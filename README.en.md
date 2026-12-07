# VDX6710 Fan Control

[![Tests](https://github.com/yattuLizard/vdx6710-fanctl/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/yattuLizard/vdx6710-fanctl/actions/workflows/tests.yml) [![Gitleaks](https://github.com/yattuLizard/vdx6710-fanctl/actions/workflows/gitleaks.yml/badge.svg?branch=main)](https://github.com/yattuLizard/vdx6710-fanctl/actions/workflows/gitleaks.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[日本語](README.md) | English

> [!WARNING]
> This is an experimental, unofficial fan controller for the Brocade VDX 6710-54. It does not intentionally reduce fan speeds below the stock normal mode, but uses an undocumented driver interface that may interfere with built-in thermal management and cause overheating, hardware damage, or network outages.
>
> Hardware tests were limited to one device. Full trials used earlier revisions; the current revision received short manual checks and one 12-hour supervised run. There is no independent hardware watchdog. Do not use this software on production or unattended systems.
>
> ---
>
> 本ソフトウェアはBrocade VDX 6710-54向けの非公式な実験用ファン制御プログラムです．標準回転以下への低速化は意図していませんが，非公開のドライバインターフェースを利用するため，装置標準の冷却制御と競合し，過熱，機器故障，ネットワーク障害を引き起こす可能性があります．
>
> 実機試験は1台の検証個体に限定されています．本格的な試験は旧版のコードで行い，現行版は短時間の手動確認と，監視付きの12時間の連続運転1回のみです．独立したハードウェアウォッチドッグはありません．本番環境や無人運転での使用は推奨しません．

Experimental temperature-based fan control for the Brocade VDX 6710-54, switching between the stock normal and high fan modes through the existing NOS driver. The original hardware tests recorded approximately 3,500–3,600 RPM in normal mode and 7,500–7,900 RPM in high mode. Platform and driver fingerprints are checked before control.

## Features

- Two discrete fan modes using the native driver, without intentionally reducing fan speed below stock normal mode.
- Three temperature presets, using three temperature sensors and six rotor tachometers.
- Optional `--boost-only` mode that leaves fan-speed reductions to NOS.
- Platform checks, driver SHA-256 verification, rotating JSON logs, and mocked regression tests.

## Documentation

- [Hardware observations and driver interface (Japanese)](docs/hardware.ja.md)
- [Continuous operation and SysV startup (Japanese)](docs/service.ja.md)
- [Initial hardware test records](results/hardware-summary.json)
- [Deployment and reboot verification](results/quiet-deployment.json)
- [MIT License](LICENSE)

## Hardware test results

> [!NOTE]
> The following measurements are historical results from November 27, 2026, not tests of the current controller. The boost and temperature-driven trials are recorded in [hardware-summary.json](results/hardware-summary.json); its controller SHA-256 differs from the current source. The controller and init script used in the deployment and reboot test match [the initial commit `4072492`](https://github.com/yattuLizard/vdx6710-fanctl/tree/40724926096bdab4c57b3fd8c1dcc32b9f53f86d) ([quiet-deployment.json](results/quiet-deployment.json)). Later safety changes have been tested with mocked hardware on a development PC. The current revision received only the [manual checks on December 6–7, 2026](#manual-checks-on-december-67-2026); startup after a reboot and a 12-hour run were checked, but longer operation and behavior under load were not.

### Normal and high fan speeds

![Minimum and maximum RPM across six rotors in the normal/high test](docs/images/fan-speed-measurements.svg)

The historical 12-second boost test recorded approximately 3,500–3,600 RPM in normal mode and 7,500–7,900 RPM in high mode. Each range represents the minimum and maximum of six rotors.

### Temperature-based control

![Measured temperatures and requested mode during the cooling preset trial](docs/images/cooling-trial.svg)

During the historical 180-second `cooling` trial, high mode was requested at 46°C. The normal-mode request occurred at 112.2 seconds after observations at or below 43°C for 20 seconds. The chart shows six recorded samples and the request history; dashed lines interpolate between samples rather than representing continuous raw data.

The test unit had port-side exhaust, only PSU 1 powered, and both fan groups enabled. Other configurations, high-load thermal behavior, and long-term operation were not validated.

### Manual checks on December 6–7, 2026

The controller was temporarily copied to the same unit (NOS 4.1.3c) and exercised over the serial console. Afterwards the fans were returned to normal mode and the copied files were removed. On that day both PSUs reported `Good` and the airflow direction was `REVERSE`, which differs from the November trials. The controller in `fba51f3` and the init script in `1de83e0` and later are identical to the current ones.

| Commit | Check | Result |
| --- | --- | --- |
| `fce7bd2` (controller SHA-256 `cb8ae55f`…) | `--boost 10` | Minimum of six rotors in high mode: 7,039 RPM; returned to normal afterwards |
| same | Log and lock safety | Rejected a symlinked log, a log under `/tmp`, a symlinked lock and a world-writable lock, with no fan writes |
| same | SysV init script | `start`, `status`, `stop`, duplicate-start protection and lock rejection of a second process |
| same | `--boost 10 --boost-only` | High mode kept at exit; NOS did not return to normal during the next 120 seconds while the maximum temperature fell from 46°C to 43°C |
| `dff7d57` (controller SHA-256 `79856b1b`…) | `--boost 10` | Minimum of six rotors in high mode: 6,895 RPM; returned to normal afterwards |
| same | Stdout reader exits early | Boost and return to normal completed; exit code 0 |
| same | `--log-file` set to the PID file path | Rejected before start |
| same | `--boost 10 --boost-only` | High mode kept at exit |
| `1de83e0` (controller SHA-256 `58d51ceb`…, init script `c7240109`…) | `--preset cooling --seconds 900` | Started at a 47°C maximum and requested high mode; boosted and returned to normal three times between 43°C and 47°C. NOS returned high mode to normal twice; both times more than 30 seconds had passed since the last request, so high mode was requested again. Minimum of six rotors in high mode: 6,895 RPM; ended at 44°C in normal mode with exit code 0 |
| same | Boost at the deadline (N04) | 10-second run with only the preset decision replaced by "normal during the run, high at the deadline". High mode was requested at the deadline, 7,039 RPM confirmed on all six rotors, and the run exited with high mode retained and exit code 0 |
| same | Init script PID check (N07) | The start time recorded in the PID file matched `/proc`. With only the start time changed, `status` reported the service as not running; a PID-only file from an earlier version was still recognized. `stop` stopped the service |
| `fba51f3` (controller SHA-256 `d5240355`…, December 7) | Final re-check of cleanup (R01) | 10-second run with only the preset decision replaced by "high during the run, release at the deadline, then high again". Minimum of six rotors in high mode: 7,039 RPM; after the release to normal the run exited with an error (exit code 1) instead of success, with the fans at normal speed |
| same | `--boost 10` | Minimum of six rotors in high mode: 7,039 RPM; returned to normal afterwards, exit code 0 |
| same | `--preset balanced --seconds 900` | The maximum temperature stayed at 47°C, below the 48°C threshold; normal mode throughout, exit code 0. No transition to high mode occurred |
| same | `--preset quiet --seconds 600` | The maximum temperature stayed at 47°C; normal mode throughout, exit code 0 |
| same (init script `c7240109`…) | Startup after a reboot | Registered in `rc3.d` and rebooted with `reboot` from the root shell. About 119 seconds after confirming, the service start message appeared before the login prompt. After logging in again, the kernel boot ID had changed and the same PID was running `--preset quiet --continuous --boot-wait 300`. It logged `boot_wait` 21 times until all temperature sensors were healthy, then `boot_ready` (43°C maximum); about 470 seconds later it was still in normal mode at 46°C. The service was then stopped and removed |
| same | 12-hour run as a service (`--preset quiet --continuous`) | Started with `start` on December 7 and checked 143 times at 5-minute intervals. The PID never changed and every check reported `running`. Over about 43,300 seconds, the 5-minute checks saw a maximum of 49°C, no high-mode requests, a minimum of 3,379 RPM across six rotors in normal mode, and no errors. The log rotated at 1 MB and leveled off at about 3.1 MB across three files. Resident memory (VmRSS) at the end: 7,260 kB. Stopped with `stop` and removed |

Operation beyond 12 hours was not checked with the current revision. The temperature never reached the `quiet` and `balanced` thresholds, so only staying in normal mode was checked; their transitions to high mode were not checked on the switch. The unit's Python 3.3.2 lacks `unittest`, so the unit tests were not run on the switch.

## Verified platform

| Item | Hardware test environment |
| --- | --- |
| Switch | Brocade VDX 6710-54 |
| Firmware | NOS 4.1.3c, PowerPC Linux 2.6.34.6 |
| Python | Device-provided Python 3.3.2 |
| Cooling | Two combined PSU/fan FRUs, six tachometer readings |
| Airflow and power | November 2026: port-side exhaust, PSU 1 powered, both fan groups enabled. December 6–7, 2026: `REVERSE` airflow, both PSUs `Good`, both fan groups enabled |

Control requires an authorized root shell on the switch. Before writing, the controller checks the architecture, byte order, kernel release, device-tree model, character device, loaded module names, and on-disk driver SHA-256 fingerprints. The module hash check is not an attestation of the loaded kernel memory. Do not assume compatibility with other hardware or NOS versions.

## Usage

Copy `vdx6710_fanctl.py` to the switch. Run it **on the switch**, from the directory containing the file, not on your development PC.

Read-only telemetry:

```sh
/usr/local/python/3.3.2/bin/python3 vdx6710_fanctl.py
```

This reports JSON with airflow direction, PSU state, three temperature readings and six rotor speeds. Exit code 0 is not a thermal health check.

An example of a supervised finite trial, using the boost-only option to avoid explicitly requesting normal mode:

```sh
/usr/local/python/3.3.2/bin/python3 vdx6710_fanctl.py --preset quiet --seconds 120 --boost-only
```

| Option | Behavior |
| --- | --- |
| No arguments | Read-only status |
| `--preset NAME` | `quiet`, `balanced`, or `cooling` |
| `--seconds N` | Finite preset run, 5–3,600 seconds, default 120 |
| `--boost N` | Request high mode for a finite trial, 5–30 seconds; starts only in normal mode at or below 47°C |
| `--boost-only` | Never request normal mode; leave speed reductions to NOS |
| `--continuous` | Run the selected preset until stopped or a fault occurs |
| `--boot-wait N` | Startup readiness wait, 0–600 seconds; requires continuous mode |
| `--log-file PATH` | Rotate JSON logs at 1 MiB with two backups (must not overlap the lock or PID files) |

The preset and manual boost are mutually exclusive. Continuous mode cannot be combined with a finite preset duration. A finite run can take longer than requested because of spin-up and final verification; high mode may remain active after it ends.

### Temperature presets

| Preset | Request high at or above | Consider returning to normal at or below |
| --- | ---: | ---: |
| `quiet` | 52°C | 48°C |
| `balanced` | 48°C | 45°C |
| `cooling` | 45°C | 43°C |

The controller polls approximately every five seconds and uses the highest of the three sensor readings. The policy requires 20 seconds of cool observations before releasing its own high-mode request. This is an experimental policy, not a vendor-validated thermal profile. With `--boost-only`, it does not issue normal-mode requests, including at timed cleanup. NOS may maintain high mode indefinitely.

High-mode RPM monitoring allows five seconds for spin-up. Below 6,000 RPM on any rotor after that grace period, the first low sample is logged as `high_rpm_low`; two consecutive low samples stop the running loop. At finite cleanup, if high mode is observed, the controller waits out any remaining grace and checks the RPM in the final high-mode sample. These provisional limits come from one unit's measurements, not vendor specifications.

A timed run may consider returning its own high request to normal at or below 47°C, subject to topology, temperature and preset policy checks. The preset additionally checks its release condition and cooling dwell. A fresh temperature increase can defer the reduction. Normal mode is not guaranteed at exit.

## Safety checks and limitations

- Both fan groups must be present and enabled; all six measured rotor speeds must be at least 3,000 RPM. Three valid temperature readings, at least one healthy PSU, and matching airflow directions are required.
- On invalid observations or changes in the verified topology, control stops rather than continuing writes.
- An already-high mode at startup is not assumed to be owned by this controller. When NOS reverts a required boost, the controller normally reasserts it only after at least 30 seconds since its previous request; an earlier revert stops control. The emergency threshold bypasses that cooldown.
- In the regular loop and final temperature checks, the controller attempts to request high and abort at 55°C or above when it can validate the state. This is not a hardware fail-safe or a guaranteed response time.
- The shared mode byte cannot distinguish a high request from NOS from an identical request made by this program. `--boost-only` avoids sending reductions, but does not guarantee full coordination with the native controller.
- If pre-reduction revalidation sees 55°C or above, the controller keeps high mode and exits with an error. A reduction deferred by a temperature rise restarts the preset's 20-second cooling dwell. At exit, the controller checks that the latest high-mode request was followed by a sample with all six rotors at 6,000 RPM or more; a run that ends with that request unconfirmed (including a native revert, even after an earlier confirmed boost) exits with an error. An earlier request that NOS reverted before confirmation does not fail the run if a later request is confirmed, so success of every high request is not guaranteed. Exceptions while writing to stdout or the log file do not stop control, and high requests in the loop and at timed cleanup are issued before the corresponding log output. A write that blocks without returning can still stall control. If the preset asks for high mode at timed cleanup while the fans are at normal speed, the controller requests high mode, confirms all six rotors and exits with high mode retained. If the last sample of cleanup still calls for high mode while the fans are at normal speed (for example a temperature rise right after the release, or a native revert during spin-up), the run exits with an error instead of success. Neither exit code 0 nor a `finished` event proves that all cooling requests were satisfied.
- The init script does not check the process start time for a PID file in the earlier PID-only format, and the race between identifying the process and sending the stop signal cannot be fully closed on this kernel.
- The temperature command has a four-second timeout, but kernel `/proc` reads and driver ioctls have no explicit execution deadline. A blocked kernel operation can prevent the polling interval or boot deadline from being met.
- There is no independent watchdog. After a process fault, signal or OS failure, continued cooling depends on NOS and the hardware; the program does not attempt to reduce speed after an abnormal observation or signal.
- Actual thermal transitions of the `quiet` and `balanced` presets, other hardware units, behavior under load, and operation beyond 12 hours are not hardware-validated. Startup of the current service after a reboot received only a short check, and continuous operation one 12-hour run.

## Continuous operation and SysV startup

The included [init script](scripts/vdx6710-fanctl.init) uses `--preset quiet --continuous --boot-wait 300` and logs to `/var/log/vdx6710-fanctl.log`. Its default is still bidirectional control, not boost-only. Automatic startup is an experimental, opt-in deployment configuration; it should not be enabled for production or unattended use.

The original deployment/reboot test (initial commit) recorded automatic service startup approximately 118.2 seconds after reload confirmation. After about 181.7 seconds of operation the maximum temperature was 44°C, with group minima of 3,593 and 3,557 RPM. A simulated-temperature test on the original device verified the quiet policy's 52°C increase and 48°C / 20-second release conditions. This does not validate physical transitions or the current version.

See [service.ja.md](docs/service.ja.md) for paths and service commands. A running PID or successful stop does not confirm the cooling mode or healthy temperatures; check NOS environmental telemetry independently. The root-owned control, service and logging paths must be protected. When running as root, use a trusted directory and regular log files with no untrusted owner, writable permission, symlink or extra hardlink. The controller checks the existing log and its two backups.

## Logs and tests

The `sample` event reports the mode and RPM before a write. The `mode_after` field records the resulting mode; the next sample provides new rotor measurements. Do not treat a successful write or mode read-back as proof of actual acceleration.

Run the mocked unit tests from the repository root on a development PC:

```sh
python -m unittest discover -s tests -v
```

The Tests workflow runs the unit suite and checks Python 3.3 syntax, embedded init-script Python, shell syntax, and JSON syntax. The Gitleaks workflow scans Git history and current files. Syntax checks do not establish runtime compatibility with Python 3.3.2; CI does not establish hardware safety.

## Related project and license

- [vdx6740-fanctl](https://github.com/yattuLizard/vdx6740-fanctl) — Experimental fan control for a different switch model, VDX 6740. The hardware and control strategy are different; the implementations are not interchangeable.
- [MIT License](LICENSE) applies to the original code and documentation. This project is unofficial and does not imply vendor endorsement.
