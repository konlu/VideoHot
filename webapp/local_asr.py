"""Bounded, offline speech recognition for the project content library.
Uses a persistent in-memory SenseVoice + Silero VAD worker when models are ready,
falling back cleanly to chunked coli CLI (for first-time model download) or FunASR.
"""
import json
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import app_paths
import asr_worker

ROOT = app_paths.app_root()
REAL_COLI = app_paths.resolve_local_asr_dir() / 'node_modules/@marswave/coli/distribution/source/cli.js'
COLI = REAL_COLI
LABELS = {
    'sherpa': '本地常驻 SenseVoice（VAD）',
    'coli': '本地 SenseVoice（coli）',
    'funasr': '本地 FunASR',
}


def parse_coli(output):
    # The first model download may print progress before the final JSON object.
    for index, char in enumerate(output):
        if char != '{':
            continue
        try:
            value = json.loads(output[index:])
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get('text'), str):
            return value['text']
    raise ValueError('coli 返回的逐字稿格式无效')


def run(command, timeout=180):
    try:
        result = subprocess.run(command, capture_output=True, encoding='utf-8',
                                errors='replace', timeout=timeout, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f'本地转录超时（{timeout} 秒），可重试或切换本地引擎') from exc
    if result.returncode:
        detail = (result.stderr or result.stdout)[-600:]
        if 'Output file does not contain any stream' in detail or 'matches no streams' in detail:
            raise ValueError('该视频不含音轨（静音画面），无口播可提取')
        raise ValueError('本地转录失败：' + detail)
    return result.stdout


def extract_wav(media, folder):
    audio = folder / 'speech.wav'
    run([app_paths.resolve_ffmpeg(), '-nostdin', '-y', '-v', 'error', '-i', str(media), '-vn',
         '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', str(audio)], timeout=600)
    return audio


def sherpa_text(media, folder, progress):
    if not asr_worker.is_available():
        return coli_text(media, folder, progress, allow_daemon=False)
    audio = extract_wav(media, folder)
    text, _ = asr_worker.WORKER.transcribe_wav(audio, progress=progress)
    return text


def coli_text(media, folder, progress, allow_daemon=True):
    if not COLI.is_file():
        raise ValueError('未安装 coli，请进入项目 tools/local-asr 目录执行 npm ci')
    audio = extract_wav(media, folder)
    if allow_daemon and COLI == REAL_COLI and asr_worker.is_available():
        try:
            text, _ = asr_worker.WORKER.transcribe_wav(audio, progress=progress)
            if text.strip():
                return text
        except ValueError:
            pass
    texts = []
    # Bound memory and provide progress for long videos. Keep only one 30s chunk on disk.
    with wave.open(str(audio), 'rb') as source:
        frames = source.getnframes()
        chunk_frames = source.getframerate() * 30
        total = max(1, (frames + chunk_frames - 1) // chunk_frames)
        for index in range(total):
            chunk = folder / 'chunk.wav'
            with wave.open(str(chunk), 'wb') as dest:
                dest.setparams(source.getparams())
                dest.writeframes(source.readframes(chunk_frames))
            progress('正在本地转写口播', round(index / total * 100),
                     f'SenseVoice：第 {index + 1} / {total} 段')
            text = parse_coli(run([app_paths.resolve_node(), str(COLI), 'asr', '-j', '--model', 'sensevoice', str(chunk)]))
            if text.strip():
                texts.append(text.strip())
    return '\n'.join(texts)


def transcribe(media, folder, cfg, progress):
    engine = cfg.get('local_asr_engine', 'coli')
    if engine not in LABELS:
        raise ValueError('本地转录引擎必须为 sherpa、coli 或 funasr')
    # Subprocess timeouts prevent model initialization/network stalls from blocking the queue forever.
    with tempfile.TemporaryDirectory(prefix='asr-', dir=folder) as temp:
        work = Path(temp)
        if engine == 'sherpa':
            text = sherpa_text(media, work, progress)
        elif engine == 'coli':
            text = coli_text(media, work, progress)
        else:
            if app_paths.is_frozen():
                if sys.platform == 'darwin':
                    raise ValueError('macOS 安装版提供 SenseVoice，请切换到本地 SenseVoice 转写')
                raise ValueError('当前打包版仅提供 SenseVoice，请切换到本地 SenseVoice 转写')
            progress('正在本地转写口播', detail='正在加载 FunASR，最多等待 180 秒')
            output = work / 'text.json'
            run([sys.executable, str(Path(__file__).resolve()), str(media), str(work), str(output)])
            text = json.loads(output.read_text(encoding='utf-8'))['text']
    if not text.strip():
        raise ValueError('没有识别到口播文字，未保存逐字稿')
    label = LABELS['sherpa'] if (engine == 'coli' and COLI == REAL_COLI and asr_worker.is_available()) else LABELS[engine]
    return text, label


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
    import vca_batch
    import re
    media, folder, output = map(Path, sys.argv[1:])
    srt = folder / 'subtitle.srt'
    vca_batch.transcribe(media, srt, folder=folder, engine='funasr')
    lines = srt.read_text(encoding='utf-8').splitlines() if srt.exists() else []
    text = '\n'.join(line.strip() for line in lines if line.strip()
                     and not re.fullmatch(r'\d+', line.strip()) and '-->' not in line)
    output.write_text(json.dumps({'text': text}, ensure_ascii=False), encoding='utf-8')
