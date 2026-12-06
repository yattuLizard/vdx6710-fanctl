#!/usr/bin/env python3
"""Discrete fan control for the verified Brocade VDX 6710-54 on NOS 4.1.3c."""

import argparse
from collections import namedtuple
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:
    fcntl = None


FPGA = '/proc/system/fpga'
SYSTEM_CONTROL = '/proc/system/system_control'
DEVICE_MODEL = '/proc/device-tree/model'
FAN_DEVICE = '/dev/fabsys'
LOCK = '/var/run/vdx6710-fanctl.lock'
# Files the control program and the SysV service keep for locking.
RESERVED_PATHS = (LOCK, '/var/run/vdx6710-fanctl.pid',
                  '/var/run/vdx6710-fanctl.service.lock')
TEMPSHOW = '/fabos/bin/tempshow'
SENSOR_ENV = {'PATH': '/sbin:/bin:/usr/sbin:/usr/bin',
              'CHASSIS_ROLEID': '0', 'CURRENT_VF': '128'}
MODULES = (
    ('carme_module', '/fabos/modules/carme-module.ko',
     'e94cc7462084ab26338de330353b88942f98cc4834551ffcfbdfac29f6a2f8e6'),
    ('fabsys_module', '/fabos/modules/fabsys-module.ko',
     'a97e7cbd783604aa498572a318e2cadd46fbf8bf7064f8154ec1d826b2d7cb23'),
)
NORMAL = 0x19
HIGH = 0x99
FAN_IOCTL = 0xc020df53
RPM_FLOOR = 3000
# Provisional guard from the one tested unit, not a vendor specification.
HIGH_RPM_FLOOR = 6000
HIGH_SPINUP_SECONDS = 5.0
# Consecutive slow samples after spin-up before a running control loop stops.
HIGH_RPM_CONFIRM_SAMPLES = 2
TEMP_LIMIT = 55
BOOST_RETURN_MAX = 47
POLL_SECONDS = 5
COOL_DWELL = 20
MIN_REBOOST_INTERVAL = 30
PRESETS = {'quiet': (52, 48), 'balanced': (48, 45), 'cooling': (45, 43)}
MODE_NAMES = {NORMAL: 'normal', HIGH: 'high'}
Frame = namedtuple('Frame', 'mode enabled present rpm')
Topology = namedtuple('Topology', 'direction power fans')
Sample = namedtuple('Sample', 'frame topology temperatures')


class ControlError(RuntimeError):
    pass


class PlatformMismatch(ControlError):
    pass


class Interrupted(ControlError):
    pass


class TransitionDeferred(ControlError):
    """A normal-mode request was skipped; high cooling stays in place."""


READ_ERRORS = (ControlError, OSError, subprocess.SubprocessError, UnicodeError)


def read_text(path):
    with open(path, 'r', encoding='ascii') as handle:
        return handle.read()


def parse_frame(text):
    rows = {}
    for line in text.splitlines():
        match = re.match(r'^0x([0-9a-f]+):[ \t]+(.*)$', line, re.I)
        if not match:
            continue
        address = int(match.group(1), 16)
        words = match.group(2).split()
        if len(words) == 16 and all(re.match(r'[0-9a-f]{2}\Z', word, re.I) for word in words):
            rows[address] = tuple(int(word, 16) for word in words)
    base = 0xf8000000
    needed = (base, base + 0x40, base + 0x100, base + 0x110)
    if not all(address in rows for address in needed):
        raise ControlError('Incomplete or unsupported Carme CPLD register dump')
    board, supply, fan_a, fan_b = (rows[address] for address in needed)
    if (board[0], board[7], board[8]) != (0x32, 0x92, 0x56):
        raise ControlError('Unsupported Carme CPLD fingerprint')
    counts = fan_a[12:16] + fan_b[0:2]
    if not all(0 < count < 255 for count in counts):
        raise ControlError('Invalid tachometer count')
    rpm = tuple((1351320 // (4 * count)) | 1 for count in counts)
    return Frame(fan_a[11], fan_b[2], supply[2] & 3, rpm)


def parse_topology(text):
    direction = re.search(r'^System Direction Policy is[ \t]+(FORWARD|REVERSE)[ \t]*$',
                          text, re.M)
    power = re.findall(r'^PS([12]):[ \t]+Present is[ \t]+(Good|Bad)[ \t]*$', text, re.M)
    fans = re.findall(r'^FAN[0-9-]+[ \t]+\(PS([12])\):[ \t]+Present and in[ \t]+'
                      r'(FORWARD|REVERSE) direction[ \t]*$', text, re.M)
    power.sort()
    fans.sort()
    if (not direction or [pair[0] for pair in power] != ['1', '2'] or
            [pair[0] for pair in fans] != ['1', '2']):
        raise ControlError('Missing or unsupported power/fan topology')
    return Topology(direction.group(1), tuple(pair[1] for pair in power),
                    tuple(pair[1] for pair in fans))


def parse_temperatures(text):
    values = re.findall(r'^[ \t]*(\d+)[ \t]+Ok[ \t]+(-?\d+)[ \t]+-?\d+[ \t]*$',
                        text, re.M)
    if [sensor for sensor, _ in values] != ['1', '2', '3']:
        raise ControlError('Expected three healthy temperature sensors')
    readings = tuple(int(degrees) for _, degrees in values)
    if not all(0 <= degrees <= 100 for degrees in readings):
        raise ControlError('Temperature reading is outside the plausible range')
    return readings


def read_frame():
    return parse_frame(read_text(FPGA))


def read_sample():
    raw_temp = subprocess.check_output([TEMPSHOW], env=SENSOR_ENV, timeout=4)
    temperatures = parse_temperatures(raw_temp.decode('ascii'))
    topology = parse_topology(read_text(SYSTEM_CONTROL))
    return Sample(read_frame(), topology, temperatures)


def check_frame(frame):
    if frame.mode not in MODE_NAMES:
        raise ControlError('Unknown fan mode 0x%02x' % frame.mode)
    if frame.enabled != 3 or frame.present != 3:
        raise ControlError('Both fan groups must be present and enabled')
    if min(frame.rpm) < RPM_FLOOR:
        raise ControlError('A rotor is below %d RPM' % RPM_FLOOR)


def check_sample(sample):
    check_frame(sample.frame)
    if ('Good' not in sample.topology.power or
            any(direction != sample.topology.direction for direction in sample.topology.fans)):
        raise ControlError('Power or airflow state does not permit fan control')


def validate_platform():
    if (fcntl is None or os.geteuid() != 0 or sys.byteorder != 'big' or
            os.uname().machine != 'ppc' or os.uname().release != '2.6.34.6'):
        raise PlatformMismatch('Writes require the verified PowerPC NOS platform and root')
    if read_text(DEVICE_MODEL).rstrip('\0\n') != 'brocade,SILKWORM8548':
        raise PlatformMismatch('Unsupported device-tree model')
    if not stat.S_ISCHR(os.stat(FAN_DEVICE).st_mode):
        raise PlatformMismatch('The native fan driver path is not a character device')
    loaded = {line.split()[0] for line in read_text('/proc/modules').splitlines() if line.strip()}
    for name, path, expected in MODULES:
        with open(path, 'rb') as handle:
            actual = hashlib.sha256(handle.read()).hexdigest()
        if actual != expected:
            raise PlatformMismatch('Unverified fan driver: ' + name)
        if name not in loaded:
            raise ControlError('Fan driver is not loaded: ' + name)


def wait_ready(seconds):
    deadline = time.monotonic() + seconds
    while True:
        try:
            validate_platform()
            sample = read_sample()
            check_sample(sample)
            return sample
        except (PlatformMismatch, Interrupted):
            raise
        except READ_ERRORS as error:
            if not seconds:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ControlError('Boot readiness deadline exceeded: %s' % error)
            emit('boot_wait', reason=str(error))
            time.sleep(min(POLL_SECONDS, remaining))


def revalidate_normal_request(observed):
    """Refresh temperature and topology before lowering cooling."""
    fresh = read_sample()
    check_sample(fresh)
    if fresh.topology != observed.topology:
        raise ControlError('Fan, airflow or power topology changed before the native request')
    if fresh.frame.mode != HIGH:
        raise ControlError('Fan mode changed before the native request')
    temperature = max(fresh.temperatures)
    if temperature >= TEMP_LIMIT:
        # An emergency is not a deferral: stop with high cooling in place.
        raise ControlError('Temperature reached %d C before normal-mode request; '
                           'ending with high cooling' % temperature)
    if temperature > max(observed.temperatures):
        raise TransitionDeferred('Temperature increased to %d C before normal-mode request; '
                                 'retaining high' % temperature)


def set_mode(current, requested, *, observed=None):
    if (current, requested) not in ((NORMAL, HIGH), (HIGH, NORMAL)):
        raise ControlError('Unsupported fan mode transition')
    # Only lowering cooling needs fresh telemetry; a high request must not
    # depend on the temperature command succeeding.
    if requested == NORMAL:
        if observed is None:
            raise ControlError('A normal-mode request requires an observed sample')
        revalidate_normal_request(observed)
    frame = read_frame()
    check_frame(frame)
    if frame.mode != current:
        raise ControlError('Fan mode changed before the native request')
    words = (3, 1, 0, int(requested == HIGH), 1, 0, 0, 0)
    with open(FAN_DEVICE, 'rb', buffering=0) as device:
        if fcntl.ioctl(device, FAN_IOCTL, bytearray(struct.pack('=8I', *words))) != 0:
            raise ControlError('Native fan mode request failed')
    result = read_frame()
    check_frame(result)
    if result.mode != requested:
        raise ControlError('Native fan mode request did not read back')


class ThermalPolicy:
    def __init__(self, high_at, normal_at):
        self.high_at = high_at
        self.normal_at = normal_at
        self.want_high = False
        self.cool_since = None

    def update(self, temperature, now):
        if temperature >= self.high_at:
            self.want_high = True
            self.cool_since = None
        elif temperature > self.normal_at:
            self.cool_since = None
        elif self.want_high:
            if self.cool_since is None:
                self.cool_since = now
            if now - self.cool_since >= COOL_DWELL:
                self.want_high = False
                self.cool_since = None
        return self.want_high

    def restart_cooling(self):
        """Require a fresh cooling dwell after a deferred normal-mode request."""
        self.want_high = True
        self.cool_since = None


class HighRPMMonitor:
    """Verify all six rotors after a bounded high-mode spin-up period."""
    def __init__(self):
        self.high_since = None
        self.low_samples = 0
        # Time of the latest sample that met the high-mode RPM floor.
        self.confirmed_at = None

    def note_mode(self, mode, now):
        if mode == HIGH:
            if self.high_since is None:
                self.high_since = now
        else:
            self.high_since = None
            self.low_samples = 0

    def spinup_remaining(self, frame, now):
        """Seconds left in the spin-up grace period for a high-mode frame."""
        self.note_mode(frame.mode, now)
        if frame.mode != HIGH:
            return 0
        return max(0, HIGH_SPINUP_SECONDS - (now - self.high_since))

    def observe(self, frame, now, require_confirmed=False):
        """Check rotor speed once spin-up has elapsed.

        In the control loop a single slow sample is logged and only
        HIGH_RPM_CONFIRM_SAMPLES consecutive slow samples stop control.
        require_confirmed (timed-run cleanup) fails on the first slow sample.
        """
        self.note_mode(frame.mode, now)
        if frame.mode != HIGH:
            return
        if not require_confirmed and now - self.high_since < HIGH_SPINUP_SECONDS:
            return
        if min(frame.rpm) >= HIGH_RPM_FLOOR:
            self.low_samples = 0
            self.confirmed_at = now
            return
        self.low_samples += 1
        if require_confirmed or self.low_samples >= HIGH_RPM_CONFIRM_SAMPLES:
            raise ControlError('High mode did not reach %d RPM on all rotors: %s' %
                               (HIGH_RPM_FLOOR, frame.rpm))
        emit('high_rpm_low', rpm=frame.rpm, floor=HIGH_RPM_FLOOR,
             consecutive=self.low_samples)


class FanSession:
    def __init__(self, initial, allow_normal=True):
        check_sample(initial)
        self.allow_normal = allow_normal
        self.topology = initial.topology
        self.owns_high = False
        self.last_boost = None
        # Time of the latest high-mode request made by this session.
        self.last_high_request = None
        self.release_deferred = False

    def observe(self, sample):
        check_sample(sample)
        if sample.topology != self.topology:
            raise ControlError('Fan, airflow or power topology changed')
        if self.owns_high and sample.frame.mode != HIGH:
            self.owns_high = False
            emit('native_revert', mode=MODE_NAMES[sample.frame.mode])

    def apply(self, sample, want_high, now):
        self.observe(sample)
        self.release_deferred = False
        mode = sample.frame.mode
        if want_high and mode == NORMAL:
            if (self.last_boost is not None and now - self.last_boost < MIN_REBOOST_INTERVAL
                    and max(sample.temperatures) < TEMP_LIMIT):
                raise ControlError('NOS reverted the boost within %d seconds' %
                                   MIN_REBOOST_INTERVAL)
            set_mode(NORMAL, HIGH, observed=sample)
            self.last_high_request = now
            if self.last_boost is not None:
                emit('boost_reasserted', temperature=max(sample.temperatures))
            self.owns_high = True
            self.last_boost = now
            return HIGH
        if not want_high:
            if self.owns_high and self.allow_normal:
                try:
                    set_mode(HIGH, NORMAL, observed=sample)
                except TransitionDeferred as error:
                    # Keep the owned boost and let the next sample decide again.
                    emit('normal_deferred', reason=str(error))
                    self.release_deferred = True
                    return mode
                self.owns_high = False
                mode = NORMAL
            self.last_boost = None
        return mode


def trusted_directory(path):
    """Resolve a directory and require root-controlled ancestors."""
    resolved = os.path.realpath(path)
    directory = resolved
    while True:
        info = os.stat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or
                info.st_mode & 0o022):
            raise OSError('Unsafe directory for root-owned files: ' + directory)
        parent = os.path.dirname(directory)
        if parent == directory:
            return resolved
        directory = parent


def safe_regular_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and
            info.st_nlink == 1 and not info.st_mode & 0o022)


def secure_lock_opener(path, flags):
    """Reject symlinks, special files, hardlinks and untrusted lock owners."""
    if os.geteuid() != 0:
        raise OSError('Fan control lock requires root')
    parent = trusted_directory(os.path.dirname(os.path.abspath(path)))
    resolved = os.path.join(parent, os.path.basename(path))
    fd = os.open(resolved, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not safe_regular_file(os.fstat(fd)):
            raise OSError('Unsafe root-owned lock or PID file: ' + resolved)
    except BaseException:
        os.close(fd)
        raise
    return fd


def safe_root_log_path(path):
    parent = trusted_directory(os.path.dirname(os.path.abspath(path)))
    path = os.path.join(parent, os.path.basename(path))
    for candidate in (path, path + '.1', path + '.2'):
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if not safe_regular_file(info):
            raise OSError('Unsafe root-owned log or backup file: ' + candidate)
    return path


def setup_log(path):
    logger = logging.getLogger('vdx6710-fanctl')
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if path:
        if getattr(os, 'geteuid', lambda: -1)() == 0:
            path = safe_root_log_path(path)
        handler = RotatingFileHandler(path, maxBytes=1048576, backupCount=2)
        handler.setFormatter(logging.Formatter('%(message)s'))
        logger.addHandler(handler)


def emit(event, **data):
    """Write one JSON event; output failures must never stop fan control."""
    data['event'] = event
    line = json.dumps(data, sort_keys=True)
    try:
        print(line, flush=True)
    except (OSError, ValueError):
        # A closed or broken stdout (for example a pipe whose reader exited).
        pass
    try:
        logging.getLogger('vdx6710-fanctl').info(line)
    except Exception:
        # Logging is best effort; a write that blocks cannot be caught here.
        pass


def report(event, sample, **fields):
    frame = sample.frame
    emit(event, mode=MODE_NAMES.get(frame.mode, 'unknown'), control_byte=frame.mode,
         enabled=frame.enabled, present=frame.present, temperatures=sample.temperatures,
         control_temperature=max(sample.temperatures), rpm=frame.rpm,
         group_min_rpm=(min(frame.rpm[:3]), min(frame.rpm[3:])),
         direction=sample.topology.direction, psu=sample.topology.power, **fields)


def interrupt(signum, _frame):
    raise Interrupted('Control interrupted by signal %d' % signum)


def guard_final_temperature(session, sample):
    """Apply the same emergency temperature limit to timed-run cleanup."""
    if max(sample.temperatures) >= TEMP_LIMIT:
        session.apply(sample, True, time.monotonic())
        raise ControlError('Temperature reached %d C during final verification; '
                           'ending with high cooling' % max(sample.temperatures))


def run_control(args):
    if fcntl is None:
        raise PlatformMismatch('Writes require the verified PowerPC NOS platform and root')
    with open(LOCK, 'a', opener=secure_lock_opener) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        sample = wait_ready(args.boot_wait)
        if args.boot_wait:
            report('boot_ready', sample, preset=args.preset)
        session = FanSession(sample, allow_normal=not getattr(args, 'boost_only', False))
        high_monitor = HighRPMMonitor()
        if args.boost is not None:
            if sample.frame.mode != NORMAL or max(sample.temperatures) > BOOST_RETURN_MAX:
                raise ControlError('Timed boost requires normal mode and at most %d C' %
                                   BOOST_RETURN_MAX)
        policy = ThermalPolicy(*PRESETS[args.preset]) if args.preset else None
        start = time.monotonic()
        duration = args.boost if args.boost is not None else args.seconds
        deadline = None if args.continuous else start + duration
        prior_request = None
        while True:
            tick = time.monotonic()
            elapsed = round(tick - start, 1)
            temperature = max(sample.temperatures)
            want_high = policy.update(temperature, tick) if policy else True
            want_high = want_high or temperature >= TEMP_LIMIT
            requested = 'high' if want_high else 'normal'
            high_monitor.observe(sample.frame, tick)
            # Write first so that logging can never delay emergency cooling.
            # The reported tachometers and mode belong to the sample before any write.
            actual = session.apply(sample, want_high, tick)
            if requested != prior_request:
                emit('target_change', requested=requested, temperature=temperature, seconds=elapsed)
                prior_request = requested
            if policy is not None and session.release_deferred:
                # The release did not happen; start the cooling dwell again.
                policy.restart_cooling()
            high_monitor.note_mode(actual, time.monotonic())
            report('sample', sample, requested=requested, mode_after=MODE_NAMES[actual],
                   seconds=elapsed, preset=args.preset)
            if temperature >= TEMP_LIMIT:
                raise ControlError('Temperature reached %d C; ending with high cooling' % temperature)
            next_tick = tick + POLL_SECONDS
            if deadline is not None:
                next_tick = min(next_tick, deadline)
            time.sleep(max(0, next_tick - time.monotonic()))
            if deadline is not None and time.monotonic() >= deadline:
                break
            sample = read_sample()

        final = read_sample()
        session.observe(final)
        guard_final_temperature(session, final)
        if (policy is not None and final.frame.mode == NORMAL and
                policy.update(max(final.temperatures), time.monotonic())):
            # The preset asks for cooling at the deadline: request it before
            # ending instead of leaving the unit at normal speed.
            session.apply(final, True, time.monotonic())
            emit('final_boost', temperature=max(final.temperatures), preset=args.preset)
            final = read_sample()
            session.observe(final)
            guard_final_temperature(session, final)
        # A boost requested shortly before the deadline gets its full spin-up
        # period before the final rotor check.
        spinup = high_monitor.spinup_remaining(final.frame, time.monotonic())
        if spinup > 0:
            time.sleep(spinup)
            final = read_sample()
            session.observe(final)
            guard_final_temperature(session, final)
        high_monitor.observe(final.frame, time.monotonic(), require_confirmed=True)
        if (session.last_high_request is not None and
                (high_monitor.confirmed_at is None or
                 high_monitor.confirmed_at <= session.last_high_request)):
            # Every high request must be confirmed after it was made; an earlier
            # confirmed boost does not cover a later request that NOS reverted.
            raise ControlError('High mode was requested but %d RPM on all rotors was never '
                               'confirmed' % HIGH_RPM_FLOOR)
        # A timed preset must not bypass its own cooling dwell at the deadline.
        final_temperature = max(final.temperatures)
        release_allowed = final_temperature <= BOOST_RETURN_MAX
        if policy is not None:
            release_allowed = release_allowed and not policy.update(
                final_temperature, time.monotonic())
        if (session.allow_normal and session.owns_high and release_allowed and
                session.apply(final, False, time.monotonic()) == NORMAL):
            time.sleep(3)
            final = read_sample()
            session.observe(final)
            guard_final_temperature(session, final)
            if final.frame.mode != NORMAL:
                raise ControlError('Normal mode was not confirmed at the end of the timed run')
        if (policy is not None and final.frame.mode != HIGH and
                policy.update(max(final.temperatures), time.monotonic())):
            # The last sample still calls for cooling (for example after the
            # release or a native revert during spin-up): this is not success.
            raise ControlError('Preset %s still requested high cooling at %d C but the fans '
                               'ended at normal speed' % (args.preset, max(final.temperatures)))
        report('finished', final, boost_retained=session.owns_high)


def overlaps_reserved_path(log_path):
    """True if the log or one of its rotated backups is a lock or PID file."""
    reserved = {os.path.realpath(path) for path in RESERVED_PATHS}
    base = os.path.realpath(os.path.abspath(log_path))
    return any(candidate in reserved for candidate in (base, base + '.1', base + '.2'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--preset', choices=sorted(PRESETS))
    modes.add_argument('--boost', type=int, metavar='SECONDS',
                       help='temporarily request high mode for 5 to 30 seconds')
    parser.add_argument('--seconds', type=int, help='preset run length (default 120 seconds)')
    parser.add_argument('--continuous', action='store_true', help='run the selected preset until stopped')
    parser.add_argument('--boost-only', action='store_true',
                        help='never request normal mode; leave reductions to NOS')
    parser.add_argument('--boot-wait', type=int, default=0, metavar='SECONDS',
                        help='wait for healthy startup telemetry (continuous mode only)')
    parser.add_argument('--log-file', help='append JSON events to a rotating log')
    args = parser.parse_args()
    if args.boost_only and not (args.preset or args.boost is not None):
        parser.error('--boost-only requires --preset or --boost')
    if args.boost is not None and not 5 <= args.boost <= 30:
        parser.error('--boost must be 5 to 30 seconds')
    if (args.seconds is not None or args.continuous) and not args.preset:
        parser.error('--seconds and --continuous require a preset')
    if args.seconds is not None and (not 5 <= args.seconds <= 3600 or args.continuous):
        parser.error('--seconds must be 5 to 3600 and cannot be used with --continuous')
    if not 0 <= args.boot_wait <= 600 or (args.boot_wait and not args.continuous):
        parser.error('--boot-wait must be 0 to 600 and requires --continuous')
    if args.log_file and overlaps_reserved_path(args.log_file):
        parser.error('--log-file must not use a lock or PID file path')
    if args.seconds is None:
        args.seconds = 120
    try:
        if getattr(os, 'geteuid', lambda: -1)() == 0:
            os.umask(0o077)
        setup_log(args.log_file)
        if args.preset or args.boost is not None:
            signal.signal(signal.SIGTERM, interrupt)
            signal.signal(signal.SIGINT, interrupt)
            run_control(args)
        else:
            report('status', read_sample())
    except READ_ERRORS as error:
        emit('error', reason=str(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
