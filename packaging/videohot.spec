# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir spec for VideoHot native Windows desktop client."""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
WEBAPP = ROOT / "webapp"
ICON = ROOT / "packaging" / "icon.ico"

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
    (str(WEBAPP / "start_wx_channel.ps1"), "webapp"),
    (str(WEBAPP / "config.example.json"), "webapp"),
    (str(WEBAPP / "js"), "webapp/js"),
    (str(ROOT / "scripts"), "scripts"),
    (str(ROOT / "references"), "references"),
]
if ICON.is_file():
    datas.append((str(ICON), "packaging"))

for pkg in ("webview", "pythonnet", "clr_loader", "f2", "playwright", "yt_dlp_ejs"):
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
    "vca_batch",
    "mcp_server",
    "providers",
    "providers.base",
    "providers.channels",
    "providers.douyin",
    "pystray._win32",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "clr",
    "pythonnet",
    "clr_loader",
    "bottle",
    "proxy_tools",
    "pysrt",
]

for pkg in ("yt_dlp", "yt_dlp_ejs", "f2", "playwright", "clr_loader", "pythonnet"):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "desktop_app.py")],
    pathex=[str(ROOT), str(WEBAPP)],
    binaries=[],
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
