"""Local downloaded media tracking, folder reveal, and safe cleanup helpers.

Tracks media files kept after speech recognition (Douyin retained downloads and
WeChat Channels helper downloads) so users can jump to the file in Explorer,
delete single/selected media, or perform a safe 1-click space cleanup without
deleting saved transcripts, commerce reviews, or Obsidian notes.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import app_paths

HERE = app_paths.webapp_dir()
ROOT = app_paths.app_root()
DATA_DIR = app_paths.data_dir()
WORK_MEDIA_ROOT = app_paths.work_media_dir()
MEDIA_TEMP_ROOT = app_paths.media_temp_dir()
VIDEO_LIBRARY_ROOT = app_paths.video_library_dir()


def refresh_roots() -> None:
    global WORK_MEDIA_ROOT, MEDIA_TEMP_ROOT, VIDEO_LIBRARY_ROOT
    WORK_MEDIA_ROOT = app_paths.work_media_dir()
    MEDIA_TEMP_ROOT = app_paths.media_temp_dir()
    VIDEO_LIBRARY_ROOT = app_paths.video_library_dir()
    invalidate_wx_cache()
MEDIA_EXTENSIONS = frozenset({
    '.mp4', '.mkv', '.webm', '.mov', '.avi', '.flv', '.ts',
    '.mp3', '.m4a', '.wav', '.aac', '.ogg', '.flac', '.opus', '.media',
})

_WX_INDEX_CACHE = {'ts': 0.0, 'map': {}}


def safe_segment(text: str, fallback: str = 'item', limit: int = 48) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', str(text or '')).strip('. ')
    return (cleaned or fallback)[:limit]


def work_dir(aid: str, wid: str) -> Path:
    wid_hash = hashlib.sha256(str(wid).encode('utf-8')).hexdigest()[:16]
    return WORK_MEDIA_ROOT / safe_segment(aid, 'account', 32) / wid_hash


def _wx_download_roots() -> list[Path]:
    roots = []
    candidates = [
        app_paths.wx_downloads_dir(),
        app_paths.data_dir() / 'wx-downloads',
    ]
    for rt in app_paths.runtime_roots():
        candidates.extend((rt / 'wx_channel' / 'downloads', rt / 'wx_channel' / 'app' / 'downloads'))
    tools = ROOT / 'tools'
    if tools.is_dir():
        for base in tools.glob('wx_channel-*'):
            candidates.extend((base / 'app' / 'downloads', base / 'downloads'))
    for sub in candidates:
        if sub.is_dir() and sub not in roots:
            roots.append(sub)
    return roots


def _db_tracked_wx_files(connect, excluded_roots: list[Path]) -> tuple[list[Path], list[Path]]:
    """Discover real downloaded media tracked in SQLite (even if an external helper stored them elsewhere)."""
    if connect is None:
        return [], []
    files: list[Path] = []
    dirs: list[Path] = []
    seen_files: set[Path] = set()
    resolved_excl = []
    for r in excluded_roots:
        try:
            resolved_excl.append(r.resolve())
        except OSError:
            pass
    try:
        with connect() as db:
            rows = db.execute(
                """SELECT c.media_path
                   FROM work_content c
                   JOIN accounts a ON a.id = c.account_id
                   WHERE COALESCE(c.media_path, '') <> ''"""
            ).fetchall()
    except Exception:
        return [], []
    for row in rows:
        mp = str(row['media_path'] or '').strip()
        if not mp:
            continue
        p = Path(mp)
        if not _is_media_file(p):
            continue
        try:
            rp = p.resolve()
        except OSError:
            continue
        if any(rp.is_relative_to(er) for er in resolved_excl):
            continue
        if rp not in seen_files:
            seen_files.add(rp)
            files.append(p)
        # Prefer the parent 'downloads' folder when path looks like .../downloads/<author>/<file.mp4>
        parent = rp.parent
        hint_dir = parent.parent if parent.parent.name.lower() in ('downloads', 'wx-downloads') else parent
        if hint_dir not in dirs:
            dirs.append(hint_dir)
    return files, dirs


def _wx_records_map() -> dict[str, Path]:
    now = time.monotonic()
    if now - _WX_INDEX_CACHE['ts'] < 5.0:
        return _WX_INDEX_CACHE['map']
    mapping: dict[str, Path] = {}
    for root in _wx_download_roots():
        for rec_file in root.glob('records*.json'):
            try:
                data = json.loads(rec_file.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            rows = data if isinstance(data, list) else (data.get('records') or data.get('data') or [])
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                vid = str(row.get('videoId') or row.get('id') or '').strip()
                fpath = str(row.get('filePath') or '').strip()
                if vid and fpath and row.get('status') in (None, 'completed'):
                    mapping[vid] = Path(fpath)
    _WX_INDEX_CACHE['ts'] = now
    _WX_INDEX_CACHE['map'] = mapping
    return mapping


def invalidate_wx_cache() -> None:
    _WX_INDEX_CACHE['ts'] = 0.0


def _is_media_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS


def resolve_work_media(wid: str, stored_path: str = '', platform: str = '') -> Path | None:
    candidate = str(stored_path or '').strip()
    if candidate:
        p = Path(candidate)
        if p.is_file():
            return p
    if platform == 'channels' or not candidate:
        mapped = _wx_records_map().get(str(wid))
        if mapped and mapped.is_file():
            return mapped
    return None


def _allowed_delete_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    allowed_roots = [WORK_MEDIA_ROOT.resolve(), MEDIA_TEMP_ROOT.resolve(), VIDEO_LIBRARY_ROOT.resolve()]
    allowed_roots.extend(r.resolve() for r in _wx_download_roots())
    return any(resolved.is_relative_to(root) for root in allowed_roots)


def delete_single_media_file(path: Path, trusted: bool = False) -> int:
    if not path or not path.is_file() or (not trusted and not _allowed_delete_path(path)):
        return 0
    if not _is_media_file(path):
        return 0
    size = path.stat().st_size
    path.unlink()
    invalidate_wx_cache()
    # Prune empty work subfolder inside WORK_MEDIA_ROOT
    try:
        parent = path.parent.resolve()
        root = WORK_MEDIA_ROOT.resolve()
        if parent.is_relative_to(root) and parent != root and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass
    return size


def current_desktop_isolated() -> bool:
    """Return True when running inside a non-Default Windows desktop (e.g. agent sandbox)."""
    if not sys.platform.startswith('win'):
        return False
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        hdesk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        if not hdesk:
            return False
        buf = ctypes.create_unicode_buffer(256)
        if not u32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), None):
            return False
        name = buf.value.strip()
        return bool(name) and name.lower() != 'default'
    except Exception:
        return False


def _win_shell_reveal(resolved: Path) -> bool:
    """Open Explorer on the containing folder and select the file via Win32 Shell COM."""
    import ctypes
    import ctypes.wintypes as wt

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    u32 = ctypes.windll.user32
    try:
        u32.AllowSetForegroundWindow(-1)  # ASFW_ANY
    except Exception:
        pass
    coinit = ole32.CoInitialize(None)
    pidl = ctypes.c_void_p()
    try:
        SHParseDisplayName = shell32.SHParseDisplayName
        SHParseDisplayName.argtypes = [
            wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            wt.ULONG, ctypes.POINTER(wt.ULONG),
        ]
        SHParseDisplayName.restype = ctypes.c_long
        hr = SHParseDisplayName(str(resolved), None, ctypes.byref(pidl), 0, None)
        if hr != 0 or not pidl:
            return False
        SHOpenFolderAndSelectItems = shell32.SHOpenFolderAndSelectItems
        SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wt.UINT, ctypes.c_void_p, wt.DWORD]
        SHOpenFolderAndSelectItems.restype = ctypes.c_long
        hr2 = SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        return hr2 == 0
    finally:
        if pidl:
            ole32.CoTaskMemFree(pidl)
        if coinit in (0, 1):  # S_OK or S_FALSE
            ole32.CoUninitialize()


def _win_explorer_cmd(resolved: Path) -> str:
    """Build Windows explorer.exe command without quoting the /select, switch."""
    safe = str(resolved).replace('"', '')
    if resolved.is_file():
        return f'explorer.exe /select,"{safe}"'
    return f'explorer.exe "{safe}"'


def reveal_in_explorer(path: Path) -> None:
    target = Path(path)
    if not target.exists():
        raise ValueError('本地音视频文件不存在或已被清理')
    resolved = target.resolve()
    if sys.platform.startswith('win'):
        opened = False
        if resolved.is_file():
            try:
                opened = _win_shell_reveal(resolved)
            except Exception:
                opened = False
        if not opened:
            try:
                # Pass raw string so Windows does not quote `/select,` when path has spaces.
                subprocess.Popen(_win_explorer_cmd(resolved))
                opened = True
            except OSError:
                opened = False
        if not opened:
            folder = resolved.parent if resolved.is_file() else resolved
            os.startfile(str(folder))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', str(resolved)] if resolved.is_file() else ['open', str(resolved)])
    else:
        folder = resolved.parent if resolved.is_file() else resolved
        subprocess.Popen(['xdg-open', str(folder)])


def _scan_media_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return [p for p in root.rglob('*') if _is_media_file(p)]


def _summarize_files(files: list[Path]) -> tuple[int, int]:
    total = 0
    count = 0
    for f in files:
        try:
            total += f.stat().st_size
            count += 1
        except OSError:
            pass
    return count, total


def media_stats(connect=None) -> dict:
    ws_files = _scan_media_files(WORK_MEDIA_ROOT) + _scan_media_files(MEDIA_TEMP_ROOT)
    wx_roots = _wx_download_roots()
    wx_root_files = [p for r in wx_roots for p in _scan_media_files(r)]
    vlib_files = _scan_media_files(VIDEO_LIBRARY_ROOT)

    extra_wx_files, extra_wx_dirs = _db_tracked_wx_files(
        connect,
        [WORK_MEDIA_ROOT, MEDIA_TEMP_ROOT, VIDEO_LIBRARY_ROOT, *wx_roots],
    )
    wx_seen = {p.resolve() for p in wx_root_files if p.exists()}
    wx_files = list(wx_root_files)
    for f in extra_wx_files:
        try:
            rf = f.resolve()
        except OSError:
            continue
        if rf not in wx_seen:
            wx_seen.add(rf)
            wx_files.append(f)

    ws_count, ws_bytes = _summarize_files(ws_files)
    wx_count, wx_bytes = _summarize_files(wx_files)
    vlib_count, vlib_bytes = _summarize_files(vlib_files)

    non_empty_roots = [r for r in wx_roots if any(_scan_media_files(r))]
    display_dirs = extra_wx_dirs or non_empty_roots or wx_roots
    wx_path_label = str(display_dirs[0]) if display_dirs else str(app_paths.wx_downloads_dir())
    if len(display_dirs) > 1:
        wx_path_label = f'{display_dirs[0]}（等 {len(display_dirs)} 处）'
    return {
        'scopes': [
            {
                'key': 'workspace',
                'label': '对标工作台留存与临时音视频',
                'path': f'{WORK_MEDIA_ROOT}（及 {MEDIA_TEMP_ROOT.name}）',
                'count': ws_count,
                'bytes': ws_bytes,
                'default_checked': True,
                'note': '仅删音视频原文件，保留已保存逐字稿与带货分析',
            },
            {
                'key': 'wx_channels',
                'label': '微信视频号助手下载视频',
                'path': wx_path_label,
                'count': wx_count,
                'bytes': wx_bytes,
                'default_checked': True,
                'note': '清理助手下载目录中的视频文件，保留 records 元数据与已保存逐字稿',
            },
            {
                'key': 'video_library',
                'label': '单条链接采集素材库原视频',
                'path': str(VIDEO_LIBRARY_ROOT),
                'count': vlib_count,
                'bytes': vlib_bytes,
                'default_checked': False,
                'note': '仅删除 video.* 等音视频文件，保留 subtitle.srt 与 meta.json',
            },
        ],
        'total_count': ws_count + wx_count + vlib_count,
        'total_bytes': ws_bytes + wx_bytes + vlib_bytes,
        'transcript_cache_path': str(DATA_DIR / 'transcript-cache'),
    }


def cleanup_scopes(scopes: list[str], connect=None) -> dict:
    valid = {'workspace', 'wx_channels', 'video_library'}
    chosen = [s for s in (scopes or []) if s in valid]
    if not chosen:
        raise ValueError('请至少选择 1 个要清理的音视频位置')
    deleted_files = 0
    freed_bytes = 0
    deleted_paths: set[str] = set()

    def wipe_dir_media(root: Path, prune_subdirs: bool = False):
        nonlocal deleted_files, freed_bytes
        if not root.is_dir():
            return
        for f in _scan_media_files(root):
            try:
                resolved = str(f.resolve())
                size = f.stat().st_size
                f.unlink()
                deleted_files += 1
                freed_bytes += size
                deleted_paths.add(resolved)
            except OSError:
                pass
        if prune_subdirs:
            for d in sorted((p for p in root.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                try:
                    if not any(d.iterdir()):
                        d.rmdir()
                except OSError:
                    pass

    if 'workspace' in chosen:
        wipe_dir_media(WORK_MEDIA_ROOT, prune_subdirs=True)
        wipe_dir_media(MEDIA_TEMP_ROOT, prune_subdirs=True)
        # Clean leftover empty temp dirs or chunk leftovers inside media-temp
        if MEDIA_TEMP_ROOT.is_dir():
            for p in list(MEDIA_TEMP_ROOT.iterdir()):
                if p.is_dir():
                    try:
                        if not any(p.rglob('*')):
                            shutil.rmtree(p, ignore_errors=True)
                    except OSError:
                        pass

    if 'wx_channels' in chosen:
        wx_roots = _wx_download_roots()
        for r in wx_roots:
            wipe_dir_media(r, prune_subdirs=False)
        extra_wx_files, _ = _db_tracked_wx_files(
            connect,
            [WORK_MEDIA_ROOT, MEDIA_TEMP_ROOT, VIDEO_LIBRARY_ROOT, *wx_roots],
        )
        for f in extra_wx_files:
            try:
                if _is_media_file(f):
                    resolved = str(f.resolve())
                    size = f.stat().st_size
                    f.unlink()
                    deleted_files += 1
                    freed_bytes += size
                    deleted_paths.add(resolved)
            except OSError:
                pass
        invalidate_wx_cache()

    if 'video_library' in chosen:
        wipe_dir_media(VIDEO_LIBRARY_ROOT, prune_subdirs=False)

    if connect is not None:
        try:
            with connect() as db:
                rows = db.execute("SELECT account_id, work_id, media_path FROM work_content WHERE COALESCE(media_path,'')<>''").fetchall()
                to_clear = []
                for row in rows:
                    mp = row['media_path']
                    if not mp:
                        continue
                    p = Path(mp)
                    if str(p) in deleted_paths or not p.is_file():
                        to_clear.append((row['account_id'], row['work_id']))
                if to_clear:
                    db.executemany("UPDATE work_content SET media_path='' WHERE account_id=? AND work_id=?", to_clear)
        except Exception:
            pass

    return {
        'ok': True,
        'scopes': chosen,
        'deleted_files': deleted_files,
        'freed_bytes': freed_bytes,
        'stats': media_stats(connect=connect),
    }
