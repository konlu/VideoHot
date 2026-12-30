"""One-click environment auto-setup for open-source users.

Supports both web API (/api/setup/run, /api/setup/status) and CLI (python setup_env.py):
- ffmpeg: installs via winget on Windows (or locates existing local tool dirs)
- asr: runs `npm ci` inside tools/local-asr
- douyin: creates .venv-accounts and installs `f2`
- vault: creates the configured Obsidian Vault directory if missing
"""
import os
import shutil
import subprocess
import sys
import threading
import time
from importlib.util import find_spec
from pathlib import Path

import app_paths

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

_LOCK = threading.Lock()
_STATE = {
    'running': False,
    'targets': [],
    'current': '',
    'started_at': None,
    'finished_at': None,
    'results': {},
    'logs': [],
}


def _log(msg: str) -> None:
    line = f'[{time.strftime("%H:%M:%S")}] {msg}'
    with _LOCK:
        _STATE['logs'].append(line)
        if len(_STATE['logs']) > 200:
            _STATE['logs'] = _STATE['logs'][-200:]


def _run_cmd(cmd: list[str], cwd: Path | None = None, timeout: int = 300) -> tuple[int, str]:
    _log('$ ' + ' '.join(str(c) for c in cmd))
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        out = ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()
        for line in out.splitlines()[-8:]:
            if line.strip():
                _log('  ' + line.strip()[:180])
        return proc.returncode, out
    except FileNotFoundError as exc:
        _log(f'  命令不可用：{exc}')
        return 127, str(exc)
    except subprocess.TimeoutExpired:
        _log(f'  命令超时（>{timeout}s）')
        return 124, 'timeout'


def setup_ffmpeg() -> dict:
    sys.path.insert(0, str(ROOT))
    import vca_batch
    if vca_batch.ensure_ffmpeg():
        return {'ok': True, 'msg': 'FFmpeg 已就绪'}
    if sys.platform.startswith('win') and shutil.which('winget'):
        code, _ = _run_cmd([
            'winget', 'install', '--id', 'Gyan.FFmpeg', '-e',
            '--accept-package-agreements', '--accept-source-agreements', '--silent',
        ], timeout=300)
        if code == 0 and vca_batch.ensure_ffmpeg():
            return {'ok': True, 'msg': '已通过 WinGet 安装 FFmpeg'}
        return {'ok': False, 'msg': 'WinGet 安装未完成，请手动执行：winget install Gyan.FFmpeg'}
    if sys.platform == 'darwin' and shutil.which('brew'):
        code, _ = _run_cmd(['brew', 'install', 'ffmpeg'], timeout=300)
        if code == 0:
            return {'ok': True, 'msg': '已通过 Homebrew 安装 FFmpeg'}
    return {'ok': False, 'msg': '请先手动安装 FFmpeg 并加入系统 PATH'}


def setup_asr() -> dict:
    if app_paths.is_frozen():
        import asr_worker
        if sys.platform == 'darwin':
            if asr_worker.is_available() and shutil.which('node'):
                return {'ok': True, 'msg': '内置离线转写引擎已就绪'}
            return {'ok': False, 'msg': '应用内的转写引擎或模型缺失，请重新安装完整的 macOS 版'}
        node = app_paths.resolve_node()
        has_node = Path(node).is_file() or bool(shutil.which(node))
        if has_node and asr_worker.is_available():
            return {'ok': True, 'msg': '内置离线转写引擎已就绪'}
        coli = app_paths.resolve_local_asr_dir() / 'node_modules' / '@marswave' / 'coli' / 'distribution' / 'source' / 'cli.js'
        if has_node and coli.is_file():
            return {'ok': True, 'msg': '内置本地转写组件已就绪（首次转写将自动下载模型）'}
        return {'ok': False, 'msg': '应用内的转写引擎缺失，请重新安装 VideoHot'}
    asr_dir = ROOT / 'tools' / 'local-asr'
    if not (asr_dir / 'package.json').is_file():
        return {'ok': False, 'msg': '缺少 tools/local-asr/package.json'}
    npm = shutil.which('npm') or shutil.which('npm.cmd')
    if not npm:
        return {'ok': False, 'msg': '未检测到 Node.js / npm，请先安装 Node.js 18+'}
    code, _ = _run_cmd([npm, 'ci'], cwd=asr_dir, timeout=300)
    if code != 0:
        code, _ = _run_cmd([npm, 'install'], cwd=asr_dir, timeout=300)
    if code == 0:
        return {'ok': True, 'msg': '本地离线转写依赖已安装完成'}
    return {'ok': False, 'msg': 'npm 安装失败，请检查网络后在 tools/local-asr 执行 npm ci'}


def setup_douyin() -> dict:
    if app_paths.is_frozen() and sys.platform == 'darwin':
        if find_spec('f2') and find_spec('playwright'):
            return {'ok': True, 'msg': '已内置同步组件，请确认已安装 Chrome 或 Edge'}
        return {'ok': False, 'msg': '同步组件缺失，请重新安装完整的 macOS 版'}
    if find_spec('f2') and find_spec('playwright'):
        return {'ok': True, 'msg': '抖音主页同步组件已就绪（粘贴 Cookie 后即可同步）'}
    if app_paths.is_frozen():
        return {'ok': False, 'msg': '抖音主页同步组件缺失，请重新安装 VideoHot'}
    venv_dir = ROOT / '.venv-accounts'
    py_bin = venv_dir / ('Scripts/python.exe' if sys.platform.startswith('win') else 'bin/python')
    if not py_bin.is_file():
        code, _ = _run_cmd([sys.executable, '-m', 'venv', str(venv_dir)], timeout=120)
        if code != 0 or not py_bin.is_file():
            return {'ok': False, 'msg': '创建 .venv-accounts 虚拟环境失败'}
    code, _ = _run_cmd([str(py_bin), '-m', 'pip', 'install', '--upgrade', 'pip', 'f2', 'playwright'], timeout=300)
    if code == 0:
        return {'ok': True, 'msg': '抖音主页同步组件已就绪（粘贴 Cookie 后即可同步）'}
    return {'ok': False, 'msg': '安装抖音主页同步组件失败，请检查网络后重试'}


def setup_vault(vault_path: Path) -> dict:
    try:
        vault = Path(vault_path)
        vault.mkdir(parents=True, exist_ok=True)
        return {'ok': True, 'msg': f'知识库目录已就绪：{vault}'}
    except OSError as exc:
        return {'ok': False, 'msg': f'无法创建目录：{exc}'}


def status() -> dict:
    with _LOCK:
        return {
            'running': _STATE['running'],
            'targets': list(_STATE['targets']),
            'current': _STATE['current'],
            'started_at': _STATE['started_at'],
            'finished_at': _STATE['finished_at'],
            'results': dict(_STATE['results']),
            'logs': list(_STATE['logs']),
        }


def start_setup(targets: list[str], vault_path: Path) -> dict:
    allowed = ('ffmpeg', 'asr', 'douyin', 'vault')
    chosen = list(allowed) if not targets or 'all' in targets else [t for t in targets if t in allowed]
    if not chosen:
        raise ValueError('没有可自动配置的项目')
    with _LOCK:
        if _STATE['running']:
            return {'ok': True, 'already_running': True, **status()}
        _STATE.update(
            running=True, targets=chosen, current=chosen[0],
            started_at=time.time(), finished_at=None, results={}, logs=[],
        )

    def run():
        handlers = {
            'ffmpeg': setup_ffmpeg,
            'asr': setup_asr,
            'douyin': setup_douyin,
            'vault': lambda: setup_vault(vault_path),
        }
        try:
            for key in chosen:
                with _LOCK:
                    _STATE['current'] = key
                _log(f'开始配置：{key}')
                try:
                    res = handlers[key]()
                except Exception as exc:
                    res = {'ok': False, 'msg': str(exc)[:200]}
                with _LOCK:
                    _STATE['results'][key] = res
                _log(f'完成 {key}：{"成功" if res.get("ok") else "未完成"} - {res.get("msg", "")}')
        finally:
            with _LOCK:
                _STATE['running'] = False
                _STATE['current'] = ''
                _STATE['finished_at'] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return {'ok': True, 'started': True, **status()}
