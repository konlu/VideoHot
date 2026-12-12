import json
import tempfile
import time
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from flask import Flask
import accounts


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old = accounts.DB
        accounts.DB = Path(self.tmp.name).resolve() / 'test.sqlite3'
        accounts.JOBS.clear()
        accounts.SYNCING.clear()
        app = Flask(__name__)
        self.notes = SimpleNamespace(VAULT=(Path(self.tmp.name).resolve()/'vault'),LIBRARY_SUBDIR='视频拆解库')
        self.config = {'api_key': 'test'}
        self.llm = SimpleNamespace(chat=lambda *a,**kw:json.dumps({'status':'no_signal','product':'','reason':'没有推广信息','evidence':[]},ensure_ascii=False))
        accounts.register(app,lambda:self.config,self.notes,self.llm,None)
        self.client = app.test_client()
        self.aid = self.client.post('/api/library/accounts',json={'platform':'channels','remote_id':'test-user','name':'测试账号','category':'知识'}).json['id']
        self.account = self.client.get('/api/library/accounts').json['items'][0]

    def tearDown(self):
        accounts.DB = self.old
        # SQLite connections may remain open until GC on Windows.
        import gc
        gc.collect()
        self.tmp.cleanup()

    def sync(self, ids, mode='incremental'):
        with patch.object(accounts,'wx',return_value={'object':[{'id':i,'likeCount':0,'objectDesc':{'description':'文案'+i,'mediaType':4}} for i in ids]}):
            accounts.refresh(self.account,mode)

    def test_keyword_search_scope_and_pagination(self):
        self.sync([str(i) for i in range(45)])
        other = self.client.post('/api/library/accounts', json={'platform':'channels','remote_id':'other','name':'另一个账号'}).json['id']
        with accounts.connect() as db:
            db.execute("UPDATE works SET data=? WHERE account_id=?", (json.dumps({'title':'关键词 Alpha 100%_','id':'test'}), self.aid))
            db.execute("INSERT INTO works(account_id,id,position,data,first_seen) VALUES(?,?,?,?,?)", (other,'other',0,json.dumps({'title':'关键词 other','id':'other'}),'2026-09-08'))
        global_result = self.client.get('/api/library/works', query_string={'q':'关键词'}).json
        self.assertEqual(global_result['total'], 46)
        grouped = self.client.get('/api/library/works', query_string={'q':'关键词','group':'account'}).json
        self.assertEqual(grouped['total'],46)
        self.assertEqual({g['id']:g['total'] for g in grouped['groups']},{self.aid:45,other:1})
        self.assertEqual(self.client.get('/api/library/works',query_string={'q':'无匹配','group':'account'}).json['groups'],[])

        second = self.client.get('/api/library/works', query_string={'q':'关键词','page':2}).json
        self.assertEqual(len(second['items']), 6)
        self.assertEqual({x['account_id'] for x in global_result['items']+second['items']}, {self.aid,other})
        scoped = self.client.get(f'/api/library/accounts/{other}/works', query_string={'q':'关键词'}).json
        self.assertEqual(scoped['total'],1)
        self.assertEqual(scoped['items'][0]['account_name'],'另一个账号')
        for query, count in [(' alpha ',45), ('100%_',45), ('不存在',0), (' ',46)]:
            result = self.client.get('/api/library/works', query_string={'q':query}).json
            self.assertEqual(result['total'],count)

    def test_global_filters_compose_before_pagination(self):
        self.sync([str(i) for i in range(45)])
        other = self.client.post('/api/library/accounts', json={'platform':'channels','remote_id':'second','name':'另一账号','category':'历史'}).json['id']
        with accounts.connect() as db:
            db.execute("UPDATE accounts SET platform='douyin' WHERE id=?", (other,))
            db.execute("INSERT INTO works(account_id,id,position,data,first_seen,note) VALUES(?,?,?,?,?,?)",
                       (other,'saved',0,json.dumps({'id':'saved','title':'文案历史','likes':99}),'2026-09-09','note.md'))
        for filters, total in [({'platform':'douyin'},1), ({'category':'知识'},45),
                               ({'platform':'douyin','category':'知识'},0),
                               ({'platform':'douyin','category':'历史','q':'文案','sort':'likes','archived':'1'},1)]:
            result = self.client.get('/api/library/works', query_string=filters).json
            self.assertEqual(result['total'],total)
            self.assertEqual(len(result['items']),min(total,40))
        cleared = self.client.get('/api/library/works?q=').json
        self.assertEqual(cleared['total'],46)
        self.assertEqual(len(cleared['items']),40)

    def test_cached_media_migration_runs_once(self):
        self.sync(['1','2'])
        # Simulate a database created before the one-time migration marker.
        with accounts.connect() as db:
            db.execute("DELETE FROM schema_migrations WHERE name='normalize_cached_media_v1'")
        with patch.object(accounts,'normalize',wraps=accounts.normalize) as normalize:
            self.assertEqual(self.client.get('/api/library/works').status_code,200)
            self.assertEqual(normalize.call_count,2)
            self.assertEqual(self.client.get('/api/library/works?q=文案').status_code,200)
            self.assertEqual(self.client.get('/api/library/accounts').status_code,200)
            self.assertEqual(normalize.call_count,2, 'Read requests must not rewrite the entire library')

    def test_archived_filter_and_account_count(self):
        self.sync(['saved', 'plain'])
        with accounts.connect() as db:
            db.execute("UPDATE works SET note=? WHERE account_id=? AND id=?",
                       ('已归档/笔记.md', self.aid, 'saved'))
        listed = self.client.get('/api/library/accounts').json['items'][0]
        self.assertEqual(listed['archive_count'], 1)
        scoped = self.client.get(f'/api/library/accounts/{self.aid}/works?archived=1').json
        self.assertTrue(scoped['archived'])
        self.assertEqual(scoped['total'], 1)
        self.assertEqual(scoped['items'][0]['id'], 'saved')
        archive_option = self.client.get(f'/api/library/accounts/{self.aid}/works?sort=archived').json
        self.assertTrue(archive_option['archived'])
        self.assertEqual(archive_option['total'], 1)
        grouped = self.client.get('/api/library/works?group=account&archived=true').json
        self.assertEqual(grouped['total'], 1)
        self.assertEqual(grouped['groups'][0]['id'], self.aid)

    def test_account_dedup_and_edit(self):
        result=self.client.post('/api/library/accounts',json={'platform':'channels','remote_id':'test-user','name':'新名字','category':'商业'})
        self.assertEqual(result.json['id'],self.aid)
        self.assertEqual(len(self.client.get('/api/library/accounts').json['items']),1)
        self.assertEqual(self.client.patch('/api/library/accounts/'+self.aid,json={'category':'口播'}).status_code,200)

    def test_delete_account_removes_works(self):
        self.sync(['1','2'])
        self.assertEqual(self.client.get(f'/api/library/accounts/{self.aid}/works').json['total'],2)
        result=self.client.delete(f'/api/library/accounts/{self.aid}')
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.client.get('/api/library/accounts').json['items'],[])
        self.assertEqual(self.client.get(f'/api/library/accounts/{self.aid}/works').status_code,400)
        self.assertEqual(self.client.delete('/api/library/accounts/missing').status_code,400)

    def test_homepage_validation(self):
        self.assertEqual(self.client.post('/api/library/accounts',json={'platform':'douyin','source':'https://evil.example/user/MS4test'}).status_code,400)
        self.assertEqual(self.client.post('/api/library/accounts',json={'platform':'douyin','source':'https://www.douyin.com/user/MS4test','name':'抖音'}).status_code,200)

    def test_order_and_cache_preservation(self):
        self.sync(['3','1','2','3'])
        self.sync(['2','3'], mode='full')
        data=self.client.get(f'/api/library/accounts/{self.aid}/works').json
        self.assertEqual([i['id'] for i in data['items']],['2','3','1'])
        self.assertTrue(data['items'][-1]['cached'])
        self.assertEqual(data['items'][0]['likes'],0)
        self.assertIsNone(data['items'][0]['collects'])
        self.assertEqual([i['index'] for i in data['items']],[1,2,3])

    def test_works_sort_by_stats(self):
        objs=[{'id':'a','likeCount':10,'favCount':5,'commentCount':1,'forwardCount':0,'createTime':100,'objectDesc':{'description':'A','mediaType':4}},
              {'id':'b','likeCount':40,'favCount':1,'commentCount':9,'forwardCount':2,'createTime':300,'objectDesc':{'description':'B','mediaType':4}},
              {'id':'c','likeCount':20,'favCount':8,'commentCount':3,'forwardCount':1,'createTime':200,'objectDesc':{'description':'C','mediaType':4}}]
        with patch.object(accounts,'wx',return_value={'object':objs}):
            accounts.refresh(self.account)
        default=self.client.get(f'/api/library/accounts/{self.aid}/works').json['items']
        self.assertEqual([i['id'] for i in default],['a','b','c'])
        liked=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=likes').json['items']
        self.assertEqual([i['id'] for i in liked],['b','c','a'])
        self.assertEqual([i['index'] for i in liked],[1,2,3])
        collected=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=collects').json['items']
        self.assertEqual([i['id'] for i in collected],['c','a','b'])
        commented=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=comments').json['items']
        self.assertEqual([i['id'] for i in commented],['b','c','a'])
        shared=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=shares').json['items']
        self.assertEqual([i['id'] for i in shared],['b','c','a'])
        newest=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=published').json['items']
        self.assertEqual([i['id'] for i in newest],['b','c','a'])
        fallback=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=hack').json['items']
        self.assertEqual([i['id'] for i in fallback],['a','b','c'])

    def test_channels_createtime_sorts_and_shows_index(self):
        objs=[{'id':'old','likeCount':1,'favCount':1,'commentCount':1,'forwardCount':1,'createtime':100,'objectDesc':{'description':'旧','mediaType':4}},
              {'id':'new','likeCount':2,'favCount':2,'commentCount':2,'forwardCount':2,'createtime':300,'objectDesc':{'description':'新','mediaType':4}}]
        with patch.object(accounts,'wx',return_value={'object':objs}):
            accounts.refresh(self.account)
        items=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=published').json['items']
        self.assertEqual([i['id'] for i in items],['new','old'])
        self.assertEqual([i['index'] for i in items],[1,2])
        self.assertEqual(items[0]['published'],300)

    def test_legacy_cache_reads_raw_createtime(self):
        self.sync(['old','new'])
        with accounts.connect() as db:
            for wid, ts in (('old', 100), ('new', 300)):
                row = db.execute('SELECT data FROM works WHERE account_id=? AND id=?', (self.aid, wid)).fetchone()
                data = json.loads(row['data'])
                data['published'] = None
                data['raw'] = {'createtime': ts}
                db.execute('UPDATE works SET data=? WHERE account_id=? AND id=?', (json.dumps(data, ensure_ascii=False), self.aid, wid))
        items=self.client.get(f'/api/library/accounts/{self.aid}/works?sort=published').json['items']
        self.assertEqual([i['id'] for i in items],['new','old'])
        self.assertEqual(items[0]['published'],300)

    def test_failed_sync_keeps_cache(self):
        self.sync(['1'])
        with patch.object(accounts,'wx',side_effect=ValueError('登录失效')):
            accounts.refresh(self.account)
        data=self.client.get(f'/api/library/accounts/{self.aid}/works').json
        self.assertEqual(data['total'],1)
        self.assertEqual(data['account']['error'],'登录失效')

    def test_repeated_refresh_only_marks_actual_new_items(self):
        self.sync(['1'])
        self.client.post(f'/api/library/accounts/{self.aid}/seen')
        self.sync(['2','1'])
        items=self.client.get(f'/api/library/accounts/{self.aid}/works').json['items']
        self.assertTrue(items[0]['new'])
        self.assertFalse(items[1]['new'])

    def test_unseen_count_and_one_time_highlight(self):
        self.sync(['1'])
        listed=self.client.get('/api/library/accounts').json['items'][0]
        self.assertEqual(listed['new_count'],1)
        self.assertTrue(self.client.get(f'/api/library/accounts/{self.aid}/works').json['items'][0]['new'])
        self.sync(['2','1'])
        listed=self.client.get('/api/library/accounts').json['items'][0]
        self.assertEqual(listed['new_count'],2)
        self.assertEqual(self.client.post(f'/api/library/accounts/{self.aid}/seen').status_code,200)
        listed=self.client.get('/api/library/accounts').json['items'][0]
        self.assertEqual(listed['new_count'],0)
        items=self.client.get(f'/api/library/accounts/{self.aid}/works').json['items']
        self.assertFalse(any(i['new'] for i in items))

    def test_refresh_all_starts_sync(self):
        with patch.object(accounts,'refresh_accounts', lambda rows,*opts: accounts.SYNCING.difference_update(a['id'] for a in rows)):
            result=self.client.post('/api/library/refresh-all')
        self.assertEqual(result.status_code,200)
        self.assertGreaterEqual(result.json.get('count',0),1)

    def test_repeated_cursor_preserves_received_page(self):
        with patch.object(accounts,'wx',return_value={'object':[{'id':'1'}],'lastBuffer':'same'}),patch.object(accounts.time,'sleep'):
            accounts.refresh(self.account)
        data=self.client.get(f'/api/library/accounts/{self.aid}/works').json
        self.assertEqual(data['total'],1)
        self.assertIn('重复返回',data['account']['error'])

    def test_empty_page_with_marker_finishes_sync(self):
        pages=[
            {'object':[{'id':'1','objectDesc':{'description':'一','mediaType':4}}],'lastBuffer':'m1'},
            {'object':[{'id':'2','objectDesc':{'description':'二','mediaType':4}}],'lastBuffer':'m2'},
            {'object':[],'lastBuffer':'m3'},
        ]
        with patch.object(accounts,'wx',side_effect=pages),patch.object(accounts.time,'sleep'):
            accounts.refresh(self.account)
        data=self.client.get(f'/api/library/accounts/{self.aid}/works').json
        self.assertEqual([item['id'] for item in data['items']],['1','2'])
        self.assertEqual(data['account']['error'],'')

    def test_settings_mask_and_localhost(self):
        self.client.post('/api/library/settings',json={'douyin_cookie':'private-cookie'})
        result=self.client.get('/api/library/settings')
        self.assertTrue(result.json['has_cookie'])
        self.assertNotIn('private-cookie',result.text)
        self.assertEqual(self.client.post('/api/library/settings',json={'wx_api':'http://evil.example'}).status_code,400)

    def test_wx_new_double_data_wrapper(self):
        response=SimpleNamespace()
        response.status_code=200
        response.raise_for_status=lambda:None
        response.json=lambda:{'code':0,'data':{'data':{'infoList':[{'contact':{'username':'u','nickname':'n'}}]}}}
        with patch.object(accounts.requests,'get',return_value=response):
            self.assertEqual(accounts.wx('/search')['infoList'][0]['contact']['username'],'u')

    def test_ensure_wx_helper_skips_when_ready(self):
        response = SimpleNamespace(json=lambda: {'data': {'runtime': {'injection': {'started': True}}}})
        with patch.object(accounts,'wx_helper_listening',return_value=True), \
                patch.object(accounts.requests,'get',return_value=response), \
                patch.object(accounts.subprocess,'Popen') as popen:
            self.assertTrue(accounts.ensure_wx_helper())
            popen.assert_not_called()

    def test_wx_starts_helper_after_connection_failure(self):
        response=SimpleNamespace()
        response.status_code=200
        response.raise_for_status=lambda:None
        response.json=lambda:{'code':0,'data':{'infoList':[{'contact':{'username':'u','nickname':'n'}}]}}
        with patch.object(accounts,'wx_helper_listening',return_value=False),patch.object(accounts,'ensure_wx_helper',return_value=True) as started,patch.object(accounts.requests,'get',side_effect=[accounts.requests.RequestException('down'),response]):
            self.assertEqual(accounts.wx('/search')['infoList'][0]['contact']['username'],'u')
            started.assert_called()

    def test_wx_503_asks_to_open_channels_page(self):
        import inspect
        self.assertGreaterEqual(inspect.signature(accounts.ensure_wx_helper).parameters['wait'].default, 30)
        response=SimpleNamespace(status_code=503)
        response.json=lambda:{'code':1,'message':'no client'}
        with patch.object(accounts,'ensure_wx_helper') as started,patch.object(accounts.requests,'get',return_value=response):
            with self.assertRaises(ValueError) as err:
                accounts.wx('/api/channels/contact/search')
        self.assertIn('「视频号」',str(err.exception))
        self.assertIn('关闭视频号窗口后重新打开',str(err.exception))
        self.assertNotIn('F5',str(err.exception))
        started.assert_not_called()

    def test_analysis_writes_real_note(self):
        self.sync(['1'])
        result=self.client.post(f'/api/library/accounts/{self.aid}/analyze',json={'ids':['1'],'mode':'text'})
        self.assertEqual(result.status_code,200)
        job=accounts.JOBS[result.json['id']]
        for _ in range(100):
            if job['status'] not in ('queued','running'):break
            time.sleep(.02)
        self.assertEqual(job['status'],'done',job)
        note=Path(job['notes'][0])
        self.assertTrue(note.is_relative_to(self.notes.VAULT))
        self.assertIn('文案1',note.read_text(encoding='utf-8'))
        self.assertNotIn('## 分析',note.read_text(encoding='utf-8'))
        self.assertTrue(self.client.get(f'/api/library/accounts/{self.aid}/works').json['items'][0]['note'])
        archived = self.client.get(f'/api/library/accounts/{self.aid}/works/1/note')
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.json['account'], '测试账号')
        self.assertIn('文案1', archived.json['content'])
        self.assertNotIn('## 分析', archived.json['content'])

    def test_archived_note_reader_rejects_files_outside_vault(self):
        self.sync(['1'])
        outside = Path(self.tmp.name) / 'outside.md'
        outside.write_text('# 不应读取', encoding='utf-8')
        with accounts.connect() as db:
            db.execute('UPDATE works SET note=? WHERE account_id=? AND id=?',
                       (str(outside), self.aid, '1'))
        result = self.client.get(f'/api/library/accounts/{self.aid}/works/1/note')
        self.assertEqual(result.status_code, 400)
        self.assertIn('位置无效', result.json['error'])

    def test_archived_note_reader_explains_missing_archive(self):
        self.sync(['1'])
        result = self.client.get(f'/api/library/accounts/{self.aid}/works/1/note')
        self.assertEqual(result.status_code, 400)
        self.assertIn('还没有归档', result.json['error'])

    def test_missing_work_rejected(self):
        self.assertEqual(self.client.post(f'/api/library/accounts/{self.aid}/analyze',json={'ids':['missing']}).status_code,400)

    def test_capabilities_advertise_transcript_without_caching(self):
        result = self.client.get('/api/library/capabilities')
        self.assertEqual(result.status_code, 200)
        self.assertIn('transcript', result.json['analysis_modes'])
        self.assertTrue(result.json['batch_reviews'])
        self.assertEqual(result.json['max_selection'], 200)
        self.assertEqual(result.headers['Cache-Control'], 'no-store')

    def test_analysis_validation_distinguishes_errors(self):
        cases = [
            ({'ids': []}, '至少 1 条'),
            ({'ids': [str(i) for i in range(201)]}, '最多处理 200 条'),
            ({'ids': ['1'], 'mode': 'unknown'}, '重启控制台'),
            ({'ids': '1'}, '列表格式'),
            ({'ids': [None]}, '列表格式'),
            ({'ids': [True]}, '列表格式'),
            ({'ids': ['']}, '列表格式'),
            ([], '数据格式'),
        ]
        for body, message in cases:
            with self.subTest(body=body):
                result = self.client.post(f'/api/library/accounts/{self.aid}/analyze', json=body)
                self.assertEqual(result.status_code, 400)
                self.assertIn(message, result.json['error'])
        self.assertFalse(accounts.JOBS)

    def test_transcript_without_model_key_writes_note_once(self):
        self.sync(['1'])
        self.config.clear()
        with patch('transcripts.acquire', return_value={'text':'真实口播内容', 'source':'平台字幕'}) as acquire, \
                patch.object(self.llm, 'chat') as chat:
            result = self.client.post(f'/api/library/accounts/{self.aid}/analyze',
                                     json={'ids':['1', '1'], 'mode':'transcript'})
            self.assertEqual(result.status_code, 200, result.json)
            job = accounts.JOBS[result.json['id']]
            for _ in range(100):
                if job['status'] not in ('queued', 'running'): break
                time.sleep(.02)
            self.assertEqual(job['status'], 'done', job)
            self.assertEqual(job['total'], 1)
            acquire.assert_called_once()
            chat.assert_not_called()
        note = Path(job['notes'][0])
        self.assertTrue(note.is_relative_to(self.notes.VAULT))
        self.assertTrue(note.name.endswith('_transcript.md'))
        content = note.read_text(encoding='utf-8')
        self.assertIn('真实口播内容', content)
        self.assertIn('来源：平台字幕', content)
        self.assertNotIn('## 分析', content)

    def test_analysis_modes_still_require_model_key(self):
        self.sync(['1'])
        self.config.clear()
        for mode in ('text', 'video'):
            result = self.client.post(f'/api/library/accounts/{self.aid}/analyze',
                                     json={'ids':['1'], 'mode':mode})
            self.assertEqual(result.status_code, 400)
            self.assertIn('API Key', result.json['error'])
        self.assertFalse(accounts.JOBS)

    def test_queue_accepts_more_work_reports_progress_and_continues_after_failure(self):
        self.sync(['1', '2'])
        entered, release = threading.Event(), threading.Event()
        seen = []
        def acquire(item, a, vca, notes, wx, cfg, progress):
            seen.append(item['id'])
            progress('正在下载视频并解密', 42, '已下载 4.2 / 10 MB')
            if item['id'] == '1':
                entered.set()
                if not release.wait(5): raise RuntimeError('测试未释放')
                raise ValueError('模拟下载失败')
            return {'text':'第二条口播', 'source':'平台字幕'}
        endpoint = f'/api/library/accounts/{self.aid}/analyze'
        jobs = []
        with patch('transcripts.acquire', side_effect=acquire):
            try:
                first = self.client.post(endpoint, json={'ids':['1'], 'mode':'transcript'})
                self.assertEqual(first.status_code, 200)
                jobs.append(accounts.JOBS[first.json['id']])
                self.assertTrue(entered.wait(2))
                second = self.client.post(endpoint, json={'ids':['2'], 'mode':'transcript'})
                self.assertEqual(second.status_code, 200)
                jobs.append(accounts.JOBS[second.json['id']])
                duplicate = self.client.post(endpoint, json={'ids':['2'], 'mode':'transcript'})
                self.assertEqual(duplicate.json['id'], second.json['id'])
                self.assertTrue(duplicate.json['duplicate'])
                listed = {j['id']: j for j in self.client.get('/api/library/jobs').json['items']}
                self.assertEqual(listed[first.json['id']]['stage_percent'], 42)
                self.assertEqual(listed[first.json['id']]['stage_detail'], '已下载 4.2 / 10 MB')
                self.assertEqual(listed[second.json['id']]['status'], 'queued')
                self.assertEqual(listed[second.json['id']]['queue_position'], 1)
                self.assertEqual(seen, ['1'])
            finally:
                release.set()
                for _ in range(150):
                    if all(j.get('finished_at') for j in jobs): break
                    time.sleep(.02)
        self.assertEqual(seen, ['1', '2'])
        self.assertEqual(jobs[0]['status'], 'failed')
        self.assertEqual(jobs[1]['status'], 'done')
        self.assertGreaterEqual(jobs[1]['started_at'], jobs[0]['finished_at'])
        self.assertTrue(Path(jobs[1]['notes'][0]).is_file())

    def test_douyin_profile_resolve_cookie_test_and_auto_name(self):
        # 1. Missing cookie fails cleanly on resolve & test-cookie
        r_no_cookie = self.client.post('/api/library/douyin/resolve', json={'url': 'https://www.douyin.com/user/MS4wLjABAAAA_demo'})
        self.assertEqual(r_no_cookie.status_code, 400)
        self.assertIn('Cookie', r_no_cookie.json['error'])

        r_test_empty = self.client.post('/api/library/douyin/test-cookie', json={})
        self.assertEqual(r_test_empty.status_code, 400)

        # Adding douyin account without name when cookie is missing explains how to proceed
        r_add_no_name = self.client.post('/api/library/accounts', json={
            'platform': 'douyin', 'source': 'https://www.douyin.com/user/MS4wLjABAAAA_demo'
        })
        self.assertEqual(r_add_no_name.status_code, 400)
        self.assertIn('未能自动匹配账号名称', r_add_no_name.json['error'])

        # 2. Save cookie -> resolve and auto-fill name + avatar
        self.client.post('/api/library/settings', json={'douyin_cookie': 'sessionid=demo'})
        fake_profile = {
            'ok': True,
            'remote_id': 'MS4wLjABAAAA_demo',
            'source': 'https://www.douyin.com/user/MS4wLjABAAAA_demo',
            'name': '自动匹配账号名',
            'avatar': 'https://example.com/avatar.jpg',
            'aweme_count': 42,
        }
        with patch.object(accounts, 'douyin_call', return_value=fake_profile) as mocked:
            r_test_ok = self.client.post('/api/library/douyin/test-cookie', json={})
            self.assertEqual(r_test_ok.status_code, 200)
            self.assertTrue(r_test_ok.json['valid'])

            r_res = self.client.post('/api/library/douyin/resolve', json={'url': 'https://v.douyin.com/short123/'})
            self.assertEqual(r_res.status_code, 200)
            self.assertEqual(r_res.json['name'], '自动匹配账号名')

            r_add = self.client.post('/api/library/accounts', json={
                'platform': 'douyin',
                'source': 'https://www.douyin.com/user/MS4wLjABAAAA_demo?from_tab_name=main',
                'category': '历史人文',
            })
            self.assertEqual(r_add.status_code, 200)
            self.assertGreaterEqual(mocked.call_count, 3)

        listed = [x for x in self.client.get('/api/library/accounts').json['items'] if x['platform'] == 'douyin']
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]['name'], '自动匹配账号名')
        self.assertEqual(listed[0]['avatar'], 'https://example.com/avatar.jpg')
        self.assertEqual(listed[0]['category'], '历史人文')


if __name__=='__main__':
    unittest.main()
