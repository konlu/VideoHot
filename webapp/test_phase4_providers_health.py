"""Phase 4 tests: PlatformProvider registry, /api/health wizard, and /ui/js/ ES module security."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import providers
import server
from providers.base import PlatformProvider


class _MockCustomProvider(PlatformProvider):
    platform = 'demo_xhs'
    label = '小红书（插件示例）'

    def check_health(self, cfg: dict) -> dict:
        return {'key': 'demo_xhs', 'label': self.label, 'status': 'ok', 'summary': '插件就绪', 'hint': ''}

    def fetch_works(self, account, cfg, mode, known_ids, max_pages, on_page):
        on_page([{'id': 'x1', 'desc': 'demo'}])
        return {'exhausted': True, 'pages': 1}

    def extract_media_candidates(self, item, cfg):
        return {'captions': [], 'audio': [], 'video': ['https://example.com/v.mp4'], 'low_spec': None}


class PhaseFourTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()

    def test_builtin_providers_registered(self):
        names = [p.platform for p in providers.list_providers()]
        self.assertIn('douyin', names)
        self.assertIn('channels', names)

        dy = providers.get_provider('douyin')
        ch = providers.get_provider('channels')
        self.assertEqual(dy.label, '抖音')
        self.assertEqual(ch.label, '微信视频号')

        dy_media = dy.extract_media_candidates({
            'raw': {'video': {'bit_rate': [
                {'bit_rate': 900000, 'data_size': 4000000, 'play_addr': {'url_list': ['https://v.douyinvod.com/a.mp4']}},
                {'bit_rate': 300000, 'data_size': 1200000, 'play_addr': {'url_list': ['https://v.douyinvod.com/low.mp4']}},
            ]}}
        }, {})
        self.assertEqual(dy_media['video'][0], 'https://v.douyinvod.com/low.mp4')

        ch_media = ch.extract_media_candidates({
            'raw': {'objectDesc': {'media': [{'spec': [
                {'fileFormat': 'xWT111', 'bitRate': 1800000},
                {'fileFormat': 'xWT158', 'bitRate': 400000},
            ]}]}}
        }, {})
        self.assertEqual(ch_media['low_spec']['fileFormat'], 'xWT158')

    def test_custom_provider_plugin_registration(self):
        plugin = _MockCustomProvider()
        with mock.patch.dict(providers._REGISTRY, dict(providers._REGISTRY), clear=True):
            providers.register_provider(plugin)
            got = providers.get_provider('demo_xhs')
            self.assertIs(got, plugin)
            self.assertEqual(got.check_health({})['status'], 'ok')
            seen = []
            res = got.fetch_works({'id': 'a'}, {}, 'incremental', set(), 1, lambda b: seen.extend(b) or False)
            self.assertTrue(res['exhausted'])
            self.assertEqual(len(seen), 1)

    def test_api_health_returns_all_six_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(server.notes, 'VAULT', Path(tmp)), \
             mock.patch.object(providers.get_provider('channels'), 'check_health', return_value={
                 'key': 'channels', 'label': '微信视频号助手', 'status': 'warn', 'summary': '未连接', 'hint': ''
             }):
            res = self.client.get('/api/health')
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data['ok'])
            keys = [it['key'] for it in data['items']]
            for required in ('ffmpeg', 'asr', 'douyin', 'channels', 'llm', 'vault'):
                self.assertIn(required, keys)
            self.assertEqual(data['total_count'], len(data['items']))
            self.assertIn('providers', data)
            self.assertGreaterEqual(len(data['providers']), 2)

    def test_ui_js_module_whitelist_and_traversal_blocked(self):
        html = self.client.get('/').text
        self.assertIn('<script type="module" src="/ui/js/app.js"></script>', html)
        for mod in ('app.js', 'api.js', 'health.js', 'jobs.js', 'accounts_crud.js', 'reader.js'):
            r = self.client.get('/ui/js/' + mod)
            self.assertEqual(r.status_code, 200, f'Expected 200 for /ui/js/{mod}')
            self.assertIn('javascript', r.content_type)
        for blocked in ('../config.json', '..%2fconfig.json', 'accounts.sqlite3', 'unknown.js', 'server.py'):
            r = self.client.get('/ui/js/' + blocked)
            self.assertEqual(r.status_code, 404, f'Expected 404 for /ui/js/{blocked}')


if __name__ == '__main__':
    unittest.main()
