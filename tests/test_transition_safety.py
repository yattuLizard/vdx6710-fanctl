import unittest
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

import vdx6710_fanctl as fanctl


class TransitionSafetyTest(unittest.TestCase):
    def setUp(self):
        self.topology = fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                       ('FORWARD', 'FORWARD'))
        self.high = fanctl.Sample(
            fanctl.Frame(fanctl.HIGH, 3, 3, (7600,) * 6),
            self.topology, (43, 40, 40))
        self.normal = self.high._replace(
            frame=fanctl.Frame(fanctl.NORMAL, 3, 3, (3600,) * 6))

    def assert_rejected(self, fresh, message, error=fanctl.ControlError, observed=None):
        observed = observed or self.high
        driver = Mock()
        with patch.object(fanctl, 'read_sample', return_value=fresh), \
             patch.object(fanctl, 'read_frame') as read, \
             patch.object(fanctl, 'fcntl', driver):
            with self.assertRaisesRegex(error, message) as caught:
                fanctl.set_mode(fanctl.HIGH, fanctl.NORMAL, observed=observed)
            self.raised = caught.exception
            read.assert_not_called()
            driver.ioctl.assert_not_called()

    def test_rising_temperature_defers_normal_request(self):
        self.assert_rejected(self.high._replace(temperatures=(44, 40, 40)),
                             'Temperature increased', fanctl.TransitionDeferred)

    def test_overheated_observation_ends_instead_of_deferring(self):
        hot = self.high._replace(temperatures=(55, 40, 40))
        self.assert_rejected(hot, 'ending with high cooling', observed=hot)
        self.assertNotIsInstance(self.raised, fanctl.TransitionDeferred)

    def test_topology_change_blocks_normal_request(self):
        fresh = self.high._replace(topology=self.topology._replace(power=('Good', 'Good')))
        self.assert_rejected(fresh, 'topology changed')
        # A topology change is a hard error, not a deferral.
        self.assertNotIsInstance(self.raised, fanctl.TransitionDeferred)

    def test_stale_mode_blocks_normal_request(self):
        self.assert_rejected(self.normal, 'Fan mode changed')

    def test_normal_request_requires_observation(self):
        with patch.object(fanctl, 'read_sample') as fresh:
            with self.assertRaisesRegex(fanctl.ControlError, 'observed sample'):
                fanctl.set_mode(fanctl.HIGH, fanctl.NORMAL)
            fresh.assert_not_called()

    def test_high_request_does_not_depend_on_temperature_command(self):
        driver = Mock()
        driver.ioctl.return_value = 0
        failure = fanctl.ControlError('tempshow timed out')
        with patch.object(fanctl, 'read_sample', side_effect=failure) as fresh, \
             patch.object(fanctl, 'read_frame', side_effect=[self.normal.frame, self.high.frame]), \
             patch.object(fanctl, 'fcntl', driver), patch('builtins.open', mock_open()):
            fanctl.set_mode(fanctl.NORMAL, fanctl.HIGH, observed=self.normal)
        fresh.assert_not_called()
        driver.ioctl.assert_called_once()

    def test_deferred_release_keeps_owned_boost_and_retries(self):
        deferred = fanctl.TransitionDeferred('Temperature increased')
        with patch.object(fanctl, 'set_mode', side_effect=[None, deferred, None]) as write, \
             patch.object(fanctl, 'emit') as logged:
            session = fanctl.FanSession(self.normal)
            self.assertEqual(session.apply(self.normal, True, 0), fanctl.HIGH)
            self.assertEqual(session.apply(self.high, False, 30), fanctl.HIGH)
            self.assertTrue(session.owns_high)
            logged.assert_called_with('normal_deferred', reason='Temperature increased')
            self.assertEqual(session.apply(self.high, False, 35), fanctl.NORMAL)
            self.assertFalse(session.owns_high)
            self.assertEqual([call[0] for call in write.call_args_list],
                             [(fanctl.NORMAL, fanctl.HIGH), (fanctl.HIGH, fanctl.NORMAL),
                              (fanctl.HIGH, fanctl.NORMAL)])

    def test_timed_run_finishes_with_boost_when_release_is_deferred(self):
        args = SimpleNamespace(boot_wait=0, boost=5, preset=None,
                               seconds=120, continuous=False)
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        def write(current, requested, observed=None):
            if requested == fanctl.NORMAL:
                raise fanctl.TransitionDeferred('Temperature increased')

        with patch.object(fanctl.fcntl, 'flock'), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=self.normal), \
             patch.object(fanctl, 'read_sample', return_value=self.high), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode', side_effect=write), \
             patch.object(fanctl, 'emit'), \
             patch.object(fanctl, 'report') as reported:
            fanctl.run_control(args)
        self.assertEqual(reported.call_args[0][0], 'finished')
        self.assertEqual(reported.call_args[1], {'boost_retained': True})
