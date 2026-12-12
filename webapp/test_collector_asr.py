import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
import vca_batch
import notes


class CollectorASRTests(unittest.TestCase):
    def setUp(self):
        self.old_env = os.environ.get('VCA_ASR_ENGINE')
        os.environ.pop('VCA_ASR_ENGINE', None)
        self.prev_engine = vca_batch.get_asr_engine()

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop('VCA_ASR_ENGINE', None)
        else:
            os.environ['VCA_ASR_ENGINE'] = self.old_env
        vca_batch.set_asr_engine(self.prev_engine)

    def test_web_console_defaults_to_coli_and_skips_volcengine_check(self):
        self.assertEqual(server.resolve_collector_asr(), 'coli')
        self.assertEqual(vca_batch.get_asr_engine(), 'coli')
        with tempfile.TemporaryDirectory() as temp:
            fake_coli = Path(temp) / 'cli.js'
            fake_coli.write_text('// stub', encoding='utf-8')
            with patch('local_asr.COLI', fake_coli):
                self.assertIsNone(server.collector_asr_blocker('coli'))
        os.environ['VCA_ASR_ENGINE'] = 'volcengine'
        self.assertEqual(server.resolve_collector_asr(), 'volcengine')

    def test_coli_transcribe_writes_srt_without_calling_volcengine(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            video = folder / 'video.mp4'
            srt = folder / 'subtitle.srt'
            video.write_bytes(b'x')
            with patch('transcribe_volcengine.transcribe_to_srt') as volc, \
                    patch('local_asr.transcribe', return_value=('第一段\n第二段', '本地 SenseVoice（coli）')) as local:
                lines, label = vca_batch.transcribe(video, srt, folder=folder, engine='coli')
            volc.assert_not_called()
            local.assert_called_once()
            self.assertEqual(label, '本地 SenseVoice（coli）')
            self.assertEqual(lines, 2)
            self.assertEqual(notes.read_srt_text(srt), '第一段第二段')

    def _download_with_fake_ytdlp(self, frozen, platform='bilibili', node=None):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen['cmd'] = cmd
            seen['kwargs'] = kwargs
            (folder / 'video.mp4').write_bytes(b'x')
            return subprocess.CompletedProcess(cmd, 0, stdout='done\n')

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch.object(vca_batch.sys, 'frozen', frozen, create=True), \
                    patch.object(vca_batch.shutil, 'which', return_value=node), \
                    patch.object(vca_batch.subprocess, 'run', side_effect=fake_run):
                path, _ = vca_batch.download('https://example.com/v', platform, folder)
            self.assertEqual(path, folder / 'video.mp4')
        return seen

    def test_frozen_build_runs_ytdlp_through_worker_flag(self):
        seen = self._download_with_fake_ytdlp(frozen=True)
        self.assertEqual(seen['cmd'][:2], [vca_batch.sys.executable, '--yt-dlp-worker'])
        self.assertNotIn('-m', seen['cmd'][:3])
        self.assertIn('--no-playlist', seen['cmd'])
        # Windowed builds have no console; the worker must get real pipes.
        self.assertEqual(seen['kwargs'].get('stdout'), subprocess.PIPE)

    def test_source_mode_runs_ytdlp_as_module(self):
        seen = self._download_with_fake_ytdlp(frozen=False)
        self.assertEqual(seen['cmd'][:3], [vca_batch.sys.executable, '-m', 'yt_dlp'])

    def test_youtube_solves_js_challenges_with_node(self):
        seen = self._download_with_fake_ytdlp(frozen=True, platform='youtube', node=r'C:\rt\node\node.exe')
        i = seen['cmd'].index('--js-runtimes')
        self.assertEqual(seen['cmd'][i + 1], r'node:C:\rt\node\node.exe')

    def test_bilibili_does_not_need_js_runtime(self):
        seen = self._download_with_fake_ytdlp(frozen=False, node=r'C:\rt\node\node.exe')
        self.assertNotIn('--js-runtimes', seen['cmd'])

    def test_collector_ui_says_local_coli(self):
        script = server.app.test_client().get('/ui/collector.js').text
        self.assertIn('本地 SenseVoice', script)
        self.assertNotIn('火山 API / FunASR', script)


if __name__ == '__main__':
    unittest.main()
