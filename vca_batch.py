#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vca_batch.py — 视频文案分析「采集层」批量脚本
==================================================
职责（确定性、可脚本化的部分）：
  1. 接收 1 条或多条视频链接（命令行参数 / _inbox/links.txt）
  2. 自动判别平台（抖音 / B站 / YouTube）
  3. 下载视频到「每视频一个独立文件夹」
  4. 提取字幕(SRT)：默认火山字幕 API；可用 --asr funasr 回退本地 FunASR
  5. 写入 meta.json，便于后续 AI 分析与 Obsidian 入库

不负责（交给 Cursor 里的 AI 分析层）：
  - 文字稿校正、三维度分析、结构化、合并成单篇 Obsidian 笔记

目录约定：
  ai视频相关/video-library/
    _inbox/links.txt          # 批量链接，一行一个
    _logs/                    # 运行日志
    <日期>_<平台>_<id>/        # 每个视频一个文件夹
      video.mp4
      subtitle.srt
      meta.json

用法：
  python vca_batch.py "https://v.douyin.com/xxxx/"            # 单条（默认火山）
  python vca_batch.py "url1" "url2" "url3"                     # 多条
  python vca_batch.py                                          # 读取 _inbox/links.txt
  python vca_batch.py --links D:/path/links.txt               # 指定链接文件
  python vca_batch.py --force "url"                            # 已存在也重新处理
  python vca_batch.py --asr funasr "url"                       # 强制本地 FunASR
"""

import sys
import os
import re
import json
import shutil
import argparse
import subprocess
import tempfile
import time
from datetime import datetime, timezone, timedelta

# ---- 让脚本自身在中文 Windows 终端也能正常输出 emoji/中文 ----
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)).resolve()  # repo or frozen bundle root
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

# 素材库根目录（大文件留本地，只在 Obsidian 笔记里链接）
if os.environ.get("VCA_LIB"):
    LIB = Path(os.environ["VCA_LIB"]).resolve()
elif getattr(sys, "frozen", False):
    try:
        sys.path.insert(0, str(ROOT / "webapp"))
        import app_paths as _app_paths
        LIB = _app_paths.video_library_dir()
    except Exception:
        LIB = (Path(sys.executable).resolve().parent / "data" / "video-library").resolve()
else:
    LIB = (ROOT.parent / "video-library").resolve()
INBOX = LIB / "_inbox"
LOGS = LIB / "_logs"

CN_TZ = timezone(timedelta(hours=8))


# ============================================================
# 环境：确保 ffmpeg 可用（找不到就尝试 winget 安装目录）
# ============================================================
def ensure_ffmpeg() -> bool:
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    # 在 winget 包目录与本机工具目录里找 ffmpeg
    candidates = list(Path(os.environ.get("LOCALAPPDATA", "")).glob(
        "Microsoft/WinGet/Packages/Gyan.FFmpeg*/**/bin"))
    candidates.append(Path.home() / ".agent-reach" / "tools" / "ffmpeg" / "bin")
    for bindir in candidates:
        if (bindir / "ffmpeg.exe").exists():
            os.environ["PATH"] = str(bindir) + os.pathsep + os.environ.get("PATH", "")
            if shutil.which("ffmpeg"):
                print(f"   (已自动定位 ffmpeg: {bindir})")
                return True
    return shutil.which("ffmpeg") is not None


# ============================================================
# 平台判别 & ID 提取
# ============================================================
def detect_platform(url: str) -> str:
    if re.search(r"douyin\.com", url):
        return "douyin"
    if re.search(r"bilibili\.com|b23\.tv", url):
        return "bilibili"
    if re.search(r"youtube\.com|youtu\.be", url):
        return "youtube"
    if re.search(r"xiaohongshu\.com|xhslink\.com", url):
        return "xiaohongshu"
    return "other"


# Windows 文件夹名非法字符
_ILLEGAL_FN = re.compile(r'[\\/:*?"<>|\r\n\t]')


def sanitize_title(title: str, max_len: int = 30) -> str:
    """清洗视频标题用于文件夹命名：去 #话题 标签、非法字符、空白，并截断长度。"""
    t = (title or "").strip()
    t = re.sub(r"#\S+", "", t)            # 去掉 #话题 标签
    t = _ILLEGAL_FN.sub("", t)            # 去掉 Windows 非法字符
    t = re.sub(r"\s+", "-", t.strip())    # 空白 → 连字符
    t = t.strip("-._ ")
    if len(t) > max_len:
        t = t[:max_len]
    return t.rstrip("-._ ")


def find_existing_folder(platform: str, vid: str):
    """按 平台+ID 查找已存在的素材文件夹（兼容旧命名和带标题后缀的新命名）。"""
    for pat in (f"*_{platform}_{vid}", f"*_{platform}_{vid}_*"):
        for p in sorted(LIB.glob(pat)):
            if p.is_dir():
                return p
    return None


def extract_id(url: str, platform: str) -> str:
    if platform == "bilibili":
        m = re.search(r"(BV[a-zA-Z0-9]{10})", url)
        if m:
            return m.group(1)
    if platform == "youtube":
        m = re.search(r"(?:v=|youtu\.be/)([a-zA-Z0-9_-]{11})", url)
        if m:
            return m.group(1)
    if platform == "douyin":
        m = re.search(r"/video/(\d+)", url) or re.search(r"modal_id=(\d+)", url)
        if m:
            return m.group(1)
        m = re.search(r"v\.douyin\.com/([A-Za-z0-9\-]+)", url)
        if m:
            return m.group(1).strip("/").replace("ig-", "")
    # 兜底：用链接尾段或哈希
    tail = re.sub(r"[^A-Za-z0-9]", "", url.rstrip("/").split("/")[-1])[-12:]
    return tail or hex(abs(hash(url)) & 0xFFFFFF)[2:]


# ============================================================
# 下载
# ============================================================
def download(url: str, platform: str, folder: Path) -> tuple:
    """下载视频。返回 (视频路径|None, 视频标题str)。"""
    video_path = folder / "video.mp4"
    if platform == "douyin":
        from download_douyin import download_douyin_video
        info = {}
        ok = download_douyin_video(url, str(video_path), info_out=info)
        title = (info.get("title") or "").strip()
        return (video_path if ok and video_path.exists() else None), title
    elif platform in ("bilibili", "youtube"):
        out_tmpl = str(folder / "video.%(ext)s")
        # 打包版的 sys.executable 是 VideoHot.exe，不认 `-m`，需走 desktop_app 的 worker 入口
        runner = ["--yt-dlp-worker"] if getattr(sys, "frozen", False) else ["-m", "yt_dlp"]
        cmd = [
            sys.executable, *runner,
            "--encoding", "utf-8",
            "-f", "bestvideo[height<=1080]+bestaudio/best[height<=1080]",
            "--merge-output-format", "mp4",
            "--no-playlist",
            "--write-info-json",
            "-o", out_tmpl, url,
        ]
        # YouTube 需要 JS 运行时解 n/sig 挑战，否则视频流返回 403；yt-dlp 默认只认 deno
        node = shutil.which("node")
        if platform == "youtube" and node:
            cmd[1 + len(runner):1 + len(runner)] = ["--js-runtimes", f"node:{node}"]
        # 无控制台的打包版没有可继承的 stdout，必须显式给管道
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding="utf-8", errors="replace")
        for line in (r.stdout or "").splitlines()[-15:]:
            print(f"   {line}")
        # 从 yt-dlp 的 info.json 里读标题（读完即删，保持目录干净）
        title = ""
        info_file = folder / "video.info.json"
        if info_file.exists():
            try:
                title = (json.loads(info_file.read_text(encoding="utf-8")).get("title") or "").strip()
            except Exception:
                pass
            try:
                info_file.unlink()
            except Exception:
                pass
        if r.returncode != 0:
            return None, title
        for ext in ("mp4", "mkv", "webm"):
            p = folder / f"video.{ext}"
            if p.exists():
                return p, title
        return None, title
    else:
        print(f"   ⚠️ 暂不支持的平台({platform})，跳过下载。小红书图文请用 AnyToCopy 工作流。")
        return None, ""


# ============================================================
# 转写引擎：默认火山字幕 API；FunASR 作显式备用
# ============================================================
# 可用环境变量 VCA_ASR_ENGINE=volcengine|funasr 覆盖默认
DEFAULT_ASR_ENGINE = os.environ.get("VCA_ASR_ENGINE", "volcengine").strip().lower() or "volcengine"
_ASR_ENGINE = DEFAULT_ASR_ENGINE
_MODEL = None

ENGINE_LABEL = {
    "coli": "本地 SenseVoice（coli）",
    "volcengine": "volcengine-video-caption",
    "funasr": "FunASR paraformer-zh",
}
ASR_ENGINES = tuple(ENGINE_LABEL)


def set_asr_engine(engine: str) -> str:
    """设置全局转写引擎，返回规范化后的名称。"""
    global _ASR_ENGINE
    eng = (engine or DEFAULT_ASR_ENGINE).strip().lower()
    if eng not in ASR_ENGINES:
        raise ValueError(f"不支持的 ASR 引擎: {engine}（可选 {' / '.join(ASR_ENGINES)}）")
    _ASR_ENGINE = eng
    return _ASR_ENGINE


def get_asr_engine() -> str:
    return _ASR_ENGINE


def get_model():
    global _MODEL
    if _MODEL is None:
        from funasr import AutoModel
        print("🔧 首次加载 FunASR 模型(paraformer-zh + VAD + 标点)...")
        _MODEL = AutoModel(
            model="paraformer-zh",
            vad_model="fsmn-vad",
            vad_kwargs={"max_single_segment_time": 60000},
            punc_model="ct-punc",
            disable_update=True,
        )
    return _MODEL


def transcribe_funasr(video_path: Path, srt_path: Path) -> int:
    """本地 FunASR 转写。返回字幕条数；0 表示失败/空。"""
    from extract_subtitle_funasr import (
        extract_audio, format_timestamp, _split_text_by_punctuation,
    )
    with tempfile.NamedTemporaryFile(suffix=".wav", dir=srt_path.parent, delete=False) as tmp:
        audio = tmp.name
    try:
        if not extract_audio(str(video_path), audio):
            return 0
        model = get_model()
        result = model.generate(input=audio, batch_size_s=300, cache={})

        count = 0
        with open(srt_path, "w", encoding="utf-8") as f:
            for res in result:
                text = (res.get("text") or "").strip()
                timestamps = res.get("timestamp", [])
                sentence_info = res.get("sentence_info", [])
                if sentence_info:
                    for sent in sentence_info:
                        st = (sent.get("text") or "").strip()
                        if st:
                            count += 1
                            start = format_timestamp(sent.get("start", 0) / 1000)
                            end = format_timestamp(sent.get("end", 0) / 1000)
                            f.write(f"{count}\n{start} --> {end}\n{st}\n\n")
                elif timestamps and text:
                    for sent in _split_text_by_punctuation(text, timestamps):
                        count += 1
                        start = format_timestamp(sent["start_ms"] / 1000)
                        end = format_timestamp(sent["end_ms"] / 1000)
                        f.write(f"{count}\n{start} --> {end}\n{sent['text']}\n\n")
                elif text:
                    count += 1
                    f.write(f"{count}\n00:00:00,000 --> 00:00:00,000\n{text}\n\n")
        return count
    finally:
        try:
            os.unlink(audio)
        except Exception:
            pass


def _run_volcengine(video_path: Path, srt_path: Path, folder: Path | None = None) -> int:
    """火山字幕 API 转写。失败抛异常（额度问题不静默降级）。"""
    from transcribe_volcengine import transcribe_to_srt as volc_transcribe
    raw = None
    if folder is not None:
        raw = folder / "volcengine-subtitle-raw.json"
    return volc_transcribe(video_path, srt_path, raw_json_path=raw)


def text_to_srt(text: str) -> str:
    paras = [p.strip() for p in str(text).replace('\r\n', '\n').split('\n') if p.strip()]
    return ''.join(f"{i}\n00:00:00,000 --> 00:00:00,000\n{p}\n\n" for i, p in enumerate(paras, 1))


def transcribe_coli(video_path: Path, srt_path: Path, folder: Path | None = None) -> tuple[int, str]:
    webapp = ROOT / 'webapp'
    if str(webapp) not in sys.path:
        sys.path.insert(0, str(webapp))
    import local_asr

    def progress(stage, percent=None, detail=''):
        extra = f' {percent:.0f}%' if isinstance(percent, (int, float)) else ''
        print(f'🎤 {stage}{extra}' + (f' · {detail}' if detail else ''), flush=True)

    text, label = local_asr.transcribe(
        video_path, folder or srt_path.parent, {'local_asr_engine': 'coli'}, progress)
    srt_path.write_text(text_to_srt(text), encoding='utf-8')
    return len([p for p in text.replace('\r\n', '\n').split('\n') if p.strip()]), label


def transcribe(video_path: Path, srt_path: Path, folder: Path | None = None,
               engine: str | None = None) -> tuple[int, str]:
    """
    按引擎转写。返回 (字幕条数, engine_label)。
    火山失败时抛异常，由上层写入 meta.error；不自动切 FunASR / coli。
    """
    eng = (engine or get_asr_engine()).strip().lower()
    if eng == "coli":
        return transcribe_coli(video_path, srt_path, folder=folder)
    if eng == "funasr":
        n = transcribe_funasr(video_path, srt_path)
        return n, ENGINE_LABEL["funasr"]
    if eng == "volcengine":
        n = _run_volcengine(video_path, srt_path, folder=folder)
        return n, ENGINE_LABEL["volcengine"]
    raise ValueError(f"不支持的 ASR 引擎: {eng}")


def get_duration(video_path: Path) -> float:
    try:
        cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)]
        out = subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
        return round(float(out), 1)
    except Exception:
        return 0.0


# ============================================================
# 处理单条（拆成两段：下载段 / 转写段，供流水线并行调度）
# ============================================================
def download_stage(url: str, force: bool = False) -> dict:
    """流水线·第一段（网络 IO 型，可多路并行）：
    定位/新建文件夹 → 下载 → 标题回填 + 目录重命名。
    返回 {"action": "transcribe"|"finished", "meta": ..., "folder": ..., "video_path": ...}
      · action=transcribe：下载成功，等待进入转写队列
      · action=finished  ：已跳过 / 下载失败，meta 即最终结果
    """
    url = url.strip()
    platform = detect_platform(url)
    vid = extract_id(url, platform)
    date = datetime.now(CN_TZ).strftime("%Y-%m-%d")
    # 先按 平台+ID 找旧文件夹（兼容带标题后缀的命名），找不到才新建
    existing = find_existing_folder(platform, vid)
    folder = existing or (LIB / f"{date}_{platform}_{vid}")

    meta = {
        "source_platform": platform,
        "source_url": url,
        "video_id": vid,
        "title": "",
        "author": "",
        "duration_sec": 0,
        "collected_time": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "category": "",
        "tags": [],
        "status": "pending",
        "asset_dir": folder.name,
        "video_path": "video.mp4",
        "subtitle_path": "subtitle.srt",
        "subtitle_engine": ENGINE_LABEL.get(get_asr_engine(), get_asr_engine()),
        "subtitle_lines": 0,
        "note_path": "",
        "error": "",
    }

    srt_path = folder / "subtitle.srt"
    meta_path = folder / "meta.json"

    if folder.exists() and srt_path.exists() and not force:
        print(f"⏭️  已存在，跳过：{folder.name}（加 --force 可重跑）")
        if meta_path.exists():
            try:
                old = json.loads(meta_path.read_text(encoding="utf-8"))
                return {"action": "finished", "meta": old, "folder": folder, "video_path": None}
            except Exception:
                pass
        meta["status"] = "skipped"
        return {"action": "finished", "meta": meta, "folder": folder, "video_path": None}

    folder.mkdir(parents=True, exist_ok=True)
    print(f"\n{'='*60}\n🎬 处理：{url}\n   平台={platform}  id={vid}\n   目录={folder}")

    # 1) 下载
    print("📥 [1/2] 下载视频...")
    video_path, raw_title = download(url, platform, folder)
    if not video_path:
        meta["status"] = "download_failed"
        meta["error"] = "下载失败"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print("❌ 下载失败")
        return {"action": "finished", "meta": meta, "folder": folder, "video_path": None}
    meta["duration_sec"] = get_duration(video_path)
    print(f"✅ 下载完成：{video_path.name}（{video_path.stat().st_size:,} bytes, {meta['duration_sec']}s）")

    # 1.5) 拿到标题 → 回填 meta + 文件夹名追加标题（便于人工辨认）
    if raw_title:
        if not meta.get("title"):
            meta["title"] = raw_title
        short = sanitize_title(raw_title)
        if short and short not in folder.name:
            new_folder = folder.with_name(f"{folder.name}_{short}")
            try:
                folder.rename(new_folder)
                folder = new_folder
                video_path = folder / video_path.name
                meta["asset_dir"] = folder.name
                print(f"📁 目录已重命名：{folder.name}")
            except Exception as re_err:
                print(f"⚠️ 目录重命名失败（不影响后续流程）：{re_err}")

    return {"action": "transcribe", "meta": meta, "folder": folder, "video_path": video_path}


def transcribe_stage(stage: dict) -> dict:
    """流水线·第二段（全局单路排队）：控制台默认 coli，可切 FunASR / 火山；写 meta.json。"""
    folder = stage["folder"]
    meta = stage["meta"]
    video_path = stage["video_path"]
    srt_path = folder / "subtitle.srt"
    meta_path = folder / "meta.json"
    eng = get_asr_engine()
    label = ENGINE_LABEL.get(eng, eng)

    print(f"🎤 [2/2] {label} 转写字幕...（{folder.name}）")
    try:
        lines, used_label = transcribe(video_path, srt_path, folder=folder, engine=eng)
    except Exception as e:
        meta["status"] = "transcribe_failed"
        meta["subtitle_engine"] = label
        meta["error"] = str(e)[:500]
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"❌ 字幕提取失败：{e}")
        return meta

    if lines <= 0:
        meta["status"] = "transcribe_failed"
        meta["subtitle_engine"] = used_label
        meta["error"] = "字幕提取失败（结果为空）"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print("❌ 字幕提取失败")
        return meta
    meta["subtitle_engine"] = used_label
    meta["subtitle_lines"] = lines
    meta["status"] = "extracted"   # 已提取字幕，等待 AI 分析
    meta["error"] = ""
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ 字幕完成：{lines} 条 → {srt_path.name}（{used_label}）")
    return meta


def process_one(url: str, force: bool = False) -> dict:
    """串行完整流程（命令行 / 单条重试用）：下载段 + 转写段。"""
    st = download_stage(url, force=force)
    if st["action"] == "transcribe":
        return transcribe_stage(st)
    return st["meta"]


# ============================================================
# 入口
# ============================================================
# 仅匹配 ASCII URL 字符，遇到中文/空格自动截断（兼容直接粘贴的整段分享文案）
_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")


def clean_link(line: str):
    """从一行文本里提取真正的链接。
    支持直接粘贴抖音/小红书等的整段分享文案（前后有多余文字）。
    返回干净 URL；无链接或为注释行返回 None。
    """
    line = (line or "").strip()
    if not line or line.startswith("#"):
        return None
    m = _URL_RE.search(line)
    if m:
        # 去掉结尾可能粘连的标点/括号
        return m.group(0).rstrip("，。！？、）)]】.,。")
    # 没有 http，但本身可能就是裸链接（极少见）→ 原样返回
    return line if "." in line else None


def collect_urls(args) -> list[str]:
    urls = []
    if args.urls:
        urls = list(args.urls)
    elif args.links:
        urls = Path(args.links).read_text(encoding="utf-8").splitlines()
    else:
        lf = INBOX / "links.txt"
        if lf.exists():
            urls = lf.read_text(encoding="utf-8").splitlines()
    # 清洗：提取链接/去空行/注释/去重
    seen, clean = set(), []
    for line in urls:
        u = clean_link(line)
        if u and u not in seen:
            seen.add(u)
            clean.append(u)
    return clean


def main():
    ap = argparse.ArgumentParser(description="视频批量采集（下载+字幕）")
    ap.add_argument("urls", nargs="*", help="一个或多个视频链接")
    ap.add_argument("--links", help="链接文件路径（一行一个）")
    ap.add_argument("--force", action="store_true", help="已存在也重新处理")
    ap.add_argument(
        "--asr",
        choices=ASR_ENGINES,
        default=None,
        help="转写引擎：coli=本地 SenseVoice（控制台单条默认）/ funasr=本地 FunASR / volcengine=火山字幕API",
    )
    args = ap.parse_args()

    LIB.mkdir(parents=True, exist_ok=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)

    if not ensure_ffmpeg():
        print("❌ 未找到 ffmpeg，请先安装并加入 PATH（winget install Gyan.FFmpeg）")
        sys.exit(1)

    eng = set_asr_engine(args.asr or DEFAULT_ASR_ENGINE)
    if eng == "volcengine":
        try:
            from transcribe_volcengine import check_config
            if not check_config():
                print("❌ 未检测到火山字幕凭据（VOLCENGINE_SUBTITLE_APP_ID / ACCESS_TOKEN / SECRET_KEY）")
                print("   请先配置环境变量，或改用：python vca_batch.py --asr coli ...")
                sys.exit(1)
        except Exception as e:
            print(f"❌ 火山字幕配置检查失败：{e}")
            sys.exit(1)

    urls = collect_urls(args)
    if not urls:
        print("⚠️ 没有链接。用法：python vca_batch.py <链接...>  或把链接写入 _inbox/links.txt")
        sys.exit(1)

    print(f"📋 共 {len(urls)} 条链接待处理，素材库：{LIB}")
    print(f"🎤 转写引擎：{ENGINE_LABEL.get(eng, eng)}")
    results = []
    for u in urls:
        try:
            results.append(process_one(u, force=args.force))
        except Exception as e:
            import traceback
            traceback.print_exc()
            results.append({"source_url": u, "status": "error", "error": str(e)})

    # 写批次日志
    stamp = datetime.now(CN_TZ).strftime("%Y%m%d_%H%M%S")
    (LOGS / f"run-{stamp}.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    # 汇总
    print(f"\n{'='*60}\n📊 批次汇总")
    ok = [r for r in results if r.get("status") in ("extracted", "skipped")]
    for r in results:
        flag = "✅" if r.get("status") in ("extracted", "skipped") else "❌"
        print(f"  {flag} [{r.get('status')}] {r.get('asset_dir', r.get('source_url'))}"
              + (f"  字幕{r.get('subtitle_lines')}条" if r.get("subtitle_lines") else ""))
    print(f"\n成功 {len(ok)}/{len(results)}。")
    print("👉 下一步：在 Cursor 里对我说「分析素材库里待处理的视频」，"
          "我会读取各 subtitle.srt 生成合并笔记并归类进 Obsidian。")


if __name__ == "__main__":
    main()
