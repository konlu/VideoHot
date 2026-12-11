"""Base PlatformProvider plugin interface for video-copy-analyzer.

To add a new platform (e.g. Xiaohongshu, Bilibili, YouTube, or a third-party API):
1. Subclass PlatformProvider and implement check_health, fetch_works, and extract_media_candidates.
2. Call register_provider(YourProvider()) in providers/__init__.py.
"""
from abc import ABC, abstractmethod


class PlatformProvider(ABC):
    platform: str = ''
    label: str = ''

    @abstractmethod
    def check_health(self, cfg: dict) -> dict:
        """Return {'status': 'ok'|'warn'|'error', 'summary': str, 'hint': str, ...}."""

    @abstractmethod
    def fetch_works(self, account: dict, cfg: dict, mode: str, known_ids: set,
                    max_pages, on_page) -> dict:
        """Stream pages of raw platform items to on_page(items) -> should_stop: bool.

        Returns {'exhausted': bool, 'pages': int}.
        """

    @abstractmethod
    def extract_media_candidates(self, item: dict, cfg: dict) -> dict:
        """Return {'captions': [...], 'audio': [...], 'video': [...], 'low_spec': ...}."""
