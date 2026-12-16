"""Douyin PlatformProvider backed by F2 isolated runtime and low-bitrate stream probing."""
import sys
from importlib.util import find_spec
from pathlib import Path

from .base import PlatformProvider


class DouyinProvider(PlatformProvider):
    platform = 'douyin'
    label = '抖音'

    @staticmethod
    def runtime_path() -> Path:
        if getattr(sys, 'frozen', False) or (find_spec('f2') and find_spec('playwright')):
            return Path(sys.executable)
        root = Path(__file__).resolve().parents[2]
        win = root / '.venv-accounts' / 'Scripts' / 'python.exe'
        if sys.platform == 'win32' and win.exists():
            return win
        return root / '.venv-accounts' / 'bin' / 'python'

    def check_health(self, cfg: dict) -> dict:
        runtime = self.runtime_path()
        has_runtime = runtime.is_file()
        has_cookie = bool(str((cfg or {}).get('douyin_cookie') or '').strip())
        if has_runtime and has_cookie:
            return {
                'key': 'douyin',
                'label': '抖音主页同步',
                'status': 'ok',
                'summary': '同步组件已就绪，已保存抖音登录 Cookie',
                'hint': '',
                'has_runtime': True,
                'has_cookie': True,
            }
        if not has_runtime:
            return {
                'key': 'douyin',
                'label': '抖音主页同步',
                'status': 'warn',
                'summary': '尚未安装抖音主页同步组件（.venv-accounts）',
                'hint': '点击右侧一键安装，或在当前 Python 环境中安装 f2 和 playwright',
                'has_runtime': False,
                'has_cookie': has_cookie,
            }
        return {
            'key': 'douyin',
            'label': '抖音主页同步',
            'status': 'warn',
            'summary': '同步组件已就绪，尚未粘贴抖音登录 Cookie',
            'hint': '在下方「抖音」区块粘贴浏览器 Cookie 并点击保存，即可同步抖音对标账号',
            'has_runtime': True,
            'has_cookie': False,
        }

    def fetch_works(self, account: dict, cfg: dict, mode: str, known_ids: set,
                    max_pages, on_page) -> dict:
        import accounts
        options = [{
            'id': account['id'],
            'url': account['source'],
            'known_ids': list(known_ids) if mode == 'incremental' else [],
            'mode': mode,
            'max_pages': max_pages,
        }]
        pages = 0
        exhausted = False
        for event in accounts.douyin_events({
            'accounts': options,
            'cookie': (cfg or {}).get('douyin_cookie', ''),
            'stream': True,
        }):
            aid = event.get('id')
            if aid is None and event.get('error'):
                raise ValueError(event['error'])
            if aid != account['id']:
                continue
            if event.get('error'):
                raise ValueError(event['error'])
            if event.get('done'):
                exhausted = bool(event.get('exhausted', False))
                break
            if event.get('page_items'):
                pages += 1
                if on_page(event['page_items']):
                    break
        return {'exhausted': exhausted, 'pages': pages}

    def extract_media_candidates(self, item: dict, cfg: dict) -> dict:
        import transcripts
        raw = item.get('raw') or {}
        captions, audio = transcripts.candidates(raw)
        videos = transcripts.lowest_douyin_videos(raw)
        return {'captions': captions, 'audio': audio, 'video': videos, 'low_spec': None}
