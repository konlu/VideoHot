"""In-app GitHub Releases update checker, SHA256-verified downloader, and Windows installer launcher."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests

import app_meta
import app_paths

CHECK_TTL_SECONDS = 12 * 3600
REQUEST_TIMEOUT = 15
DOWNLOAD_CHUNK_SIZE = 128 * 1024
ALLOWED_DOWNLOAD_HOSTS = {
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
}

_LOCK = threading.Lock()
_QUIT_CALLBACK: Callable[[], None] | None = None
_STATE: dict = {
    "state": "idle",  # idle | downloading | verifying | ready | installing | error
    "stage": "",
    "progress": 0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "speed_bps": 0,
    "version": "",
    "asset_name": "",
    "file_path": "",
    "sha256": "",
    "sha256_verified": False,
    "error": "",
    "install_mode": "source",
}


def set_quit_callback(cb: Callable[[], None] | None) -> None:
    global _QUIT_CALLBACK
    _QUIT_CALLBACK = cb


def install_mode() -> str:
    if app_paths.is_frozen():
        if sys.platform == 'darwin':
            return 'macos'
        if app_paths.is_portable_mode():
            return "portable"
        if sys.platform.startswith("win"):
            return "installer"
    return "source"


def _cache_path() -> Path:
    return app_paths.data_dir() / "update-check.json"


def _updates_dir() -> Path:
    d = app_paths.data_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_cache() -> dict:
    p = _cache_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_cache(data: dict) -> None:
    p = _cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def parse_version(raw: str) -> tuple[tuple[int, ...], int, str]:
    """Parse semver-like version string ('v1.0.1', '1.2.0-rc.1') for reliable ordering.

    Returns (numeric_parts, is_stable_flag, prerelease_tag) where stable (1) > prerelease (0).
    """
    s = str(raw or "").strip()
    if s.lower().startswith("v"):
        s = s[1:]
    main, _, pre = s.partition("-")
    nums = tuple(int(m) for m in re.findall(r"\d+", main)) or (0,)
    # Pad to at least 3 components so 1.2 == 1.2.0
    if len(nums) < 3:
        nums = nums + (0,) * (3 - len(nums))
    return (nums, 0 if pre else 1, pre.lower())


def is_newer_version(latest: str, current: str) -> bool:
    if not latest or not current:
        return False
    return parse_version(latest) > parse_version(current)


def is_allowed_github_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host in ALLOWED_DOWNLOAD_HOSTS:
        return True
    return host.endswith(".githubusercontent.com")


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse standard SHA256SUMS.txt lines ('<64-hex>  <filename>')."""
    out: dict[str, str] = {}
    for line in str(text or "").lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if m:
            digest = m.group(1).lower()
            name = Path(m.group(2).strip()).name
            out[name] = digest
            out[name.lower()] = digest
    return out


def _pick_release_assets(release: dict, mode: str) -> tuple[dict | None, dict | None]:
    assets = release.get("assets") or []
    checksum_asset = None
    setup_asset = None
    portable_asset = None
    mac_zip = None
    mac_dmg = None
    arch = platform.machine().lower()
    mac_zip_suffix = f"-macos-{arch}.zip" if mode == "macos" else ""
    mac_dmg_suffix = f"-macos-{arch}.dmg" if mode == "macos" else ""

    for item in assets:
        name = str(item.get("name") or "")
        low = name.lower()
        if low in ("sha256sums.txt", "sha256sums"):
            checksum_asset = item
        elif mac_zip_suffix and low.endswith(mac_zip_suffix):
            mac_zip = item
        elif mac_dmg_suffix and low.endswith(mac_dmg_suffix):
            mac_dmg = item
        elif low.endswith("-setup.exe") or (low.endswith(".exe") and "setup" in low):
            setup_asset = item
        elif low.endswith(".zip") and "portable" in low:
            portable_asset = item

    if mode == "macos":
        return (mac_zip or mac_dmg), checksum_asset
    target = portable_asset if mode == "portable" else (setup_asset or portable_asset)
    return target, checksum_asset


def _extract_asset_digest(asset: dict | None) -> str:
    if not isinstance(asset, dict):
        return ""
    raw = str(asset.get("digest") or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw[7:]
    return raw if re.fullmatch(r"[0-9a-f]{64}", raw) else ""


def _build_check_payload(release: dict, *, cached: bool, checked_at: float, skipped_version: str) -> dict:
    current = app_meta.APP_VERSION
    tag = str(release.get("tag_name") or "").strip()
    latest = tag.lstrip("vV")
    mode = install_mode()
    target, checksum_asset = _pick_release_assets(release, mode)
    has_update = is_newer_version(latest, current) and (mode == "source" or target is not None)

    return {
        "ok": True,
        "repo": app_meta.GITHUB_REPO,
        "current_version": current,
        "latest_version": latest,
        "tag_name": tag,
        "has_update": has_update,
        "skipped": bool(has_update and skipped_version and parse_version(skipped_version) == parse_version(latest)),
        "skipped_version": skipped_version,
        "release_name": str(release.get("name") or tag or f"v{latest}"),
        "release_url": str(release.get("html_url") or (f"https://github.com/{app_meta.GITHUB_REPO}/releases/latest" if app_meta.GITHUB_REPO else "")),
        "published_at": str(release.get("published_at") or ""),
        "notes": str(release.get("body") or "").strip(),
        "asset_name": str(target.get("name") or "") if target else "",
        "asset_url": str(target.get("browser_download_url") or "") if target else "",
        "asset_size": int(target.get("size") or 0) if target else 0,
        "checksum_url": str(checksum_asset.get("browser_download_url") or "") if checksum_asset else "",
        "expected_sha256": _extract_asset_digest(target),
        "install_mode": mode,
        "checked_at": checked_at,
        "cached": cached,
    }


def check_for_updates(*, force: bool = False) -> dict:
    repo = str(app_meta.GITHUB_REPO or "").strip()
    cache = _read_cache()
    skipped_version = str(cache.get("skipped_version") or "").strip()

    if not repo:
        return {
            "ok": True,
            "configured": False,
            "current_version": app_meta.APP_VERSION,
            "latest_version": app_meta.APP_VERSION,
            "has_update": False,
            "skipped": False,
            "install_mode": install_mode(),
            "notes": "",
            "release_url": "",
            "cached": True,
        }

    now = time.time()
    cached_rel = cache.get("release")
    checked_at = float(cache.get("checked_at") or 0)
    if not force and isinstance(cached_rel, dict) and (now - checked_at) < CHECK_TTL_SECONDS:
        payload = _build_check_payload(cached_rel, cached=True, checked_at=checked_at, skipped_version=skipped_version)
        payload["configured"] = True
        return payload

    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{app_meta.APP_NAME}/{app_meta.APP_VERSION}",
    }
    try:
        resp = requests.get(api_url, headers=headers, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 404:
            return {
                "ok": True,
                "configured": True,
                "current_version": app_meta.APP_VERSION,
                "latest_version": app_meta.APP_VERSION,
                "has_update": False,
                "skipped": False,
                "install_mode": install_mode(),
                "release_url": f"https://github.com/{repo}/releases",
                "notes": "",
                "checked_at": now,
                "cached": False,
            }
        resp.raise_for_status()
        release = resp.json()
        if not isinstance(release, dict):
            raise ValueError("GitHub Releases 返回格式异常")
    except Exception as exc:
        if isinstance(cached_rel, dict) and not force:
            payload = _build_check_payload(cached_rel, cached=True, checked_at=checked_at, skipped_version=skipped_version)
            payload["configured"] = True
            payload["warning"] = str(exc)
            return payload
        return {
            "ok": False,
            "configured": True,
            "current_version": app_meta.APP_VERSION,
            "has_update": False,
            "install_mode": install_mode(),
            "error": f"检查更新失败：{exc}",
        }

    cache["release"] = release
    cache["checked_at"] = now
    _write_cache(cache)
    payload = _build_check_payload(release, cached=False, checked_at=now, skipped_version=skipped_version)
    payload["configured"] = True
    return payload


def set_skipped_version(version: str) -> dict:
    v = str(version or "").strip().lstrip("vV")
    cache = _read_cache()
    cache["skipped_version"] = v
    _write_cache(cache)
    return {"ok": True, "skipped_version": v}


def get_status() -> dict:
    with _LOCK:
        snap = dict(_STATE)
    snap["ok"] = True
    snap["current_version"] = app_meta.APP_VERSION
    snap["install_mode"] = install_mode()
    return snap


def _set_state(**fields) -> None:
    with _LOCK:
        _STATE.update(fields)


def _fetch_expected_sha256(asset_name: str, checksum_url: str, fallback_digest: str) -> str:
    if checksum_url and is_allowed_github_url(checksum_url):
        try:
            resp = requests.get(
                checksum_url,
                headers={"User-Agent": f"{app_meta.APP_NAME}/{app_meta.APP_VERSION}"},
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            sums = parse_sha256sums(resp.text)
            hit = sums.get(asset_name) or sums.get(asset_name.lower())
            if hit:
                return hit
        except Exception:
            if fallback_digest:
                return fallback_digest
            raise
    return fallback_digest


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(DOWNLOAD_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _launch_installer_and_quit(installer_path: Path) -> None:
    if not installer_path.is_file():
        raise FileNotFoundError(f"找不到已下载的安装包：{installer_path}")

    mode = install_mode()
    if mode == "macos":
        subprocess.Popen(["/usr/bin/open", "-R", str(installer_path)])
        _set_state(state="ready", stage="macOS 更新包已校验完成，已在 Finder 中定位")
        return
    if mode == "portable":
        if sys.platform.startswith("win"):
            import media_store
            media_store.reveal_in_explorer(installer_path)
        _set_state(state="ready", stage="便携版压缩包已校验完成，已在文件管理器中定位")
        return

    if not sys.platform.startswith("win"):
        raise RuntimeError("自动安装仅支持 Windows 客户端")

    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    si = subprocess.STARTUPINFO()
    si.dwFlags = 0

    subprocess.Popen(
        [
            str(installer_path),
            "/SILENT",
            "/CLOSEAPPLICATIONS",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
        ],
        cwd=str(installer_path.parent),
        creationflags=creation_flags,
        startupinfo=si,
        close_fds=True,
    )
    _set_state(
        state="installing",
        stage="校验通过，已启动安装程序并正在退出旧版客户端…",
        progress=100,
    )

    def _trigger_quit():
        cb = _QUIT_CALLBACK
        if callable(cb):
            try:
                cb()
                return
            except Exception:
                pass
        os._exit(0)

    threading.Timer(0.8, _trigger_quit).start()


def _download_worker(info: dict, auto_install: bool) -> None:
    asset_name = str(info.get("asset_name") or "").strip()
    asset_url = str(info.get("asset_url") or "").strip()
    checksum_url = str(info.get("checksum_url") or "").strip()
    fallback_digest = str(info.get("expected_sha256") or "").strip().lower()
    version = str(info.get("latest_version") or "").strip()
    declared_size = int(info.get("asset_size") or 0)
    mode = install_mode()

    if not asset_name or not asset_url:
        _set_state(state="error", stage="更新失败", error="当前发布页未找到适用于本机的更新包")
        return
    if not is_allowed_github_url(asset_url):
        _set_state(state="error", stage="安全拦截", error="下载地址不在受信任的 GitHub 域名白名单中")
        return

    safe_name = Path(asset_name).name
    final_path = _updates_dir() / safe_name
    part_path = _updates_dir() / f"{safe_name}.part"

    try:
        _set_state(
            state="downloading",
            stage="正在读取 SHA256SUMS.txt 校验清单…",
            progress=0,
            downloaded_bytes=0,
            total_bytes=declared_size,
            speed_bps=0,
            version=version,
            asset_name=safe_name,
            file_path="",
            sha256="",
            sha256_verified=False,
            error="",
            install_mode=mode,
        )
        expected_sha256 = _fetch_expected_sha256(safe_name, checksum_url, fallback_digest)
        if not expected_sha256:
            raise RuntimeError("未能获取官方 SHA256SUMS.txt 校验值，已取消更新以保障安全")

        # Reuse already-downloaded file if its SHA256 matches
        if final_path.is_file():
            _set_state(state="verifying", stage="检测到已下载安装包，正在校验 SHA256…")
            existing_hash = _sha256_file(final_path)
            if hmac.compare_digest(existing_hash, expected_sha256):
                size_now = final_path.stat().st_size
                _set_state(
                    state="ready",
                    stage="SHA256 校验通过，准备安装…",
                    progress=100,
                    downloaded_bytes=size_now,
                    total_bytes=size_now,
                    file_path=str(final_path),
                    sha256=existing_hash,
                    sha256_verified=True,
                )
                if auto_install:
                    _launch_installer_and_quit(final_path)
                return
            final_path.unlink(missing_ok=True)

        _set_state(state="downloading", stage=f"正在后台下载 {safe_name}…")
        hasher = hashlib.sha256()
        downloaded = 0
        started = time.monotonic()
        last_tick = started

        with requests.get(
            asset_url,
            headers={"User-Agent": f"{app_meta.APP_NAME}/{app_meta.APP_VERSION}"},
            stream=True,
            timeout=(REQUEST_TIMEOUT, 60),
        ) as resp:
            resp.raise_for_status()
            if not is_allowed_github_url(resp.url):
                raise RuntimeError("下载重定向到了非 GitHub 域名，已中止更新")
            total = int(resp.headers.get("Content-Length") or declared_size or 0)
            _set_state(total_bytes=total)

            with part_path.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if now - last_tick >= 0.15 or (total and downloaded >= total):
                        elapsed = max(0.05, now - started)
                        speed = int(downloaded / elapsed)
                        pct = min(99, int(downloaded * 100 / total)) if total > 0 else 0
                        _set_state(
                            downloaded_bytes=downloaded,
                            total_bytes=total,
                            speed_bps=speed,
                            progress=pct,
                        )
                        last_tick = now

        _set_state(
            state="verifying",
            stage="下载完成，正在核对 SHA256SUMS.txt 签名…",
            downloaded_bytes=downloaded,
            progress=99,
        )
        actual_sha256 = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_sha256, expected_sha256):
            part_path.unlink(missing_ok=True)
            raise RuntimeError("安装包 SHA256 校验未通过，文件可能已损坏，已自动删除，请重试")

        part_path.replace(final_path)
        _set_state(
            state="ready",
            stage="SHA256 校验通过，安装包已就绪",
            progress=100,
            downloaded_bytes=downloaded,
            total_bytes=downloaded,
            file_path=str(final_path),
            sha256=actual_sha256,
            sha256_verified=True,
        )
        if auto_install:
            _launch_installer_and_quit(final_path)
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        _set_state(state="error", stage="更新失败", error=str(exc))


def start_download(*, auto_install: bool = True) -> dict:
    with _LOCK:
        if _STATE["state"] in ("downloading", "verifying", "installing"):
            return get_status()

    info = check_for_updates(force=True)
    if not info.get("ok"):
        return {"ok": False, "error": info.get("error") or "无法获取最新版本信息"}
    if not info.get("has_update"):
        return {"ok": False, "error": f"当前已是最新版本 v{app_meta.APP_VERSION}"}
    if not info.get("asset_url"):
        return {"ok": False, "error": "最新 Release 尚未附带适用于本机的更新包"}

    mode = install_mode()
    if mode == "source":
        return {
            "ok": False,
            "error": "当前为源码开发运行模式，请通过 git pull 更新，或前往 Releases 下载安装版",
            "release_url": info.get("release_url") or "",
        }

    t = threading.Thread(
        target=_download_worker,
        args=(info, bool(auto_install)),
        name="videohot-updater",
        daemon=True,
    )
    t.start()
    return get_status()


def trigger_install() -> dict:
    with _LOCK:
        st = dict(_STATE)
    if st["state"] != "ready" or not st.get("sha256_verified") or not st.get("file_path"):
        return {"ok": False, "error": "尚未准备好已校验的安装包"}
    try:
        _launch_installer_and_quit(Path(st["file_path"]))
        return get_status()
    except Exception as exc:
        _set_state(state="error", stage="启动安装程序失败", error=str(exc))
        return {"ok": False, "error": str(exc)}
