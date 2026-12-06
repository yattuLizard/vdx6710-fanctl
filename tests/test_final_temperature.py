import unittest
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import vdx6710_fanctl as fanctl


class FinalTemperatureTest(unittest.TestCase):
    def sample(self, mode, temp):
        rpm = 7600 if mode == fanctl.HIGH else 3600
        return fanctl.Sample(fanctl.Frame(mode, 3, 3, (rpm,) * 6),
                             fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                            ('FORWARD', 'FORWARD')),
                             (temp, 40, 40))

    def run_mocked(self, initial, later, boost, expected_writes, should_fail=True):
        args = SimpleNamespace(boot_wait=0, boost=boost,
                               preset=None if boost else 'quiet',
                               seconds=5, continuous=False)
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds

        with patch.object(fanctl.fcntl, 'flock'), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=initial), \
             patch.object(fanctl, 'read_sample', side_effect=later), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode') as write, \
             patch.object(fanctl, 'emit') as log:
            if should_fail:
                with self.assertRaisesRegex(fanctl.ControlError, 'during final verification'):
                    fanctl.run_control(args)
                self.assertFalse(any(call[0][0] == 'finished' for call in log.call_args_list))
            else:
                fanctl.run_control(args)
                self.assertTrue(any(call[0][0] == 'finished' for call in log.call_args_list))
            self.assertEqual([call[0] for call in write.call_args_list], expected_writes)

    def test_overheat_at_deadline_requests_high_and_fails(self):
        self.run_mocked(self.sample(fanctl.NORMAL, 44),
                        [self.sample(fanctl.NORMAL, 55)], None,
                        [(fanctl.NORMAL, fanctl.HIGH)])

    def test_overheat_after_normal_restore_requests_high_again_and_fails(self):
        self.run_mocked(self.sample(fanctl.NORMAL, 44),
                        [self.sample(fanctl.HIGH, 44),
                         self.sample(fanctl.NORMAL, 55)], 5,
                        [(fanctl.NORMAL, fanctl.HIGH),
                         (fanctl.HIGH, fanctl.NORMAL),
                         (fanctl.NORMAL, fanctl.HIGH)])

    def test_healthy_timed_run_still_finishes(self):
        self.run_mocked(self.sample(fanctl.NORMAL, 44),
                        [self.sample(fanctl.NORMAL, 44)], None, [], False)
