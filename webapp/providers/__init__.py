"""Provider registry for pluggable video platforms."""
from .base import PlatformProvider
from .channels import ChannelsProvider
from .douyin import DouyinProvider

_REGISTRY: dict[str, PlatformProvider] = {}


def register_provider(provider: PlatformProvider) -> None:
    if not isinstance(provider, PlatformProvider) or not provider.platform:
        raise ValueError('Invalid PlatformProvider instance')
    _REGISTRY[provider.platform] = provider


def get_provider(platform: str) -> PlatformProvider:
    if platform not in _REGISTRY:
        raise KeyError(f'Unsupported platform provider: {platform}')
    return _REGISTRY[platform]


def list_providers() -> list[PlatformProvider]:
    return list(_REGISTRY.values())


register_provider(DouyinProvider())
register_provider(ChannelsProvider())

__all__ = [
    'PlatformProvider',
    'DouyinProvider',
    'ChannelsProvider',
    'register_provider',
    'get_provider',
    'list_providers',
]
