import os
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import vdx6710_fanctl as fanctl


class RootFileSafetyTest(unittest.TestCase):
    def info(self, mode=stat.S_IFREG | 0o600, uid=0, links=1):
        return SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=links)

    def test_lock_uses_no_follow_and_rejects_nonregular_file(self):
        with patch.object(fanctl.os, 'geteuid', return_value=0), \
             patch.object(fanctl, 'trusted_directory', return_value='/var/run'), \
             patch.object(fanctl.os, 'open', return_value=19) as opened, \
             patch.object(fanctl.os, 'fstat', return_value=self.info(stat.S_IFIFO | 0o600)), \
             patch.object(fanctl.os, 'close') as closed:
            with self.assertRaisesRegex(OSError, 'Unsafe root-owned'):
                fanctl.secure_lock_opener('/var/run/test.lock', os.O_CREAT | os.O_RDWR)
            opened.assert_called_once_with('/var/run/test.lock',
                                           os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                                           0o600)
            closed.assert_called_once_with(19)

    def test_nonroot_cannot_create_control_lock(self):
        with patch.object(fanctl.os, 'geteuid', return_value=1000), \
             patch.object(fanctl.os, 'open') as opened:
            with self.assertRaisesRegex(OSError, 'requires root'):
                fanctl.secure_lock_opener('/var/run/test.lock', os.O_CREAT | os.O_RDWR)
            opened.assert_not_called()

    def test_trusted_directory_rejects_writable_ancestor(self):
        with patch.object(fanctl.os.path, 'realpath', return_value='/var/test'), \
             patch.object(fanctl.os, 'stat', side_effect=[
                 self.info(stat.S_IFDIR | 0o755),
                 self.info(stat.S_IFDIR | 0o777)]):
            with self.assertRaisesRegex(OSError, 'Unsafe directory'):
                fanctl.trusted_directory('/var/test')

    def test_unsafe_log_backup_is_rejected(self):
        with patch.object(fanctl, 'trusted_directory', return_value='/var/log'), \
             patch.object(fanctl.os, 'lstat', side_effect=[
                 self.info(), self.info(stat.S_IFLNK | 0o777)]):
            with self.assertRaisesRegex(OSError, 'Unsafe root-owned log'):
                fanctl.safe_root_log_path('/var/log/test.log')

    def test_rejects_unsafe_file_metadata(self):
        for info in (self.info(uid=1000), self.info(links=2),
                     self.info(stat.S_IFREG | 0o666), self.info(stat.S_IFDIR | 0o700)):
            self.assertFalse(fanctl.safe_regular_file(info))
        self.assertTrue(fanctl.safe_regular_file(self.info()))
