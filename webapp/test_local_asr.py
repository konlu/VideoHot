import json
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch, Mock
import local_asr


class LocalASRTests(unittest.TestCase):
    def test_first_model_download_output_and_malformed_json(self):
        self.assertEqual(local_asr.parse_coli('Downloading...\r100%\n{"text":"原文"}\n'), '原文')
        for value in ('[]', '{"text":null}', 'failed', '{"text":"partial"} extra'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '格式无效'):
                local_asr.parse_coli(value)

    def test_chunks_long_audio_reports_progress_and_cleans_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def command(args, **kwargs):
                if Path(args[0]).stem == 'ffmpeg':
                    with wave.open(args[-1], 'wb') as audio:
                        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                        audio.writeframes(b'\0\0' * 16000 * 61)
                    return ''
                with wave.open(args[-1], 'rb') as audio:
                    self.assertLessEqual(audio.getnframes(), 30 * 16000)
                self.assertIn('sensevoice', args)
                return json.dumps({'text': '测试原文'})
            progress = Mock()
            with patch.object(local_asr, 'COLI', Path(__file__)), patch.object(local_asr, 'run', side_effect=command):
                text, engine = local_asr.transcribe(root / 'source.mp4', root, {}, progress)
            self.assertEqual(text, '\n'.join(['测试原文'] * 3))
            self.assertIn('SenseVoice', engine)
            self.assertEqual(progress.call_count, 3)
            self.assertEqual(list(root.iterdir()), [])

    def test_empty_malformed_and_failed_asr_never_return_success(self):
        for error in (ValueError('invalid JSON'), RuntimeError('failed')):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temp:
                with patch.object(local_asr, 'coli_text', side_effect=error):
                    with self.assertRaises(type(error)):
                        local_asr.transcribe(Path('media'), Path(temp), {}, Mock())
                self.assertEqual(list(Path(temp).iterdir()), [])
        with tempfile.TemporaryDirectory() as temp, patch.object(local_asr, 'coli_text', return_value=' '):
            with self.assertRaisesRegex(ValueError, '没有识别'):
                local_asr.transcribe(Path('media'), Path(temp), {}, Mock())

    def test_timeout_and_explicit_local_only_engine(self):
        with patch.object(local_asr.subprocess, 'run', side_effect=subprocess.TimeoutExpired('node', 180)):
            with self.assertRaisesRegex(ValueError, '超时'):
                local_asr.run(['node'])
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, 'coli 或 funasr'):
                local_asr.transcribe(Path('media'), Path(temp), {'local_asr_engine': 'volcengine'}, Mock())
            def worker(args, **kwargs):
                self.assertEqual(Path(args[1]).name, 'local_asr.py')
                Path(args[-1]).write_text('{"text":"saved"}', encoding='utf-8')
            with patch.object(local_asr, 'run', side_effect=worker):
                self.assertEqual(local_asr.transcribe(Path('media'), Path(temp), {'local_asr_engine': 'funasr'}, Mock()), ('saved', '本地 FunASR'))
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_frozen_windows_rejects_funasr_without_spawning_executable(self):
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(local_asr.sys, 'platform', 'win32'), \
             patch.object(local_asr.app_paths, 'is_frozen', return_value=True), \
             patch.object(local_asr.subprocess, 'run') as mock_run:
            with self.assertRaisesRegex(ValueError, 'SenseVoice'):
                local_asr.transcribe(Path('media.mp4'), Path(temp), {'local_asr_engine': 'funasr'}, Mock())
            mock_run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
