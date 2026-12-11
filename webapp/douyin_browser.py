"""Playwright-backed Douyin web fetcher.

Uses the local Chrome/Edge browser via Playwright so Douyin's own frontend JS
generates valid Argus / UIFID signatures for /aweme/v1/web/aweme/post/.
"""
import asyncio
import random
import re
import time
from urllib.parse import parse_qs, unquote, urlparse

from sync_policy import PagePolicy

DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)


def parse_cookie_header(raw_cookie: str) -> list[dict]:
    """Parse a raw HTTP Cookie header string into Playwright cookie dicts."""
    text = str(raw_cookie or '').strip()
    if text.lower().startswith('cookie:'):
        text = text.split(':', 1)[1].strip()
    text = re.sub(r'[\r\n]+', '', text)
    dedup = {}
    for part in text.split(';'):
        part = part.strip()
        if not part or '=' not in part:
            continue
        name, value = part.split('=', 1)
        name = name.strip()
        value = value.strip()
        if not name:
            continue
        dedup[name] = value
    return [
        {'name': name, 'value': value, 'domain': '.douyin.com', 'path': '/'}
        for name, value in dedup.items()
    ]


def inspect_cookie_meta(raw_cookie: str) -> dict:
    """Return non-sensitive session metadata from a Douyin Cookie header."""
    cookies = {c['name']: c['value'] for c in parse_cookie_header(raw_cookie)}
    has_session = any(bool(cookies.get(k)) for k in ('sessionid', 'sessionid_ss', 'sid_tt'))
    sid_guard_expired = False
    sid_guard_expires_at = None
    raw_guard = unquote(cookies.get('sid_guard', ''))
    parts = raw_guard.split('|')
    if len(parts) >= 3:
        try:
            created = int(parts[1])
            ttl = int(parts[2])
            sid_guard_expires_at = created + ttl
            sid_guard_expired = sid_guard_expires_at < time.time()
        except (TypeError, ValueError):
            pass
    return {
        'cookie_count': len(cookies),
        'has_session': has_session,
        'sid_guard_expired': sid_guard_expired,
        'sid_guard_expires_at': sid_guard_expires_at,
    }


def _pick_avatar(user: dict) -> str:
    if not isinstance(user, dict):
        return ''
    for key in ('avatar_thumb', 'avatar_medium', 'avatar_larger'):
        urls = (user.get(key) or {}).get('url_list') or []
        if urls:
            return str(urls[0])
    return ''


async def _launch_chromium(pw):
    last_exc = None
    launch_args = ['--disable-blink-features=AutomationControlled']
    for channel in ('chrome', 'msedge', None):
        kwargs = {'headless': True, 'args': launch_args}
        if channel:
            kwargs['channel'] = channel
        try:
            return await pw.chromium.launch(**kwargs)
        except Exception as exc:
            last_exc = exc
    raise ValueError(
        '无法启动本机浏览器（Chrome / Edge）进行抖音采集，请确认已安装 Chrome 或 Edge 浏览器'
    ) from last_exc


async def _inspect_page_state(page) -> dict:
    try:
        return await page.evaluate(
            """() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) {
                        return false;
                    }
                    const r = el.getBoundingClientRect();
                    return r.width > 40 && r.height > 40;
                };
                const text = (document.body && document.body.innerText) ? document.body.innerText : '';
                const captchaNodes = document.querySelectorAll(
                    '.secsdk-captcha-drag-wrapper, #captcha_container, [class*="captcha-verify"], [id*="captcha-verify"]'
                );
                const hasVisibleCaptcha = [...captchaNodes].some(isVisible)
                    || /请完成下列验证|拖动滑块拼图/.test(text);
                const hasLoginModal = /登录后免费畅享|扫码登录|登录后查看更多/.test(text);
                const hasGuestCard = /看更多最新作品/.test(text);
                const noMore = /暂时没有更多了/.test(text);
                const c = document.querySelector('.route-scroll-container') || document.scrollingElement;
                return {
                    has_captcha: hasVisibleCaptcha,
                    has_login_wall: hasLoginModal || hasGuestCard,
                    no_more: noMore,
                    scroll_top: c ? c.scrollTop : 0,
                    scroll_height: c ? c.scrollHeight : 0,
                    client_height: c ? c.clientHeight : 0,
                };
            }"""
        )
    except Exception:
        return {
            'has_captcha': False,
            'has_login_wall': False,
            'no_more': False,
            'scroll_top': 0,
            'scroll_height': 0,
            'client_height': 0,
        }


async def _scroll_page(page):
    try:
        await page.evaluate(
            """() => {
                const containers = [
                    document.querySelector('.route-scroll-container'),
                    document.scrollingElement,
                ].filter(Boolean);
                for (const c of containers) {
                    c.scrollTop = c.scrollHeight;
                    c.dispatchEvent(new Event('scroll', { bubbles: true }));
                }
                window.scrollTo(0, document.body.scrollHeight);
            }"""
        )
        await page.mouse.move(700, 520)
        await page.mouse.wheel(0, 1800)
    except Exception:
        pass


class DouyinBrowserSession:
    """Reusable headless Chrome/Edge Playwright session for Douyin web pages."""

    def __init__(self, raw_cookie: str):
        self.raw_cookie = str(raw_cookie or '').strip()
        self.meta = inspect_cookie_meta(self.raw_cookie)
        self._pw_cm = None
        self._pw = None
        self._browser = None
        self._context = None

    async def __aenter__(self):
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ValueError('抖音采集环境缺少 Playwright，请重新运行 webapp/setup_accounts.ps1') from exc
        cookies = parse_cookie_header(self.raw_cookie)
        if not cookies:
            raise ValueError('需要有效的抖音登录 Cookie')
        self._pw_cm = async_playwright()
        self._pw = await self._pw_cm.__aenter__()
        self._browser = await _launch_chromium(self._pw)
        self._context = await self._browser.new_context(
            viewport={'width': 1366, 'height': 900},
            locale='zh-CN',
            user_agent=DEFAULT_UA,
        )
        await self._context.add_cookies(cookies)

        async def _route_filter(route):
            req = route.request
            if req.resource_type in ('media', 'font'):
                await route.abort()
            else:
                await route.continue_()

        await self._context.route('**/*', _route_filter)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if self._context is not None:
                await self._context.close()
        finally:
            try:
                if self._browser is not None:
                    await self._browser.close()
            finally:
                if self._pw_cm is not None:
                    await self._pw_cm.__aexit__(exc_type, exc, tb)

    async def fetch_profile(self, uid: str) -> dict:
        page = await self._context.new_page()
        profile_user = {}
        first_author = {}
        got_event = asyncio.Event()

        async def on_resp(resp):
            nonlocal profile_user, first_author
            url = resp.url
            if '/aweme/v1/web/user/profile/other/' in url:
                try:
                    data = await resp.json()
                    if isinstance(data, dict) and not data.get('status_code', 0) and data.get('user'):
                        profile_user = data['user']
                        if profile_user.get('nickname'):
                            got_event.set()
                except Exception:
                    pass
            elif '/aweme/v1/web/aweme/post/' in url:
                qs = parse_qs(urlparse(url).query)
                if (qs.get('sec_user_id') or [''])[0] != uid:
                    return
                try:
                    data = await resp.json()
                    for item in (data.get('aweme_list') or []):
                        author = item.get('author') or item.get('user_info') or {}
                        if author.get('nickname'):
                            first_author = author
                            got_event.set()
                            break
                except Exception:
                    pass

        page.on('response', on_resp)
        try:
            await page.goto(f'https://www.douyin.com/user/{uid}', wait_until='domcontentloaded', timeout=25000)
            try:
                await asyncio.wait_for(got_event.wait(), timeout=18)
            except asyncio.TimeoutError:
                pass
            if not profile_user and not first_author:
                state = await _inspect_page_state(page)
                if state['has_captcha']:
                    raise ValueError('抖音触发了安全验证，请先在电脑浏览器打开 douyin.com 完成验证后重试')
                raise ValueError('未能读取到抖音账号昵称，请检查 Cookie 是否有效或主页链接是否正确')
            user = profile_user or first_author
            nickname = str(user.get('nickname') or first_author.get('nickname') or '').strip()
            if not nickname:
                raise ValueError('未能读取到抖音账号昵称，请检查 Cookie 是否有效后重试')
            avatar = _pick_avatar(profile_user) or _pick_avatar(first_author)
            return {
                'ok': True,
                'remote_id': uid,
                'source': f'https://www.douyin.com/user/{uid}',
                'name': nickname,
                'avatar': avatar,
                'unique_id': str(profile_user.get('unique_id') or '').strip(),
                'follower_count': profile_user.get('follower_count'),
                'aweme_count': profile_user.get('aweme_count'),
            }
        finally:
            await page.close()

    async def test_cookie(self, uid: str) -> dict:
        page = await self._context.new_page()
        post_result = None
        profile_ok = False
        post_event = asyncio.Event()

        async def on_resp(resp):
            nonlocal post_result, profile_ok
            url = resp.url
            if '/aweme/v1/web/user/profile/other/' in url:
                try:
                    data = await resp.json()
                    if isinstance(data, dict) and not data.get('status_code', 0) and (data.get('user') or {}).get('nickname'):
                        profile_ok = True
                except Exception:
                    pass
            elif '/aweme/v1/web/aweme/post/' in url:
                qs = parse_qs(urlparse(url).query)
                if (qs.get('sec_user_id') or [''])[0] != uid:
                    return
                try:
                    data = await resp.json()
                    if isinstance(data, dict) and not data.get('status_code', 0) and isinstance(data.get('aweme_list'), list):
                        post_result = data
                        post_event.set()
                except Exception:
                    pass

        page.on('response', on_resp)
        try:
            await page.goto(f'https://www.douyin.com/user/{uid}', wait_until='domcontentloaded', timeout=25000)
            try:
                await asyncio.wait_for(post_event.wait(), timeout=20)
            except asyncio.TimeoutError:
                pass
            # Let modal/login state finish rendering briefly
            await asyncio.sleep(1.5)
            state = await _inspect_page_state(page)
            if state['has_captcha']:
                raise ValueError('抖音触发了安全验证，请先在电脑浏览器打开 douyin.com 完成验证后再重新检测')
            if post_result is None:
                if profile_ok:
                    raise ValueError('浏览器模式已识别账号名，但未能拉取到作品列表，请重新登录抖音并复制完整 Cookie 后保存')
                raise ValueError('当前 Cookie 已失效或无效，请按下方步骤重新登录抖音并复制完整 Cookie 保存')
            if state['has_login_wall'] or self.meta['sid_guard_expired'] or not self.meta['has_session']:
                raise ValueError(
                    '当前 Cookie 的登录态已过期或缺少登录凭证（页面要求重新登录，仅能看首页少量作品无法翻页），'
                    '请在浏览器重新登录抖音并复制最新完整 Cookie 后覆盖保存'
                )
            return {
                'ok': True,
                'valid': True,
                'engine': 'playwright',
                'count': len(post_result.get('aweme_list') or []),
            }
        finally:
            await page.close()

    async def fetch_account(self, uid: str, cfg: dict, emit=None) -> dict:
        policy = PagePolicy(
            cfg.get('mode', 'incremental'),
            cfg.get('known_ids', []),
            cfg.get('max_pages'),
            cfg.get('stop_after_known', 6),
        )
        page = await self._context.new_page()
        page_queue = asyncio.Queue()
        seen_cursors = set()

        async def on_resp(resp):
            url = resp.url
            if '/aweme/v1/web/aweme/post/' not in url:
                return
            qs = parse_qs(urlparse(url).query)
            if (qs.get('sec_user_id') or [''])[0] != uid:
                return
            req_cursor = (qs.get('max_cursor') or ['0'])[0]
            try:
                data = await resp.json()
            except Exception:
                return
            if not isinstance(data, dict) or data.get('status_code', 0) or not isinstance(data.get('aweme_list'), list):
                return
            if req_cursor in seen_cursors:
                return
            seen_cursors.add(req_cursor)
            await page_queue.put(data)

        page.on('response', on_resp)
        items, seen = [], set()
        try:
            await page.goto(f'https://www.douyin.com/user/{uid}', wait_until='domcontentloaded', timeout=25000)
            for page_num in range(1, policy.limit + 1):
                raw = None
                if page_num == 1:
                    try:
                        raw = await asyncio.wait_for(page_queue.get(), timeout=20)
                    except asyncio.TimeoutError:
                        state = await _inspect_page_state(page)
                        if state['has_captcha']:
                            raise ValueError('抖音触发了安全验证，请先在电脑浏览器打开 douyin.com 完成验证后重试')
                        if state['has_login_wall'] or self.meta['sid_guard_expired']:
                            raise ValueError('抖音 Cookie 登录态已过期，请按指引重新登录抖音并更新 Cookie')
                        raise ValueError('抖音没有返回有效作品数据，请检查 Cookie 或网络连接后重试')
                else:
                    # Wait briefly for page render then scroll to trigger next batch
                    deadline = time.monotonic() + 14.0
                    while time.monotonic() < deadline:
                        await _scroll_page(page)
                        try:
                            raw = await asyncio.wait_for(page_queue.get(), timeout=1.6)
                            break
                        except asyncio.TimeoutError:
                            state = await _inspect_page_state(page)
                            if state['no_more']:
                                return {'items': items, 'exhausted': True}
                            if state['has_captcha']:
                                raise ValueError('同步过程中抖音触发安全验证，已保留已获取作品，请稍后重试')
                    if raw is None:
                        state = await _inspect_page_state(page)
                        if state['no_more']:
                            return {'items': items, 'exhausted': True}
                        if state['has_login_wall'] or self.meta['sid_guard_expired']:
                            raise ValueError('抖音 Cookie 登录态已过期，仅获取到首页部分作品，请更新 Cookie 后重试')
                        return {'items': items, 'exhausted': False, 'limited': True}

                batch = raw['aweme_list']
                if not batch and raw.get('has_more'):
                    raise ValueError('平台仍有后续分页但返回空列表')
                fresh_items = []
                fresh_ids = []
                for item in batch:
                    wid = str(item.get('aweme_id') or '')
                    if not wid or wid in seen:
                        continue
                    seen.add(wid)
                    fresh_ids.append(wid)
                    fresh_items.append(item)
                if emit and fresh_items:
                    emit({'id': cfg.get('id'), 'page_items': fresh_items})
                elif not emit:
                    items.extend(fresh_items)
                if not raw.get('has_more'):
                    return {'items': items, 'exhausted': True}
                if policy.stop(fresh_ids) or (
                    page_num == policy.limit and (cfg.get('max_pages') or policy.mode == 'recent')
                ):
                    return {'items': items, 'exhausted': False, 'limited': True}
                if page_num < policy.limit:
                    await asyncio.sleep(random.uniform(0.7, 1.3))
            return {'items': items, 'exhausted': False, 'limited': True}
        finally:
            await page.close()
