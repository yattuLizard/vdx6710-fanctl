import unittest
from unittest.mock import Mock, mock_open, patch
import struct

import vdx6710_fanctl as fanctl


FPGA = """CP Read CPLD Registers (fpgaAddr=0x0f8000000):
0x0f8000000: 32 00 00 00 00 00 00 92 56 00 00 00 00 00 00 00
0x0f8000040: 00 3f 03 00 23 22 01 00 30 03 02 00 04 84 11 10
0x0f8000100: 00 00 00 3f 00 07 00 07 00 00 07 19 5d 5e 5d 5e
0x0f8000110: 61 5e 03 00 00 00 00 00 00 00 00 00 00 00 00 00
0x0f8000130: 62
"""
SYSTEM = """
System Direction Policy is FORWARD

PS1:     Present is  Good
PS2:     Present is  Bad
FAN1-2-3 (PS1):    Present and in  FORWARD direction
FAN3-4-5 (PS2):    Present and in  FORWARD direction
"""
TEMPS = """Sensor	State		Centigrade     Fahrenheit
  ID
=================================================
  1	Ok           	    45	   113
  2	Ok           	    43	   109
  3	Ok           	    42	   107
"""


class TelemetryTest(unittest.TestCase):
    def test_byte_layout_and_six_counter_conversion(self):
        frame = fanctl.parse_frame(FPGA)
        self.assertEqual(frame, fanctl.Frame(0x19, 3, 3, (3633, 3593, 3633, 3593, 3483, 3593)))
        fanctl.check_frame(frame)

    def test_rejects_other_board(self):
        with self.assertRaisesRegex(fanctl.ControlError, 'fingerprint'):
            fanctl.parse_frame(FPGA.replace('00 92 56', '00 83 56'))

    def test_rejects_missing_bank(self):
        with self.assertRaisesRegex(fanctl.ControlError, 'register dump'):
            fanctl.parse_frame(FPGA.replace('0x0f8000110', '0x0f8000120'))

    def test_rejects_invalid_count(self):
        for value in ('00', 'ff'):
            with self.assertRaisesRegex(fanctl.ControlError, 'tachometer count'):
                fanctl.parse_frame(FPGA.replace('61 5e 03', value + ' 5e 03'))

    def test_limits_use_all_six_rotors_and_both_groups(self):
        frame = fanctl.parse_frame(FPGA)
        with self.assertRaisesRegex(fanctl.ControlError, 'below'):
            fanctl.check_frame(frame._replace(rpm=(3600, 3600, 3600, 3550, 3550, 2999)))
        with self.assertRaisesRegex(fanctl.ControlError, 'present and enabled'):
            fanctl.check_frame(frame._replace(enabled=1))
        with self.assertRaisesRegex(fanctl.ControlError, 'present and enabled'):
            fanctl.check_frame(frame._replace(present=1))

    def test_temperature_parser_requires_all_three_ids(self):
        self.assertEqual(fanctl.parse_temperatures(TEMPS), (45, 43, 42))
        with self.assertRaisesRegex(fanctl.ControlError, 'three healthy'):
            fanctl.parse_temperatures(TEMPS.replace('3\tOk', '2\tOk'))

    def test_misaligned_airflow_prevents_control(self):
        text = SYSTEM.replace('and in  FORWARD direction', 'and in  REVERSE direction', 1)
        sample = fanctl.Sample(fanctl.parse_frame(FPGA), fanctl.parse_topology(text), (45, 43, 42))
        with self.assertRaisesRegex(fanctl.ControlError, 'Power or airflow'):
            fanctl.FanSession(sample)

    def test_reads_sensors_without_login_shell(self):
        with patch.object(fanctl.subprocess, 'check_output', return_value=TEMPS.encode()) as execute, \
             patch.object(fanctl, 'read_text', side_effect=[SYSTEM, FPGA]):
            sample = fanctl.read_sample()
        self.assertEqual(sample.topology.power, ('Good', 'Bad'))
        execute.assert_called_once_with([fanctl.TEMPSHOW], env=fanctl.SENSOR_ENV, timeout=4)


class ControlTest(unittest.TestCase):
    def setUp(self):
        frame = fanctl.parse_frame(FPGA)
        topology = fanctl.parse_topology(SYSTEM)
        self.normal = fanctl.Sample(frame, topology, (45, 43, 42))
        self.high = self.normal._replace(frame=frame._replace(mode=fanctl.HIGH))

    def test_every_preset_increases_immediately_and_waits_to_release(self):
        for high, low in fanctl.PRESETS.values():
            policy = fanctl.ThermalPolicy(high, low)
            self.assertFalse(policy.update(high - 1, 0))
            self.assertTrue(policy.update(high, 1))
            self.assertTrue(policy.update(low, 5))
            self.assertTrue(policy.update(low, 24))
            self.assertFalse(policy.update(low, 25))

    def test_temperature_rise_restarts_cool_dwell(self):
        policy = fanctl.ThermalPolicy(45, 43)
        policy.update(45, 0)
        policy.update(43, 5)
        policy.update(44, 20)
        self.assertTrue(policy.update(43, 25))
        self.assertFalse(policy.update(43, 45))

    def test_only_owned_boost_is_released(self):
        with patch.object(fanctl, 'set_mode') as write:
            session = fanctl.FanSession(self.high)
            self.assertEqual(session.apply(self.high, False, 0), fanctl.HIGH)
            self.assertEqual(write.call_count, 0)
            self.assertEqual(session.apply(self.normal, True, 5), fanctl.HIGH)
            self.assertEqual(session.apply(self.high, True, 10), fanctl.HIGH)
            self.assertEqual(session.apply(self.high, False, 30), fanctl.NORMAL)
            self.assertEqual([call[0] for call in write.call_args_list],
                             [(fanctl.NORMAL, fanctl.HIGH), (fanctl.HIGH, fanctl.NORMAL)])

    def test_yields_if_power_state_changes(self):
        power = self.high.topology._replace(power=('Good', 'Good'))
        with patch.object(fanctl, 'set_mode') as write:
            session = fanctl.FanSession(self.normal)
            session.apply(self.normal, True, 0)
            with self.assertRaisesRegex(fanctl.ControlError, 'topology changed'):
                session.apply(self.high._replace(topology=power), False, 30)
            write.assert_called_once_with(fanctl.NORMAL, fanctl.HIGH, observed=self.normal)

    def test_yields_on_an_early_native_revert(self):
        with patch.object(fanctl, 'set_mode') as write, patch.object(fanctl, 'emit'):
            session = fanctl.FanSession(self.normal)
            session.apply(self.normal, True, 0)
            with self.assertRaisesRegex(fanctl.ControlError, 'within 30 seconds'):
                session.apply(self.normal, True, 10)
            write.assert_called_once_with(fanctl.NORMAL, fanctl.HIGH, observed=self.normal)

    def test_reboosts_after_a_late_native_revert_if_still_needed(self):
        with patch.object(fanctl, 'set_mode') as write, patch.object(fanctl, 'emit') as logged:
            session = fanctl.FanSession(self.normal)
            session.apply(self.normal, True, 0)
            self.assertEqual(session.apply(self.normal, True, 90), fanctl.HIGH)
            self.assertEqual(write.call_count, 2)
            logged.assert_called_with('boost_reasserted', temperature=45)

    def test_keeps_normal_if_nos_reverts_after_cooling(self):
        with patch.object(fanctl, 'set_mode') as write, patch.object(fanctl, 'emit'):
            session = fanctl.FanSession(self.normal)
            session.apply(self.normal, True, 0)
            self.assertEqual(session.apply(self.normal, False, 90), fanctl.NORMAL)
            self.assertFalse(session.owns_high)
            write.assert_called_once_with(fanctl.NORMAL, fanctl.HIGH, observed=self.normal)

    def test_does_not_write_unknown_modes(self):
        with patch.object(fanctl, 'read_frame') as read:
            with self.assertRaisesRegex(fanctl.ControlError, 'Unsupported'):
                fanctl.set_mode(fanctl.HIGH, 0x18, observed=self.high)
            self.assertEqual(read.call_count, 0)

    def test_carme_uses_a_32_byte_native_request(self):
        driver = Mock()
        driver.ioctl.return_value = 0
        with patch.object(fanctl, 'read_sample') as fresh, \
             patch.object(fanctl, 'read_frame', side_effect=[self.normal.frame, self.high.frame]), \
             patch.object(fanctl, 'fcntl', driver), patch('builtins.open', mock_open()):
            fanctl.set_mode(fanctl.NORMAL, fanctl.HIGH, observed=self.normal)
        fresh.assert_not_called()
        request, payload = driver.ioctl.call_args[0][1:]
        self.assertEqual(request, 0xc020df53)
        self.assertEqual(len(payload), 32)
        self.assertEqual(struct.unpack('=8I', payload), (3, 1, 0, 1, 1, 0, 0, 0))

    def test_boot_retries_until_healthy_without_fan_writes(self):
        incomplete = fanctl.ControlError('Missing temperature telemetry')
        with patch.object(fanctl, 'validate_platform'), \
             patch.object(fanctl, 'read_sample', side_effect=[incomplete, self.normal]), \
             patch.object(fanctl.time, 'monotonic', return_value=0), \
             patch.object(fanctl.time, 'sleep') as sleep, \
             patch.object(fanctl, 'emit') as log, patch.object(fanctl, 'set_mode') as write:
            self.assertEqual(fanctl.wait_ready(300), self.normal)
        sleep.assert_called_once_with(fanctl.POLL_SECONDS)
        log.assert_called_once_with('boot_wait', reason=str(incomplete))
        self.assertEqual(write.call_count, 0)

    def test_boot_readiness_deadline_is_reported(self):
        sensor_error = fanctl.ControlError('Sensor not ready')
        with patch.object(fanctl, 'validate_platform'), \
             patch.object(fanctl, 'read_sample', side_effect=sensor_error), \
             patch.object(fanctl.time, 'monotonic', side_effect=[0, 300]), \
             patch.object(fanctl.time, 'sleep') as sleep:
            with self.assertRaisesRegex(fanctl.ControlError, 'deadline exceeded: Sensor not ready'):
                fanctl.wait_ready(300)
        self.assertEqual(sleep.call_count, 0)

    def test_boot_does_not_retry_unsupported_platform_or_interruption(self):
        for error in (fanctl.PlatformMismatch('Wrong platform'), fanctl.Interrupted('SIGTERM')):
            with patch.object(fanctl, 'validate_platform', side_effect=error), \
                 patch.object(fanctl.time, 'sleep') as sleep:
                with self.assertRaises(type(error)):
                    fanctl.wait_ready(300)
            self.assertEqual(sleep.call_count, 0)


if __name__ == '__main__':
    unittest.main()
