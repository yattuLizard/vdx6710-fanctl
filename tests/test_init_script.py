import io
import os
import unittest
from types import SimpleNamespace

SCRIPT = os.path.join(os.path.dirname(__file__), '..', 'scripts', 'vdx6710-fanctl.init')


def load_service_functions():
    """Load the embedded Python without running its start/stop/status entry point."""
    with open(SCRIPT, encoding='utf-8') as handle:
        source = handle.read()
    embedded = source.split('\n', 2)[2].rsplit('\nPYTHON', 1)[0]
    namespace = {'__name__': 'vdx6710_fanctl_init'}
    exec(compile(embedded.split('\nactions = ', 1)[0], SCRIPT, 'exec'), namespace)
    return namespace


class ServicePidTest(unittest.TestCase):
    def setUp(self):
        try:
            self.ns = load_service_functions()
        except ImportError as error:
            self.skipTest('init script imports need a POSIX host: %s' % error)
        self.pid_file = '1234 555\n'
        self.uid = 0
        self.cmdline = self.ns['COMMAND_LINE']
        self.stat = b'1234 (python3 ) x) S 1 ' + b' '.join(
            str(value).encode() for value in range(5, 24)) + b'\n'

        def fake_open(path, mode='r', **_kwargs):
            if path == self.ns['PID_FILE']:
                if self.pid_file is None:
                    raise FileNotFoundError(path)
                return io.StringIO(self.pid_file)
            if path == '/proc/1234/cmdline':
                return io.BytesIO(self.cmdline)
            if path == '/proc/1234/stat':
                return io.BytesIO(self.stat)
            raise FileNotFoundError(path)

        real_os = self.ns['os']
        self.ns['open'] = fake_open
        self.ns['os'] = SimpleNamespace(
            stat=lambda path: SimpleNamespace(st_uid=self.uid),
            path=real_os.path)

    def test_start_time_is_read_after_a_command_name_with_spaces(self):
        # Field 22 of /proc/PID/stat; this fake numbers fields 5..23 after 'S 1'.
        self.assertEqual(self.ns['process_start'](1234), 22)

    def test_matching_pid_command_uid_and_start_time(self):
        self.stat = self.stat.replace(b' 22 ', b' 555 ')
        self.assertEqual(self.ns['active_pid'](), 1234)

    def test_reused_pid_with_a_different_start_time_is_rejected(self):
        self.assertIsNone(self.ns['active_pid']())

    def test_non_root_process_is_rejected(self):
        self.stat = self.stat.replace(b' 22 ', b' 555 ')
        self.uid = 1000
        self.assertIsNone(self.ns['active_pid']())

    def test_other_command_line_is_rejected(self):
        self.stat = self.stat.replace(b' 22 ', b' 555 ')
        self.cmdline = b'/bin/sh\0'
        self.assertIsNone(self.ns['active_pid']())

    def test_pid_file_from_an_earlier_version_is_still_recognized(self):
        self.pid_file = '1234\n'
        self.assertEqual(self.ns['active_pid'](), 1234)

    def test_malformed_or_missing_pid_file_is_ignored(self):
        for content in ('', '1234 555 9\n', 'abc\n', '1 555\n', None):
            with self.subTest(content=content):
                self.pid_file = content
                self.assertIsNone(self.ns['active_pid']())


if __name__ == '__main__':
    unittest.main()
