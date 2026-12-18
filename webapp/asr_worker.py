"""Thread-safe persistent local ASR worker manager (zero cold-start SenseVoice + Silero VAD)."""
from collections import deque
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import app_paths

HERE = app_paths.webapp_dir()
ROOT = app_paths.app_root()
DAEMON_SCRIPT = HERE / 'asr_daemon.mjs'
SHERPA_NODE_DIR = app_paths.resolve_local_asr_dir() / 'node_modules' / 'sherpa-onnx-node'
DEFAULT_MODELS_DIR = app_paths.resolve_models_dir()


def models_dir():
    return app_paths.resolve_models_dir()


def find_sensevoice_model():
    root = models_dir()
    if not root.is_dir():
        return None
    for entry in root.iterdir():
        if entry.is_dir() and entry.name.startswith('sherpa-onnx-sense-voice'):
            model = entry / 'model.int8.onnx'
            if not model.is_file():
                model = entry / 'model.onnx'
            if model.is_file() and (entry / 'tokens.txt').is_file():
                return model
    return None


def is_available():
    return DAEMON_SCRIPT.is_file() and SHERPA_NODE_DIR.is_dir() and find_sensevoice_model() is not None


class PersistentASRWorker:
    def __init__(self, idle_sec=None):
        self._lock = threading.Lock()
        self._proc = None
        self._seq = 0
        self._idle_sec = int(idle_sec or os.environ.get('VCA_ASR_IDLE_UNLOAD_SEC') or 600)
        self._stderr_lock = threading.Lock()
        self._stderr_tail = deque(maxlen=50)
        self._stderr_thread = None

    @staticmethod
    def _drain_stderr(stream, buf, lock):
        try:
            for line in stream:
                with lock:
                    buf.append(line)
        except Exception:
            pass

    def _recent_stderr(self, limit=400, wait=0.0):
        thread = self._stderr_thread
        if wait > 0 and thread is not None and thread.is_alive():
            thread.join(timeout=wait)
        with self._stderr_lock:
            lines = list(self._stderr_tail)
        return ''.join(lines).strip()[-limit:]

    def _start(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        env = dict(os.environ)
        env['VCA_ASR_IDLE_UNLOAD_SEC'] = str(self._idle_sec)
        env.setdefault('VCA_ASR_MODELS_DIR', str(models_dir()))
        env.setdefault('VCA_LOCAL_ASR_DIR', str(app_paths.resolve_local_asr_dir()))
        env.setdefault('NODE_PATH', str(app_paths.resolve_local_asr_dir() / 'node_modules'))
        self._proc = subprocess.Popen(
            [app_paths.resolve_node(), str(DAEMON_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        with self._stderr_lock:
            self._stderr_tail = deque(maxlen=50)
        self._stderr_thread = None
        if self._proc.stderr is not None:
            t = threading.Thread(
                target=self._drain_stderr,
                args=(self._proc.stderr, self._stderr_tail, self._stderr_lock),
                name='vca-asr-stderr',
                daemon=True,
            )
            t.start()
            self._stderr_thread = t
        line = self._proc.stdout.readline()
        if not line:
            err = self._recent_stderr(limit=400, wait=1.0)
            self.stop()
            raise ValueError('常驻 ASR 引擎启动失败：' + err)
        msg = json.loads(line)
        if msg.get('type') != 'ready':
            self.stop()
            raise ValueError('常驻 ASR 引擎握手异常')

    def stop(self):
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin:
                proc.stdin.write(json.dumps({'cmd': 'shutdown'}) + '\n')
                proc.stdin.flush()
                proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass
        finally:
            thread = self._stderr_thread
            self._stderr_thread = None
            if thread is not None and thread.is_alive():
                thread.join(timeout=0.5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass

    def transcribe_wav(self, wav_path, progress=None, timeout=300):
        with self._lock:
            self._start()
            self._seq += 1
            req_id = self._seq
            proc = self._proc
            try:
                proc.stdin.write(json.dumps({'id': req_id, 'wav': str(wav_path)}, ensure_ascii=False) + '\n')
                proc.stdin.flush()
            except OSError as exc:
                self.stop()
                raise ValueError(f'常驻 ASR 进程通信中断：{exc}') from exc

            result_box = {}
            err_box = {}

            def reader():
                try:
                    while True:
                        line = proc.stdout.readline()
                        if not line:
                            err_box['error'] = '常驻 ASR 进程意外退出'
                            return
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if msg.get('id') != req_id:
                            continue
                        kind = msg.get('type')
                        if kind == 'progress':
                            if progress:
                                progress('正在本地转写口播', msg.get('percent'), msg.get('detail', ''))
                        elif kind == 'result':
                            result_box.update(msg)
                            return
                        elif kind == 'error':
                            err_box['error'] = msg.get('error') or '常驻 ASR 识别失败'
                            return
                except Exception as exc:
                    err_box['error'] = str(exc)

            t = threading.Thread(target=reader, daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                self.stop()
                raise ValueError(f'常驻 ASR 转录超时（{timeout} 秒）')
            if err_box:
                detail = err_box['error']
                if '意外退出' in detail:
                    stderr_tail = self._recent_stderr(limit=300, wait=0.5)
                    self.stop()
                    if stderr_tail:
                        detail = f'{detail}（{stderr_tail}）'
                raise ValueError('本地转录失败：' + detail)
            return str(result_box.get('text') or ''), result_box


WORKER = PersistentASRWorker()
