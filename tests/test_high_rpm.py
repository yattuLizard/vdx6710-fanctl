import unittest
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import vdx6710_fanctl as fanctl


class HighRPMMonitorTest(unittest.TestCase):
    def frame(self, mode, rpm):
        return fanctl.Frame(mode, 3, 3, rpm)

    def test_spinup_grace_then_rejects_persistently_slow_rotor(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.note_mode(fanctl.HIGH, 0)
        slow = self.frame(fanctl.HIGH, (7600,) * 5 + (3593,))
        with patch.object(fanctl, 'emit') as logged:
            monitor.observe(slow, 4.99)
            logged.assert_not_called()
            monitor.observe(slow, 5)
            self.assertEqual(logged.call_args[0][0], 'high_rpm_low')
            with self.assertRaisesRegex(fanctl.ControlError, 'High mode did not reach'):
                monitor.observe(slow, 10)

    def test_single_slow_sample_is_forgiven(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.note_mode(fanctl.HIGH, 0)
        slow = self.frame(fanctl.HIGH, (7600,) * 5 + (3593,))
        fast = self.frame(fanctl.HIGH, (7600,) * 6)
        with patch.object(fanctl, 'emit'):
            monitor.observe(slow, 5)
            monitor.observe(fast, 10)
            monitor.observe(slow, 15)
            self.assertEqual(monitor.low_samples, 1)

    def test_all_six_rotors_reach_high(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.observe(self.frame(fanctl.HIGH, (7507,) * 6), 0)
        monitor.observe(self.frame(fanctl.HIGH, (7507,) * 6), 5)

    def test_normal_resets_grace_and_count(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.note_mode(fanctl.HIGH, 0)
        with patch.object(fanctl, 'emit'):
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 5)
            monitor.observe(self.frame(fanctl.NORMAL, (3593,) * 6), 10)
            self.assertEqual(monitor.low_samples, 0)
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 20)
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 24)
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 25)
            with self.assertRaises(fanctl.ControlError):
                monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 30)

    def test_spinup_remaining(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.note_mode(fanctl.HIGH, 5)
        self.assertEqual(monitor.spinup_remaining(self.frame(fanctl.HIGH, (3593,) * 6), 7), 3)
        self.assertEqual(monitor.spinup_remaining(self.frame(fanctl.HIGH, (7600,) * 6), 11), 0)
        self.assertEqual(monitor.spinup_remaining(self.frame(fanctl.NORMAL, (3593,) * 6), 12), 0)

    def test_timed_finish_cannot_claim_unconfirmed_high(self):
        monitor = fanctl.HighRPMMonitor()
        with self.assertRaises(fanctl.ControlError):
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 0,
                            require_confirmed=True)


class TimedFinishSpinupTest(unittest.TestCase):
    def sample(self, mode, temp, rpm):
        return fanctl.Sample(fanctl.Frame(mode, 3, 3, (rpm,) * 6),
                             fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                            ('FORWARD', 'FORWARD')),
                             (temp, 40, 40))

    def run_late_boost(self, final_samples):
        # Cooling preset: high is requested at t=5, two seconds before the deadline.
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=7, continuous=False)
        clock = [0.0]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        later = [self.sample(fanctl.NORMAL, 46, 3600)] + final_samples
        with patch.object(fanctl.fcntl, 'flock'), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=self.sample(fanctl.NORMAL, 44, 3600)), \
             patch.object(fanctl, 'read_sample', side_effect=later), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode') as write, \
             patch.object(fanctl, 'emit'):
            fanctl.run_control(args)
        return sleeps, [call[0] for call in write.call_args_list]

    def test_waits_for_spinup_before_final_rpm_check(self):
        sleeps, writes = self.run_late_boost([
            self.sample(fanctl.HIGH, 46, 3600),   # deadline: still spinning up
            self.sample(fanctl.HIGH, 46, 7600),   # after the remaining grace
        ])
        self.assertIn(3, sleeps)
        # 46 C is above the cooling preset's release point, so the boost is
        # retained at the deadline instead of being lowered.
        self.assertEqual(writes, [(fanctl.NORMAL, fanctl.HIGH)])

    def test_still_slow_after_spinup_fails_without_normal_write(self):
        with self.assertRaisesRegex(fanctl.ControlError, 'High mode did not reach'):
            self.run_late_boost([
                self.sample(fanctl.HIGH, 46, 3600),
                self.sample(fanctl.HIGH, 46, 3600),
            ])

    def test_overheat_after_spinup_wait_fails_with_high_cooling(self):
        with self.assertRaisesRegex(fanctl.ControlError, 'during final verification'):
            self.run_late_boost([
                self.sample(fanctl.HIGH, 46, 3600),
                self.sample(fanctl.HIGH, 55, 7600),
            ])
