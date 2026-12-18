"""Run F2 in its own environment. Stdout carries only JSON page/account events."""
import asyncio
import contextlib
import errno
import json
import os
import random
import re
import socket
import ssl
import sys
import tempfile
from urllib.parse import urlparse

from sync_policy import PagePolicy

_DOUYIN_URL_RE = re.compile(r'https?://(?:www\.|m\.|v\.)?douyin\.com/[^\s"\'<>]+', re.I)
_SEC_UID_RE = re.compile(r'/user/([^/?#]+)')
_FETCH_FAILED_MSG = '抖音采集失败，请检查 Cookie、主页链接和平台访问状态。'
_LOCAL_FS_ERRNOS = {errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOSPC}
_NETWORK_ERRORS = (ConnectionError, TimeoutError, socket.gaierror, socket.herror, ssl.SSLError)


def enter_writable_dir() -> str:
    """F2 creates ./logs on import. Apps launched from Finder start in `/` and Windows installs
    may start in Program Files, both read-only, so run the worker from the writable data dir."""
    try:
        import app_paths
        os.chdir(app_paths.data_dir())
    except Exception:
        with contextlib.suppress(OSError):
            os.chdir(tempfile.gettempdir())
    return os.getcwd()


def failure_message(exc: BaseException) -> str:
    """Local file-system errors (read-only dir, no permission, disk full) are not Cookie problems."""
    if isinstance(exc, OSError) and not isinstance(exc, _NETWORK_ERRORS) and exc.errno in _LOCAL_FS_ERRNOS:
        return f'抖音采集进程无法写入本地文件（{exc}），请检查软件数据目录的权限和磁盘空间后重试；这与 Cookie 和主页链接无关。'
    return _FETCH_FAILED_MSG


def extract_douyin_url(text: str) -> str:
    raw = str(text or '').strip()
    if not raw:
        raise ValueError('请提供抖音账号主页链接')
    match = _DOUYIN_URL_RE.search(raw)
    url = match.group(0) if match else raw
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if host not in ('www.douyin.com', 'douyin.com', 'm.douyin.com', 'v.douyin.com'):
        raise ValueError('请粘贴抖音账号主页链接（如 https://www.douyin.com/user/MS4… 或 https://v.douyin.com/…）')
    return url


async def resolve_sec_user_id(url_or_text: str) -> str:
    url = extract_douyin_url(url_or_text)
    parsed = urlparse(url)
    found = _SEC_UID_RE.search(parsed.path or '')
    if found:
        return found.group(1)
    from f2.apps.douyin.utils import SecUserIdFetcher
    sec_uid = await asyncio.wait_for(SecUserIdFetcher.get_sec_user_id(url), timeout=15)
    sec_uid = str(sec_uid or '').strip()
    if not sec_uid or not re.match(r'^MS4[\w.-]+$', sec_uid):
        raise ValueError('需要抖音账号主页链接（暂不支持单条视频链接），请确认链接指向创作者主页')
    return sec_uid


def _pick_avatar(user: dict) -> str:
    if not isinstance(user, dict):
        return ''
    for key in ('avatar_thumb', 'avatar_medium', 'avatar_larger'):
        urls = (user.get(key) or {}).get('url_list') or []
        if urls:
            return str(urls[0])
    return ''


async def fetch_profile(crawler, cfg):
    from f2.apps.douyin.model import UserPost, UserProfile
    uid = await resolve_sec_user_id(cfg.get('url', ''))
    user = {}
    try:
        raw = await asyncio.wait_for(
            crawler.fetch_user_profile(UserProfile(sec_user_id=uid)), timeout=20
        )
        if isinstance(raw, dict) and not raw.get('status_code', 0):
            user = raw.get('user') or {}
    except Exception:
        user = {}

    nickname = str(user.get('nickname') or '').strip()
    avatar = _pick_avatar(user)
    if not nickname:
        raw_post = await asyncio.wait_for(
            crawler.fetch_user_post(UserPost(sec_user_id=uid, max_cursor=0, count=5)), timeout=25
        )
        if not isinstance(raw_post, dict) or raw_post.get('status_code', 0) or not isinstance(raw_post.get('aweme_list'), list):
            raise ValueError('抖音没有返回有效账号信息，请检查 Cookie 是否有效或主页链接是否正确')
        for item in raw_post.get('aweme_list') or []:
            author = item.get('author') or item.get('user_info') or {}
            nickname = str(author.get('nickname') or '').strip()
            avatar = avatar or _pick_avatar(author)
            if nickname:
                break
    if not nickname:
        raise ValueError('未能读取到抖音账号昵称，请检查 Cookie 是否有效后重试')
    return {
        'ok': True,
        'remote_id': uid,
        'source': f'https://www.douyin.com/user/{uid}',
        'name': nickname,
        'avatar': avatar,
        'unique_id': str(user.get('unique_id') or '').strip(),
        'follower_count': user.get('follower_count'),
        'aweme_count': user.get('aweme_count'),
    }


async def test_cookie_health(crawler, cfg):
    from f2.apps.douyin.model import UserPost, UserProfile
    uid = await resolve_sec_user_id(cfg.get('url', ''))
    profile_ok = False
    try:
        raw_profile = await asyncio.wait_for(
            crawler.fetch_user_profile(UserProfile(sec_user_id=uid)), timeout=15
        )
        profile_ok = bool(isinstance(raw_profile, dict) and not raw_profile.get('status_code', 0)
                          and (raw_profile.get('user') or {}).get('nickname'))
    except Exception:
        profile_ok = False
    try:
        raw_post = await asyncio.wait_for(
            crawler.fetch_user_post(UserPost(sec_user_id=uid, max_cursor=0, count=5)), timeout=20
        )
        if isinstance(raw_post, dict) and not raw_post.get('status_code', 0) and isinstance(raw_post.get('aweme_list'), list):
            return {'ok': True, 'valid': True}
    except Exception:
        pass
    if profile_ok:
        raise ValueError('当前 Cookie 已部分失效（能识别账号名，但无法拉取作品列表），请按下方步骤重新登录抖音并复制完整 Cookie 覆盖保存')
    raise ValueError('当前 Cookie 已失效或无效，请按下方步骤重新登录抖音并复制完整 Cookie 保存')


async def fetch_account(crawler, model, cfg, emit):
    uid = await resolve_sec_user_id(cfg['url'])
    policy = PagePolicy(cfg.get('mode','incremental'), cfg.get('known_ids',[]),
                        cfg.get('max_pages'), cfg.get('stop_after_known',6))
    items, cursor, cursors, seen = [], 0, set(), set()
    for page in range(1, policy.limit+1):
        for attempt in range(3):
            try:
                raw = await asyncio.wait_for(crawler.fetch_user_post(
                    model(sec_user_id=uid,max_cursor=cursor,count=20)), timeout=35)
                if not isinstance(raw,dict) or raw.get('status_code',0) or not isinstance(raw.get('aweme_list'),list):
                    raise ValueError('抖音没有返回有效作品数据，请检查平台访问状态')
                break
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(2**attempt + random.uniform(.8,1.2))
        batch = raw['aweme_list']
        if not batch and raw.get('has_more'):
            raise ValueError('平台仍有后续分页但返回空列表')
        ids = list(dict.fromkeys(str(x['aweme_id']) for x in batch if x.get('aweme_id')))
        fresh = [wid for wid in ids if wid not in seen]
        if batch and not fresh:
            raise ValueError('平台重复返回相同作品')
        seen.update(fresh)
        if emit and batch:
            emit({'id':cfg.get('id'), 'page_items':batch})
        elif not emit:
            items.extend(batch)
        if not raw.get('has_more'):
            return {'items':items,'exhausted':True}
        if policy.stop(fresh) or (page == policy.limit and (cfg.get('max_pages') or policy.mode == 'recent')):
            return {'items':items,'exhausted':False,'limited':True}
        cursor = raw.get('max_cursor')
        if cursor is None or cursor in cursors:
            raise ValueError('分页标记重复')
        cursors.add(cursor)
        if page < policy.limit:
            await asyncio.sleep(random.uniform(.8,1.2))
    raise ValueError('超过分页上限')


async def _fetch_profile_fast(cfg):
    from f2.apps.douyin.crawler import DouyinCrawler
    from f2.apps.douyin.model import UserProfile
    uid = await resolve_sec_user_id(cfg.get('url', ''))
    options = {'cookie': cfg['cookie'], 'timeout': 15, 'max_retries': 1, 'headers': {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
        'Referer': 'https://www.douyin.com/'}}
    async with DouyinCrawler(options) as crawler:
        raw = await asyncio.wait_for(
            crawler.fetch_user_profile(UserProfile(sec_user_id=uid)), timeout=15
        )
    if not isinstance(raw, dict) or raw.get('status_code', 0):
        return None
    user = raw.get('user') or {}
    nickname = str(user.get('nickname') or '').strip()
    if not nickname:
        return None
    return {
        'ok': True,
        'remote_id': uid,
        'source': f'https://www.douyin.com/user/{uid}',
        'name': nickname,
        'avatar': _pick_avatar(user),
        'unique_id': str(user.get('unique_id') or '').strip(),
        'follower_count': user.get('follower_count'),
        'aweme_count': user.get('aweme_count'),
    }


async def fetch(cfg, emit=None):
    if cfg.get('action') == 'resolve_url':
        uid = await resolve_sec_user_id(cfg.get('url', ''))
        return {'ok': True, 'remote_id': uid, 'source': f'https://www.douyin.com/user/{uid}'}
    if not cfg.get('cookie'):
        raise ValueError('需要抖音登录 Cookie')

    action = cfg.get('action')
    if action == 'profile':
        try:
            fast = await _fetch_profile_fast(cfg)
            if fast:
                return fast
        except Exception:
            pass
        from douyin_browser import DouyinBrowserSession
        uid = await resolve_sec_user_id(cfg.get('url', ''))
        async with DouyinBrowserSession(cfg['cookie']) as session:
            return await session.fetch_profile(uid)

    from douyin_browser import DouyinBrowserSession
    async with DouyinBrowserSession(cfg['cookie']) as session:
        if action == 'test_cookie':
            uid = await resolve_sec_user_id(cfg.get('url', ''))
            return await session.test_cookie(uid)
        if 'accounts' not in cfg:
            uid = await resolve_sec_user_id(cfg.get('url', ''))
            return await session.fetch_account(uid, cfg, emit)
        results = []
        for idx, account in enumerate(cfg['accounts']):
            if idx > 0:
                await asyncio.sleep(random.uniform(1.0, 2.0))
            try:
                uid = await resolve_sec_user_id(account.get('url', ''))
                result = await session.fetch_account(uid, account, emit)
            except BrokenPipeError:
                raise
            except ValueError as exc:
                result = {'error': str(exc)}
            except Exception as exc:
                result = {'error': failure_message(exc)}
            event = {'id': account['id'], 'done': True, **result}
            if emit:
                event.pop('items', None)
                emit(event)
            else:
                results.append(event)
        return {'accounts': results}


def main() -> None:
    enter_writable_dir()
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8')
            except Exception:
                pass
    cfg = json.loads(sys.stdin.read())
    output = sys.stdout

    def emit(data):
        print(json.dumps(data, ensure_ascii=False), file=output, flush=True)

    try:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                result = asyncio.run(fetch(cfg, emit if cfg.get('stream') else None))
        except BrokenPipeError:
            raise
        except ValueError as exc:
            result = {'error': str(exc), 'error_type': type(exc).__name__}
        except Exception as exc:
            result = {'error': failure_message(exc), 'error_type': type(exc).__name__}
        if cfg.get('stream') and not result.get('error'):
            result = {'done': True, 'exhausted': result.get('exhausted', False)}
        emit(result)
    except BrokenPipeError:
        with open(os.devnull, 'w') as sink:
            os.dup2(sink.fileno(), output.fileno())


if __name__ == '__main__':
    main()
