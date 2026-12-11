"""Phase 2 tests: smart single-action pipeline, process-pending, and account CRUD/batch APIs."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

import accounts
import transcripts


class PhaseTwoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'library.sqlite3'
        self.enterContext(patch.object(accounts, 'DB', self.path))
        self.enterContext(patch.dict(accounts.JOBS, {}, clear=True))
        self.cfg = {'api_key': 'sk-test', 'model': 'deepseek-v4-flash'}
        self.llm = SimpleNamespace(chat=self._fake_chat)
        app = Flask(__name__)
        accounts.register(app, lambda: dict(self.cfg),
                          SimpleNamespace(VAULT=self.root / 'vault', LIBRARY_SUBDIR='视频拆解库'),
                          self.llm, None)
        self.client = app.test_client()

    def _fake_chat(self, cfg, messages, **kw):
        user = json.loads(messages[1]['content'])
        text = user['text']
        if '小黄车' in text:
            return json.dumps({
                'status': 'suspected', 'product': '小黄车', 'reason': '引导下单',
                'evidence': [{'quote': '小黄车', 'kind': '购买引导', 'reason': '引导点击'}]
            }, ensure_ascii=False)
        return json.dumps({'status': 'no_signal', 'product': '', 'reason': '无推广', 'evidence': []}, ensure_ascii=False)

    def _wait_job(self, jid):
        for _ in range(80):
            if accounts.JOBS[jid]['status'] not in ('queued', 'running'):
                return accounts.JOBS[jid]
            time.sleep(0.05)
        self.fail('job timed out')

    def _seed_account_and_works(self):
        aid = self.client.post('/api/library/accounts', json={
            'platform': 'douyin', 'source': 'https://www.douyin.com/user/MS4wLjABAAAA_test1',
            'name': '原名', 'category': '旧分类'
        }).json['id']
        with accounts.connect() as db:
            db.execute('INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                       (aid, 'v1', 0, json.dumps({'id': 'v1', 'title': '视频一', 'is_video': True})))
            db.execute('INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                       (aid, 'img1', 1, json.dumps({'id': 'img1', 'title': '图文小黄车推荐', 'is_video': False})))
        return aid

    def test_smart_mode_handles_video_reuse_image_and_missing_key(self):
        aid = self._seed_account_and_works()
        acquire_calls = 0

        def fake_acquire(item, account, vca, notes, wx, cfg, progress):
            nonlocal acquire_calls
            acquire_calls += 1
            return {'text': '这里介绍小黄车好物', 'source': '测试转写'}

        with patch.object(transcripts, 'acquire', side_effect=fake_acquire):
            # 1. Video + non-video in one smart batch
            r = self.client.post(f'/api/library/accounts/{aid}/analyze',
                                 json={'ids': ['v1', 'img1'], 'mode': 'smart', 'destination': 'project'})
            self.assertEqual(r.status_code, 200)
            job = self._wait_job(r.json['id'])
            self.assertEqual(job['status'], 'done')
            self.assertEqual(acquire_calls, 1)
            c1 = self.client.get(f'/api/library/accounts/{aid}/works/v1/content').json
            self.assertTrue(c1['commerce']['suspected'])
            c2 = self.client.get(f'/api/library/accounts/{aid}/works/img1/content').json
            self.assertTrue(c2['commerce']['suspected'])

            # 2. Running process-pending skips both already-completed works
            r2 = self.client.post(f'/api/library/accounts/{aid}/process-pending', json={})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json['count'], 0)

            # 3. Video without API key still extracts & saves transcript cleanly
            self.cfg['api_key'] = ''
            with accounts.connect() as db:
                db.execute('INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                           (aid, 'v2', 2, json.dumps({'id': 'v2', 'title': '无Key视频', 'is_video': True})))
            r3 = self.client.post(f'/api/library/accounts/{aid}/analyze',
                                  json={'ids': ['v2'], 'mode': 'smart', 'destination': 'project'})
            self.assertEqual(r3.status_code, 200)
            job3 = self._wait_job(r3.json['id'])
            self.assertEqual(job3['status'], 'done')
            c3 = self.client.get(f'/api/library/accounts/{aid}/works/v2/content').json
            self.assertIn('小黄车', c3['transcript'])
            self.assertIn('配置分析模型', c3['error'])

    def test_account_crud_and_batch_operations(self):
        aid1 = self._seed_account_and_works()
        aid2 = self.client.post('/api/library/accounts', json={
            'platform': 'channels', 'remote_id': 'wx_2', 'name': '二号', 'category': '旧分类'
        }).json['id']
        # Edit name, category, and Douyin source URL
        r = self.client.patch(f'/api/library/accounts/{aid1}', json={
            'name': '新名称', 'category': '新分类',
            'source': 'https://www.douyin.com/user/MS4wLjABAAAA_updated'
        })
        self.assertEqual(r.status_code, 200)
        accs = {a['id']: a for a in self.client.get('/api/library/accounts').json['items']}
        self.assertEqual(accs[aid1]['name'], '新名称')
        self.assertEqual(accs[aid1]['category'], '新分类')
        self.assertEqual(accs[aid1]['remote_id'], 'MS4wLjABAAAA_updated')

        # Batch categorize
        rc = self.client.post('/api/library/accounts/batch',
                              json={'action': 'categorize', 'ids': [aid1, aid2], 'category': '统一分类'})
        self.assertEqual(rc.status_code, 200)
        accs = {a['id']: a for a in self.client.get('/api/library/accounts').json['items']}
        self.assertEqual(accs[aid1]['category'], '统一分类')
        self.assertEqual(accs[aid2]['category'], '统一分类')

        # Batch delete
        rd = self.client.post('/api/library/accounts/batch', json={'action': 'delete', 'ids': [aid1, aid2]})
        self.assertEqual(rd.status_code, 200)
        self.assertEqual(self.client.get('/api/library/accounts').json['items'], [])

    def test_category_crud_create_rename_merge_delete(self):
        aid = self.client.post('/api/library/accounts', json={
            'platform': 'channels', 'remote_id': 'wx_cat_1', 'name': '故事号', 'category': '历史人文'
        }).json['id']

        # Create empty custom category
        c_res = self.client.post('/api/library/categories', json={'name': '心理成长'})
        self.assertEqual(c_res.status_code, 200)
        cats = {c['name']: c['count'] for c in self.client.get('/api/library/accounts').json['categories']}
        self.assertEqual(cats['心理成长'], 0)
        self.assertEqual(cats['历史人文'], 1)

        # Duplicate rejected
        dup = self.client.post('/api/library/categories', json={'name': '心理成长'})
        self.assertEqual(dup.status_code, 400)

        # Rename & merge into existing category
        r_res = self.client.patch('/api/library/categories', json={'old_name': '历史人文', 'new_name': '历史人物'})
        self.assertEqual(r_res.status_code, 200)
        self.assertEqual(r_res.json['updated_accounts'], 1)
        self.assertFalse(r_res.json['merged'])
        acc = self.client.get('/api/library/accounts').json['items'][0]
        self.assertEqual(acc['category'], '历史人物')

        # Delete category -> accounts safely moved to 未分类
        d_res = self.client.delete('/api/library/categories', json={'name': '历史人物'})
        self.assertEqual(d_res.status_code, 200)
        self.assertEqual(d_res.json['moved_accounts'], 1)
        acc = self.client.get('/api/library/accounts').json['items'][0]
        self.assertEqual(acc['id'], aid)
        self.assertEqual(acc['category'], '未分类')

        # Builtin 未分类 cannot be deleted
        bad_del = self.client.delete('/api/library/categories', json={'name': '未分类'})
        self.assertEqual(bad_del.status_code, 400)


if __name__ == '__main__':
    unittest.main()
