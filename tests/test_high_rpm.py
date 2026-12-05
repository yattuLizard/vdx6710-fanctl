import unittest

import vdx6710_fanctl as fanctl


class HighRPMMonitorTest(unittest.TestCase):
    def frame(self, mode, rpm):
        return fanctl.Frame(mode, 3, 3, rpm)

    def test_spinup_grace_then_rejects_one_slow_rotor(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.note_mode(fanctl.HIGH, 0)
        slow = self.frame(fanctl.HIGH, (7600,) * 5 + (3593,))
        monitor.observe(slow, 4.99)
        with self.assertRaisesRegex(fanctl.ControlError, 'High mode did not reach'):
            monitor.observe(slow, 5)

    def test_all_six_rotors_reach_high(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.observe(self.frame(fanctl.HIGH, (7507,) * 6), 0)
        monitor.observe(self.frame(fanctl.HIGH, (7507,) * 6), 5)

    def test_normal_resets_grace(self):
        monitor = fanctl.HighRPMMonitor()
        monitor.note_mode(fanctl.HIGH, 0)
        monitor.observe(self.frame(fanctl.NORMAL, (3593,) * 6), 10)
        monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 20)
        monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 24)
        with self.assertRaises(fanctl.ControlError):
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 25)

    def test_timed_finish_cannot_claim_unconfirmed_high(self):
        monitor = fanctl.HighRPMMonitor()
        with self.assertRaises(fanctl.ControlError):
            monitor.observe(self.frame(fanctl.HIGH, (3593,) * 6), 0,
                            require_confirmed=True)
