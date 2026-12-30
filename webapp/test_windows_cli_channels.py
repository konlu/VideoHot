"""Regression tests for Windows CLI, Channels helper, proxy bypass, and Python 3.13 cert fixes."""
import datetime
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests
from requests.utils import select_proxy

WEBAPP = Path(__file__).resolve().parent
ROOT = WEBAPP.parent
SCRIPTS = ROOT / 'scripts'
for _p in (str(WEBAPP), str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_BOOTSTRAP_DB_DIR = tempfile.TemporaryDirectory()
os.environ.setdefault('VCA_DB', str(Path(_BOOTSTRAP_DB_DIR.name) / 'accounts.sqlite3'))
os.environ.setdefault('VCA_DATA_DIR', str(Path(_BOOTSTRAP_DB_DIR.name)))

import accounts
import app_paths
import download_douyin
import main as cli_main
import server
import win_process
from providers import channels

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    import wx_helper_macos
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

PROXY_ENV = {
    'HTTP_PROXY': 'http://127.0.0.1:9999',
    'HTTPS_PROXY': 'http://127.0.0.1:9999',
    'ALL_PROXY': 'http://127.0.0.1:8888',
    'NO_PROXY': '',
}


def _assert_bypasses_all_proxies(test_case: unittest.TestCase, url: str, proxies):
    test_case.assertIsInstance(proxies, dict)
    with mock.patch.dict(os.environ, PROXY_ENV, clear=False):
        merged = requests.Session().merge_environment_settings(url, dict(proxies), None, None, None)['proxies']
    test_case.assertIsNone(select_proxy(url, merged))


class DownloadDouyinWindowsTests(unittest.TestCase):
    def test_load_saved_cookie_uses_app_paths_data_dir_and_direct_cli_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'accounts.sqlite3'
            con = sqlite3.connect(db)
            try:
                con.execute('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)')
                con.execute("INSERT INTO settings(key, value) VALUES('douyin_cookie', 'sid=from-data-dir')")
                con.commit()
            finally:
                con.close()

            env = {k: v for k, v in os.environ.items() if k != 'DOUYIN_COOKIE'}
            env['VCA_DATA_DIR'] = tmp
            env['PYTHONUTF8'] = '0'
            env.pop('PYTHONPATH', None)
            code = (
                f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
                "import download_douyin; print(download_douyin.load_saved_cookie())"
            )
            proc = subprocess.run(
                [sys.executable, '-I', '-c', code],
                env=env, capture_output=True, encoding='utf-8', errors='replace', check=True,
            )
            self.assertEqual(proc.stdout.strip(), 'sid=from-data-dir')

            with mock.patch.dict(os.environ, {'DOUYIN_COOKIE': 'sid=from-env', 'VCA_DATA_DIR': tmp}, clear=False):
                self.assertEqual(download_douyin.load_saved_cookie(), 'sid=from-env')

    def test_try_ytdlp_uses_frozen_worker_and_places_cookie_after_flag(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen['cmd'] = cmd
            return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='boom')

        with mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', r'C:\App\VideoHot.exe'), \
             mock.patch.object(download_douyin.shutil, 'which', return_value=None), \
             mock.patch.object(download_douyin.subprocess, 'run', side_effect=fake_run):
            download_douyin.try_ytdlp('https://www.douyin.com/video/1', 'out.mp4', cookie='sid=abc')

        cmd = seen['cmd']
        self.assertEqual(cmd[:2], [r'C:\App\VideoHot.exe', '--yt-dlp-worker'])
        forwarded = cmd[cmd.index('--yt-dlp-worker') + 1:]
        self.assertIn('--add-header', forwarded)
        self.assertIn('Cookie: sid=abc', forwarded)

    def test_try_ytdlp_non_frozen_returns_false_when_missing(self):
        with mock.patch.object(sys, 'frozen', False, create=True), \
             mock.patch.object(download_douyin.shutil, 'which', return_value=None), \
             mock.patch.object(download_douyin.subprocess, 'run') as m_run:
            self.assertFalse(download_douyin.try_ytdlp('https://www.douyin.com/video/1', 'out.mp4'))
        m_run.assert_not_called()


class LoopbackProxyBypassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(accounts, 'DB', Path(self.tmp) / 'accounts.sqlite3'))

    def test_accounts_loopback_calls_bypass_http_https_and_all_proxy(self):
        ok_resp = mock.Mock(ok=True, status_code=200)
        ok_resp.json.return_value = {'code': 0, 'data': {'runtime': {'injection': {'started': True}}, 'client_list': []}}
        with mock.patch.object(accounts, 'wx_helper_listening', return_value=True), \
             mock.patch.object(accounts.sys, 'platform', 'win32'), \
             mock.patch.object(accounts.requests, 'get', return_value=ok_resp) as m_get, \
             mock.patch.object(channels, 'is_wechat_running', return_value=True):
            self.assertTrue(accounts.ensure_wx_helper())
            accounts._wx_ready_clients({'wx_api': 'http://localhost:2026', 'wx_token': 't'})
            accounts.wx('/api/channels/status')

        self.assertEqual(m_get.call_count, 3)
        passed = [call.kwargs.get('proxies') for call in m_get.call_args_list]
        self.assertEqual(len({id(p) for p in passed}), 3)
        before = dict(accounts._NO_PROXY)
        for call, proxies in zip(m_get.call_args_list, passed):
            url = call.args[0]
            self.assertIsNot(proxies, accounts._NO_PROXY)
            _assert_bypasses_all_proxies(self, url, proxies)
            with mock.patch.dict(os.environ, {**PROXY_ENV, 'FTP_PROXY': 'http://127.0.0.1:9998'}, clear=False):
                requests.Session().merge_environment_settings(url, proxies, None, None, None)
        self.assertEqual(accounts._NO_PROXY, before)
        self.assertNotIn('ftp', accounts._NO_PROXY)

    def test_channels_probe_bypasses_loopback_only(self):
        fake_resp = mock.Mock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {'data': {'client_list': [], 'runtime': {'injection': {'started': True}}}}

        with mock.patch.object(channels, '_is_local_port_open', return_value=True), \
             mock.patch.object(channels, 'is_wechat_running', return_value=True), \
             mock.patch.object(channels, 'native_finder_status', return_value=None), \
             mock.patch.object(channels.requests, 'get', return_value=fake_resp) as m_get:
            channels.probe_channels_status({'wx_api': 'http://127.0.0.1:2026'})
            _assert_bypasses_all_proxies(self, 'http://127.0.0.1:2026/api/channels/status', m_get.call_args.kwargs.get('proxies'))

            m_get.reset_mock()
            channels.probe_channels_status({'wx_api': 'https://example.com:2026'})
            self.assertIsNone(m_get.call_args.kwargs.get('proxies'))

    def test_loopback_proxies_returns_fresh_dict_and_never_mutates_global(self):
        before = dict(channels._NO_PROXY)
        p1 = channels._loopback_proxies('http://127.0.0.1:2026')
        p2 = channels._loopback_proxies('http://127.0.0.1:2026')
        self.assertIsNot(p1, p2)
        self.assertIsNot(p1, channels._NO_PROXY)
        with mock.patch.dict(os.environ, {**PROXY_ENV, 'FTP_PROXY': 'http://127.0.0.1:9998'}, clear=False):
            requests.Session().merge_environment_settings('http://127.0.0.1:2026/x', p1, None, None, None)
        self.assertEqual(channels._NO_PROXY, before)
        self.assertEqual(p2, before)


@unittest.skipUnless(HAS_CRYPTO, 'cryptography/wx_helper_macos required')
class CertAuthorityAkiTests(unittest.TestCase):
    def test_ca_and_leaf_include_aki_and_pass_strict_tls_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            ca = wx_helper_macos.CertAuthority(Path(tmp) / 'ca')
            ca_path, _ = ca.ensure_ca()
            srv_ctx = ca.get_ssl_context('channels.weixin.qq.com')

            ca_cert = x509.load_pem_x509_certificate(ca_path.read_bytes())
            leaf_cert = x509.load_pem_x509_certificate((ca.hosts_dir / 'channels.weixin.qq.com.crt').read_bytes())
            ca_ski = ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
            ca_aki = ca_cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
            leaf_aki = leaf_cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
            self.assertEqual(ca_aki.key_identifier, ca_ski.digest)
            self.assertEqual(leaf_aki.key_identifier, ca_ski.digest)

            client_ctx = ssl.create_default_context(cafile=str(ca_path))
            if hasattr(ssl, 'VERIFY_X509_STRICT'):
                client_ctx.verify_flags |= ssl.VERIFY_X509_STRICT

            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            errors = []

            def _accept():
                try:
                    conn, _ = listener.accept()
                    with conn, srv_ctx.wrap_socket(conn, server_side=True) as tls:
                        tls.recv(16)
                        tls.sendall(b'ok')
                except Exception as exc:
                    errors.append(exc)

            t = threading.Thread(target=_accept, daemon=True)
            t.start()
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=3) as raw:
                    with client_ctx.wrap_socket(raw, server_hostname='channels.weixin.qq.com') as tls:
                        tls.sendall(b'hi')
                        self.assertEqual(tls.recv(16), b'ok')
            finally:
                t.join(timeout=3)
                listener.close()
            self.assertEqual(errors, [])

    def test_cached_leaf_without_aki_is_reminted_from_legacy_ca(self):
        with tempfile.TemporaryDirectory() as tmp:
            ca = wx_helper_macos.CertAuthority(Path(tmp) / 'ca')
            ca.ca_dir.mkdir(parents=True)
            ca.hosts_dir.mkdir(parents=True)
            now = datetime.datetime.now(datetime.timezone.utc)
            ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            ca_subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Legacy CA')])
            ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
            legacy_ca = (
                x509.CertificateBuilder()
                .subject_name(ca_subj).issuer_name(ca_subj).public_key(ca_key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .add_extension(ca_ski, critical=False)
                .sign(ca_key, hashes.SHA256())
            )
            ca.ca_key_path.write_bytes(ca_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
            ca.ca_cert_path.write_bytes(legacy_ca.public_bytes(serialization.Encoding.PEM))

            leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            legacy_leaf = (
                x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'example.com')]))
                .issuer_name(ca_subj).public_key(leaf_key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName('example.com')]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(ca_key, hashes.SHA256())
            )
            (ca.hosts_dir / 'example.com.key').write_bytes(leaf_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
            (ca.hosts_dir / 'example.com.crt').write_bytes(legacy_leaf.public_bytes(serialization.Encoding.PEM))

            ca.get_ssl_context('example.com')
            refreshed = x509.load_pem_x509_certificate((ca.hosts_dir / 'example.com.crt').read_bytes())
            aki = refreshed.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
            self.assertEqual(aki.key_identifier, ca_ski.digest)
            self.assertNotEqual(refreshed.serial_number, legacy_leaf.serial_number)


class WeChatDetectionAndHelperStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(accounts, 'DB', Path(self.tmp) / 'accounts.sqlite3'))
        self.client = server.app.test_client()

    def test_wecom_wechatappex_ignored_while_personal_wechat_detected(self):
        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(win_process, 'processes', return_value=[(101, 'wechatappex.exe')]), \
             mock.patch.object(win_process, 'image_path', return_value=r'C:\Program Files (x86)\WXWork\4.1.0\WeChatAppEx.exe'):
            self.assertFalse(channels.is_wechat_running())

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(win_process, 'processes', return_value=[(102, 'wechatappex.exe')]), \
             mock.patch.object(win_process, 'image_path', return_value=r'C:\Program Files\Tencent\WeChat\WeChatAppEx.exe'):
            self.assertTrue(channels.is_wechat_running())

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(win_process, 'processes', return_value=[(103, 'weixin.exe')]):
            self.assertTrue(channels.is_wechat_running())

    @unittest.skipUnless(sys.platform.startswith('win'), 'Win32 ctypes handle types')
    def test_win_process_sets_handle_restype_and_close_argtypes(self):
        from ctypes import wintypes
        k32 = win_process._kernel32()
        self.assertIs(k32.CreateToolhelp32Snapshot.restype, wintypes.HANDLE)
        self.assertEqual(tuple(k32.CloseHandle.argtypes), (wintypes.HANDLE,))

    def test_missing_wx_channel_exe_reports_accurate_message_without_uac_prompt(self):
        missing = Path(self.tmp) / 'missing' / 'wx_channel.exe'
        present = Path(self.tmp) / 'wx_channel.exe'
        present.write_bytes(b'')

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(channels, '_is_local_port_open', return_value=False), \
             mock.patch.object(channels, 'is_wechat_running', return_value=True), \
             mock.patch.object(channels, 'native_finder_status', return_value=None), \
             mock.patch.object(app_paths, 'resolve_wx_helper', return_value=missing), \
             mock.patch.object(accounts, 'WX_HELPER', missing):
            res = channels.probe_channels_status({'wx_api': 'http://127.0.0.1:2026'})
            self.assertIn('wx_channel.exe', res['message'])
            self.assertNotIn('授权提示已点击', res['health_item']['hint'])

            with mock.patch.object(channels, 'is_wechat_running', return_value=False):
                api_res = self.client.get('/api/library/connection?start=1').get_json()['data']
                self.assertFalse(api_res['starting'])
                self.assertIn('wx_channel.exe', api_res['message'])
                self.assertIn('wx_channel.exe', api_res['health_item']['summary'])

            with mock.patch.object(accounts, 'wx_helper_listening', return_value=False), \
                 mock.patch.object(accounts, 'ensure_wx_helper', return_value=False), \
                 mock.patch.object(accounts.requests, 'get', side_effect=requests.ConnectionError('down')):
                with self.assertRaises(ValueError) as ctx:
                    accounts.wx('/api/channels/status')
                self.assertIn('wx_channel.exe', str(ctx.exception))

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(channels, '_is_local_port_open', return_value=False), \
             mock.patch.object(channels, 'is_wechat_running', return_value=True), \
             mock.patch.object(channels, 'native_finder_status', return_value=None), \
             mock.patch.object(app_paths, 'resolve_wx_helper', return_value=present):
            res = channels.probe_channels_status({'wx_api': 'http://127.0.0.1:2026'})
            self.assertIn('授权提示', res['health_item']['hint'])

    def test_windows_wx_helper_stop_and_start_endpoints_are_honest(self):
        missing = Path(self.tmp) / 'missing.exe'
        present = Path(self.tmp) / 'wx_channel.exe'
        present.write_bytes(b'')

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(accounts, 'wx_helper_listening', return_value=False):
            r = self.client.post('/api/library/wx-helper/stop', json={})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json(), {'ok': True, 'running': False})

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(accounts, 'wx_helper_listening', return_value=True):
            r = self.client.post('/api/library/wx-helper/stop', json={})
            self.assertEqual(r.status_code, 501)
            body = r.get_json()
            self.assertFalse(body['ok'])
            self.assertTrue(body['running'])
            self.assertTrue(body['unsupported'])

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(accounts, 'ensure_wx_helper', return_value=False), \
             mock.patch.object(accounts, 'WX_HELPER', missing), \
             mock.patch.object(app_paths, 'resolve_wx_helper', return_value=missing):
            r = self.client.post('/api/library/wx-helper/start', json={})
            self.assertEqual(r.status_code, 404)
            self.assertIn('wx_channel.exe', r.get_json()['error'])

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(accounts, 'ensure_wx_helper', return_value=False), \
             mock.patch.object(accounts, 'WX_HELPER', present), \
             mock.patch.object(app_paths, 'resolve_wx_helper', return_value=present):
            r = self.client.post('/api/library/wx-helper/start', json={})
            self.assertEqual(r.status_code, 500)
            self.assertFalse(r.get_json()['ok'])

        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(accounts, 'ensure_wx_helper', return_value=True):
            r = self.client.post('/api/library/wx-helper/start', json={})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json(), {'ok': True, 'running': True})


class MainAndScriptsWindowsTests(unittest.TestCase):
    def test_main_resolves_venv_paths_per_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win_py = root / 'venv' / 'Scripts' / 'python.exe'
            win_yt = root / 'venv' / 'Scripts' / 'yt-dlp.exe'
            posix_py = root / 'venv' / 'bin' / 'python'
            posix_yt = root / 'venv' / 'bin' / 'yt-dlp'
            for p in (win_py, win_yt, posix_py, posix_yt):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b'')

            with mock.patch.object(cli_main, 'get_script_dir', return_value=root):
                with mock.patch.object(sys, 'platform', 'win32'):
                    self.assertEqual(cli_main.get_venv_python(), str(win_py))
                    self.assertEqual(cli_main.get_venv_ytdlp(), str(win_yt))
                with mock.patch.object(sys, 'platform', 'darwin'):
                    self.assertEqual(cli_main.get_venv_python(), str(posix_py))
                    self.assertEqual(cli_main.get_venv_ytdlp(), str(posix_yt))

        with tempfile.TemporaryDirectory() as empty, \
             mock.patch.object(cli_main, 'get_script_dir', return_value=Path(empty)), \
             mock.patch.object(sys, 'platform', 'win32'):
            self.assertEqual(cli_main.get_venv_python(), sys.executable)
            self.assertEqual(cli_main.get_venv_ytdlp(), 'yt-dlp')

    def test_main_subprocess_uses_utf8_replace_and_stdio_reconfigure_is_safe(self):
        fake_proc = SimpleNamespace(returncode=1, stdout='', stderr='err')
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(cli_main.subprocess, 'run', return_value=fake_proc) as m_run:
            cli_main.download_video('https://example.com/v', Path(tmp))
            cli_main.transcribe_video(Path(tmp) / 'a.mp4', Path(tmp))

        self.assertEqual(m_run.call_count, 2)
        for call in m_run.call_args_list:
            self.assertEqual(call.kwargs.get('encoding'), 'utf-8')
            self.assertEqual(call.kwargs.get('errors'), 'replace')

        reconf_calls = []
        fake_out = SimpleNamespace(reconfigure=lambda **kw: reconf_calls.append(kw))
        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(sys, 'stdout', fake_out), \
             mock.patch.object(sys, 'stderr', None):
            cli_main._configure_stdio()
        self.assertEqual(reconf_calls, [{'encoding': 'utf-8', 'errors': 'replace'}])

        reconf_calls.clear()
        with mock.patch.object(sys, 'platform', 'linux'), \
             mock.patch.object(sys, 'stdout', fake_out), \
             mock.patch.object(sys, 'stderr', object()):
            cli_main._configure_stdio()
        self.assertEqual(reconf_calls, [])

    @unittest.skipUnless(shutil.which('node'), 'node required')
    def test_douyin_browser_includes_localappdata_chrome_fallback(self):
        script = SCRIPTS / 'douyin_browser.mjs'
        check = subprocess.run(['node', '--check', str(script)], capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(check.returncode, 0, check.stderr)
        probe = (
            "import { readFileSync } from 'node:fs';"
            "import { join } from 'node:path';"
            f"const src = readFileSync({str(script)!r}, 'utf8');"
            "const m = src.match(/function browserCandidates\\(\\) \\{[\\s\\S]*?\\n\\}/);"
            "if (!m) throw new Error('missing browserCandidates');"
            "const fn = new Function('join', `${m[0]}; return browserCandidates();`);"
            "console.log(JSON.stringify(fn(join)));"
        )
        local_app = r'C:\Users\user\AppData\Local'
        run = subprocess.run(
            ['node', '--input-type=module', '-e', probe],
            env={**os.environ, 'LOCALAPPDATA': local_app},
            capture_output=True, encoding='utf-8', errors='replace', check=True,
        )
        import json
        candidates = json.loads(run.stdout)
        self.assertTrue(any(c.replace('\\', '/').endswith('AppData/Local/Google/Chrome/Application/chrome.exe') for c in candidates), candidates)

    @unittest.skipUnless(sys.platform.startswith('win') and shutil.which('powershell'), 'Windows PowerShell required')
    def test_setup_accounts_ps1_parses_and_resolves_python_311_plus(self):
        ps1 = WEBAPP / 'setup_accounts.ps1'
        parse_cmd = (
            f"$t=$null; $e=$null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps1}', [ref]$t, [ref]$e); "
            "if ($e.Count -gt 0) { $e | ForEach-Object { Write-Error $_.Message }; exit 1 }"
        )
        res = subprocess.run(['powershell', '-NoProfile', '-Command', parse_cmd], capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(res.returncode, 0, res.stderr)

        # Run only the resolver slice in an isolated stub PATH to verify 3.10 is skipped and 3.11+ is accepted.
        text = ps1.read_text(encoding='utf-8')
        resolver = text.split('& $pythonCmd.Exe')[0]
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / 'bin'
            bin_dir.mkdir()
            (bin_dir / 'py.cmd').write_text(
                '@echo off\r\n'
                'if "%1"=="-3.11" (echo No Python 3.11 1>&2 & exit /b 103)\r\n'
                'if "%1"=="-3" (echo 0 & exit /b 0)\r\n'
                'exit /b 1\r\n',
                encoding='ascii',
            )
            (bin_dir / 'python.cmd').write_text('@echo off\r\necho 1\r\nexit /b 0\r\n', encoding='ascii')
            probe_script = Path(tmp) / 'probe.ps1'
            probe_script.write_text(
                resolver + '\r\nWrite-Output "$($pythonCmd.Exe)|$($pythonCmd.Args -join \',\')"\r\n',
                encoding='utf-8',
            )
            env = {**os.environ, 'PATH': str(bin_dir)}
            out = subprocess.run(
                ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(probe_script)],
                env=env, capture_output=True, encoding='utf-8', errors='replace',
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), 'python|')

            # When all candidates are < 3.11, resolver throws a clear error.
            (bin_dir / 'python.cmd').write_text('@echo off\r\necho 0\r\nexit /b 0\r\n', encoding='ascii')
            fail = subprocess.run(
                ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(probe_script)],
                env=env, capture_output=True, encoding='utf-8', errors='replace',
            )
            self.assertNotEqual(fail.returncode, 0)
            self.assertIn('3.11', fail.stderr)


if __name__ == '__main__':
    unittest.main()
