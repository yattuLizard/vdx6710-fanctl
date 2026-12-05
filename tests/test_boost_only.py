import unittest
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import vdx6710_fanctl as fanctl


class BoostOnlyTest(unittest.TestCase):
    def sample(self, mode, temperature):
        rpm = 7600 if mode == fanctl.HIGH else 3600
        return fanctl.Sample(fanctl.Frame(mode, 3, 3, (rpm,) * 6),
                             fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                            ('FORWARD', 'FORWARD')),
                             (temperature, 40, 40))

    def test_never_writes_normal_after_own_boost(self):
        session = fanctl.FanSession(self.sample(fanctl.NORMAL, 44),
                                    allow_normal=False)
        with patch.object(fanctl, 'set_mode') as write:
            self.assertEqual(session.apply(self.sample(fanctl.NORMAL, 44), True, 0),
                             fanctl.HIGH)
            self.assertEqual(session.apply(self.sample(fanctl.HIGH, 43), False, 30),
                             fanctl.HIGH)
            self.assertEqual([call[0] for call in write.call_args_list],
                             [(fanctl.NORMAL, fanctl.HIGH)])

    def test_timed_boost_does_not_restore_normal(self):
        args = SimpleNamespace(boot_wait=0, boost=5, preset=None,
                               seconds=120, continuous=False, boost_only=True)
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(fanctl.fcntl, 'flock'), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=self.sample(fanctl.NORMAL, 44)), \
             patch.object(fanctl, 'read_sample', return_value=self.sample(fanctl.HIGH, 43)), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode') as write, \
             patch.object(fanctl, 'emit'):
            fanctl.run_control(args)
            self.assertEqual([call[0] for call in write.call_args_list],
                             [(fanctl.NORMAL, fanctl.HIGH)])
