"""Comprehensive tests for snapshots/velocity radar, account profile, keyword search, sph ingest, hard proof, radar scheduler, and MCP server."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

ROOT = Path(__file__).resolve().parent.parent
WEBAPP = Path(__file__).resolve().parent
for p in (str(WEBAPP), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import accounts
import analytics
import channels_intel
import mcp_server
import radar_scheduler


class _FakeNotes:
    LIBRARY_SUBDIR = '视频拆解库'

    def __init__(self, vault):
        self.VAULT = Path(vault)


class IntelAndMcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / 'library.sqlite3'
        self.enterContext(mock.patch.object(accounts, 'DB', self.db_path))
        self.enterContext(mock.patch.dict(accounts.JOBS, {}, clear=True))

        app = Flask(__name__)
        cfg = {'api_key': 'sk-test', 'model': 'deepseek-v4-flash'}
        llm = SimpleNamespace(chat=lambda *a, **k: json.dumps(
            {'status': 'no_signal', 'product': '', 'reason': '无推广', 'evidence': []}, ensure_ascii=False))
        accounts.register(app, lambda: dict(cfg), _FakeNotes(self.root / 'vault'), llm, None)
        self.client = app.test_client()

        now_ts = int(time.time())
        with accounts.connect() as db:
            db.execute(
                'INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar,starred) VALUES(?,?,?,?,?,?,?,?)',
                ('acc1', 'channels', 'v2_demo@finder', '测试故事号', '人物故事', 'v2_demo@finder', '', 1),
            )
            works = [
                ('w1', 0, '普通日常故事 #人物', now_ts - 5 * 86400, 100, 20, 5, 10),
                ('w2', 1, '另一条日常故事 #人物', now_ts - 4 * 86400, 120, 25, 6, 12),
                ('w3', 2, '稳定故事 #人物', now_ts - 3 * 86400, 110, 22, 4, 15),
                ('w4', 3, '超级黑马爆款！点击左下角同款好书', now_ts - 12 * 3600, 950, 320, 88, 290),
            ]
            for wid, pos, title, pub, l, c, m, s in works:
                data = {'id': wid, 'title': title, 'url': '', 'published': pub, 'likes': l, 'collects': c, 'comments': m, 'shares': s, 'is_video': True}
                db.execute(
                    'INSERT INTO works(account_id,id,position,data,first_seen) VALUES(?,?,?,?,?)',
                    ('acc1', wid, pos, json.dumps(data, ensure_ascii=False), '2026-12-01'),
                )
            # Multi-point snapshot for w4 (10h ago: 350 -> now: 950 => +600 delta!)
            db.execute(
                'INSERT INTO work_snapshots(account_id,work_id,captured_at,likes,collects,comments,shares) VALUES(?,?,?,?,?,?,?)',
                ('acc1', 'w4', now_ts - 10 * 3600, 350, 100, 20, 80),
            )
            db.execute(
                'INSERT INTO work_snapshots(account_id,work_id,captured_at,likes,collects,comments,shares) VALUES(?,?,?,?,?,?,?)',
                ('acc1', 'w4', now_ts - 60, 950, 320, 88, 290),
            )
        # Transcript + commerce + hard proof for w4, clean review for w1
        accounts.save_content(
            'acc1', 'w4',
            transcript='三十年前一个冬天，他背着布包走进县城，这个故事让无数人泪目，左下角同款传记值得一看。',
            commerce_json=json.dumps({'status': 'suspected', 'suspected': True, 'product': '经典人物传记', 'reason': '左下角推荐同款书籍'}, ensure_ascii=False),
            evidence_json=json.dumps({'hard_proof': True, 'labels': ['实锤挂车'], 'products': ['经典人物传记'], 'links': [{'kind': '商品挂载', 'title': '经典人物传记', 'url': ''}], 'caption_cues': ['小黄车/商品链接']}, ensure_ascii=False),
        )
        accounts.save_content(
            'acc1', 'w1',
            transcript='今天分享一个普通人跨越十年的温暖往事。',
            commerce_json=json.dumps({'status': 'no_signal', 'suspected': False, 'product': '', 'reason': '无推广'}, ensure_ascii=False),
        )

    def test_velocity_radar_and_seed_snapshots(self):
        seed = self.client.post('/api/analytics/seed-snapshots', json={}).get_json()
        self.assertTrue(seed['ok'])
        self.assertEqual(seed['seeded'], 3)  # w1, w2, w3 got initial snapshots; w4 already had 2

        radar = self.client.get('/api/analytics/radar?window_hours=24').get_json()
        self.assertTrue(radar['ok'])
        self.assertEqual(radar['multi_snapshot_works'], 1)
        self.assertTrue(len(radar['rising']) >= 1)
        top = radar['rising'][0]
        self.assertEqual(top['id'], 'w4')
        self.assertEqual(top['delta_likes_24h'], 600)
        self.assertGreater(top['breakout_ratio'], 5.0)
        self.assertTrue(top['hard_proof'])
        self.assertEqual(top['account_category'], '人物故事')
        self.assertTrue(any(c['category'] == '人物故事' for c in radar['categories']))

    def test_velocity_radar_category_filter_and_grouping(self):
        now_ts = int(time.time())
        with accounts.connect() as db:
            db.execute(
                'INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar,starred) VALUES(?,?,?,?,?,?,?,?)',
                ('acc2', 'douyin', 'dy_cog_1', '认知观察站', '个人认知', 'https://example.com', '', 0),
            )
            cog_works = [
                ('cw1', 0, '普通认知分享', now_ts - 5 * 86400, 80, 10, 4, 8),
                ('cw2', 1, '高起量认知视频', now_ts - 8 * 3600, 620, 180, 35, 140),
            ]
            for wid, pos, title, pub, l, c, m, s in cog_works:
                data = {'id': wid, 'title': title, 'url': '', 'published': pub, 'likes': l, 'collects': c, 'comments': m, 'shares': s, 'is_video': True}
                db.execute(
                    'INSERT INTO works(account_id,id,position,data,first_seen) VALUES(?,?,?,?,?)',
                    ('acc2', wid, pos, json.dumps(data, ensure_ascii=False), '2026-12-01'),
                )
            db.execute(
                'INSERT INTO work_snapshots(account_id,work_id,captured_at,likes,collects,comments,shares) VALUES(?,?,?,?,?,?,?)',
                ('acc2', 'cw2', now_ts - 6 * 3600, 220, 60, 10, 40),
            )
            db.execute(
                'INSERT INTO work_snapshots(account_id,work_id,captured_at,likes,collects,comments,shares) VALUES(?,?,?,?,?,?,?)',
                ('acc2', 'cw2', now_ts - 60, 620, 180, 35, 140),
            )

        grouped = self.client.get('/api/analytics/radar?window_hours=24&group_by_category=1').get_json()
        self.assertTrue(grouped['ok'])
        self.assertTrue(grouped['group_by_category'])
        group_cats = [g['category'] for g in grouped['rising_groups']]
        self.assertIn('人物故事', group_cats)
        self.assertIn('个人认知', group_cats)

        filtered = self.client.get('/api/analytics/radar?window_hours=24&category=个人认知').get_json()
        self.assertTrue(filtered['ok'])
        self.assertEqual(filtered['category'], '个人认知')
        self.assertTrue(len(filtered['rising']) >= 1)
        self.assertTrue(all(x['account_category'] == '个人认知' for x in filtered['rising']))
        self.assertTrue(all(x['account_category'] == '个人认知' for x in filtered['breakouts']))

    def test_account_monetization_and_schedule_profile(self):
        prof = self.client.get('/api/library/accounts/acc1/profile?days=30').get_json()
        self.assertTrue(prof['ok'])
        self.assertEqual(prof['overview']['total_works'], 4)
        self.assertEqual(prof['monetization']['checked_count'], 2)
        self.assertEqual(prof['monetization']['suspected_count'], 1)
        self.assertEqual(prof['monetization']['hard_proof_count'], 1)
        self.assertEqual(prof['monetization']['commerce_rate'], 50.0)
        self.assertTrue(any(p['name'] == '经典人物传记' for p in prof['monetization']['top_products']))
        self.assertEqual(len(prof['schedule']['weekdays']), 7)
        self.assertEqual(len(prof['schedule']['slots']), 6)

    def test_keyword_search_dark_horse_and_adopt(self):
        fake_payload = {
            'objectList': [{
                'id': 'wx_dark_999',
                'username': 'v2_small@finder',
                'nickname': '潜力小号',
                'likeCount': 4800,
                'favCount': 2100,
                'commentCount': 320,
                'forwardCount': 1900,
                'createTime': int(time.time()) - 3600 * 18,
                'contact': {'username': 'v2_small@finder', 'nickname': '潜力小号', 'friendFollowCount': 1200, 'feedCount': 12, 'headUrl': ''},
                'objectDesc': {
                    'description': '小号爆款历史人物故事',
                    'mediaType': 4,
                    'media': [{'coverUrl': '', 'videoPlayLen': 95}],
                    'extReading': {'title': '深度长文合集', 'link': 'https://mp.weixin.qq.com/s/demo'},
                },
            }],
            'lastBuffer': 'cursor_page_2',
        }
        with mock.patch.object(accounts, 'wx', return_value=fake_payload):
            r = self.client.post('/api/channels/search-videos', json={'keyword': '历史人物'}).get_json()
        self.assertTrue(r['ok'])
        self.assertEqual(r['count'], 1)
        self.assertEqual(r['next_marker'], 'cursor_page_2')
        item = r['items'][0]
        self.assertTrue(item['is_dark_horse'])
        self.assertTrue(item['hard_proof'])
        self.assertIn('挂载公众号', item['hard_proof_labels'])

        adopt = self.client.post('/api/channels/adopt-video', json={**item, 'category': '黑马发现'}).get_json()
        self.assertTrue(adopt['ok'])
        self.assertTrue(adopt['created_account'])
        self.assertEqual(adopt['work_id'], 'wx_dark_999')

    def test_sph_batch_ingest_and_hard_evidence_enrich(self):
        urls = channels_intel.extract_sph_urls('快看这条 https://weixin.qq.com/sph/AbC123_x！还有 https://weixin.qq.com/sph/AbC123_x。')
        self.assertEqual(urls, ['https://weixin.qq.com/sph/AbC123_x'])

        fake_resolve = {
            'resolved': [{
                'inputUrl': 'https://weixin.qq.com/sph/AbC123_x',
                'id': 'sph_vid_1',
                'title': '手机随手转发的爆款',
                'authorName': '随手作者',
                'url': 'https://finder.video.qq.com/demo.mp4',
                'key': '123456',
                'durationMs': 64000,
            }],
            'failed': [],
        }
        fake_profile = {
            'object': {
                'id': 'sph_vid_1',
                'username': 'v2_sph@finder',
                'nickname': '随手作者',
                'likeCount': 666,
                'favCount': 222,
                'forwardCount': 180,
                'createTime': int(time.time()) - 7200,
                'attachmentList': {'attachments': [{'type': 2, 'wording': '好物推荐图书', 'product': {'productName': '好物推荐图书'}}]},
                'objectDesc': {'description': '手机随手转发的爆款', 'mediaType': 4, 'media': [{'videoPlayLen': 64}]},
            }
        }
        with mock.patch.object(channels_intel, '_wx_post', return_value=fake_resolve), \
             mock.patch.object(accounts, 'wx', return_value=fake_profile):
            res = self.client.post('/api/channels/ingest-sph', json={'text': '好内容 https://weixin.qq.com/sph/AbC123_x'}).get_json()
        self.assertTrue(res['ok'])
        self.assertEqual(res['ingested_count'], 1)
        self.assertTrue(res['ingested'][0]['hard_proof'])

        # Test on-demand enrich-evidence on existing work w1
        with mock.patch.object(accounts, 'wx', return_value=fake_profile):
            enr = self.client.post('/api/library/accounts/acc1/works/w1/enrich-evidence').get_json()
        self.assertTrue(enr['ok'])
        self.assertTrue(enr['evidence']['hard_proof'])
        self.assertEqual(enr['evidence']['source'], 'channels_feed_profile')

        # Regression: WeChat organic videos carry adFlag=4 by default and must NOT be marked as ads
        organic = channels_intel.extract_hard_evidence({
            'id': 'organic_1', 'adFlag': 4, 'attachmentList': {'attachments': []},
            'objectExtend': {'advertisementInfo': {'jumpInfoList': []}},
            'objectDesc': {'description': '普通人物故事', 'extReading': {'link': '', 'title': ''}},
        })
        self.assertFalse(organic['hard_proof'])
        self.assertEqual(organic['labels'], [])

        mounted_ad = channels_intel.extract_hard_evidence({
            'id': 'mounted_1', 'adFlag': 4,
            'objectExtend': {'advertisementInfo': {'jumpInfoList': [{'wording': '同款好书', 'miniAppInfo': {'appId': 'wx123', 'path': 'pages/shop/item'}}]}},
        })
        self.assertTrue(mounted_ad['hard_proof'])
        self.assertIn('实锤挂车', mounted_ad['labels'])

    def test_radar_scheduler_rules_and_sweep(self):
        en = self.client.post('/api/radar/enable-starred', json={'interval_minutes': 30, 'auto_analyze': False}).get_json()
        self.assertTrue(en['ok'])
        self.assertEqual(en['enabled_count'], 1)

        st = self.client.post('/api/radar/settings', json={'enabled': True, 'default_interval': 30, 'webhook_url': 'https://example.invalid/hook'}).get_json()
        self.assertTrue(st['settings']['enabled'])

        with mock.patch.object(accounts, 'refresh', return_value=None), \
             mock.patch.object(radar_scheduler, '_send_webhook', return_value=True) as wh:
            sweep = self.client.post('/api/radar/run-now', json={'sync': True}).get_json()
        self.assertTrue(sweep['ok'])
        self.assertEqual(sweep['checked'], 1)
        self.assertTrue(sweep['webhook_sent'])
        wh.assert_called_once()

        state = self.client.get('/api/radar/state').get_json()
        self.assertEqual(state['active_count'], 1)
        self.assertEqual(len(state['runs']), 1)

    def test_mcp_server_rpc_and_stdio_roundtrip(self):
        # Direct RPC dispatch checks
        init = mcp_server.handle_rpc_request({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
        self.assertEqual(init['result']['serverInfo']['name'], 'video-copy-analyzer')

        tools = mcp_server.handle_rpc_request({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}})
        names = [t['name'] for t in tools['result']['tools']]
        self.assertGreaterEqual(len(names), 9)
        self.assertIn('get_velocity_radar', names)
        self.assertIn('get_account_profile', names)
        self.assertIn('ingest_sph_links', names)

        call_res = mcp_server.handle_rpc_request({
            'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
            'params': {'name': 'get_top_hooks', 'arguments': {'limit': 5}},
        })
        self.assertFalse(call_res['result']['isError'])
        hooks_data = json.loads(call_res['result']['content'][0]['text'])
        self.assertGreaterEqual(hooks_data['count'], 2)

        res_read = mcp_server.handle_rpc_request({
            'jsonrpc': '2.0', 'id': 4, 'method': 'resources/read',
            'params': {'uri': 'vca://summary'},
        })
        summary = json.loads(res_read['result']['contents'][0]['text'])
        self.assertEqual(summary['accounts'], 1)
        self.assertEqual(summary['works'], 4)

        # Resource templates list + dynamic URI reads
        tpl_res = mcp_server.handle_rpc_request({'jsonrpc': '2.0', 'id': 5, 'method': 'resources/templates/list', 'params': {}})
        self.assertNotIn('error', tpl_res)
        tpl_uris = [t['uriTemplate'] for t in tpl_res['result']['resourceTemplates']]
        self.assertIn('vca://accounts/{account_id}/profile', tpl_uris)
        self.assertIn('vca://accounts/{account_id}/works/{work_id}', tpl_uris)

        prof_read = mcp_server.handle_rpc_request({
            'jsonrpc': '2.0', 'id': 6, 'method': 'resources/read',
            'params': {'uri': 'vca://accounts/acc1/profile'},
        })
        self.assertNotIn('error', prof_read)
        prof_data = json.loads(prof_read['result']['contents'][0]['text'])
        self.assertEqual(prof_data['overview']['total_works'], 4)

        work_read = mcp_server.handle_rpc_request({
            'jsonrpc': '2.0', 'id': 7, 'method': 'resources/read',
            'params': {'uri': 'vca://accounts/acc1/works/w4'},
        })
        self.assertNotIn('error', work_read)
        work_data = json.loads(work_read['result']['contents'][0]['text'])
        self.assertEqual(work_data['work']['id'], 'w4')

        # Real subprocess stdio newline-delimited JSON-RPC round-trip
        env = {**os.environ, 'VCA_DB': str(self.db_path)}
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / 'mcp_server.py')],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env,
        )
        req_lines = (
            json.dumps({'jsonrpc': '2.0', 'id': 10, 'method': 'initialize', 'params': {}}) + '\n' +
            json.dumps({'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call', 'params': {'name': 'list_accounts', 'arguments': {}}}) + '\n' +
            json.dumps({'jsonrpc': '2.0', 'id': 12, 'method': 'resources/templates/list', 'params': {}}) + '\n'
        ).encode('utf-8')
        out, err = proc.communicate(req_lines, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=err.decode('utf-8', errors='replace'))
        lines = [json.loads(line) for line in out.decode('utf-8').splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        acc_payload = json.loads(lines[1]['result']['content'][0]['text'])
        self.assertEqual(acc_payload['count'], 1)
        self.assertEqual(acc_payload['accounts'][0]['name'], '测试故事号')
        self.assertEqual(len(lines[2]['result']['resourceTemplates']), 2)

        # /api/mcp/config endpoint (source mode & frozen Windows EXE mode)
        cfg_res = self.client.get('/api/mcp/config').get_json()
        self.assertTrue(cfg_res['ok'])
        self.assertIn('mcpServers', cfg_res['claude_cursor_json'])
        self.assertEqual(len(cfg_res['tools']), 9)
        self.assertFalse(cfg_res['frozen'])
        self.assertTrue(cfg_res['args'][0].endswith('mcp_server.py'))

        with mock.patch.object(accounts.app_paths, 'is_frozen', return_value=True):
            frozen_cfg = self.client.get('/api/mcp/config').get_json()
            self.assertTrue(frozen_cfg['ok'])
            self.assertTrue(frozen_cfg['frozen'])
            self.assertEqual(frozen_cfg['args'], ['--mcp'])
            parsed_cfg = json.loads(frozen_cfg['claude_cursor_json'])
            entry = parsed_cfg['mcpServers']['video-copy-analyzer']
            self.assertEqual(entry['args'], ['--mcp'])
            self.assertIn('VCA_DB', entry['env'])
            self.assertIn('VCA_DATA_DIR', entry['env'])


if __name__ == '__main__':
    unittest.main()
