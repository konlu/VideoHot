import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import download_douyin


class DownloadDouyinTests(unittest.TestCase):
    def test_browser_extract_decodes_utf8_chinese_title(self):
        payload = json.dumps({
            'play_urls': ['https://v26-web.douyinvod.com/play/a'],
            'uri': 'v0123456789abcdef',
            'desc': '为什么贵人拉你一把后立刻疏远？',
        }, ensure_ascii=False)

        def fake_run(cmd, **kwargs):
            self.assertEqual(kwargs.get('encoding'), 'utf-8')
            return subprocess.CompletedProcess(cmd, 0, stdout=payload + '\n', stderr='got aweme detail\n')

        with patch.object(download_douyin.shutil, 'which', return_value='node'), \
                patch.object(download_douyin.subprocess, 'run', side_effect=fake_run):
            urls = download_douyin.try_browser_extract('https://www.douyin.com/video/1')
        self.assertTrue(any('douyinvod.com' in u for u in urls))

    def test_ytdlp_and_http_download_use_saved_cookie(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen['cmd'] = cmd
            return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='Fresh cookies are needed')

        with patch.object(download_douyin.shutil, 'which', return_value='yt-dlp'), \
                patch.object(download_douyin.subprocess, 'run', side_effect=fake_run):
            download_douyin.try_ytdlp('https://www.douyin.com/video/1', str(Path(tempfile.gettempdir()) / 'x.mp4'),
                                      cookie='sessionid=abc')
        joined = ' '.join(seen['cmd'])
        self.assertIn('Cookie: sessionid=abc', joined)

        headers = download_douyin.play_headers('sessionid=abc')
        self.assertEqual(headers['Cookie'], 'sessionid=abc')
        self.assertNotIn('sessionid=abc', str(download_douyin.PLAY_HEADERS))


if __name__ == '__main__':
    unittest.main()
