#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
notes.py — 把分析结果渲染成合并笔记并写入 Obsidian
====================================================
- render_note(): 按既定模板渲染 Markdown（与手写示例同款）
- write_note():  写入 Obsidian 视频拆解库/<账号库>/<分类>/，回填 meta.json，更新账号库 MOC
- read_srt_text(): 把 SRT 转成纯文本逐字稿（喂给大模型）
"""
import os
import re
import json
from pathlib import Path

# Obsidian 知识库根（优先读取 VCA_VAULT 环境变量或 config.json 的 vault_path）
VAULT = Path(os.environ.get("VCA_VAULT") or (Path.home() / "Documents" / "ObsidianVault"))
LIBRARY_SUBDIR = "视频拆解库"
# 一级按对标账号风格分库；后续新增账号库时改此默认值或由调用方传入
DEFAULT_ACCOUNT_LIB = "默认账号库"
# 账号库根目录下的「粘贴链接进度」文件名（最新一批置顶）
COLLECT_LOG_NAME = "_采集链接清单.md"

PLATFORM_CN = {"douyin": "抖音", "bilibili": "B站", "youtube": "YouTube",
               "xiaohongshu": "小红书", "other": "其他"}

_ILLEGAL = re.compile(r'[\\/:*?"<>|]')
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_STATUS_MARK = {
    "analyzed": "✓已分析",
    "extracted": "○已提取",
    "skipped": "○已提取",
    "download_failed": "△失败",
    "failed": "△失败",
    "pending": "·待处理",
}


def read_srt_text(srt_path: Path) -> str:
    """提取 SRT 里的纯文本（去序号/时间轴），合并成逐字稿。"""
    lines = []
    for block in srt_path.read_text(encoding="utf-8").strip().split("\n\n"):
        rows = [r for r in block.splitlines() if r.strip()]
        # 跳过序号行 + 时间轴行
        text_rows = [r for r in rows
                     if not r.strip().isdigit() and "-->" not in r]
        if text_rows:
            lines.append("".join(text_rows))
    return "".join(lines)


def _fmt_duration(sec) -> str:
    try:
        sec = int(float(sec))
    except Exception:
        return ""
    m, s = divmod(sec, 60)
    return f"{m}分{s}秒" if m else f"{s}秒"


def _stars(n) -> str:
    try:
        n = max(0, min(5, int(n)))
    except Exception:
        n = 0
    return "⭐" * n


def _sanitize_filename(title: str) -> str:
    name = _ILLEGAL.sub("", title)
    name = name.replace("——", "-").replace("—", "-").strip()
    return name[:60] or "未命名视频"


def render_note(meta: dict, data: dict, lib_dir: Path) -> str:
    """lib_dir = 该视频素材文件夹的绝对路径（含 video.mp4 / subtitle.srt）。"""
    platform = meta.get("source_platform", "")
    plat_cn = PLATFORM_CN.get(platform, platform)
    url = meta.get("source_url", "")
    title = data.get("title") or meta.get("title") or meta.get("video_id", "未命名视频")
    category = data.get("category", "其他")
    duration_text = _fmt_duration(meta.get("duration_sec", 0))
    collected = (meta.get("collected_time", "") or "")[:10]
    viral = data.get("viral_score", "")
    tags = data.get("tags", []) or []
    hashtags = data.get("hashtags", []) or []
    summary = data.get("summary", "")
    track = data.get("track", "")
    an = data.get("analysis", {}) or {}
    tc = an.get("text_content", {}) or {}
    v5d = an.get("viral_5d", []) or []
    brainstorm = an.get("brainstorm", []) or []
    tips = an.get("tips", []) or []
    structured = data.get("structured", []) or []
    corrected = data.get("corrected_transcript", "")

    video_uri = "file:///" + str(lib_dir / "video.mp4").replace("\\", "/")
    srt_uri = "file:///" + str(lib_dir / "subtitle.srt").replace("\\", "/")

    # ---- frontmatter ----
    fm_tags = ["视频拆解", category] + [t for t in tags if t not in ("视频拆解", category)]
    fm_lines = ["---",
                f"title: {title}",
                f"platform: {platform}",
                f"source_url: {url}",
                f'author: "{meta.get("author", "")}"',
                f"duration: {duration_text}",
                f"collected: {collected}",
                f"category: {category}",
                f"viral_score: {viral}",
                "status: analyzed",
                f"asset_dir: ai视频相关/video-library/{meta.get('asset_dir', '')}",
                "tags:"]
    fm_lines += [f"  - {t}" for t in fm_tags]
    fm_lines.append("---")

    kw = tc.get("keywords", []) or []
    kw_str = " ".join(f"`{k}`" for k in kw)
    ht_str = " ".join(hashtags)

    parts = ["\n".join(fm_lines), "",
             f"# {title}", "",
             "> [!abstract] 一句话总结",
             f"> {summary}", "",
             "## 📌 速览", "",
             "| 项 | 内容 |", "|----|------|",
             f"| 平台 | {plat_cn} ｜ 时长 {duration_text} |",
             f"| 赛道 | {track} |",
             f"| 主题标签 | {ht_str} |",
             f"| Viral-5D | **{viral} ⭐** |",
             f"| 原链接 | {url} |",
             f"| 本地素材 | [▶️ 视频]({video_uri}) ｜ [字幕SRT]({srt_uri}) |",
             "", "---", "",
             "## 🧠 三维度拆解", "",
             "### 1️⃣ 内容文本分析（TextContent）", "",
             f"**叙事结构**：{tc.get('structure', '')}", "",
             f"**叙事声音**：{tc.get('voice', '')}", "",
             f"**修辞手法**：{tc.get('rhetoric', '')}", "",
             f"**关键词库**：{kw_str}", "",
             "### 2️⃣ Viral-5D 诊断", "",
             "| 维度 | 评分 | 分析 |", "|------|------|------|"]
    for d in v5d:
        parts.append(f"| {d.get('dim', '')} | {_stars(d.get('stars', 0))} | {d.get('note', '')} |")
    parts += ["",
              f"**风格定位**：{an.get('style', '')}", "",
              "### 3️⃣ 头脑风暴（创意衍生）", ""]
    parts += [f"- {b}" for b in brainstorm]
    if tips:
        parts += ["", "> [!tip] 可执行优化（抄作业）"]
        parts += [f"> {i + 1}. {t}" for i, t in enumerate(tips)]
    parts += ["", "---", "", "## 🧱 结构化文字稿", ""]
    for seg in structured:
        parts.append(f"### {seg.get('h', '')}")
        parts.append(seg.get("body", ""))
        parts.append("")
    parts += ["---", "", "## 📄 完整文字稿（校正版）", "", corrected, ""]

    return "\n".join(parts)


def _norm_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def _collect_log_path(account_lib: str) -> Path:
    return VAULT / LIBRARY_SUBDIR / account_lib / COLLECT_LOG_NAME


def _lookup_url_status(url: str) -> tuple[str, str]:
    """扫本地素材库，按 source_url 匹配 status/title。返回 (status_key, title)。"""
    try:
        import vca_batch  # 延迟导入，避免循环
        lib = vca_batch.LIB
    except Exception:
        return "", ""
    target = _norm_url(url)
    if not target or not lib.exists():
        return "", ""
    for meta_path in lib.glob("*/meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if _norm_url(meta.get("source_url", "")) == target:
            return meta.get("status", ""), meta.get("title", "") or ""
    return "", ""


def _parse_paste_entries(raw: str, urls: list[str]) -> list[dict]:
    """
    从整段粘贴文案里为每个 url 抽一个可读标题。
    返回顺序与 urls 一致（即文本框从上到下）。
    """
    lines = str(raw or "").splitlines()
    # 每个 url → 出现前最近的「像标题」的一行
    url_to_title = {}
    pending_title = ""
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = _URL_RE.search(s)
        if m:
            u = _norm_url(m.group(0))
            title = pending_title
            # 同行里 url 前面也可能有标题
            before = s[:m.start()].strip()
            if before and not before.startswith("http"):
                title = before
            if title and ("复制此链接" in title or "打开Dou" in title or "打开抖音" in title):
                title = ""
            # 去掉话题标签尾巴，标题更干净
            if title:
                title = re.split(r"\s+#", title, maxsplit=1)[0].strip()
            url_to_title[u] = title
            pending_title = ""
            continue
        if "复制此链接" in s or "打开Dou" in s or "打开抖音" in s:
            continue
        # 跳过纯分享口令行（短且含大量符号）
        if len(s) < 80 and re.search(r"[@:/]", s) and not re.search(r"[\u4e00-\u9fff]{2,}", s):
            continue
        if re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s):
            pending_title = re.split(r"\s+#", s, maxsplit=1)[0].strip()

    entries = []
    for u in urls:
        nu = _norm_url(u)
        title = url_to_title.get(nu, "") or nu
        entries.append({"url": u if u.endswith("/") else u, "title": title})
    return entries


def _format_collect_bullet(stamp: str, title: str, url: str, status_key: str = "") -> str:
    mark = _STATUS_MARK.get(status_key, "·待处理")
    title = (title or "").replace("\n", " ").strip() or url
    return f"- [{mark}] {stamp}｜{title}｜{url}"


def _parse_collect_bullets(text: str) -> list[str]:
    """抽出清单里的条目行（以 '- [' 开头）。"""
    return [ln for ln in text.splitlines() if ln.startswith("- [")]


def prepend_collect_log(account_lib: str, raw: str, urls: list[str],
                        stamp: str | None = None) -> str | None:
    """
    把本批粘贴的链接插到账号库 `_采集链接清单.md` 最上方。
    - 同一 url 若已存在：先移除旧行，再以新粘贴出现在顶部（等于「做到哪」刷新）
    - 自动对照 video-library 的 meta 标注 ✓/○/△/·
    返回写入的绝对路径；未指定账号库则跳过。
    """
    account_lib = (account_lib or "").strip()
    if not account_lib or not urls:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo
    stamp = stamp or datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")

    path = _collect_log_path(account_lib)
    path.parent.mkdir(parents=True, exist_ok=True)

    entries = _parse_paste_entries(raw, urls)
    new_urls = {_norm_url(e["url"]) for e in entries}

    old_bullets = []
    if path.exists():
        old_bullets = _parse_collect_bullets(path.read_text(encoding="utf-8"))
        # 去掉本批重复 url 的旧行
        kept = []
        for b in old_bullets:
            m = _URL_RE.search(b)
            if m and _norm_url(m.group(0)) in new_urls:
                continue
            kept.append(b)
        old_bullets = kept

    new_bullets = []
    for e in entries:
        st, meta_title = _lookup_url_status(e["url"])
        title = e["title"]
        if meta_title and (title == e["url"] or title.startswith("http")):
            title = meta_title
        # meta 标题若带一长串话题，截断
        if title and " #" in title:
            title = title.split(" #", 1)[0].strip()
        new_bullets.append(_format_collect_bullet(stamp, title, e["url"], st))

    header = (
        f"---\n"
        f"title: {account_lib} · 采集链接清单\n"
        f"tags:\n"
        f"  - 采集进度\n"
        f"  - {account_lib.replace('账号库', '')}\n"
        f"account_lib: {account_lib}\n"
        f"---\n\n"
        f"# 📋 采集链接清单\n\n"
        f"> 最新粘贴的一批排在**最上面**。状态：`✓已分析` `○已提取` `△失败` `·待处理`\n"
        f"> 网页控制台选中本账号库并点「开始处理」时自动写入；同链接再次粘贴会回到顶部。\n\n"
        f"## 全部链接（最新置顶）\n"
    )
    body = "\n".join(new_bullets + old_bullets) + "\n"
    path.write_text(header + "\n" + body, encoding="utf-8")
    return str(path)


def refresh_collect_log_status(account_lib: str) -> None:
    """按 video-library meta 刷新清单里每条链接的状态标记（不改变顺序）。"""
    account_lib = (account_lib or "").strip()
    if not account_lib:
        return
    path = _collect_log_path(account_lib)
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8")
    out = []
    for ln in text.splitlines():
        if not ln.startswith("- ["):
            out.append(ln)
            continue
        m = _URL_RE.search(ln)
        if not m:
            out.append(ln)
            continue
        url = m.group(0)
        st, meta_title = _lookup_url_status(url)
        # 保留原时间戳与标题：`- [xx] stamp｜title｜url`
        rest = ln.split("] ", 1)[-1] if "] " in ln else ln
        parts = rest.split("｜")
        if len(parts) >= 3:
            stamp, title, _u = parts[0], parts[1], parts[-1]
            if meta_title and meta_title.strip():
                t = meta_title.split(" #", 1)[0].strip()
                if t:
                    title = t
            out.append(_format_collect_bullet(stamp.strip(), title.strip(), url, st))
        else:
            out.append(_format_collect_bullet("", meta_title or url, url, st))
    path.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")


def _update_moc(account_lib: str, category: str, title: str, plat_cn: str, viral: str, hashtags: list):
    # 优先写账号库内部索引；不存在则回退到总索引（兼容旧结构）
    moc = VAULT / LIBRARY_SUBDIR / account_lib / f"_MOC {account_lib}.md"
    if not moc.exists():
        moc = VAULT / LIBRARY_SUBDIR / "_MOC 视频拆解索引.md"
    if not moc.exists():
        return
    text = moc.read_text(encoding="utf-8")
    ht = " ".join(hashtags[:2])
    bullet = f"- [[{title}]] — {plat_cn} ｜ Viral {viral} ｜ {ht}".rstrip()
    if f"[[{title}]]" in text:
        return  # 已存在，避免重复
    lines = text.splitlines()
    out = []
    i, n, inserted = 0, len(lines), False
    while i < n:
        ln = lines[i]
        out.append(ln)
        if not inserted and ln.strip() == f"### {category}":
            inserted = True
            out.append(bullet)                       # 在分类标题下插入新条目
            if i + 1 < n and lines[i + 1].strip().startswith("> （待补充）"):
                i += 1                               # 跳过“待补充”占位行
        i += 1
    if inserted:
        moc.write_text("\n".join(out), encoding="utf-8")


def write_note(meta: dict, data: dict, lib_dir: Path, account_lib: str | None = None) -> dict:
    """
    渲染并写入 Obsidian；回填 meta（不落盘，由调用方决定）；更新账号库 MOC。
    路径：视频拆解库/<账号库>/<分类>/<标题>.md
    返回 {note_abs, note_rel, title, category, account_lib}
    """
    account_lib = account_lib or meta.get("account_lib") or DEFAULT_ACCOUNT_LIB
    category = data.get("category", "其他")
    title = data.get("title") or meta.get("video_id", "未命名视频")
    fname = _sanitize_filename(title) + ".md"
    cat_dir = VAULT / LIBRARY_SUBDIR / account_lib / category
    cat_dir.mkdir(parents=True, exist_ok=True)
    note_abs = cat_dir / fname

    content = render_note(meta, data, lib_dir)
    note_abs.write_text(content, encoding="utf-8")

    note_rel = f"{LIBRARY_SUBDIR}/{account_lib}/{category}/{fname}"

    # 回填 meta（内存）
    meta["title"] = title
    meta["category"] = category
    meta["account_lib"] = account_lib
    meta["tags"] = data.get("tags", [])
    meta["viral_score"] = data.get("viral_score", "")
    meta["note_path"] = note_rel
    meta["status"] = "analyzed"

    # 更新账号库 MOC 手动索引
    try:
        _update_moc(account_lib, category, title,
                    PLATFORM_CN.get(meta.get("source_platform", ""), ""),
                    data.get("viral_score", ""), data.get("hashtags", []) or [])
    except Exception:
        pass

    return {"note_abs": str(note_abs), "note_rel": note_rel,
            "title": title, "category": category, "account_lib": account_lib}
