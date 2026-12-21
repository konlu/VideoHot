import hashlib
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

WEBAPP = Path(__file__).resolve().parent
if str(WEBAPP) not in sys.path:
    sys.path.insert(0, str(WEBAPP))

import app_meta
import app_paths
import updater


class FakeResponse:
    def __init__(self, *, status_code=200, json_data=None, text="", chunks=None, url="https://objects.githubusercontent.com/videohot/Setup.exe"):
        self.status_code = status_code
        self._json = json_data
        self.text = text
        self._chunks = chunks or []
        self.url = url
        total = sum(len(c) for c in self._chunks)
        self.headers = {"Content-Length": str(total)} if total else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json

    def iter_content(self, chunk_size=1024):
        for c in self._chunks:
            yield c

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._old_env = os.environ.get("VCA_DATA_DIR")
        os.environ["VCA_DATA_DIR"] = self.tmp.name
        updater._set_state(
            state="idle", stage="", progress=0, downloaded_bytes=0, total_bytes=0,
            speed_bps=0, version="", asset_name="", file_path="", sha256="",
            sha256_verified=False, error="", install_mode="source",
        )
        updater.set_quit_callback(None)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("VCA_DATA_DIR", None)
        else:
            os.environ["VCA_DATA_DIR"] = self._old_env
        updater.set_quit_callback(None)
        self.tmp.cleanup()

    def test_version_parsing_and_comparison(self):
        self.assertTrue(updater.is_newer_version("1.0.2", "1.0.1"))
        self.assertTrue(updater.is_newer_version("v1.10.0", "1.2.9"))
        self.assertTrue(updater.is_newer_version("1.2.0", "1.2.0-rc.1"))
        self.assertFalse(updater.is_newer_version("1.0.1", "1.0.1"))
        self.assertFalse(updater.is_newer_version("0.9.9", "1.0.0"))

    def test_allowed_github_url_whitelist(self):
        self.assertTrue(updater.is_allowed_github_url("https://github.com/konlu/VideoHot/releases/download/v1.0.2/VideoHot-v1.0.2-Setup.exe"))
        self.assertTrue(updater.is_allowed_github_url("https://objects.githubusercontent.com/abc/def"))
        self.assertFalse(updater.is_allowed_github_url("http://github.com/konlu/VideoHot/releases/download/v1.0.2/a.exe"))
        self.assertFalse(updater.is_allowed_github_url("https://evil.example.com/VideoHot-Setup.exe"))

    def test_macos_update_requires_a_matching_architecture(self):
        windows = {"name": "VideoHot-v2.0.0-Setup.exe"}
        intel = {"name": "VideoHot-v2.0.0-macos-x86_64.zip"}
        silicon = {"name": "VideoHot-v2.0.0-macos-arm64.zip"}
        release = {"tag_name": "v2.0.0", "assets": [windows, intel]}
        with patch.object(updater, "install_mode", return_value="macos"), \
             patch.object(updater.platform, "machine", return_value="arm64"):
            info = updater._build_check_payload(release, cached=False, checked_at=0, skipped_version="")
            self.assertFalse(info["has_update"])
            release["assets"].append(silicon)
            info = updater._build_check_payload(release, cached=False, checked_at=0, skipped_version="")
            self.assertTrue(info["has_update"])
            self.assertEqual(info["asset_name"], silicon["name"])

    def test_windows_modes_require_windows_asset_while_source_still_notifies(self):
        mac_only = [
            {"name": "VideoHot-v2.0.0-macos-arm64.zip"},
            {"name": "VideoHot-v2.0.0-macos-x86_64.dmg"},
        ]
        setup = {"name": "VideoHot-v2.0.0-Setup.exe"}
        portable = {"name": "VideoHot-v2.0.0-Portable-win64.zip"}

        for mode, assets, expected in (
            ("installer", mac_only, False),
            ("portable", mac_only, False),
            ("source", mac_only, True),
            ("installer", [*mac_only, setup], True),
            ("portable", [*mac_only, setup], False),
            ("portable", [*mac_only, portable], True),
        ):
            with self.subTest(mode=mode, count=len(assets)), \
                 patch.object(updater, "install_mode", return_value=mode):
                info = updater._build_check_payload(
                    {"tag_name": "v2.0.0", "assets": assets},
                    cached=False, checked_at=0, skipped_version="",
                )
                self.assertEqual(info["has_update"], expected)

    @patch.object(sys, "platform", "win32")
    def test_portable_windows_update_reveals_spaced_path_without_quoting_select(self):
        import media_store

        spaced_dir = Path(self.tmp.name) / "My Updates"
        spaced_dir.mkdir()
        zip_path = spaced_dir / "VideoHot-v2.0.0-Portable-win64.zip"
        zip_path.write_bytes(b"PK\x03\x04")

        with patch.object(app_paths, "is_frozen", return_value=True), \
             patch.object(app_paths, "is_portable_mode", return_value=True), \
             patch.object(media_store, "_win_shell_reveal", return_value=False), \
             patch("subprocess.Popen") as popen:
            updater._launch_installer_and_quit(zip_path)

        popen.assert_called_once_with(f'explorer.exe /select,"{zip_path.resolve()}"')
        self.assertEqual(updater.get_status()["state"], "ready")

    def test_parse_sha256sums_handles_bom_and_star(self):
        h1 = "a" * 64
        h2 = "B" * 64
        text = f"\ufeff{h1}  VideoHot-v1.0.2-Setup.exe\n{h2} *VideoHot-v1.0.2-Portable-win64.zip\n"
        parsed = updater.parse_sha256sums(text)
        self.assertEqual(parsed["VideoHot-v1.0.2-Setup.exe"], h1)
        self.assertEqual(parsed["VideoHot-v1.0.2-Portable-win64.zip"], h2.lower())

    def test_check_cache_and_skip_version(self):
        fake_release = {
            "tag_name": "v2.0.0",
            "name": "VideoHot v2.0.0",
            "html_url": "https://github.com/konlu/VideoHot/releases/tag/v2.0.0",
            "published_at": "2026-12-12T00:00:00Z",
            "body": "## 新特性\n- 支持一键更新",
            "assets": [
                {
                    "name": "VideoHot-v2.0.0-Setup.exe",
                    "browser_download_url": "https://github.com/konlu/VideoHot/releases/download/v2.0.0/VideoHot-v2.0.0-Setup.exe",
                    "size": 123456,
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://github.com/konlu/VideoHot/releases/download/v2.0.0/SHA256SUMS.txt",
                    "size": 128,
                },
            ],
        }
        with patch.object(app_meta, "APP_VERSION", "1.0.1"), \
             patch.object(app_meta, "GITHUB_REPO", "konlu/VideoHot"), \
             patch.object(updater.requests, "get", return_value=FakeResponse(json_data=fake_release)) as mock_get:
            first = updater.check_for_updates(force=False)
            self.assertTrue(first["ok"])
            self.assertTrue(first["has_update"])
            self.assertEqual(first["latest_version"], "2.0.0")
            self.assertFalse(first["cached"])
            self.assertFalse(first["skipped"])
            self.assertEqual(mock_get.call_count, 1)

            # Second non-forced check uses cache
            second = updater.check_for_updates(force=False)
            self.assertTrue(second["cached"])
            self.assertEqual(mock_get.call_count, 1)

            # Skip version
            updater.set_skipped_version("v2.0.0")
            third = updater.check_for_updates(force=False)
            self.assertTrue(third["skipped"])

    @patch.object(sys, 'platform', 'win32')
    @patch.object(updater.subprocess, 'STARTUPINFO', MagicMock, create=True)
    def test_download_verifies_sha256_and_launches_installer(self):
        payload = b"MZ-FAKE-VIDEOHOT-INSTALLER-PAYLOAD" * 64
        digest = hashlib.sha256(payload).hexdigest()
        sums_text = f"{digest}  VideoHot-v2.1.0-Setup.exe\n"
        info = {
            "latest_version": "2.1.0",
            "asset_name": "VideoHot-v2.1.0-Setup.exe",
            "asset_url": "https://github.com/konlu/VideoHot/releases/download/v2.1.0/VideoHot-v2.1.0-Setup.exe",
            "checksum_url": "https://github.com/konlu/VideoHot/releases/download/v2.1.0/SHA256SUMS.txt",
            "asset_size": len(payload),
        }

        def fake_get(url, **kwargs):
            if url.endswith("SHA256SUMS.txt"):
                return FakeResponse(text=sums_text, url=url)
            return FakeResponse(chunks=[payload[:512], payload[512:]], url="https://objects.githubusercontent.com/v2.1.0/Setup.exe")

        quit_called = threading.Event()
        updater.set_quit_callback(lambda: quit_called.set())

        with patch.object(app_paths, "is_frozen", return_value=True), \
             patch.object(app_paths, "is_portable_mode", return_value=False), \
             patch.object(updater.requests, "get", side_effect=fake_get), \
             patch.object(updater.subprocess, "Popen") as mock_popen, \
             patch.object(updater.threading, "Timer") as mock_timer:
            mock_timer.side_effect = lambda delay, fn: MagicMock(start=fn)
            updater._download_worker(info, auto_install=True)

            st = updater.get_status()
            self.assertEqual(st["state"], "installing")
            self.assertTrue(st["sha256_verified"])
            self.assertEqual(st["sha256"], digest)
            self.assertTrue(Path(st["file_path"]).is_file())
            mock_popen.assert_called_once()
            args = mock_popen.call_args.args[0]
            self.assertIn("/SILENT", args)
            self.assertIn("/CLOSEAPPLICATIONS", args)
            self.assertTrue(quit_called.is_set())

    def test_download_rejects_corrupted_sha256(self):
        payload = b"CORRUPTED-INSTALLER-BYTES"
        wrong_digest = "0" * 64
        sums_text = f"{wrong_digest}  VideoHot-v2.1.0-Setup.exe\n"
        info = {
            "latest_version": "2.1.0",
            "asset_name": "VideoHot-v2.1.0-Setup.exe",
            "asset_url": "https://github.com/konlu/VideoHot/releases/download/v2.1.0/VideoHot-v2.1.0-Setup.exe",
            "checksum_url": "https://github.com/konlu/VideoHot/releases/download/v2.1.0/SHA256SUMS.txt",
            "asset_size": len(payload),
        }

        def fake_get(url, **kwargs):
            if url.endswith("SHA256SUMS.txt"):
                return FakeResponse(text=sums_text, url=url)
            return FakeResponse(chunks=[payload], url="https://objects.githubusercontent.com/v2.1.0/Setup.exe")

        with patch.object(app_paths, "is_frozen", return_value=True), \
             patch.object(app_paths, "is_portable_mode", return_value=False), \
             patch.object(updater.requests, "get", side_effect=fake_get), \
             patch.object(updater.subprocess, "Popen") as mock_popen:
            updater._download_worker(info, auto_install=True)

            st = updater.get_status()
            self.assertEqual(st["state"], "error")
            self.assertFalse(st["sha256_verified"])
            self.assertIn("SHA256", st["error"])
            mock_popen.assert_not_called()
            self.assertFalse((Path(self.tmp.name) / "updates" / "VideoHot-v2.1.0-Setup.exe").exists())
            self.assertFalse((Path(self.tmp.name) / "updates" / "VideoHot-v2.1.0-Setup.exe.part").exists())


if __name__ == "__main__":
    unittest.main()
