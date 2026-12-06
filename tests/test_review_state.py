import unittest
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import vdx6710_fanctl as fanctl


class StateHandlingTest(unittest.TestCase):
    def sample(self, mode, temp):
        rpm = 7600 if mode == fanctl.HIGH else 3600
        return fanctl.Sample(fanctl.Frame(mode, 3, 3, (rpm,) * 6),
                             fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                            ('FORWARD', 'FORWARD')),
                             (temp, 40, 40))

    def run_mocked(self, args, initial, later):
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        def write(current, requested, observed=None):
            # Run the real pre-write revalidation against the next mocked sample.
            if requested == fanctl.NORMAL:
                fanctl.revalidate_normal_request(observed)

        with patch.object(fanctl.fcntl, 'flock'), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=initial), \
             patch.object(fanctl, 'read_sample', side_effect=later), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode', side_effect=write) as written, \
             patch.object(fanctl, 'emit'), \
             patch.object(fanctl, 'report') as reported:
            try:
                fanctl.run_control(args)
            finally:
                self.writes = [call[0][:2] for call in written.call_args_list]
                self.reports = [call[0][0] for call in reported.call_args_list]
                self.finished = [call for call in reported.call_args_list
                                 if call[0][0] == 'finished']

    def boost_args(self, seconds=5):
        return SimpleNamespace(boot_wait=0, boost=seconds, preset=None,
                               seconds=120, continuous=False)

    def test_n01_emergency_at_release_ends_with_error(self):
        with self.assertRaisesRegex(fanctl.ControlError, 'ending with high cooling'):
            self.run_mocked(self.boost_args(), self.sample(fanctl.NORMAL, 44), [
                self.sample(fanctl.HIGH, 44),   # final sample at the deadline
                self.sample(fanctl.HIGH, 55),   # fresh read before the normal request
            ])
        self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH),
                                       (fanctl.HIGH, fanctl.NORMAL)])
        self.assertEqual(self.finished, [])

    def test_n02_deferred_release_restarts_cooling_dwell(self):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=35, continuous=False)
        self.run_mocked(args, self.sample(fanctl.NORMAL, 46),
                        [self.sample(fanctl.HIGH, 43)] * 5 +    # t=5..25, dwell met at 25
                        [self.sample(fanctl.HIGH, 44),          # fresh read: deferred
                         self.sample(fanctl.HIGH, 44),          # t=30, still above 43 C
                         self.sample(fanctl.HIGH, 44)])         # final
        # Only the deferred attempt at t=25; no normal request at 44 C afterwards.
        self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH),
                                       (fanctl.HIGH, fanctl.NORMAL)])
        self.assertEqual(self.finished[0][1], {'boost_retained': True})

    def test_n03_nos_revert_before_high_rpm_is_not_success(self):
        with self.assertRaisesRegex(fanctl.ControlError, 'never confirmed'):
            self.run_mocked(self.boost_args(), self.sample(fanctl.NORMAL, 44),
                            [self.sample(fanctl.NORMAL, 44)])
        self.assertEqual(self.finished, [])

    def test_n03_confirmed_boost_still_finishes(self):
        self.run_mocked(self.boost_args(), self.sample(fanctl.NORMAL, 44), [
            self.sample(fanctl.HIGH, 44),
            self.sample(fanctl.HIGH, 44),    # fresh read before the normal request
            self.sample(fanctl.NORMAL, 44),  # normal confirmed
        ])
        self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH),
                                       (fanctl.HIGH, fanctl.NORMAL)])
        self.assertEqual(self.finished[0][1], {'boost_retained': False})

    def test_n03_no_high_request_needs_no_confirmation(self):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='quiet',
                               seconds=5, continuous=False)
        self.run_mocked(args, self.sample(fanctl.NORMAL, 44),
                        [self.sample(fanctl.NORMAL, 44)])
        self.assertEqual(self.writes, [])
        self.assertEqual(len(self.finished), 1)


    def test_n08_later_reverted_request_is_not_covered_by_earlier_boost(self):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=35, continuous=False)
        # At the deadline the preset still wants cooling; the quick NOS revert
        # stops the run before another request.
        with self.assertRaisesRegex(fanctl.ControlError, 'NOS reverted the boost'):
            self.run_mocked(args, self.sample(fanctl.NORMAL, 46),
                            [self.sample(fanctl.HIGH, 43)] * 5 +  # t=5..25, confirmed at 5
                            [self.sample(fanctl.HIGH, 43),        # fresh read: release at 25
                             self.sample(fanctl.NORMAL, 46),      # t=30: request high again
                             self.sample(fanctl.NORMAL, 46)])     # final: NOS reverted it
        self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH),
                                       (fanctl.HIGH, fanctl.NORMAL),
                                       (fanctl.NORMAL, fanctl.HIGH)])
        self.assertEqual(self.finished, [])

    def test_n08_each_confirmed_request_still_finishes(self):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=40, continuous=False)
        self.run_mocked(args, self.sample(fanctl.NORMAL, 46),
                        [self.sample(fanctl.HIGH, 43)] * 5 +
                        [self.sample(fanctl.HIGH, 43),
                         self.sample(fanctl.NORMAL, 46),       # t=30: request high again
                         self.sample(fanctl.HIGH, 46),         # t=35: spinning, not yet 5 s
                         self.sample(fanctl.HIGH, 46)])        # final at 40: confirmed
        self.assertEqual(self.finished[0][1], {'boost_retained': True})

    def preset_args(self, boost_only=False):
        return SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=10, continuous=False, boost_only=boost_only)

    def test_n04_high_condition_at_deadline_requests_boost(self):
        for boost_only in (False, True):
            with self.subTest(boost_only=boost_only):
                self.run_mocked(self.preset_args(boost_only), self.sample(fanctl.NORMAL, 44), [
                    self.sample(fanctl.NORMAL, 44),   # t=5
                    self.sample(fanctl.NORMAL, 46),   # final at 10: above 45 C
                    self.sample(fanctl.HIGH, 46),     # read after the final request
                    self.sample(fanctl.HIGH, 46),     # after the spin-up period
                ])
                self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH)])
                self.assertEqual(self.finished[0][1], {'boost_retained': True})

    def test_n04_unconfirmed_final_boost_is_not_success(self):
        with self.assertRaisesRegex(fanctl.ControlError, '6000 RPM'):
            self.run_mocked(self.preset_args(), self.sample(fanctl.NORMAL, 44), [
                self.sample(fanctl.NORMAL, 44),
                self.sample(fanctl.NORMAL, 46),
                self.sample(fanctl.NORMAL, 46),       # NOS reverted the final request
            ])
        self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH)])
        self.assertEqual(self.finished, [])

    def test_n04_below_high_condition_ends_at_normal(self):
        self.run_mocked(self.preset_args(), self.sample(fanctl.NORMAL, 44), [
            self.sample(fanctl.NORMAL, 44),
            self.sample(fanctl.NORMAL, 44),           # final: below 45 C
        ])
        self.assertEqual(self.writes, [])
        self.assertEqual(self.finished[0][1], {'boost_retained': False})

    def test_r01_rise_after_final_release_is_not_success(self):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=30, continuous=False)
        with self.assertRaisesRegex(fanctl.ControlError, 'still requested high cooling'):
            self.run_mocked(args, self.sample(fanctl.NORMAL, 46),
                            [self.sample(fanctl.HIGH, 44)] +       # t=5, no dwell yet
                            [self.sample(fanctl.HIGH, 43)] * 4 +   # t=10..25, dwell from 10
                            [self.sample(fanctl.HIGH, 43),         # final at 30: release
                             self.sample(fanctl.HIGH, 43),         # fresh read before it
                             self.sample(fanctl.NORMAL, 46)])      # 3 s later: hot again
        self.assertEqual(self.writes, [(fanctl.NORMAL, fanctl.HIGH),
                                       (fanctl.HIGH, fanctl.NORMAL)])
        self.assertEqual(self.finished, [])

    def test_r01_native_revert_during_final_spinup_is_not_success(self):
        args = SimpleNamespace(boot_wait=0, boost=None, preset='cooling',
                               seconds=10, continuous=False)
        with self.assertRaisesRegex(fanctl.ControlError, 'still requested high cooling'):
            self.run_mocked(args, self.sample(fanctl.NORMAL, 44), [
                self.sample(fanctl.NORMAL, 44),    # t=5
                self.sample(fanctl.HIGH, 46),      # final: NOS has boosted on its own
                self.sample(fanctl.NORMAL, 46),    # after spin-up: NOS reverted
            ])
        self.assertEqual(self.writes, [])
        self.assertEqual(self.finished, [])

    def test_r02_final_boost_is_logged_after_the_request(self):
        order = []
        args = self.preset_args()
        samples = [self.sample(fanctl.NORMAL, 44), self.sample(fanctl.NORMAL, 46),
                   self.sample(fanctl.HIGH, 46), self.sample(fanctl.HIGH, 46)]
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        with patch.object(fanctl.fcntl, 'flock'), \
             patch('builtins.open', mock_open()), \
             patch.object(fanctl, 'wait_ready', return_value=self.sample(fanctl.NORMAL, 44)), \
             patch.object(fanctl, 'read_sample', side_effect=samples), \
             patch.object(fanctl.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(fanctl.time, 'sleep', side_effect=sleep), \
             patch.object(fanctl, 'set_mode',
                          side_effect=lambda *a, **k: order.append(('write',) + a[:2])), \
             patch.object(fanctl, 'emit', side_effect=lambda event, **k: order.append(event)), \
             patch.object(fanctl, 'report'):
            fanctl.run_control(args)
        write = order.index(('write', fanctl.NORMAL, fanctl.HIGH))
        self.assertLess(write, order.index('final_boost'))


class OutputFailureTest(unittest.TestCase):
    def test_n05_emit_survives_broken_stdout(self):
        with patch('builtins.print', side_effect=BrokenPipeError(32, 'Broken pipe')):
            fanctl.emit('status', value=1)

    def test_r02_emit_survives_a_failing_logger(self):
        logger = fanctl.logging.getLogger('vdx6710-fanctl')
        with patch('builtins.print'), \
             patch.object(logger, 'info', side_effect=OSError(28, 'No space left')):
            fanctl.emit('final_boost', temperature=46)

    def test_n05_emergency_write_happens_before_logging(self):
        hot = fanctl.Sample(fanctl.Frame(fanctl.NORMAL, 3, 3, (3600,) * 6),
                            fanctl.Topology('FORWARD', ('Good', 'Bad'),
                                            ('FORWARD', 'FORWARD')),
                            (55, 40, 40))
        args = SimpleNamespace(boot_wait=0, boost=None, preset='quiet',
                               seconds=5, continuous=False)
        order = []
        with patch.object(fanctl.fcntl, 'flock'),              patch('builtins.open', mock_open()),              patch.object(fanctl, 'wait_ready', return_value=hot),              patch.object(fanctl, 'set_mode',
                          side_effect=lambda *a, **k: order.append(('write',) + a[:2])),              patch.object(fanctl, 'emit', side_effect=lambda event, **k: order.append(event)),              patch.object(fanctl, 'report'):
            with self.assertRaisesRegex(fanctl.ControlError, 'ending with high cooling'):
                fanctl.run_control(args)
        self.assertEqual(order[0], ('write', fanctl.NORMAL, fanctl.HIGH))


class LogPathTest(unittest.TestCase):
    def test_n06_log_cannot_overlap_lock_or_pid_files(self):
        for path in fanctl.RESERVED_PATHS:
            self.assertTrue(fanctl.overlaps_reserved_path(path))
        self.assertFalse(fanctl.overlaps_reserved_path('/var/log/vdx6710-fanctl.log'))

    def test_n06_rotated_backup_cannot_overlap(self):
        with patch.object(fanctl, 'RESERVED_PATHS', ('/var/run/test.log.1',)):
            self.assertTrue(fanctl.overlaps_reserved_path('/var/run/test.log'))
            self.assertFalse(fanctl.overlaps_reserved_path('/var/run/other.log'))

    def test_n06_main_rejects_overlapping_log(self):
        argv = ['vdx6710_fanctl.py', '--preset', 'quiet', '--log-file', fanctl.LOCK]
        with patch.object(fanctl.sys, 'argv', argv), \
             patch.object(fanctl, 'run_control') as run, \
             patch('sys.stderr'):
            with self.assertRaises(SystemExit) as caught:
                fanctl.main()
        self.assertEqual(caught.exception.code, 2)
        run.assert_not_called()
