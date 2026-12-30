"""Regression: the Douyin worker must not depend on a writable current directory.

Apps opened from Finder start with cwd `/` (read-only). F2 runs `Path("./logs").mkdir()` on import,
so resolving a v.douyin.com short link failed with OSError and was reported as a Cookie problem.
"""
import errno
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import douyin_fetch

HERE = Path(__file__).resolve().parent
FAKE_SEC_UID = 'MS4wLjABAAAAregressionFakeUser'

# Same import-time side effect as f2/log/logger.py: create ./logs relative to the cwd.
FAKE_F2 = {
    'f2/__init__.py': 'from pathlib import Path\nPath("./logs").mkdir(exist_ok=True)\n',
    'f2/apps/__init__.py': '',
    'f2/apps/douyin/__init__.py': '',
    'f2/apps/douyin/utils.py': (
        'class SecUserIdFetcher:\n'
        '    @staticmethod\n'
        '    async def get_sec_user_id(url):\n'
        f'        return {FAKE_SEC_UID!r}\n'
    ),
}


class ReadOnlyCwdTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.fake_pkgs = self.tmp / 'fake_pkgs'
        for rel, code in FAKE_F2.items():
            path = self.fake_pkgs / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(code, encoding='utf-8')
        self.data_dir = self.tmp / 'data'
        self.data_dir.mkdir()
        self.readonly = self.tmp / 'readonly'
        self.readonly.mkdir()
        self.readonly.chmod(stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(self._cleanup)
        try:
            (self.readonly / 'probe').mkdir()
        except OSError:
            pass
        else:
            self.skipTest('this platform/user can still write to a chmod 0500 directory')

    def _cleanup(self):
        self.readonly.chmod(stat.S_IRWXU)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self):
        env = dict(os.environ)
        env['PYTHONPATH'] = str(self.fake_pkgs)
        env['VCA_DATA_DIR'] = str(self.data_dir)
        return env

    def test_fake_f2_really_fails_in_readonly_cwd(self):
        # Negative control: without the fix, importing F2 from this cwd raises OSError.
        proc = subprocess.run([sys.executable, '-c', 'import f2'], cwd=self.readonly, env=self.env(),
                              capture_output=True, text=True, timeout=60)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('Error', proc.stderr)

    def test_worker_resolves_short_link_from_readonly_cwd(self):
        proc = subprocess.run(
            [sys.executable, str(HERE / 'douyin_fetch.py')],
            input=json.dumps({'action': 'resolve_url', 'url': 'https://v.douyin.com/abc123/'}),
            cwd=self.readonly, env=self.env(), capture_output=True, text=True, encoding='utf-8', timeout=60,
        )
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertNotIn('error', result, proc.stdout + proc.stderr)
        self.assertTrue(result['ok'])
        self.assertEqual(result['remote_id'], FAKE_SEC_UID)
        self.assertTrue((self.data_dir / 'logs').is_dir(), 'F2 logs should land in the data directory')
        self.assertFalse((self.readonly / 'logs').exists())


class FailureMessageTests(unittest.TestCase):
    def test_local_file_errors_are_not_blamed_on_cookie(self):
        for exc in (OSError(errno.EROFS, 'Read-only file system', 'logs'),
                    PermissionError(errno.EACCES, 'Permission denied', 'logs'),
                    OSError(errno.ENOSPC, 'No space left on device')):
            msg = douyin_fetch.failure_message(exc)
            self.assertNotIn('检查 Cookie', msg)
            self.assertIn('本地文件', msg)

    def test_network_and_unknown_errors_keep_generic_message(self):
        for exc in (TimeoutError(), ConnectionResetError(errno.ECONNRESET, 'reset'),
                    socket.gaierror(1, 'nodename nor servname provided'), RuntimeError('boom')):
            self.assertEqual(douyin_fetch.failure_message(exc), douyin_fetch._FETCH_FAILED_MSG)


if __name__ == '__main__':
    unittest.main()
