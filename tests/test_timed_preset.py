import unittest
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

import vdx6710_fanctl as fanctl


class TimedPresetTest(unittest.TestCase):
    def sample(self, mode, temp):
        rpm = 7600 if mode == fanctl.HIGH else 3600
        return fanctl.Sample(fanctl.Frame(mode, 3, 3, (rpm,) * 6),
                             fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                            ('FORWARD', 'FORWARD')),
                             (temp, 40, 40))

    def run_mocked(self, later, duration):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=duration, continuous=False)
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds

        with patch.object(fanctl, 'fcntl', Mock()), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=self.sample(fanctl.NORMAL, 46)), \
             patch.object(fanctl, 'read_sample', side_effect=later), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode') as write, \
             patch.object(fanctl, 'emit'):
            fanctl.run_control(args)
            return [call[0] for call in write.call_args_list]

    def test_deadline_above_cooling_high_threshold_retains_boost(self):
        self.assertEqual(self.run_mocked([self.sample(fanctl.HIGH, 46)], 5),
                         [(fanctl.NORMAL, fanctl.HIGH)])

    def test_deadline_at_low_threshold_without_dwell_retains_boost(self):
        self.assertEqual(self.run_mocked([self.sample(fanctl.HIGH, 43)], 5),
                         [(fanctl.NORMAL, fanctl.HIGH)])

    def test_deadline_after_full_cooling_dwell_releases_boost(self):
        samples = [self.sample(fanctl.HIGH, 43)] * 5 + [self.sample(fanctl.NORMAL, 43)]
        self.assertEqual(self.run_mocked(samples, 25),
                         [(fanctl.NORMAL, fanctl.HIGH), (fanctl.HIGH, fanctl.NORMAL)])
