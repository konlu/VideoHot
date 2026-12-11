import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accounts
import job_runner
import local_asr
import transcripts


class _FakeNotes:
    LIBRARY_SUBDIR = '对标素材'

    def __init__(self, vault):
        self.VAULT = Path(vault)


class _FakeVca:
    def download(self, url, platform, folder):
        raise RuntimeError('should not be called')


class JobRunnerAndMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_db = accounts.DB
        self.orig_jobs = dict(accounts.JOBS)
        self.orig_syncing = set(accounts.SYNCING)
        accounts.DB = self.root / 'test.sqlite3'
        accounts.JOBS.clear()
        accounts.SYNCING.clear()
        with accounts.connect():
            pass

    def tearDown(self):
        accounts.DB = self.orig_db
        accounts.JOBS.clear()
        accounts.JOBS.update(self.orig_jobs)
        accounts.SYNCING.clear()
        accounts.SYNCING.update(self.orig_syncing)
        self.tmp.cleanup()

    def _seed_account_and_works(self, n=3):
        aid = 'acc_phase3'
        with accounts.connect() as db:
            db.execute(
                'INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar) VALUES(?,?,?,?,?,?,?)',
                (aid, 'douyin', 'MS4_p3', 'Phase3账号', '测试分类', 'https://www.douyin.com/user/MS4_p3', ''),
            )
            for idx in range(1, n + 1):
                wid = f'w{idx}'
                item = {
                    'id': wid,
                    'title': f'测试视频 {idx}',
                    'url': f'https://www.douyin.com/video/{wid}',
                    'is_video': True,
                    'likes': 100 * idx,
                    'position': idx - 1,
                }
                db.execute(
                    'INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                    (aid, wid, idx - 1, json.dumps(item, ensure_ascii=False)),
                )
        return aid

    def _make_app(self, llm_chat):
        app = Flask(__name__)

        class _Llm:
            chat = staticmethod(llm_chat)

        notes = _FakeNotes(self.root / 'vault')
        cfg = {'api_key': 'sk-test', 'model': 'test-model', 'base_url': 'https://example.com'}
        accounts.register(app, lambda: cfg, notes, _Llm(), _FakeVca())
        return app.test_client()

    def _wait_job(self, client, jid, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            res = client.get('/api/library/jobs').get_json()
            found = next((j for j in res['items'] if j['id'] == jid), None)
            if found and found['status'] not in ('queued', 'running') and found.get('finished_at'):
                return found
            time.sleep(0.03)
        self.fail(f'Job {jid} did not finish within {timeout}s')

    def test_pipeline_overlaps_stages_and_preserves_order(self):
        items = [{'id': f'item_{i}'} for i in range(6)]
        cancel = threading.Event()
        asr_active = 0
        max_asr = 0
        llm_active = 0
        max_llm = 0
        lock = threading.Lock()
        done_ids = []
        errors = []

        def stage1(ctx):
            time.sleep(0.04)
            return {'needs_asr': True, 'transcript_ready': False}

        def stage2(ctx, res):
            nonlocal asr_active, max_asr
            with lock:
                asr_active += 1
                max_asr = max(max_asr, asr_active)
            time.sleep(0.025)
            with lock:
                asr_active -= 1
            res['transcript'] = 'ok-' + ctx['id']
            res['transcript_ready'] = True
            return res

        def stage3(ctx, res):
            nonlocal llm_active, max_llm
            self.assertTrue(res.get('transcript_ready'))
            with lock:
                llm_active += 1
                max_llm = max(max_llm, llm_active)
            time.sleep(0.06)
            with lock:
                llm_active -= 1
                done_ids.append(ctx['id'])

        t0 = time.monotonic()
        job_runner.run_pipeline(
            items, cancel, stage1, stage2, stage3,
            on_error=lambda c, e: errors.append((c, e)),
            on_cancelled=lambda c: None,
            download_workers=2, llm_workers=3,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(errors, [])
        self.assertEqual(len(done_ids), 6)
        self.assertEqual(max_asr, 1, 'ASR stage must remain serialized')
        self.assertGreaterEqual(max_llm, 2, 'LLM stage should execute concurrently')
        # Serial time would be 6 * (0.04 + 0.025 + 0.06) = 0.75s
        self.assertLess(elapsed, 0.55, f'Pipeline did not overlap stages (elapsed={elapsed:.3f}s)')

    def test_restart_marks_interrupted_and_resume_skips_done(self):
        aid = self._seed_account_and_works(3)
        old_job = {
            'id': 'job_interrupted_1',
            'account_id': aid,
            'account': 'Phase3账号',
            'mode': 'smart',
            'destination': 'project',
            'kind': '',
            'status': 'running',
            'total': 3,
            'done': 1,
            'created_at': time.time() - 30,
            'started_at': time.time() - 25,
            'finished_at': None,
            'stage': '正在本地转写口播',
            'stage_percent': 40,
            'stage_detail': '',
            'current': '测试视频 2',
            'ids': ['w1', 'w2', 'w3'],
            'saved': ['w1'],
            'notes': [],
            'errors': [],
        }
        job_runner.save_job(accounts.connect, old_job)
        job_runner.save_job_item(accounts.connect, old_job['id'], 'w1', '测试视频 1', 'done', '已完成')
        job_runner.save_job_item(accounts.connect, old_job['id'], 'w2', '测试视频 2', 'running', '转写中')
        job_runner.save_job_item(accounts.connect, old_job['id'], 'w3', '测试视频 3', 'queued', '排队中')

        acquired_ids = []

        def fake_acquire(item, account, vca, notes, wx, cfg, progress):
            acquired_ids.append(item['id'])
            return {'text': f'口播内容 {item["id"]}', 'source': '本地测试'}

        def fake_chat(cfg, messages, **kwargs):
            return json.dumps({'status': 'no_signal', 'product': '', 'reason': '无推广', 'evidence': []}, ensure_ascii=False)

        client = self._make_app(fake_chat)
        jobs_list = client.get('/api/library/jobs').get_json()['items']
        loaded = next(j for j in jobs_list if j['id'] == 'job_interrupted_1')
        self.assertEqual(loaded['status'], 'interrupted')

        with mock.patch.object(transcripts, 'acquire', side_effect=fake_acquire):
            res = client.post('/api/library/jobs/job_interrupted_1/resume')
            self.assertEqual(res.status_code, 200)
            new_jid = res.get_json()['id']
            done_job = self._wait_job(client, new_jid)

        self.assertEqual(done_job['status'], 'done')
        self.assertEqual(set(done_job['ids']), {'w2', 'w3'})
        self.assertEqual(set(acquired_ids), {'w2', 'w3'})

    def test_cancel_mid_batch_stops_remaining_and_keeps_saved(self):
        aid = self._seed_account_and_works(4)
        first_done = threading.Event()
        release_second = threading.Event()
        calls = []
        lock = threading.Lock()

        def fake_acquire(item, account, vca, notes, wx, cfg, progress):
            with lock:
                calls.append(item['id'])
            if item['id'] == 'w1':
                return {'text': '第一条已保存的逐字稿内容', 'source': '本地测试'}
            first_done.wait(timeout=3)
            release_second.wait(timeout=3)
            return {'text': f'逐字稿 {item["id"]}', 'source': '本地测试'}

        def fake_chat(cfg, messages, **kwargs):
            user = messages[1]['content']
            if '第一条已保存' in user:
                first_done.set()
            return json.dumps({'status': 'no_signal', 'product': '', 'reason': '无推广', 'evidence': []}, ensure_ascii=False)

        client = self._make_app(fake_chat)
        with mock.patch.object(transcripts, 'acquire', side_effect=fake_acquire):
            res = client.post(
                f'/api/library/accounts/{aid}/analyze',
                json={'ids': ['w1', 'w2', 'w3', 'w4'], 'mode': 'smart', 'destination': 'project'},
            )
            self.assertEqual(res.status_code, 200)
            jid = res.get_json()['id']
            self.assertTrue(first_done.wait(timeout=5), 'First item did not finish')
            time.sleep(0.05)
            cancel_res = client.post(f'/api/library/jobs/{jid}/cancel')
            self.assertEqual(cancel_res.status_code, 200)
            release_second.set()
            final_job = self._wait_job(client, jid)

        self.assertEqual(final_job['status'], 'cancelled')
        w1_content = accounts.read_content(aid, 'w1')
        self.assertIn('第一条已保存的逐字稿内容', w1_content.get('transcript', ''))
        self.assertLess(len(final_job['saved']), 4)

    def test_llm_failure_keeps_transcript_and_retry_skips_retranscribe(self):
        aid = self._seed_account_and_works(2)
        acquire_calls = []
        fail_once = {'w2': True}

        def fake_acquire(item, account, vca, notes, wx, cfg, progress):
            acquire_calls.append(item['id'])
            return {'text': f'稳定逐字稿-{item["id"]}', 'source': '本地测试'}

        def fake_chat(cfg, messages, **kwargs):
            user = messages[1]['content']
            if '稳定逐字稿-w2' in user and fail_once['w2']:
                fail_once['w2'] = False
                raise RuntimeError('模拟 LLM 网络超时')
            return json.dumps({'status': 'no_signal', 'product': '', 'reason': '无推广', 'evidence': []}, ensure_ascii=False)

        client = self._make_app(fake_chat)
        with mock.patch.object(transcripts, 'acquire', side_effect=fake_acquire):
            res = client.post(
                f'/api/library/accounts/{aid}/analyze',
                json={'ids': ['w1', 'w2'], 'mode': 'smart', 'destination': 'project'},
            )
            jid = res.get_json()['id']
            first_job = self._wait_job(client, jid)

            self.assertEqual(first_job['status'], 'partial')
            # Transcript for w2 must ALREADY be committed even though LLM failed
            w2_content = accounts.read_content(aid, 'w2')
            self.assertEqual(w2_content.get('transcript'), '稳定逐字稿-w2')

            acquire_calls.clear()
            retry_res = client.post(f'/api/library/jobs/{jid}/retry-failed')
            self.assertEqual(retry_res.status_code, 200)
            retry_jid = retry_res.get_json()['id']
            second_job = self._wait_job(client, retry_jid)

        self.assertEqual(second_job['status'], 'done')
        self.assertEqual(second_job['ids'], ['w2'])
        self.assertEqual(acquire_calls, [], 'Retry should reuse saved transcript without downloading/ASR again')

    def test_lowest_channels_spec_and_fallback(self):
        raw = {
            'objectDesc': {
                'media': [{
                    'url': 'https://finder.video.qq.com/251/20302/stodownload?encfilekey=abc',
                    'urlToken': '&token=xyz',
                    'decodeKey': '12345',
                    'spec': [
                        {'fileFormat': 'xWT111', 'bitRate': 1850000, 'fileSize': 12000000},
                        {'fileFormat': 'xWT158', 'bitRate': 420000, 'fileSize': 3200000},
                        {'fileFormat': 'xWT000', 'bitRate': 0, 'fileSize': 0},
                    ],
                }]
            }
        }
        chosen = transcripts.lowest_channels_spec(raw)
        self.assertEqual(chosen['fileFormat'], 'xWT158')

        fake_video = self.root / 'downloaded.mp4'
        fake_video.write_bytes(b'mp4')
        post_bodies = []
        get_count = {'n': 0}

        class _Resp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError('http error')

            def json(self):
                return self._payload

        def fake_get(url, headers=None, timeout=None):
            get_count['n'] += 1
            if '/api/downloads/' in url:
                # 1st check: no cache; 2nd check (after xWT158 post): failed -> triggers fallback; 3rd check (after default post): completed
                if len(post_bodies) == 0:
                    return _Resp(404, {})
                if len(post_bodies) == 1:
                    return _Resp(200, {'data': {'videoId': 'v1', 'status': 'failed', 'errorMessage': 'spec rejected'}})
                return _Resp(200, {'data': {'videoId': 'v1', 'status': 'completed', 'filePath': str(fake_video)}})
            return _Resp(200, {'data': {}})

        def fake_post(url, json=None, headers=None, timeout=None):
            post_bodies.append(json)
            return _Resp(200, {'code': 0, 'success': True})

        with mock.patch.object(transcripts.requests, 'get', side_effect=fake_get), \
             mock.patch.object(transcripts.requests, 'post', side_effect=fake_post), \
             mock.patch.object(transcripts.time, 'sleep', return_value=None):
            out = transcripts.download_channels(
                {'id': 'v1', 'title': 't1'},
                {'name': 'acct'},
                raw,
                {'wx_download': 'http://127.0.0.1:2025', 'wx_token': 'tok'},
                lambda *a, **k: None,
            )
        self.assertEqual(out, fake_video)
        self.assertEqual(len(post_bodies), 2)
        self.assertEqual(post_bodies[0].get('fileFormat'), 'xWT158')
        self.assertIn('X-snsvideoflag=xWT158', post_bodies[0]['videoUrl'])
        self.assertNotIn('fileFormat', post_bodies[1])
        self.assertNotIn('X-snsvideoflag=', post_bodies[1]['videoUrl'])

    def test_lowest_douyin_videos_ordering(self):
        raw = {
            'video': {
                'bit_rate': [
                    {'bit_rate': 2500000, 'data_size': 15000000, 'play_addr': {'url_list': ['https://v1.douyinvod.com/hd.mp4']}},
                    {'bit_rate': 500000, 'data_size': 2800000, 'play_addr': {'url_list': ['http://insecure.douyinvod.com/bad.mp4', 'https://v1.douyinvod.com/sd.mp4']}},
                    {'bit_rate': 1200000, 'data_size': 7000000, 'play_addr': {'url_list': ['https://v1.douyinvod.com/md.mp4']}},
                ]
            }
        }
        urls = transcripts.lowest_douyin_videos(raw)
        self.assertEqual(urls, [
            'https://v1.douyinvod.com/sd.mp4',
            'https://v1.douyinvod.com/md.mp4',
            'https://v1.douyinvod.com/hd.mp4',
        ])

    def test_local_asr_labels_include_persistent_sherpa(self):
        self.assertIn('sherpa', local_asr.LABELS)
        self.assertIn('coli', local_asr.LABELS)
        self.assertIn('funasr', local_asr.LABELS)

    def test_clear_completed_and_delete_job_keep_unfinished_and_content(self):
        aid = self._seed_account_and_works(2)
        with accounts.connect() as db:
            db.execute(
                'INSERT INTO work_content(account_id,work_id,transcript,updated) VALUES(?,?,?,?)',
                (aid, 'w1', '保留的逐字稿内容', '2026-12-09'),
            )
        seed_jobs = [
            {'id': 'j_done', 'account_id': aid, 'account': 'Phase3账号', 'mode': 'smart',
             'destination': 'project', 'status': 'done', 'total': 1, 'done': 1,
             'created_at': time.time() - 50, 'ids': ['w1'], 'saved': ['w1'], 'notes': [], 'errors': []},
            {'id': 'j_failed', 'account_id': aid, 'account': 'Phase3账号', 'mode': 'smart',
             'destination': 'project', 'status': 'failed', 'total': 1, 'done': 1,
             'created_at': time.time() - 40, 'ids': ['w2'], 'saved': [], 'notes': [],
             'errors': [{'id': 'w2', 'title': '测试视频 2', 'error': 'boom'}]},
            {'id': 'j_interrupted', 'account_id': aid, 'account': 'Phase3账号', 'mode': 'smart',
             'destination': 'project', 'status': 'interrupted', 'total': 1, 'done': 0,
             'created_at': time.time() - 30, 'ids': ['w2'], 'saved': [], 'notes': [], 'errors': []},
            {'id': 'j_running', 'account_id': aid, 'account': 'Phase3账号', 'mode': 'smart',
             'destination': 'project', 'status': 'running', 'total': 1, 'done': 0,
             'created_at': time.time() - 20, 'ids': ['w2'], 'saved': [], 'notes': [], 'errors': []},
        ]
        for job in seed_jobs:
            job_runner.save_job(accounts.connect, job)
            job_runner.save_job_item(accounts.connect, job['id'], job['ids'][0], '测试', job['status'])
            accounts.JOBS[job['id']] = job

        client = self._make_app(lambda *a, **k: '{}')
        res = client.post('/api/library/jobs/clear-completed').get_json()
        self.assertTrue(res['ok'])
        self.assertEqual(res['count'], 1)
        remaining_ids = {j['id'] for j in client.get('/api/library/jobs').get_json()['items']}
        self.assertEqual(remaining_ids, {'j_failed', 'j_interrupted', 'j_running'})

        # Running job cannot be deleted directly
        bad_del = client.delete('/api/library/jobs/j_running')
        self.assertEqual(bad_del.status_code, 400)
        self.assertFalse(bad_del.get_json()['ok'])

        # Failed job can be removed individually, while work_content stays intact
        ok_del = client.delete('/api/library/jobs/j_failed')
        self.assertEqual(ok_del.status_code, 200)
        self.assertTrue(ok_del.get_json()['ok'])
        with accounts.connect() as db:
            db_job_ids = {r['id'] for r in db.execute('SELECT id FROM jobs').fetchall()}
            db_item_ids = {r['job_id'] for r in db.execute('SELECT job_id FROM job_items').fetchall()}
            content_row = db.execute(
                'SELECT transcript FROM work_content WHERE account_id=? AND work_id=?', (aid, 'w1')
            ).fetchone()
        self.assertEqual(db_job_ids, {'j_interrupted', 'j_running'})
        self.assertEqual(db_item_ids, {'j_interrupted', 'j_running'})
        self.assertEqual(content_row['transcript'], '保留的逐字稿内容')


if __name__ == '__main__':
    unittest.main()
