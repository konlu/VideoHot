"""Unit and integration tests for the native macOS WeChat Channels helper."""
from __future__ import annotations

import asyncio
import http.server
import json
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wx_helper_macos as helper


class TestIsaac64Decryption(unittest.TestCase):
    def test_roundtrip_xor_symmetry(self):
        plaintext = b"ftypmp42" + bytes(range(256)) * 4 + b"TAIL_UNENCRYPTED"
        key = 12345678901234567
        encrypted = helper.decrypt_wx_video_bytes(plaintext, key, enc_len=256)
        self.assertNotEqual(encrypted[:256], plaintext[:256])
        self.assertEqual(encrypted[256:], plaintext[256:])
        decrypted = helper.decrypt_wx_video_bytes(encrypted, key, enc_len=256)
        self.assertEqual(decrypted, plaintext)

    def test_zero_or_empty_key_is_noop(self):
        data = b"hello world"
        self.assertEqual(helper.decrypt_wx_video_bytes(data, ""), data)
        self.assertEqual(helper.decrypt_wx_video_bytes(data, 0), data)
        self.assertEqual(helper.decrypt_wx_video_bytes(data, "0"), data)


class TestCertAuthority(unittest.TestCase):
    def test_generates_ca_and_leaf_ssl_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            ca = helper.CertAuthority(Path(tmp) / "ca")
            cert_path, key_path = ca.ensure_ca()
            self.assertTrue(cert_path.is_file())
            self.assertTrue(key_path.is_file())
            sha1 = ca.get_ca_sha1()
            self.assertEqual(len(sha1), 40)

            ctx = ca.get_ssl_context("channels.weixin.qq.com")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertTrue((ca.hosts_dir / "channels.weixin.qq.com.crt").is_file())
            self.assertTrue((ca.hosts_dir / "channels.weixin.qq.com.key").is_file())


class TestScriptInjector(unittest.TestCase):
    def test_rewrite_html_injects_bridge_scripts(self):
        inj = helper.ChannelsScriptInjector()
        html = b'<html><head><script src="/app.js"></script></head><body>ok</body></html>'
        out, modified = inj.rewrite_html(
            "channels.weixin.qq.com",
            "/web/pages/home",
            html,
            "text/html; charset=utf-8",
            api_port=2026,
            local_token="secret-tok",
        )
        text = out.decode("utf-8")
        self.assertTrue(modified)
        self.assertIn(f'/app.js{helper.INJECT_VERSION}', text)
        self.assertIn("window.__WX_LOCAL_TOKEN__", text)
        self.assertIn("window.__wx_api_client", text)
        self.assertIn("var WXE", text)

    def test_rewrite_virtual_svg_icons_hooks_api_exports(self):
        inj = helper.ChannelsScriptInjector()
        js = (
            b'async finderGetCommentDetail(e){return fetchDetail(e)}async finderUserPage(t){return fetchPage(t)}async other(){}'
            b'export{foo as finderSearch, bar as finderUserPage}'
        )
        out, modified, no_cache = inj.rewrite_js(
            "res.wx.qq.com",
            "/t/wx_fed/finder/web/web-finder/res/js/virtual_svg-icons-register.abc.js",
            js,
            "application/javascript",
        )
        text = out.decode("utf-8")
        self.assertTrue(modified)
        self.assertTrue(no_cache)
        self.assertIn("WXU.Events.APILoaded,{foo,bar}", text)
        self.assertIn("WXU.Events.FeedProfileLoaded", text)
        self.assertIn("WXU.Events.UserFeedsLoaded", text)


class TestMacWxHelperServerEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ca = helper.CertAuthority(root / "ca")
        self.downloads = helper.DownloadManager(root / "downloads")
        self.server = helper.MacWxHelperServer(
            proxy_port=0,
            api_port=0,
            token="test-tok",
            ca=self.ca,
            downloads=self.downloads,
            manage_system_proxy=False,
        )
        res = self.server.start(enable_system_proxy=False)
        self.assertTrue(res["ok"], res)
        self.api_base = f"http://127.0.0.1:{self.server.api_port}"
        self.proxy_base = f"http://127.0.0.1:{self.server.proxy_port}"
        self.headers = {"X-Local-Auth": "test-tok"}

    def tearDown(self):
        self.server.stop()
        self.tmp.cleanup()

    def test_status_and_ws_api_roundtrip(self):
        # 1) Without WS client, status reports 0 live clients and search returns 503
        r = requests.get(f"{self.api_base}/api/channels/status", headers=self.headers, timeout=3)
        self.assertEqual(r.status_code, 200)
        data = r.json()["data"]
        self.assertEqual(data["search_ready_clients"], 0)
        self.assertTrue(data["runtime"]["injection"]["started"])

        r503 = requests.get(
            f"{self.api_base}/api/channels/contact/search",
            params={"keyword": "测试"},
            headers=self.headers,
            timeout=3,
        )
        self.assertEqual(r503.status_code, 503)

        # 2) Connect a mock WeChat Channels page over WebSocket and handle API calls
        ws_url = f"ws://127.0.0.1:{self.server.api_port}/ws/api?token=test-tok"
        ready_evt = threading.Event()
        stop_evt = threading.Event()
        seen_calls = []

        async def _mock_page():
            async with websockets.connect(ws_url) as ws:
                await ws.send(json.dumps({
                    "type": "client_state",
                    "data": {
                        "pagePath": "/web/pages/home",
                        "href": "https://channels.weixin.qq.com/web/pages/home",
                        "apiReady": True,
                        "apiFunctional": True,
                        "methods": {
                            "finderSearch": True,
                            "finderUserPage": True,
                            "finderGetCommentDetail": True,
                        },
                    },
                }))
                await ws.send(json.dumps({"type": "ping"}))
                pong = json.loads(await ws.recv())
                assert pong.get("type") == "pong"
                ready_evt.set()
                while not stop_evt.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.2)
                    except asyncio.TimeoutError:
                        continue
                    msg = json.loads(raw)
                    if msg.get("type") == "api_call":
                        call = msg["data"]
                        seen_calls.append(call)
                        if call["key"] == "key:channels:contact_list":
                            resp_data = {"infoList": [{"contact": {"username": "v2_demo", "nickname": "演示账号"}}]}
                        elif call["key"] == "key:channels:feed_list":
                            resp_data = {"object": [{"id": "vid1", "objectDesc": {"description": "测试视频"}}], "lastBuffer": ""}
                        else:
                            resp_data = {"object": {"id": "vid1"}}
                        await ws.send(json.dumps({
                            "type": "api_response",
                            "data": {"id": call["id"], "data": resp_data, "errCode": 0},
                        }))

        t = threading.Thread(target=lambda: asyncio.run(_mock_page()), daemon=True)
        t.start()
        self.assertTrue(ready_evt.wait(timeout=4.0))

        try:
            st = requests.get(f"{self.api_base}/api/channels/status", headers=self.headers, timeout=3).json()["data"]
            self.assertEqual(st["search_ready_clients"], 1)
            self.assertEqual(st["fresh_clients"], 1)
            self.assertTrue(st["connected"])

            sr = requests.get(
                f"{self.api_base}/api/channels/contact/search",
                params={"keyword": "演示"},
                headers=self.headers,
                timeout=5,
            )
            self.assertEqual(sr.status_code, 200)
            self.assertEqual(sr.json()["data"]["infoList"][0]["contact"]["username"], "v2_demo")

            fl = requests.get(
                f"{self.api_base}/api/channels/contact/feed/list",
                params={"username": "v2_demo"},
                headers=self.headers,
                timeout=5,
            )
            self.assertEqual(fl.status_code, 200)
            self.assertEqual(fl.json()["data"]["object"][0]["id"], "vid1")
        finally:
            stop_evt.set()
            t.join(timeout=3.0)

    def test_ws_fragmented_large_feed_list_response(self):
        # Chromium/WebKit splits large (>64KB) finderUserPage JSON payloads into multiple WS frames
        # (FIN=0 opcode=1 followed by opcode=0 continuation frames). Verify full reassembly!
        ws_url = f"ws://127.0.0.1:{self.server.api_port}/ws/api?token=test-tok"
        ready_evt = threading.Event()
        stop_evt = threading.Event()

        async def _mock_fragmented_page():
            async with websockets.connect(ws_url, max_size=None) as ws:
                await ws.send(json.dumps({
                    "type": "client_state",
                    "data": {
                        "pagePath": "/web/pages/home",
                        "apiReady": True,
                        "methods": {"finderUserPage": True, "finderSearch": True},
                    },
                }))
                ready_evt.set()
                while not stop_evt.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.2)
                    except asyncio.TimeoutError:
                        continue
                    msg = json.loads(raw)
                    if msg.get("type") == "api_call":
                        call = msg["data"]
                        big_objects = [
                            {"id": f"vid_{i}", "objectDesc": {"description": "测试长视频描述" * 200}}
                            for i in range(40)
                        ]
                        full_text = json.dumps({
                            "type": "api_response",
                            "data": {"id": call["id"], "data": {"object": big_objects, "lastBuffer": "buf1"}, "errCode": 0},
                        }, ensure_ascii=False)
                        # Send as 16KB fragmented frames via async generator (websockets sends FIN=0 + continuation)
                        chunk_size = 16384
                        async def _chunks():
                            for off in range(0, len(full_text), chunk_size):
                                yield full_text[off:off + chunk_size]
                        await ws.send(_chunks())

        t = threading.Thread(target=lambda: asyncio.run(_mock_fragmented_page()), daemon=True)
        t.start()
        self.assertTrue(ready_evt.wait(timeout=4.0))
        try:
            fl = requests.get(
                f"{self.api_base}/api/channels/contact/feed/list",
                params={"username": "v2_big"},
                headers=self.headers,
                timeout=5,
            )
            self.assertEqual(fl.status_code, 200)
            objs = fl.json()["data"]["object"]
            self.assertEqual(len(objs), 40)
            self.assertEqual(objs[-1]["id"], "vid_39")
        finally:
            stop_evt.set()
            t.join(timeout=3.0)

    def test_video_download_and_isaac64_decrypt(self):
        plain_video = b"MP4HEADER" + (b"ABCDEFGH" * 200)
        key = 9876543210987654
        encrypted_video = helper.decrypt_wx_video_bytes(plain_video, key)

        class _VideoHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(encrypted_video)))
                self.end_headers()
                self.wfile.write(encrypted_video)

            def log_message(self, *args):
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _VideoHandler)
        vport = httpd.server_address[1]
        vt = threading.Thread(target=httpd.serve_forever, daemon=True)
        vt.start()
        try:
            r = requests.post(
                f"{self.proxy_base}/__wx_channels_api/download_video",
                json={
                    "videoUrl": f"http://127.0.0.1:{vport}/v.mp4",
                    "videoId": "vid_enc_1",
                    "title": "加密测试视频",
                    "author": "测试作者",
                    "key": str(key),
                },
                headers=self.headers,
                timeout=5,
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["code"], 0)

            deadline = time.monotonic() + 5.0
            rec = {}
            while time.monotonic() < deadline:
                rr = requests.get(f"{self.proxy_base}/api/downloads/vid_enc_1", headers=self.headers, timeout=3)
                if rr.status_code == 200:
                    rec = rr.json()["data"]
                    if rec.get("status") == "completed":
                        break
                time.sleep(0.05)

            self.assertEqual(rec.get("status"), "completed")
            out_path = Path(rec["filePath"])
            self.assertTrue(out_path.is_file())
            self.assertEqual(out_path.read_bytes(), plain_video)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_proxy_connect_passthrough_for_non_channels_host(self):
        # Start a local TCP echo server and verify CONNECT tunnels transparently without MITM
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        echo_port = srv.getsockname()[1]

        def _echo():
            conn, _ = srv.accept()
            with conn:
                data = conn.recv(64)
                conn.sendall(b"ECHO:" + data)

        et = threading.Thread(target=_echo, daemon=True)
        et.start()
        try:
            with socket.create_connection(("127.0.0.1", self.server.proxy_port), timeout=3) as s:
                s.sendall(f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\nHost: 127.0.0.1:{echo_port}\r\n\r\n".encode())
                resp = s.recv(1024)
                self.assertIn(b"200 Connection Established", resp)
                s.sendall(b"hello-tunnel")
                self.assertEqual(s.recv(1024), b"ECHO:hello-tunnel")
        finally:
            srv.close()

    def test_proxy_connect_selective_mitm_tls_handshake(self):
        # Verify CONNECT channels.weixin.qq.com:443 upgrades to TLS with our CA-signed leaf cert
        # and handles /__wx_channels_api/tip locally over TLS without hitting upstream.
        client_ctx = ssl.create_default_context(cafile=str(self.ca.ca_cert_path))
        with socket.create_connection(("127.0.0.1", self.server.proxy_port), timeout=3) as raw_sock:
            raw_sock.sendall(
                b"CONNECT channels.weixin.qq.com:443 HTTP/1.1\r\n"
                b"Host: channels.weixin.qq.com:443\r\n\r\n"
            )
            resp = raw_sock.recv(1024)
            self.assertIn(b"200 Connection Established", resp)
            with client_ctx.wrap_socket(raw_sock, server_hostname="channels.weixin.qq.com") as tls_sock:
                body = b'{"msg":"hello"}'
                req = (
                    b"POST /__wx_channels_api/tip HTTP/1.1\r\n"
                    b"Host: channels.weixin.qq.com\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
                tls_sock.sendall(req)
                chunks = []
                while True:
                    chunk = tls_sock.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                full_resp = b"".join(chunks).decode("utf-8", errors="replace")
                self.assertIn("200 OK", full_resp)
                self.assertIn('"ok": true', full_resp)

    def test_proxy_pac_endpoint(self):
        r = requests.get(f"{self.proxy_base}/proxy.pac", timeout=3)
        self.assertEqual(r.status_code, 200)
        self.assertIn("proxy-autoconfig", r.headers.get("Content-Type", "").lower())
        self.assertIn("channels.weixin.qq.com", r.text)
        self.assertIn("res.wx.qq.com", r.text)
        self.assertIn("DIRECT", r.text)


class TestSingletonManager(unittest.TestCase):
    def test_start_status_stop_no_deadlock(self):
        # Verify start_helper -> get_helper_status -> stop_helper completes immediately without deadlocking
        res = helper.start_helper(proxy_port=0, api_port=0, enable_system_proxy=False)
        try:
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["running"])
            res2 = helper.start_helper(proxy_port=0, api_port=0, enable_system_proxy=False)
            self.assertTrue(res2["ok"])
            self.assertTrue(res2.get("already_running"))
            st = helper.get_helper_status()
            self.assertTrue(st["running"])
        finally:
            stop_res = helper.stop_helper()
            self.assertTrue(stop_res["ok"])
            self.assertFalse(stop_res["running"])


class TestMacosAppLifecycle(unittest.TestCase):
    def test_lock_instance_and_local_server(self):
        if sys.platform != "darwin":
            self.skipTest("macOS only")
        root_dir = Path(__file__).resolve().parent.parent
        if str(root_dir) not in sys.path:
            sys.path.insert(0, str(root_dir))
        import macos_app

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            focused = []
            h1 = macos_app.lock_instance(data_dir, lambda p: focused.append(p) or True)
            self.assertIsNotNone(h1)
            try:
                h1.write("17899")
                h1.flush()
                h2 = macos_app.lock_instance(data_dir, lambda p: focused.append(p) or True)
                self.assertIsNone(h2)
                self.assertEqual(focused, [17899])
            finally:
                h1.close()

        from flask import Flask
        app = Flask(__name__)

        @app.get("/ping")
        def _ping():
            return "pong"

        srv = macos_app.local_server(app, 0)
        port = srv.socket.getsockname()[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            r = requests.get(f"http://127.0.0.1:{port}/ping", timeout=3)
            self.assertEqual(r.text, "pong")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
