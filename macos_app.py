"""Cocoa window, menu bar, and process lifetime for the VideoHot macOS desktop client.

Combines native macOS window lifecycle (hide-on-close, Dock reopen, single-instance
flock, Chinese Cocoa menu bar, fast loopback bind) with clean shutdown hooks for
the built-in macOS WeChat Channels helper.
"""
from __future__ import annotations

import fcntl
import socket
import subprocess
import time
import webbrowser
from pathlib import Path

import app_paths
from app_meta import APP_DISPLAY_NAME


def local_server(app, port: int):
    from werkzeug.serving import make_server

    # HTTPServer.server_bind() reverse-resolves the loopback address. On macOS
    # that can block for a full DNS timeout. Werkzeug duplicates the open fd.
    with socket.create_server(("127.0.0.1", port)) as listener:
        return make_server("127.0.0.1", port, app, threaded=True, fd=listener.fileno())


def lock_instance(data_dir: Path, focus):
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "desktop.lock"
    handle = path.open("a+", encoding="ascii")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        # The first launch may still be starting its HTTP server and window.
        for _ in range(100):
            try:
                port_txt = path.read_text(encoding="ascii").strip()
            except OSError:
                port_txt = ""
            if port_txt.isdigit() and focus(int(port_txt)):
                return None
            time.sleep(0.1)
        raise RuntimeError("VideoHot 已在运行，但主窗口未响应")
    handle.truncate(0)
    return handle


def _stop_wx_helper_action() -> None:
    try:
        import accounts as _accounts
        _accounts.stop_wx_helper()
    except Exception:
        pass


def run(state: dict, url: str, port: int, instance, show_window, shutdown) -> None:
    import AppKit
    import webview
    from PyObjCTools import AppHelper
    from webview.menu import Menu, MenuAction

    class VideoHotDelegate(AppKit.NSObject):
        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
            show_window()
            return True

        def applicationShouldTerminate_(self, app):
            # Let webview.start() return so the server, ASR worker, and Channels proxy restore cleanly.
            AppHelper.callAfter(shutdown)
            return AppKit.NSTerminateCancel

        def applicationSupportsSecureRestorableState_(self, app):
            return True

    delegate = VideoHotDelegate.alloc().init()
    AppKit.NSApplication.sharedApplication()
    screen = AppKit.NSScreen.mainScreen().visibleFrame().size
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.settings["ALLOW_DOWNLOADS"] = True
    win = webview.create_window(
        APP_DISPLAY_NAME,
        url,
        width=min(1440, int(screen.width * 0.93)),
        height=min(940, int(screen.height * 0.90)),
        min_size=(800, 540),
        text_select=True,
        background_color="#090b10",
    )
    state["window"] = win

    def configure_window():
        AppKit.NSApp.setDelegate_(delegate)
        try:
            win.native.setFrameAutosaveName_("VideoHotMainWindow")
        except Exception:
            pass
        view_menu = AppKit.NSMenu.alloc().initWithTitle_("窗口")
        menu_item = AppKit.NSApp.mainMenu().addItemWithTitle_action_keyEquivalent_("窗口", None, "")
        menu_item.setSubmenu_(view_menu)
        view_menu.addItemWithTitle_action_keyEquivalent_("最小化", "performMiniaturize:", "m")
        view_menu.addItemWithTitle_action_keyEquivalent_("关闭窗口", "performClose:", "w")
        if instance is not None:
            try:
                instance.seek(0)
                instance.truncate(0)
                instance.write(str(port))
                instance.flush()
            except OSError:
                pass

    def hide_on_close():
        if not state["quitting"]:
            win.hide()
            return False
        return True

    win.events.shown += lambda: AppHelper.callAfter(configure_window)
    win.events.closing += hide_on_close

    data = app_paths.data_dir()
    menu = [
        Menu(
            "__app__",
            [
                MenuAction("显示主窗口", show_window),
                MenuAction("在浏览器中打开", lambda: webbrowser.open(url)),
                MenuAction("打开数据目录", lambda: subprocess.Popen(["/usr/bin/open", str(data)])),
                MenuAction("停止视频号助手并恢复代理", _stop_wx_helper_action),
            ],
        )
    ]
    labels = {
        "about": "关于",
        "services": "服务",
        "view": "显示",
        "edit": "编辑",
        "hide": "隐藏",
        "hideOthers": "隐藏其他应用",
        "showAll": "全部显示",
        "quit": "退出",
        "fullscreen": "进入全屏",
        "cut": "剪切",
        "copy": "复制",
        "paste": "粘贴",
        "selectAll": "全选",
    }
    webview.start(
        gui="cocoa",
        private_mode=False,
        storage_path=str(data / "webview-cache"),
        menu=menu,
        localization={"cocoa.menu." + k: v for k, v in labels.items()},
    )
