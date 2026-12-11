"""Douyin PlatformProvider backed by F2 isolated runtime and low-bitrate stream probing."""
from pathlib import Path

from .base import PlatformProvider


class DouyinProvider(PlatformProvider):
    platform = 'douyin'
    label = '抖音'

    @staticmethod
    def runtime_path() -> Path:
        import sys
        if getattr(sys, 'frozen', False):
            return Path(sys.executable)
        root = Path(__file__).resolve().parents[2]
        win = root / '.venv-accounts' / 'Scripts' / 'python.exe'
        if win.exists():
            return win
        return root / '.venv-accounts' / 'bin' / 'python'

    def check_health(self, cfg: dict) -> dict:
        runtime = self.runtime_path()
        has_runtime = runtime.is_file()
        has_cookie = bool(str((cfg or {}).get('douyin_cookie') or '').strip())
        if has_runtime and has_cookie:
            return {
                'key': 'douyin',
                'label': '抖音采集（F2 + Cookie）',
                'status': 'ok',
                'summary': 'F2 运行环境就绪，已保存本机 Cookie',
                'hint': '',
                'has_runtime': True,
                'has_cookie': True,
            }
        if not has_runtime:
            return {
                'key': 'douyin',
                'label': '抖音采集（F2 + Cookie）',
                'status': 'warn',
                'summary': '尚未安装独立抖音采集环境（.venv-accounts）',
                'hint': '如需同步抖音主页，请运行 webapp/setup_accounts.ps1 安装 F2 依赖',
                'has_runtime': False,
                'has_cookie': has_cookie,
            }
        return {
            'key': 'douyin',
            'label': '抖音采集（F2 + Cookie）',
            'status': 'warn',
            'summary': 'F2 环境已就绪，尚未粘贴抖音登录 Cookie',
            'hint': '在下方「抖音」区块粘贴浏览器 Cookie 并点击保存后即可刷新抖音账号',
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
