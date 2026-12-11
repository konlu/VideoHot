#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
火山引擎录音文件字幕 API → SRT
================================
复用 danren-koubo 同款 OpenSpeech Video Caption 接口：
  https://openspeech.bytedance.com/api/v1/vc

凭据（本机用户环境变量）：
  VOLCENGINE_SUBTITLE_APP_ID
  VOLCENGINE_SUBTITLE_ACCESS_TOKEN
  VOLCENGINE_SUBTITLE_SECRET_KEY

用法：
  python transcribe_volcengine.py <视频或音频路径> <输出.srt>
  python transcribe_volcengine.py --check-config
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE_URL = "https://openspeech.bytedance.com/api/v1/vc"
APP_ID_ENV = "VOLCENGINE_SUBTITLE_APP_ID"
ACCESS_TOKEN_ENV = "VOLCENGINE_SUBTITLE_ACCESS_TOKEN"
SECRET_KEY_ENV = "VOLCENGINE_SUBTITLE_SECRET_KEY"
ENGINE_NAME = "volcengine-video-caption"

QUOTA_HINTS = (
    "quota",
    "balance",
    "insufficient",
    "limit exceeded",
    "resource exhausted",
    "额度",
    "余额",
    "配额",
    "欠费",
)


def credential_value(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value or os.name != "nt":
        return value
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            stored, _ = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return ""
    return str(stored).strip()


def load_credentials() -> tuple[str, str, str]:
    values = tuple(
        credential_value(name)
        for name in (APP_ID_ENV, ACCESS_TOKEN_ENV, SECRET_KEY_ENV)
    )
    missing = [
        name
        for name, value in zip((APP_ID_ENV, ACCESS_TOKEN_ENV, SECRET_KEY_ENV), values)
        if not value
    ]
    if missing:
        raise RuntimeError("缺少本机环境变量: " + ", ".join(missing))
    return values


def check_config() -> bool:
    try:
        load_credentials()
        return True
    except RuntimeError:
        return False


def quota_error(detail: str) -> RuntimeError | None:
    if not any(hint in detail.lower() for hint in QUOTA_HINTS):
        return None
    return RuntimeError(
        "火山字幕 API 额度/余额/配额可能已耗尽，请充值或改用 --asr funasr；"
        f"原始错误: {detail}"
    )


def api_error(context: str, result: dict) -> RuntimeError:
    code = result.get("code", "unknown")
    message = str(result.get("message", "unknown error"))
    detail = f"{context} ({code}): {message}"
    return quota_error(detail) or RuntimeError(detail)


def request_json(request: urllib.request.Request, timeout: float) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        detail = f"火山字幕接口 HTTP {error.code}: {body[:500]}"
        raise quota_error(detail) or RuntimeError(detail) from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"无法连接火山字幕接口: {error.reason}") from error
    try:
        return json.loads(payload)
    except json.JSONDecodeError as error:
        raise RuntimeError("火山字幕接口返回了非 JSON 内容") from error


def format_timestamp(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"


def extract_mp3(media_path: Path, mp3_path: Path) -> None:
    """视频/音频统一转成 mp3，供火山接口上传（Content-Type: audio/mpeg）。"""
    cmd = [
        "ffmpeg", "-y", "-i", str(media_path),
        "-vn", "-acodec", "libmp3lame", "-ar", "16000", "-ac", "1", "-q:a", "5",
        str(mp3_path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not mp3_path.exists() or mp3_path.stat().st_size <= 0:
        err = (r.stderr or r.stdout or "")[-400:]
        raise RuntimeError(f"ffmpeg 提取 mp3 失败: {err}")


def submit_audio(
    audio_path: Path,
    app_id: str,
    access_token: str,
    language: str,
    timeout: float,
) -> str:
    query = urllib.parse.urlencode(
        {
            "appid": app_id,
            "language": language,
            "caption_type": "speech",
            "use_itn": "True",
            "use_punc": "True",
            "max_lines": 1,
            "words_per_line": 18,
        }
    )
    request = urllib.request.Request(
        f"{BASE_URL}/submit?{query}",
        data=audio_path.read_bytes(),
        headers={
            "Authorization": f"Bearer; {access_token}",
            "Content-Type": "audio/mpeg",
            "Accept": "application/json",
        },
        method="POST",
    )
    result = request_json(request, timeout)
    if int(result.get("code", -1)) != 0 or not result.get("id"):
        raise api_error("火山字幕任务提交失败", result)
    return str(result["id"])


def wait_for_result(
    job_id: str,
    app_id: str,
    access_token: str,
    poll_interval: float,
    timeout: float,
) -> dict:
    deadline = time.monotonic() + timeout
    query = urllib.parse.urlencode({"appid": app_id, "id": job_id, "blocking": 0})
    request = urllib.request.Request(
        f"{BASE_URL}/query?{query}",
        headers={
            "Authorization": f"Bearer; {access_token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    while True:
        result = request_json(request, min(timeout, 60.0))
        code = int(result.get("code", -1))
        if code == 0:
            return result
        if code != 2000:  # 2000 = 处理中
            raise api_error("火山字幕识别失败", result)
        if time.monotonic() >= deadline:
            raise TimeoutError(f"火山字幕任务等待超过 {timeout:g} 秒")
        time.sleep(poll_interval)


def result_to_srt(result: dict, srt_path: Path) -> int:
    """把 utterances 写成 SRT，返回条数。"""
    utterances = result.get("utterances") or []
    lines = []
    count = 0
    for utt in utterances:
        text = str(utt.get("text") or "").strip()
        if not text:
            continue
        try:
            start = float(utt.get("start_time", 0)) / 1000.0
            end = float(utt.get("end_time", 0)) / 1000.0
        except (TypeError, ValueError):
            continue
        if end <= start:
            end = start + 0.3
        count += 1
        lines.append(f"{count}\n{format_timestamp(start)} --> {format_timestamp(end)}\n{text}\n")
    if count <= 0:
        raise RuntimeError("火山字幕结果为空（无 utterances 文本）")
    srt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return count


def transcribe_to_srt(
    media_path: str | Path,
    srt_path: str | Path,
    language: str = "zh-CN",
    poll_interval: float = 2.0,
    timeout: float = 900.0,
    raw_json_path: str | Path | None = None,
) -> int:
    """
    从本地视频/音频转写为 SRT。
    返回字幕条数；失败抛异常（额度耗尽也会明确报错，不静默降级）。
    """
    media_path = Path(media_path)
    srt_path = Path(srt_path)
    if not media_path.is_file():
        raise FileNotFoundError(f"媒体文件不存在: {media_path}")

    app_id, access_token, _secret = load_credentials()

    tmp_mp3 = None
    try:
        suffix = media_path.suffix.lower()
        if suffix == ".mp3":
            audio_path = media_path
        else:
            fd, tmp_name = tempfile.mkstemp(suffix=".mp3")
            os.close(fd)
            tmp_mp3 = Path(tmp_name)
            print(f"   (ffmpeg 提取音频 → mp3 …)")
            extract_mp3(media_path, tmp_mp3)
            audio_path = tmp_mp3

        print(f"[volc] 提交字幕任务... ({audio_path.name}, {audio_path.stat().st_size:,} bytes)")
        job_id = submit_audio(
            audio_path, app_id, access_token, language, min(timeout, 120.0)
        )
        print(f"   job id={job_id}, polling...")
        result = wait_for_result(job_id, app_id, access_token, poll_interval, timeout)

        if raw_json_path:
            Path(raw_json_path).write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        count = result_to_srt(result, srt_path)
        print(f"[volc] done: {count} cues -> {srt_path.name}")
        return count
    finally:
        if tmp_mp3 is not None:
            try:
                tmp_mp3.unlink()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description="火山引擎字幕 API → SRT")
    parser.add_argument("media", nargs="?", type=Path, help="视频或音频路径")
    parser.add_argument("srt", nargs="?", type=Path, help="输出 SRT 路径")
    parser.add_argument("--language", default="zh-CN")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--raw-json", type=Path, help="可选：保存原始 JSON")
    args = parser.parse_args()

    if args.check_config:
        load_credentials()
        print("Volcengine subtitle credentials are configured.")
        return
    if args.media is None or args.srt is None:
        parser.error("需要 <媒体路径> <输出.srt>，或使用 --check-config")

    n = transcribe_to_srt(
        args.media,
        args.srt,
        language=args.language,
        poll_interval=args.poll_interval,
        timeout=args.timeout,
        raw_json_path=args.raw_json,
    )
    print(f"Wrote {n} SRT cues.")


if __name__ == "__main__":
    main()
