"""Compare offline engines on identical audio; never call remote subtitle APIs.

Usage: py -3.11 webapp/benchmark_asr.py path/to/media --output benchmark.json
"""
import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path
from local_asr import run, transcribe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('media', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=12)
    args = parser.parse_args()
    root = Path(__file__).parent / 'media-temp'
    root.mkdir(exist_ok=True)
    report = {'audio_seconds': args.seconds, 'runs': [], 'note': 'Includes process/model initialization; no model download. Raw ASR, no polishing.'}
    with tempfile.TemporaryDirectory(prefix='benchmark-', dir=root) as temp:
        folder = Path(temp)
        audio = folder / 'sample.wav'
        run(['ffmpeg', '-nostdin', '-y', '-v', 'error', '-i', str(args.media.resolve()),
             '-t', str(args.seconds), '-vn', '-ar', '16000', '-ac', '1', str(audio)], 600)
        for engine in ('coli', 'funasr'):
            for index in range(3):
                start = time.perf_counter()
                row = {'engine': engine, 'run': index + 1}
                try:
                    text, _ = transcribe(audio, folder, {'local_asr_engine': engine}, lambda *a, **k: None)
                    row.update(status='success', text=text)
                except Exception as exc:
                    row.update(status='failed', error=str(exc))
                row['seconds'] = round(time.perf_counter() - start, 3)
                report['runs'].append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
                if row['status'] == 'failed':
                    break
    candidates = {engine: statistics.median(r['seconds'] for r in report['runs'] if r['engine'] == engine)
                  for engine in ('coli', 'funasr')
                  if len([r for r in report['runs'] if r['engine'] == engine and r['status'] == 'success']) == 3}
    report['selected'] = min(candidates, key=candidates.get) if candidates else None
    report['median_seconds'] = candidates
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
