import unittest
from unittest.mock import Mock, patch

import vdx6710_fanctl as fanctl


class TransitionSafetyTest(unittest.TestCase):
    def setUp(self):
        self.topology = fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                       ('FORWARD', 'FORWARD'))
        self.high = fanctl.Sample(
            fanctl.Frame(fanctl.HIGH, 3, 3, (7600,) * 6),
            self.topology, (43, 40, 40))

    def assert_rejected(self, fresh, message, requested=fanctl.NORMAL, observed=None):
        observed = observed or self.high
        driver = Mock()
        with patch.object(fanctl, 'read_sample', return_value=fresh), \
             patch.object(fanctl, 'read_frame') as read, \
             patch.object(fanctl, 'fcntl', driver):
            with self.assertRaisesRegex(fanctl.ControlError, message):
                fanctl.set_mode(observed.frame.mode, requested, observed=observed)
            read.assert_not_called()
            driver.ioctl.assert_not_called()

    def test_rising_temperature_blocks_normal_request(self):
        self.assert_rejected(self.high._replace(temperatures=(44, 40, 40)),
                             'Temperature increased')

    def test_topology_change_blocks_normal_request(self):
        fresh = self.high._replace(topology=self.topology._replace(power=('Good', 'Good')))
        self.assert_rejected(fresh, 'topology changed')

    def test_stale_mode_blocks_request(self):
        fresh = self.high._replace(frame=self.high.frame._replace(mode=fanctl.NORMAL))
        self.assert_rejected(fresh, 'Fan mode changed')

    def test_overheated_observation_cannot_lower_mode(self):
        hot = self.high._replace(temperatures=(55, 40, 40))
        self.assert_rejected(hot, 'Temperature increased', observed=hot)

    def test_topology_change_blocks_high_request(self):
        normal = self.high._replace(frame=self.high.frame._replace(mode=fanctl.NORMAL))
        fresh = normal._replace(topology=self.topology._replace(power=('Good', 'Good')))
        self.assert_rejected(fresh, 'topology changed',
                             requested=fanctl.HIGH, observed=normal)
