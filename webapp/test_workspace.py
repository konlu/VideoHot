import os
import tempfile
import unittest
from pathlib import Path

import server
import vca_batch


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()

    def test_legacy_is_same_shell_without_redirect(self):
        current = self.client.get('/')
        legacy = self.client.get('/legacy')
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(current.data, legacy.data)
        self.assertIn('/ui/integration.js', current.text)

    def test_collector_preserves_controls(self):
        html = self.client.get('/ui/collector').text
        for control in ['links','go','cards','clearDoneBtn','copyDialog','playDialog']:
            self.assertIn('id="'+control+'"', html)
        self.assertIn('开始采集', html)
        self.assertIn('清除已完成', html)
        for gone in ['实时日志','复制分析指令','分析模型设置','归档账号库','完成后自动生成笔记']:
            self.assertNotIn(gone, html)
        self.assertNotIn('<script>', html)

    def test_script_scoped_and_same_backend(self):
        script = self.client.get('/ui/collector.js').text
        self.assertIn('root.getElementById(id)', script)
        self.assertNotIn('document.getElementById(id)', script)
        for endpoint in ['/api/stream','/api/submit','/api/retry','/api/collector/clear']:
            self.assertIn(endpoint, script)
        for label in ['查看文案','原视频','播放','定位文件']:
            self.assertIn(label, script)

    def test_only_allowed_ui_assets(self):
        for name in ['collector.css','integration.js']:
            self.assertEqual(self.client.get('/ui/'+name).status_code,200)
        self.assertEqual(self.client.get('/ui/config.json').status_code,404)

    def test_douyin_cookie_has_local_save_action(self):
        html = self.client.get('/').text
        self.assertIn('保存抖音 Cookie', html)
        self.assertIn('saveDouyinCookie(e.currentTarget)', html)
        self.assertIn("await api('library/settings','POST',{douyin_cookie:value})", html)
        self.assertIn('canLeaveSettings()', html)
        self.assertIn('refreshAllAccounts()', html)
        self.assertIn("api('library/refresh-all','POST'", html)
        self.assertIn('badge-new', html)
        self.assertIn('deleteSelectedAccounts()', html)
        self.assertIn("确定删除", html)
        self.assertIn("api(`library/accounts/${id}`,'DELETE')", html)
        self.assertIn('setWorkSort(', html)
        self.assertIn('序号', html)
        self.assertIn('id="workSortSelect"', html)
        self.assertIn('value="likes"', html)
        self.assertIn("new Option('已归档','archived')", html)
        self.assertIn('&sort=', html)
        self.assertIn('id="archiveDialog"', html)
        self.assertIn('data-note-work=', html)
        self.assertIn('openArchive(', html)
        self.assertIn('/note`', html)
        self.assertIn('archiveTitleToggle', html)
        self.assertIn('展开标题', html)
        self.assertIn("['archived','已归档']", html)
        self.assertIn('archive_count', html)
        self.assertIn('douyinCookieGuide', html)
        self.assertIn('testDouyinCookie', html)
        self.assertIn('dyResolveBtn', html)
        self.assertIn('library/douyin/resolve', html)

    def test_collector_record_opens_transcript_and_can_clear(self):
        prev_items = list(server.STATE['items'])
        prev_running = server.STATE['running']
        prev_loaded = server._COLLECTOR_LOADED
        prev_env = os.environ.get('VCA_COLLECTOR_STATE')
        prev_lib = vca_batch.LIB
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lib = root / 'lib'
            asset = lib / 'demo'
            asset.mkdir(parents=True)
            (asset / 'subtitle.srt').write_text(
                '1\n00:00:00,000 --> 00:00:01,000\n你好世界\n', encoding='utf-8')
            (asset / 'video.mp4').write_bytes(b'not-a-real-video')
            state = root / 'state.json'
            state.write_text('[]', encoding='utf-8')
            os.environ['VCA_COLLECTOR_STATE'] = str(state)
            vca_batch.LIB = lib
            server.STATE['running'] = False
            server._COLLECTOR_LOADED = False
            try:
                transcript = self.client.get('/api/collector/items/missing/transcript')
                self.assertEqual(transcript.status_code, 404)
                server.STATE['items'] = [{
                    'id': 'abc', 'url': 'https://v.douyin.com/abc/', 'stage': 'done',
                    'pct': 100, 'lines': 1, 'folder': 'demo', 'platform': 'douyin',
                    'error': '', 'title': '示例', 'has_media': True, 'has_transcript': True,
                }]
                server._COLLECTOR_LOADED = True
                got = self.client.get('/api/collector/items/abc/transcript')
                self.assertEqual(got.status_code, 200)
                self.assertIn('你好世界', got.json['text'])
                cleared = self.client.post('/api/collector/clear', json={'id': 'abc'})
                self.assertEqual(cleared.status_code, 200)
                self.assertEqual(server.STATE['items'], [])
                self.assertFalse(asset.exists())
            finally:
                server.STATE['items'] = prev_items
                server.STATE['running'] = prev_running
                server._COLLECTOR_LOADED = prev_loaded
                vca_batch.LIB = prev_lib
                if prev_env is None:
                    os.environ.pop('VCA_COLLECTOR_STATE', None)
                else:
                    os.environ['VCA_COLLECTOR_STATE'] = prev_env

    def test_archived_works_show_copy_reader(self):
        script = self.client.get('/ui/integration.js').text
        self.assertIn('查看文案', script)
        self.assertIn('w.has_transcript||w.has_analysis||w.note', script)


if __name__ == '__main__':
    unittest.main()
