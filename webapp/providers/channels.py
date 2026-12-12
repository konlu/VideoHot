"""WeChat Channels PlatformProvider backed by local wx_channel helper."""
import ctypes
from ctypes import wintypes
import random
import sys
import time
import requests

from .base import PlatformProvider

_WECHAT_EXE_NAMES = frozenset({'wechat.exe', 'weixin.exe', 'wechatappex.exe'})


def is_wechat_running():
    """Fast, zero-subprocess check for whether desktop WeChat is running on Windows."""
    if not sys.platform.startswith('win'):
        return None
    try:
        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ('dwSize', wintypes.DWORD),
                ('cntUsage', wintypes.DWORD),
                ('th32ProcessID', wintypes.DWORD),
                ('th32DefaultHeapID', ctypes.c_void_p),
                ('th32ModuleID', wintypes.DWORD),
                ('cntThreads', wintypes.DWORD),
                ('th32ParentProcessID', wintypes.DWORD),
                ('pcPriClassBase', ctypes.c_long),
                ('dwFlags', wintypes.DWORD),
                ('szExeFile', wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value:
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if str(entry.szExeFile or '').lower() in _WECHAT_EXE_NAMES:
                    return True
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
            return False
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return None


def inspect_wx_live_clients(data: dict) -> dict:
    """Distinguish truly live & fresh WeChat Channels pages from stale/closed sockets."""
    if not isinstance(data, dict):
        return {'live': 0, 'stale': 0, 'wechat_running': is_wechat_running()}

    client_list = data.get('client_list')
    if isinstance(client_list, list):
        fresh_list = [c for c in client_list if isinstance(c, dict) and c.get('fresh') is True]
        live = len(fresh_list)
        if data.get('search_ready_clients') is not None:
            live = min(live, int(data.get('search_ready_clients') or 0))
        stale = max(0, len(client_list) - live)
    elif 'fresh_clients' in data:
        live = int(data.get('fresh_clients') or 0)
        if data.get('search_ready_clients') is not None:
            live = min(live, int(data.get('search_ready_clients') or 0))
        total_seen = int(data.get('ready_clients') or data.get('clients') or 0)
        stale = max(0, total_seen - live)
    else:
        live = int(data.get('search_ready_clients') or 0)
        stale = max(0, int(data.get('ready_clients') or 0) - live)

    wechat_running = is_wechat_running()
    if wechat_running is False:
        # WeChat desktop is not running at all; any reported client is a stale ghost socket.
        stale += live
        live = 0

    return {'live': live, 'stale': stale, 'wechat_running': wechat_running}


class ChannelsProvider(PlatformProvider):
    platform = 'channels'
    label = '微信视频号'

    def check_health(self, cfg: dict) -> dict:
        wx_api = str((cfg or {}).get('wx_api') or 'http://127.0.0.1:2025').rstrip('/')
        headers = {'X-Local-Auth': (cfg or {}).get('wx_token', '')}
        try:
            resp = requests.get(wx_api + '/api/channels/status', headers=headers, timeout=1.5)
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get('data', payload) if isinstance(payload, dict) else {}
            if isinstance(data, dict) and isinstance(data.get('data'), dict):
                data = data['data']
            state = inspect_wx_live_clients(data)
            if state['live'] > 0:
                return {
                    'key': 'channels',
                    'label': '微信视频号助手',
                    'status': 'ok',
                    'summary': f"视频号已连接（{state['live']} 个活跃页面）",
                    'hint': '',
                }
            if state['wechat_running'] is False:
                return {
                    'key': 'channels',
                    'label': '微信视频号助手',
                    'status': 'warn',
                    'summary': '助手已就绪，未检测到电脑微信运行',
                    'hint': '请先打开电脑微信并点开「视频号」，保持窗口开启后自动连接',
                }
            if state['stale'] > 0:
                return {
                    'key': 'channels',
                    'label': '微信视频号助手',
                    'status': 'warn',
                    'summary': '助手已启动，视频号窗口已关闭或休眠',
                    'hint': '请在电脑微信中刷新（F5）或重新点开「视频号」并保持窗口开启后自动恢复连接',
                }
            return {
                'key': 'channels',
                'label': '微信视频号助手',
                'status': 'warn',
                'summary': '助手已启动，等待电脑微信打开视频号窗口',
                'hint': '请在电脑微信里点开「视频号」并保持开启；如已打开请点左上角刷新（F5）或关闭重开',
            }
        except Exception:
            return {
                'key': 'channels',
                'label': '微信视频号助手',
                'status': 'warn',
                'summary': '未检测到视频号助手监听（可选）',
                'hint': '如需同步视频号，请确认 wx_channel 已安装并打开电脑微信视频号',
            }

    def fetch_works(self, account: dict, cfg: dict, mode: str, known_ids: set,
                    max_pages, on_page) -> dict:
        import accounts
        from sync_policy import PagePolicy
        started = time.monotonic()
        marker, visited = '', set()
        policy = PagePolicy(mode, known_ids, max_pages)
        limit = policy.limit
        pages = 0
        for page in range(1, limit + 1):
            if time.monotonic() - started > 600:
                raise ValueError('同步超过 10 分钟，已保留已获取作品。')
            for attempt in range(3):
                try:
                    payload = accounts.wx('/api/channels/contact/feed/list', {
                        'username': account['remote_id'], 'next_marker': marker})
                    break
                except accounts.FeedRateLimit:
                    if attempt == 2:
                        raise
                    time.sleep(2 ** attempt + random.uniform(.35, .6))
            if not isinstance(payload, dict) or not isinstance(payload.get('object'), list):
                raise ValueError('视频号未返回有效作品列表，请重新打开电脑微信视频号。')
            if not payload['object']:
                return {'exhausted': not payload.get('lastBuffer'), 'pages': pages}
            pages += 1
            stop = on_page(payload['object'])
            marker = payload.get('lastBuffer')
            if not marker:
                return {'exhausted': True, 'pages': pages}
            if stop or (page == limit and (max_pages is not None or policy.mode == 'recent')):
                return {'exhausted': False, 'pages': pages}
            if marker in visited:
                raise ValueError('平台分页标记重复，已保留已获取作品。')
            visited.add(marker)
            if page < limit:
                time.sleep(random.uniform(.35, .6))
        raise ValueError('达到本次分页上限，已保留已获取作品。')

    def extract_media_candidates(self, item: dict, cfg: dict) -> dict:
        import transcripts
        raw = item.get('raw') or {}
        captions, audio = transcripts.candidates(raw)
        low_spec = transcripts.lowest_channels_spec(raw)
        return {'captions': captions, 'audio': audio, 'video': [], 'low_spec': low_spec}
