# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir spec for VideoHot desktop client (Windows & macOS)."""
import os
import re
import runpy
import subprocess
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
WEBAPP = ROOT / "webapp"
IS_MAC = sys.platform == "darwin"
ICON = ROOT / "packaging" / "icon.ico"
binaries = []

sys.path.insert(0, str(WEBAPP))
from app_meta import APP_DISPLAY_NAME, APP_NAME, APP_VERSION, GITHUB_REPO

VERSION = os.environ.get("VIDEOHOT_VERSION") or APP_VERSION
VERSION_INFO = None
if not IS_MAC:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )
    _nums = [int(n) for n in re.findall(r"\d+", VERSION)[:4]]
    VERSION_TUPLE = tuple(_nums + [0] * (4 - len(_nums)))
    VERSION_INFO = VSVersionInfo(
        ffi=FixedFileInfo(filevers=VERSION_TUPLE, prodvers=VERSION_TUPLE),
        kids=[
            StringFileInfo([StringTable("080404b0", [
                StringStruct("CompanyName", "VideoHot Open Source"),
                StringStruct("FileDescription", f"{APP_DISPLAY_NAME} 视频号/抖音内容分析桌面客户端"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", APP_NAME),
                StringStruct("LegalCopyright", "Copyright (c) 2026 konlu. MIT License."),
                StringStruct("OriginalFilename", f"{APP_NAME}.exe"),
                StringStruct("ProductName", APP_DISPLAY_NAME),
                StringStruct("ProductVersion", VERSION),
                StringStruct("Comments", f"https://github.com/{GITHUB_REPO}"),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
        ],
    )

datas = [
    (str(WEBAPP / "workspace.html"), "webapp"),
    (str(WEBAPP / "workspace.css"), "webapp"),
    (str(WEBAPP / "design.css"), "webapp"),
    (str(WEBAPP / "design.js"), "webapp"),
    (str(WEBAPP / "collector.css"), "webapp"),
    (str(WEBAPP / "integration.js"), "webapp"),
    (str(WEBAPP / "motion.js"), "webapp"),
    (str(WEBAPP / "brand.svg"), "webapp"),
    (str(WEBAPP / "asr_daemon.mjs"), "webapp"),
    (str(WEBAPP / "config.example.json"), "webapp"),
    (str(WEBAPP / "js"), "webapp/js"),
    (str(WEBAPP / "wx_helper_assets"), "webapp/wx_helper_assets"),
    (str(ROOT / "scripts"), "scripts"),
    (str(ROOT / "references"), "references"),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "THIRD_PARTY_LICENSES.md"), "."),
]
if IS_MAC:
    ICON = Path(workpath) / "VideoHot.icns"
    icon_source = runpy.run_path(str(ROOT / "packaging" / "make_icon.py"))
    icon_source["render_icon"](512).save(ICON)

    node = Path(subprocess.check_output(["node", "-p", "process.execPath"], text=True).strip())
    binaries.append((str(node), "runtime/node"))
    node_license = node.parent.parent / "LICENSE"
    if node_license.is_file():
        datas.append((str(node_license), "runtime/node"))

    local_asr = ROOT / "tools" / "local-asr"
    datas.append((str(local_asr / "package.json"), "runtime/local-asr"))
    modules = local_asr / "node_modules"
    if not (modules / "sherpa-onnx-node").is_dir():
        raise SystemExit("Run npm ci --prefix tools/local-asr before building.")
    for package in modules.iterdir():
        if not package.name.startswith("."):
            datas.append((str(package), f"runtime/local-asr/node_modules/{package.name}"))

    if models_dir := os.environ.get("VCA_BUILD_MODELS_DIR"):
        datas.append((str(Path(models_dir).expanduser().resolve()), "runtime/models"))
elif ICON.is_file():
    datas.append((str(ICON), "packaging"))

platform_packages = () if IS_MAC else ("pythonnet", "clr_loader")
for pkg in ("webview", "f2", "playwright", "yt_dlp_ejs", *platform_packages):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

hiddenimports = [
    "app_meta",
    "app_paths",
    "server",
    "accounts",
    "analytics",
    "asr_worker",
    "channels_intel",
    "commerce_ai",
    "douyin_browser",
    "douyin_fetch",
    "env_setup",
    "job_runner",
    "library_assets",
    "library_db",
    "llm",
    "local_asr",
    "media_store",
    "notes",
    "radar_scheduler",
    "sync_policy",
    "transcripts",
    "updater",
    "macos_app",
    "wx_helper_macos",
    "vca_batch",
    "wechat_finder",
    "win_process",
    "wx_launch",
    "mcp_server",
    "providers",
    "providers.base",
    "providers.channels",
    "providers.douyin",
    "bottle",
    "proxy_tools",
    "pysrt",
]
if IS_MAC:
    hiddenimports += ["webview.platforms.cocoa"]
else:
    hiddenimports += [
        "pystray._win32",
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "clr",
        "pythonnet",
        "clr_loader",
    ]

for pkg in ("yt_dlp", "yt_dlp_ejs", "f2", "playwright", *platform_packages):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "desktop_app.py")],
    pathex=[str(ROOT), str(WEBAPP)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "scipy", "pandas", "pytest",
        "torch", "torchvision", "torchaudio", "funasr", "modelscope",
        "whisper", "tensorflow", "onnxruntime", "IPython", "jupyter", "notebook",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VideoHot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    icon=str(ICON) if ICON.is_file() else None,
    version=VERSION_INFO,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="VideoHot",
)

if IS_MAC:
    app = BUNDLE(
        coll,
        name="VideoHot.app",
        icon=str(ICON) if ICON.is_file() else None,
        bundle_identifier="com.konlu.videohot",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": APP_DISPLAY_NAME,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
        },
    )
