"""Tests for downloaded media retention, Explorer reveal, single/batch delete, and cleanup."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accounts
import media_store
import transcripts


class _FakeNotes:
    LIBRARY_SUBDIR = '视频拆解库'

    def __init__(self, vault):
        self.VAULT = Path(vault)


class MediaStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work_media = self.root / 'downloaded-media'
        self.media_temp = self.root / 'media-temp'
        self.video_lib = self.root / 'video-library'
        self.wx_downloads = self.root / 'wx_downloads'
        self.db_path = self.root / 'library.sqlite3'

        self.enterContext(mock.patch.object(accounts, 'DB', self.db_path))
        self.enterContext(mock.patch.dict(accounts.JOBS, {}, clear=True))
        self.enterContext(mock.patch.object(media_store, 'WORK_MEDIA_ROOT', self.work_media))
        self.enterContext(mock.patch.object(media_store, 'MEDIA_TEMP_ROOT', self.media_temp))
        self.enterContext(mock.patch.object(media_store, 'VIDEO_LIBRARY_ROOT', self.video_lib))
        self.enterContext(mock.patch.object(media_store, '_wx_download_roots', lambda: [self.wx_downloads]))
        media_store.invalidate_wx_cache()

        app = Flask(__name__)
        cfg = {'api_key': 'sk-test', 'model': 'deepseek-v4-flash'}
        llm = SimpleNamespace(chat=lambda *a, **k: json.dumps(
            {'status': 'no_signal', 'product': '', 'reason': '无推广', 'evidence': []}, ensure_ascii=False))
        accounts.register(app, lambda: dict(cfg), _FakeNotes(self.root / 'vault'), llm, None)
        self.client = app.test_client()

        with accounts.connect() as db:
            db.execute(
                'INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar) VALUES(?,?,?,?,?,?,?)',
                ('acc1', 'douyin', 'MS4_m1', '媒体测试', '测试', 'https://www.douyin.com/user/MS4_m1', ''),
            )
            for wid in ('w1', 'w2', 'w3'):
                item = {'id': wid, 'title': f'作品 {wid}', 'url': f'https://www.douyin.com/video/{wid}', 'is_video': True}
                db.execute(
                    'INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                    ('acc1', wid, int(wid[1:]), json.dumps(item, ensure_ascii=False)),
                )

    def test_acquire_retains_douyin_media_and_single_batch_delete_preserves_transcript(self):
        with mock.patch.object(transcripts, 'CACHE_ROOT', self.root / 'cache'), \
             mock.patch.object(transcripts, 'MEDIA_ROOT', self.media_temp), \
             mock.patch.object(transcripts, 'remote_bytes', return_value=b'fake-mp4-bytes'), \
             mock.patch('local_asr.transcribe', return_value=('保留的逐字稿正文', '本地常驻 SenseVoice（VAD）')):
            for wid in ('w1', 'w2'):
                item = {
                    'id': wid, 'url': f'https://www.douyin.com/video/{wid}',
                    'raw': {'video': {'bit_rate': [{'bit_rate': 500000, 'data_size': 1000,
                                                    'play_addr': {'url_list': [f'https://v1.douyinvod.com/{wid}.mp4']}}]}},
                }
                res = transcripts.acquire(
                    item, {'platform': 'douyin'}, None, SimpleNamespace(), lambda *a: {}, {},
                    lambda *a, **k: None, retain_dir=media_store.work_dir('acc1', wid),
                )
                mp = Path(res['media_path'])
                self.assertTrue(mp.is_file())
                accounts.save_content('acc1', wid, transcript=res['text'], transcript_source=res['source'], media_path=str(mp))

        # Both works expose has_media in list and content reader
        works_res = self.client.get('/api/library/accounts/acc1/works').get_json()
        self.assertTrue(all(w['has_media'] for w in works_res['items'] if w['id'] in ('w1', 'w2')))

        # Reveal media invokes Explorer helper with exact path and returns folder metadata
        with mock.patch.object(media_store, 'reveal_in_explorer') as rev, \
             mock.patch.object(media_store, 'current_desktop_isolated', return_value=False):
            r = self.client.post('/api/library/accounts/acc1/works/w1/reveal-media')
            self.assertEqual(r.status_code, 200)
            payload = r.get_json()
            self.assertEqual(payload['folder'], str(Path(payload['path']).parent))
            self.assertFalse(payload['desktop_isolated'])
            rev.assert_called_once()
            self.assertEqual(rev.call_args.args[0].name, 'video.mp4')

        # Single delete removes w1 video while preserving transcript
        del1 = self.client.post('/api/library/accounts/acc1/works/w1/delete-media').get_json()
        self.assertEqual(del1['deleted_files'], 1)
        self.assertGreater(del1['freed_bytes'], 0)
        c1 = self.client.get('/api/library/accounts/acc1/works/w1/content').get_json()
        self.assertFalse(c1['has_media'])
        self.assertEqual(c1['transcript'], '保留的逐字稿正文')

        # w2 is still untouched, batch delete cleans w2
        c2_before = self.client.get('/api/library/accounts/acc1/works/w2/content').get_json()
        self.assertTrue(c2_before['has_media'])
        del_batch = self.client.post('/api/library/accounts/acc1/delete-media', json={'ids': ['w2', 'w3']}).get_json()
        self.assertEqual(del_batch['deleted_files'], 1)
        c2_after = self.client.get('/api/library/accounts/acc1/works/w2/content').get_json()
        self.assertFalse(c2_after['has_media'])
        self.assertEqual(c2_after['transcript'], '保留的逐字稿正文')

    def test_global_media_stats_and_cleanup_keeps_metadata_and_srt(self):
        # Seed workspace media + temp leftover + wx_channel video + records.json + video-library mp4 + srt
        ws_f = self.work_media / 'acc1' / 'h1' / 'video.mp4'
        ws_f.parent.mkdir(parents=True, exist_ok=True)
        ws_f.write_bytes(b'a' * 100)

        tmp_f = self.media_temp / 'leftover' / 'speech.wav'
        tmp_f.parent.mkdir(parents=True, exist_ok=True)
        tmp_f.write_bytes(b'b' * 200)

        self.wx_downloads.mkdir(parents=True, exist_ok=True)
        wx_vid = self.wx_downloads / 'author' / 'clip.mp4'
        wx_vid.parent.mkdir(parents=True, exist_ok=True)
        wx_vid.write_bytes(b'c' * 300)
        wx_rec = self.wx_downloads / 'records.json'
        wx_rec.write_text('[]', encoding='utf-8')

        vlib_dir = self.video_lib / '2026_douyin_999'
        vlib_dir.mkdir(parents=True, exist_ok=True)
        vlib_vid = vlib_dir / 'video.mp4'
        vlib_vid.write_bytes(b'd' * 400)
        vlib_srt = vlib_dir / 'subtitle.srt'
        vlib_srt.write_text('1\n00:00:00,000 --> 00:00:01,000\n你好\n', encoding='utf-8')

        stats = self.client.get('/api/library/media-stats').get_json()
        by_key = {s['key']: s for s in stats['scopes']}
        self.assertEqual(by_key['workspace']['bytes'], 300)
        self.assertEqual(by_key['wx_channels']['bytes'], 300)
        self.assertEqual(by_key['video_library']['bytes'], 400)

        # Clean workspace + wx_channels (video_library untouched)
        res = self.client.post('/api/library/media-cleanup', json={'scopes': ['workspace', 'wx_channels']}).get_json()
        self.assertEqual(res['deleted_files'], 3)
        self.assertEqual(res['freed_bytes'], 600)
        self.assertFalse(ws_f.exists())
        self.assertFalse(tmp_f.exists())
        self.assertFalse(wx_vid.exists())
        self.assertTrue(wx_rec.exists(), 'wx_channel records.json metadata must be preserved')
        self.assertTrue(vlib_vid.exists(), 'video_library must stay intact when not selected')

        # Clean video_library keeps subtitle.srt
        res2 = self.client.post('/api/library/media-cleanup', json={'scopes': ['video_library']}).get_json()
        self.assertEqual(res2['deleted_files'], 1)
        self.assertFalse(vlib_vid.exists())
        self.assertTrue(vlib_srt.exists(), 'subtitle.srt must be preserved')

    def test_external_db_tracked_wx_media_counted_and_cleaned(self):
        ext_dir = self.root / 'external_wx_app' / 'downloads' / '故事号'
        ext_dir.mkdir(parents=True, exist_ok=True)
        ext_vid = ext_dir / 'external_clip.mp4'
        ext_vid.write_bytes(b'x' * 512)
        with accounts.connect() as db:
            db.execute(
                'INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar) VALUES(?,?,?,?,?,?,?)',
                ('wx_acc', 'channels', 'v2_ext', '外部视频号', '故事', 'v2_ext', ''),
            )
            db.execute(
                'INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                ('wx_acc', 'wx1', 1, json.dumps({'id': 'wx1', 'title': '外部下载', 'is_video': True})),
            )
        accounts.save_content('wx_acc', 'wx1', transcript='正文保留', media_path=str(ext_vid))

        stats = self.client.get('/api/library/media-stats').get_json()
        wx_scope = next(s for s in stats['scopes'] if s['key'] == 'wx_channels')
        self.assertEqual(wx_scope['count'], 1)
        self.assertEqual(wx_scope['bytes'], 512)
        self.assertIn('external_wx_app', wx_scope['path'])
        self.assertNotIn('_internal', wx_scope['path'])

        res = self.client.post('/api/library/media-cleanup', json={'scopes': ['wx_channels']}).get_json()
        self.assertEqual(res['deleted_files'], 1)
        self.assertEqual(res['freed_bytes'], 512)
        self.assertFalse(ext_vid.exists())
        c = self.client.get('/api/library/accounts/wx_acc/works/wx1/content').get_json()
        self.assertEqual(c['transcript'], '正文保留')
        self.assertFalse(c['has_media'])

    def test_windows_reveal_command_preserves_unquoted_select_and_falls_back(self):
        spaced = self.root / 'folder with space' / 'clip #tag1 #tag2.mp4'
        spaced.parent.mkdir(parents=True, exist_ok=True)
        spaced.write_bytes(b'x')

        cmd = media_store._win_explorer_cmd(spaced.resolve())
        self.assertTrue(cmd.startswith('explorer.exe /select,"'))
        self.assertNotIn('"/select,', cmd)

        with mock.patch.object(media_store.sys, 'platform', 'win32'), \
             mock.patch.object(media_store, '_win_shell_reveal', return_value=False) as sh, \
             mock.patch.object(media_store.subprocess, 'Popen') as popen:
            media_store.reveal_in_explorer(spaced)
            sh.assert_called_once()
            popen.assert_called_once_with(cmd)

        with mock.patch.object(media_store.sys, 'platform', 'win32'), \
             mock.patch.object(media_store, '_win_shell_reveal', return_value=False), \
             mock.patch.object(media_store.subprocess, 'Popen', side_effect=OSError('blocked')), \
             mock.patch.object(media_store.os, 'startfile', create=True) as sf:
            media_store.reveal_in_explorer(spaced)
            sf.assert_called_once_with(str(spaced.resolve().parent))


if __name__ == '__main__':
    unittest.main()
