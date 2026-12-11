#!/usr/bin/env python3
"""Native Windows desktop client + system tray launcher for VideoHot.

- Opens a frameless Edge WebView2 desktop window (via pywebview) with unified
  Orca-style integrated titlebar, native Windows 11 rounded corners, Aero Snap
  dragging, and 8-direction native edge resizing.
- Minimizes cleanly to the Windows system tray (via pystray) so radar/ASR jobs
  keep running in the background.
- Single-instance guard brings the existing window to front instead of colliding.
- Supports `--douyin-worker` sub-mode so frozen PyInstaller builds can run Douyin
  sync without a separate Python environment.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def _install_silent_subprocess_defaults() -> None:
    """Prevent console-window flashes from child CLI tools (ffmpeg/node/playwright) in GUI builds."""
    if not sys.platform.startswith("win"):
        return
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    detached_process = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    gui_exes = {"explorer.exe", "msedge.exe", "chrome.exe", "notepad.exe"}
    orig_init = subprocess.Popen.__init__

    def _silent_popen_init(self, args, *pargs, **kwargs):
        flags = int(kwargs.get("creationflags") or 0)
        if not (flags & (create_new_console | detached_process)):
            first = ""
            if isinstance(args, (list, tuple)) and args:
                first = str(args[0]).strip('"').lower()
            elif isinstance(args, str):
                first = args.strip().split(" ")[0].strip('"').lower()
            if Path(first).name not in gui_exes:
                kwargs["creationflags"] = flags | create_no_window
                if kwargs.get("startupinfo") is None:
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = 0  # SW_HIDE
                    kwargs["startupinfo"] = si
        return orig_init(self, args, *pargs, **kwargs)

    subprocess.Popen.__init__ = _silent_popen_init  # type: ignore[assignment]


_install_silent_subprocess_defaults()

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)).resolve()
WEBAPP = ROOT / "webapp"
for p in (str(ROOT), str(WEBAPP)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _run_douyin_worker() -> int:
    """Headless worker entry point used by accounts.py in frozen builds."""
    try:
        import douyin_fetch
        douyin_fetch.main()
        return 0
    except Exception as exc:
        try:
            print(
                json.dumps(
                    {"error": f"抖音采集进程异常: {exc}", "error_type": type(exc).__name__},
                    ensure_ascii=False,
                ),
                flush=True,
            )
        except Exception:
            pass
        return 1


if "--douyin-worker" in sys.argv:
    raise SystemExit(_run_douyin_worker())


import app_paths  # noqa: E402
app_paths.inject_bundled_path()

from app_meta import APP_DISPLAY_NAME, APP_NAME, APP_VERSION  # noqa: E402

_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2
_HIT_MAP = {
    "w": 10,   # HTLEFT
    "e": 11,   # HTRIGHT
    "n": 12,   # HTTOP
    "nw": 13,  # HTTOPLEFT
    "ne": 14,  # HTTOPRIGHT
    "s": 15,   # HTBOTTOM
    "sw": 16,  # HTBOTTOMLEFT
    "se": 17,  # HTBOTTOMRIGHT
}


def _set_win11_corners(hwnd: int, rounded: bool = True) -> None:
    if not sys.platform.startswith("win") or not hwnd:
        return
    try:
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33; DWMWCP_ROUND = 2, DWMWCP_DONOTROUND = 1
        pref = ctypes.c_int(2 if rounded else 1)
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dwm.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwm(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


def _acquire_single_instance_mutex(name: str = "Local\\VideoHotSingleInstance"):
    if not sys.platform.startswith("win"):
        return None, False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    already_exists = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    return handle, already_exists


def _ping_existing_instance(port: int) -> bool:
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/app/focus",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _pick_port(preferred: int = 7800) -> int:
    for port in (preferred, *range(preferred + 1, preferred + 25)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _load_tray_image():
    from PIL import Image, ImageDraw

    ico_path = ROOT / "packaging" / "icon.ico"
    if ico_path.is_file():
        try:
            return Image.open(ico_path)
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(13, 18, 30, 255), outline=(59, 130, 246, 255), width=3)
    draw.ellipse((14, 14, 50, 50), outline=(96, 181, 255, 190), width=2)
    draw.line((32, 32, 46, 18), fill=(147, 197, 253, 255), width=3)
    draw.ellipse((28, 28, 36, 36), fill=(59, 130, 246, 255))
    return img


def _open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _initial_window_size(default_w: int = 1200, default_h: int = 760) -> tuple[int, int]:
    """Use crisp 1200x760 default, clamped to the primary monitor working area."""
    if sys.platform.startswith("win"):
        try:
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                work_w = max(960, int(rect.right - rect.left) - 48)
                work_h = max(640, int(rect.bottom - rect.top) - 48)
                return min(default_w, work_w), min(default_h, work_h)
        except Exception:
            pass
    return default_w, default_h


def _launch_edge_app_fallback(url: str) -> bool:
    """Launch frameless Chromium/Edge app window if pywebview is unavailable."""
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            subprocess.Popen([str(exe), f"--app={url}"])
            return True
    webbrowser.open(url)
    return False


class _DesktopWindowApi:
    """JS-callable native window controls for the unified frameless desktop titlebar."""

    def __init__(self, state: dict, shutdown_cb):
        self._state = state
        self._shutdown = shutdown_cb

    def _native(self):
        win = self._state.get("window")
        return getattr(win, "native", None) if win is not None else None

    def _sync_maximized_bounds(self, native) -> None:
        if not sys.platform.startswith("win") or native is None:
            return
        try:
            import System.Drawing as Drawing
            import System.Windows.Forms as WinForms

            scr = WinForms.Screen.FromControl(native)
            wa = scr.WorkingArea
            sb = scr.Bounds
            native.MaximizedBounds = Drawing.Rectangle(
                wa.X - sb.X, wa.Y - sb.Y, wa.Width, wa.Height
            )
        except Exception:
            pass

    def _begin_invoke(self, fn) -> bool:
        native = self._native()
        if native is None:
            return False
        try:
            from System import Action

            if native.InvokeRequired:
                native.BeginInvoke(Action(fn))
            else:
                fn()
            return True
        except Exception:
            return False

    def _invoke_sync(self, fn):
        native = self._native()
        if native is None:
            return None
        box = {"val": None}

        def _wrapped():
            box["val"] = fn()

        try:
            from System import Action

            if native.InvokeRequired:
                native.Invoke(Action(_wrapped))
            else:
                _wrapped()
            return box["val"]
        except Exception:
            return None

    def is_desktop(self) -> bool:
        return True

    def is_maximized(self) -> bool:
        if not sys.platform.startswith("win"):
            return False

        def _check():
            native = self._native()
            if native is None:
                return False
            import System.Windows.Forms as WinForms

            return native.WindowState == WinForms.FormWindowState.Maximized

        return bool(self._invoke_sync(_check))

    def minimize(self) -> bool:
        win = self._state.get("window")
        if win is not None:
            try:
                win.minimize()
                return True
            except Exception:
                pass
        return False

    def toggle_maximize(self) -> bool:
        if not sys.platform.startswith("win"):
            win = self._state.get("window")
            if win is not None:
                win.maximize()
            return True

        def _toggle():
            native = self._native()
            if native is None:
                return False
            import System.Windows.Forms as WinForms

            hwnd = native.Handle.ToInt32()
            if native.WindowState == WinForms.FormWindowState.Maximized:
                native.WindowState = WinForms.FormWindowState.Normal
                _set_win11_corners(hwnd, True)
                return False
            self._sync_maximized_bounds(native)
            native.WindowState = WinForms.FormWindowState.Maximized
            _set_win11_corners(hwnd, False)
            return True

        return bool(self._invoke_sync(_toggle))

    def close(self) -> bool:
        win = self._state.get("window")
        if self._state.get("tray_ready") and win is not None:
            try:
                win.hide()
                return True
            except Exception:
                pass
        threading.Thread(target=self._shutdown, daemon=True).start()
        return True

    def quit_app(self) -> bool:
        threading.Thread(target=self._shutdown, daemon=True).start()
        return True

    def start_drag(self) -> bool:
        if not sys.platform.startswith("win"):
            return False

        def _do():
            native = self._native()
            if native is None:
                return
            self._sync_maximized_bounds(native)
            hwnd = native.Handle.ToInt32()
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)

        return self._begin_invoke(_do)

    def start_resize(self, direction: str) -> bool:
        if not sys.platform.startswith("win"):
            return False
        ht = _HIT_MAP.get(str(direction or "").lower())
        if not ht:
            return False

        def _do():
            native = self._native()
            if native is None:
                return
            import System.Windows.Forms as WinForms

            if native.WindowState == WinForms.FormWindowState.Maximized:
                return
            hwnd = native.Handle.ToInt32()
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, ht, 0)

        return self._begin_invoke(_do)

    def set_theme(self, theme: str) -> bool:
        if not sys.platform.startswith("win"):
            return False
        color_hex = "#f5f7fb" if str(theme).lower() == "light" else "#090b10"

        def _apply():
            native = self._native()
            if native is None:
                return
            from System.Drawing import ColorTranslator

            native.BackColor = ColorTranslator.FromHtml(color_hex)

        return self._begin_invoke(_apply)


def main() -> int:
    preferred_port = int(os.environ.get("VCA_PORT", "7800"))
    mutex_name = os.environ.get("VCA_MUTEX_NAME", "Local\\VideoHotSingleInstance")
    _mutex, already_running = _acquire_single_instance_mutex(mutex_name)
    if already_running:
        if _ping_existing_instance(preferred_port):
            return 0
        _launch_edge_app_fallback(f"http://127.0.0.1:{preferred_port}/")
        return 0

    port = _pick_port(preferred_port)
    os.environ["VCA_PORT"] = str(port)

    import server  # noqa: E402
    from werkzeug.serving import make_server  # noqa: E402

    server.PORT = port
    httpd = make_server("127.0.0.1", port, server.app, threaded=True)
    srv_thread = threading.Thread(target=httpd.serve_forever, name="vca-http", daemon=True)
    srv_thread.start()

    base_url = f"http://127.0.0.1:{port}/"
    _wait_ready(f"http://127.0.0.1:{port}/api/app/info", timeout=15.0)

    state = {"window": None, "tray": None, "quitting": False, "tray_ready": False}

    def show_window():
        win = state["window"]
        if win is not None:
            try:
                win.show()
                win.restore()
            except Exception:
                pass
        else:
            _launch_edge_app_fallback(base_url)

    def shutdown_all():
        if state["quitting"]:
            return
        state["quitting"] = True
        try:
            import asr_worker
            asr_worker.WORKER.stop()
        except Exception:
            pass
        win = state["window"]
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        tray = state["tray"]
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            httpd.shutdown()
        except Exception:
            pass

    server.set_desktop_focus_callback(show_window)
    server.set_desktop_quit_callback(shutdown_all)

    if "--server-only" in sys.argv:
        try:
            while not state["quitting"]:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            shutdown_all()
        return 0

    # Start Windows System Tray icon if pystray + Pillow are available
    tray_ready = False
    try:
        import pystray

        menu = pystray.Menu(
            pystray.MenuItem("打开主窗口", lambda icon, item: show_window(), default=True),
            pystray.MenuItem("在浏览器中打开", lambda icon, item: webbrowser.open(base_url)),
            pystray.MenuItem("打开数据目录", lambda icon, item: _open_folder(app_paths.data_dir())),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f"退出 {APP_NAME}", lambda icon, item: shutdown_all()),
        )
        tray_icon = pystray.Icon(
            "videohot",
            _load_tray_image(),
            f"{APP_DISPLAY_NAME} v{APP_VERSION}",
            menu,
        )
        state["tray"] = tray_icon
        threading.Thread(target=tray_icon.run, name="vca-tray", daemon=True).start()
        tray_ready = True
        state["tray_ready"] = True
    except Exception:
        tray_ready = False
        state["tray_ready"] = False

    # Prefer native frameless Edge WebView2 desktop window via pywebview
    use_browser_only = "--browser" in sys.argv or os.environ.get("VCA_BROWSER_MODE") == "1"
    if not use_browser_only:
        try:
            import webview

            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
            webview.settings["ALLOW_DOWNLOADS"] = True

            window_api = _DesktopWindowApi(state, shutdown_all)
            init_w, init_h = _initial_window_size()
            win = webview.create_window(
                APP_DISPLAY_NAME,
                base_url,
                width=init_w,
                height=init_h,
                min_size=(960, 640),
                frameless=True,
                easy_drag=False,
                shadow=True,
                text_select=True,
                background_color="#090b10",
                js_api=window_api,
            )
            state["window"] = win

            def on_shown():
                native = getattr(win, "native", None)
                if native is not None and sys.platform.startswith("win"):
                    try:
                        window_api._sync_maximized_bounds(native)
                        _set_win11_corners(native.Handle.ToInt32(), True)
                    except Exception:
                        pass

            def on_maximized():
                native = getattr(win, "native", None)
                if native is not None and sys.platform.startswith("win"):
                    try:
                        _set_win11_corners(native.Handle.ToInt32(), False)
                    except Exception:
                        pass
                try:
                    win.evaluate_js("window.__vcaDesktopState && window.__vcaDesktopState({maximized:true})")
                except Exception:
                    pass

            def on_restored():
                native = getattr(win, "native", None)
                if native is not None and sys.platform.startswith("win"):
                    try:
                        _set_win11_corners(native.Handle.ToInt32(), True)
                    except Exception:
                        pass
                try:
                    win.evaluate_js("window.__vcaDesktopState && window.__vcaDesktopState({maximized:false})")
                except Exception:
                    pass

            def on_closing():
                if not state["quitting"] and tray_ready:
                    try:
                        win.hide()
                    except Exception:
                        pass
                    return False  # Minimize to tray instead of killing background jobs
                return True

            win.events.shown += on_shown
            win.events.maximized += on_maximized
            win.events.restored += on_restored
            win.events.closing += on_closing
            gui_backend = "edgechromium" if sys.platform.startswith("win") else None
            storage_path = app_paths.data_dir() / "webview-cache"
            storage_path.mkdir(parents=True, exist_ok=True)
            webview.start(
                gui=gui_backend,
                private_mode=False,
                storage_path=str(storage_path),
            )
            shutdown_all()
            return 0
        except Exception as exc:
            try:
                import traceback
                log_path = app_paths.data_dir() / "desktop.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"[webview fallback] {exc}\n{traceback.format_exc()}\n")
            except Exception:
                pass

    # Fallback: frameless Edge/Chrome app window + tray loop
    _launch_edge_app_fallback(base_url)
    try:
        while not state["quitting"]:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
