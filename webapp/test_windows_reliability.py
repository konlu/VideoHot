"""Regression tests for Windows runtime, packaging, proxy, and desktop reliability fixes."""
import ctypes
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import uuid
import zoneinfo
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

WEBAPP = Path(__file__).resolve().parent
ROOT = WEBAPP.parent
for _p in (str(WEBAPP), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_paths
import asr_worker
import channels_intel
import desktop_app
import env_setup
import notes
import radar_scheduler
import transcripts


def _start_loopback_server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def _send_json(self, payload, status=200):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/app/info":
                self._send_json({"ok": True})
            elif self.path.startswith("/api/downloads/"):
                self._send_json({"data": self.server.download_record})
            elif self.path == "/api/v1/radar/targets":
                self._send_json({"data": []})
            else:
                self._send_json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if self.path == "/api/app/focus":
                self._send_json({"ok": True})
            elif self.path == "/api/channels/share/resolve":
                self._send_json({"code": 0, "data": {"resolved": [{"id": "w1"}]}})
            elif self.path == "/api/v1/radar/targets":
                self._send_json({"ok": True})
            else:
                self._send_json({"error": "not found"}, 404)

        def log_message(self, format, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.download_record = {}
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, thread


class WindowsReliabilityTests(unittest.TestCase):
    def test_prepend_collect_log_does_not_require_zoneinfo_tzdata(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            url = "https://www.douyin.com/video/123456"
            before = datetime.now(timezone(timedelta(hours=8))).replace(second=0, microsecond=0)
            with patch.object(notes, "VAULT", vault), \
                 patch.object(zoneinfo, "ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError("Asia/Shanghai")):
                written = notes.prepend_collect_log("测试库", url, [url])
            after = datetime.now(timezone(timedelta(hours=8))).replace(second=0, microsecond=0) + timedelta(minutes=1)
            self.assertIsNotNone(written)
            content = Path(written).read_text(encoding="utf-8")
            self.assertIn(url, content)
            bullet = next(line for line in content.splitlines() if url in line)
            stamp_str = bullet.split("] ", 1)[1].split("｜", 1)[0].strip()
            parsed = datetime.strptime(stamp_str, "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=8)))
            self.assertTrue(before <= parsed <= after, f"unexpected UTC+8 stamp: {stamp_str}")

    def test_frozen_windows_setup_asr_uses_bundled_runtime_without_running_npm(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "VideoHot"
            internal = app_dir / "_internal"
            internal.mkdir(parents=True)
            node_exe = app_dir / "runtime" / "node" / "node.exe"
            node_exe.parent.mkdir(parents=True)
            node_exe.write_bytes(b"")
            coli_cli = app_dir / "runtime" / "local-asr" / "node_modules" / "@marswave" / "coli" / "distribution" / "source" / "cli.js"
            coli_cli.parent.mkdir(parents=True)
            coli_cli.write_text("", encoding="utf-8")

            with patch.object(env_setup.sys, "platform", "win32"), \
                 patch.object(app_paths, "is_frozen", return_value=True), \
                 patch.object(app_paths, "exe_dir", return_value=app_dir), \
                 patch.object(app_paths, "app_root", return_value=internal), \
                 patch.object(env_setup, "ROOT", internal), \
                 patch.dict(os.environ, {"PATH": ""}, clear=False), \
                 patch.object(env_setup, "_run_cmd") as run_cmd:
                with patch("asr_worker.is_available", return_value=True):
                    self.assertTrue(env_setup.setup_asr()["ok"])
                with patch("asr_worker.is_available", return_value=False):
                    self.assertTrue(env_setup.setup_asr()["ok"])
                    coli_cli.unlink()
                    self.assertFalse(env_setup.setup_asr()["ok"])
                node_exe.unlink()
                with patch("asr_worker.is_available", return_value=True):
                    self.assertFalse(env_setup.setup_asr()["ok"])
                run_cmd.assert_not_called()

    def test_loopback_http_bypasses_env_and_all_proxies(self):
        srv, thread = _start_loopback_server()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), thread.join(timeout=2)))
        port = srv.server_port
        base = f"http://127.0.0.1:{port}"
        proxy_env = {
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "ALL_PROXY": "http://127.0.0.1:1",
            "FTP_PROXY": "http://127.0.0.1:1",
            "http_proxy": "http://127.0.0.1:1",
            "https_proxy": "http://127.0.0.1:1",
            "all_proxy": "http://127.0.0.1:1",
        }
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "clip.mp4"
            video.write_bytes(b"mp4")
            srv.download_record = {"videoId": "v1", "status": "completed", "filePath": str(video)}
            fake_accounts = SimpleNamespace(
                settings=lambda: {"wx_api": base, "wx_download": base, "wx_token": ""},
                wx_helper_listening=lambda: True,
                ensure_wx_helper=lambda: True,
            )
            cleaned_env = {k: v for k, v in os.environ.items() if k.lower() != "no_proxy"}
            cleaned_env.update(proxy_env)
            patches = [patch.dict(os.environ, cleaned_env, clear=True)]
            if hasattr(urllib.request, "getproxies_registry"):
                patches.append(patch.object(urllib.request, "getproxies_registry", return_value={"http": "http://127.0.0.1:1"}))
            for p in patches:
                self.enterContext(p)

            self.assertTrue(desktop_app._wait_ready(f"{base}/api/app/info", timeout=2.0))
            self.assertTrue(desktop_app._ping_existing_instance(port))
            got_path = transcripts.download_channels({"id": "v1"}, {}, {}, {"wx_download": base}, Mock())
            self.assertEqual(got_path, video)
            resolved = channels_intel._wx_post(fake_accounts, "/api/channels/share/resolve", {"urls": []})
            self.assertEqual(resolved, {"resolved": [{"id": "w1"}]})
            self.assertTrue(radar_scheduler._sync_wx_native_radar(
                fake_accounts, {"platform": "channels", "remote_id": "u1", "name": "n1"}, True, 30,
            ))
            for mod in (transcripts, channels_intel, radar_scheduler):
                self.assertEqual(mod._NO_PROXY, {"http": None, "https": None, "all": None})
                first = mod._local_proxies(base)
                second = mod._local_proxies(base)
                self.assertIsNot(first, mod._NO_PROXY)
                self.assertIsNot(first, second)

    def test_external_http_keeps_default_proxy_settings(self):
        fake_resp = Mock(status_code=200, is_redirect=False, headers={"Content-Length": "2"})
        fake_resp.raise_for_status.return_value = None
        fake_resp.iter_content.return_value = [b"ok"]
        fake_resp.__enter__ = lambda s: s
        fake_resp.__exit__ = lambda s, *a: False
        with patch.object(transcripts.requests, "get", return_value=fake_resp) as m_get:
            self.assertEqual(transcripts.remote_bytes("https://video.qq.com/a.mp4"), b"ok")
        self.assertNotIn("proxies", m_get.call_args.kwargs)

        with patch.object(radar_scheduler.requests, "post", return_value=Mock(status_code=200)) as m_post:
            self.assertTrue(radar_scheduler._send_webhook("https://open.feishu.cn/hook/1", "t", ["l"]))
        self.assertNotIn("proxies", m_post.call_args.kwargs)

    def test_asr_worker_drains_large_stderr_without_deadlock_and_reports_startup_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_daemon.py"
            script.write_text(
                "import json, os, sys\n"
                "if os.environ.get('VCA_TEST_FAIL') == '1':\n"
                "    sys.stderr.write('boom-stderr-marker\\n')\n"
                "    sys.stderr.flush()\n"
                "    raise SystemExit(1)\n"
                "print(json.dumps({'type': 'ready'}), flush=True)\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                "    if req.get('cmd') == 'shutdown':\n"
                "        break\n"
                "    if req.get('wav') == 'crash.wav':\n"
                "        sys.stderr.write('midrun-crash-marker\\n')\n"
                "        sys.stderr.flush()\n"
                "        raise SystemExit(2)\n"
                "    for i in range(1024):\n"
                "        sys.stderr.write(f'log-{i:04d}-' + ('x' * 55) + '\\n')\n"
                "    sys.stderr.flush()\n"
                "    print(json.dumps({'id': req['id'], 'type': 'result', 'text': 'ok'}), flush=True)\n",
                encoding="utf-8",
            )
            worker = asr_worker.PersistentASRWorker(idle_sec=60)
            self.addCleanup(worker.stop)
            with patch.object(asr_worker.app_paths, "resolve_node", return_value=sys.executable), \
                 patch.object(asr_worker, "DAEMON_SCRIPT", script):
                text, _ = worker.transcribe_wav(Path("dummy.wav"), timeout=5)
                self.assertEqual(text, "ok")
                self.assertLessEqual(len(worker._stderr_tail), 50)
                with self.assertRaisesRegex(ValueError, "midrun-crash-marker"):
                    worker.transcribe_wav(Path("crash.wav"), timeout=5)
                worker.stop()

                with patch.dict(os.environ, {"VCA_TEST_FAIL": "1"}):
                    with self.assertRaisesRegex(ValueError, "boom-stderr-marker"):
                        worker.transcribe_wav(Path("dummy.wav"), timeout=5)

    def test_local_server_skips_reverse_dns(self):
        with patch("socket.gethostbyaddr", side_effect=AssertionError("unexpected reverse DNS")), \
             patch("socket.getfqdn", side_effect=AssertionError("unexpected getfqdn")):
            srv = desktop_app._make_local_server(Mock(), 0)
            self.addCleanup(srv.server_close)
            self.assertEqual(srv.server_address[0], "127.0.0.1")
            self.assertEqual(srv.server_name, "127.0.0.1")
            self.assertGreater(srv.server_port, 0)

    @unittest.skipUnless(sys.platform.startswith("win"), "Win32 mutex")
    def test_single_instance_mutex_reports_second_instance(self):
        from ctypes import wintypes
        name = f"Local\\VideoHotTest-{uuid.uuid4().hex}"
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        h1, exists1 = desktop_app._acquire_single_instance_mutex(name)
        self.addCleanup(lambda: h1 and k32.CloseHandle(h1))
        h2, exists2 = desktop_app._acquire_single_instance_mutex(name)
        self.addCleanup(lambda: h2 and k32.CloseHandle(h2))
        self.assertTrue(h1)
        self.assertFalse(exists1)
        self.assertTrue(exists2)

    def test_single_instance_port_handoff_waits_for_recorded_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            port_path = Path(tmp) / "desktop.port"

            def delayed_write():
                time.sleep(0.1)
                desktop_app._write_instance_port(port_path, 7809)

            t = threading.Thread(target=delayed_write, daemon=True)
            t.start()
            with patch.object(desktop_app, "_ping_existing_instance", side_effect=lambda p: p == 7809), \
                 patch.object(desktop_app, "_launch_edge_app_fallback") as fallback:
                ok = desktop_app._handoff_to_existing_instance(7800, port_path, timeout=2.0)
            t.join(timeout=2)
            self.assertTrue(ok)
            fallback.assert_not_called()

            desktop_app._write_instance_port(port_path, 7812)
            with patch.object(desktop_app, "_ping_existing_instance", return_value=False), \
                 patch.object(desktop_app, "_launch_edge_app_fallback") as fallback:
                ok = desktop_app._handoff_to_existing_instance(7800, port_path, timeout=0.05)
            self.assertFalse(ok)
            fallback.assert_called_once_with("http://127.0.0.1:7812/")

            desktop_app._clear_instance_port(port_path, expected_port=9999)
            self.assertEqual(desktop_app._read_instance_port(port_path), 7812)
            desktop_app._clear_instance_port(port_path, expected_port=7812)
            self.assertFalse(port_path.exists())

            port_path.write_bytes(b"\xff\xfe")
            self.assertIsNone(desktop_app._read_instance_port(port_path))
            desktop_app._clear_instance_port(port_path)
            self.assertFalse(port_path.exists())

    def test_startup_error_logs_and_shows_dialog_only_when_frozen_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            fake_windll = SimpleNamespace(user32=SimpleNamespace(MessageBoxW=Mock()))
            with patch.object(desktop_app.app_paths, "data_dir", return_value=data), \
                 patch.object(desktop_app.sys, "platform", "win32"), \
                 patch.object(desktop_app.ctypes, "windll", fake_windll, create=True):
                with patch.object(desktop_app.app_paths, "is_frozen", return_value=True):
                    desktop_app._report_startup_error(RuntimeError("boom-frozen"))
                self.assertEqual(fake_windll.user32.MessageBoxW.call_count, 1)
                self.assertIn("boom-frozen", (data / "desktop.log").read_text(encoding="utf-8"))

                with patch.object(desktop_app.app_paths, "is_frozen", return_value=False):
                    desktop_app._report_startup_error(RuntimeError("boom-source"))
                self.assertEqual(fake_windll.user32.MessageBoxW.call_count, 1)
                self.assertIn("boom-source", (data / "desktop.log").read_text(encoding="utf-8"))

                with patch.object(desktop_app, "_run_main", side_effect=RuntimeError("boom-main")), \
                     patch.object(desktop_app.app_paths, "is_frozen", return_value=True):
                    self.assertEqual(desktop_app.main(), 1)
                self.assertEqual(fake_windll.user32.MessageBoxW.call_count, 2)
                self.assertIn("boom-main", (data / "desktop.log").read_text(encoding="utf-8"))

    def test_edge_app_fallback_finds_per_user_chrome(self):
        with tempfile.TemporaryDirectory() as tmp:
            chrome = Path(tmp) / "Google" / "Chrome" / "Application" / "chrome.exe"
            chrome.parent.mkdir(parents=True)
            chrome.write_bytes(b"")
            target_str = str(chrome)
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False), \
                 patch.object(desktop_app.shutil, "which", return_value=None), \
                 patch.object(desktop_app.webbrowser, "open") as wb_open, \
                 patch.object(Path, "is_file", autospec=True, side_effect=lambda self_p: str(self_p) == target_str), \
                 patch.object(desktop_app.subprocess, "Popen") as popen:
                self.assertTrue(desktop_app._launch_edge_app_fallback("http://127.0.0.1:7800/"))
            popen.assert_called_once_with([target_str, "--app=http://127.0.0.1:7800/"])
            wb_open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
