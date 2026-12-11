/* Persistent local SenseVoice + Silero VAD worker reusing tools/local-asr/node_modules/sherpa-onnx-node.
 * Protocol: newline-delimited JSON on stdin/stdout.
 *   In:  {"id": 1, "wav": "/path/to/16k_mono.wav", "language": "auto"}
 *   Out: {"id": 1, "type": "progress", "percent": 50, "detail": "..."}
 *        {"id": 1, "type": "result", "text": "...", "segments": 4, "elapsed_ms": 820}
 *        {"id": 1, "type": "error", "error": "..."}
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const localAsrDir = process.env.VCA_LOCAL_ASR_DIR || path.resolve(__dirname, '../tools/local-asr');
const localAsrPkg = path.join(localAsrDir, 'package.json');
const require = createRequire(localAsrPkg);
const onnx = require('sherpa-onnx-node');

const IDLE_MS = Math.max(30_000, Number(process.env.VCA_ASR_IDLE_UNLOAD_SEC || 600) * 1000);
const MODELS_DIR = process.env.VCA_ASR_MODELS_DIR || path.join(os.homedir(), '.coli', 'models');

function resolveSenseVoiceFiles() {
  if (!fs.existsSync(MODELS_DIR)) {
    throw new Error(`SenseVoice 模型目录不存在：${MODELS_DIR}`);
  }
  const entries = fs.readdirSync(MODELS_DIR, { withFileTypes: true });
  const dir = entries.find(e => e.isDirectory() && e.name.startsWith('sherpa-onnx-sense-voice'));
  if (!dir) {
    throw new Error(`未找到 SenseVoice 模型，请先运行一次 coli 或检查 ${MODELS_DIR}`);
  }
  const base = path.join(MODELS_DIR, dir.name);
  const model = fs.existsSync(path.join(base, 'model.int8.onnx'))
    ? path.join(base, 'model.int8.onnx')
    : path.join(base, 'model.onnx');
  const tokens = path.join(base, 'tokens.txt');
  const vad = path.join(MODELS_DIR, 'silero_vad.onnx');
  if (!fs.existsSync(model) || !fs.existsSync(tokens)) {
    throw new Error(`SenseVoice 模型文件不完整：${base}`);
  }
  return { model, tokens, vad: fs.existsSync(vad) ? vad : '' };
}

let recognizer = null;
let vadModelPath = '';

function getRecognizer() {
  if (recognizer) return recognizer;
  const files = resolveSenseVoiceFiles();
  vadModelPath = files.vad;
  const threads = Math.min(4, Math.max(2, Math.floor((os.cpus()?.length || 4) / 2)));
  recognizer = new onnx.OfflineRecognizer({
    featConfig: { sampleRate: 16_000, featureDim: 80 },
    modelConfig: {
      senseVoice: {
        model: files.model,
        useInverseTextNormalization: 1,
        language: 'auto',
      },
      tokens: files.tokens,
      numThreads: threads,
      provider: 'cpu',
      debug: 0,
    },
  });
  return recognizer;
}

function segmentWithVad(samples, sampleRate) {
  const maxChunkSamples = sampleRate * 25;
  if (!vadModelPath || !onnx.Vad || samples.length <= maxChunkSamples) {
    return [samples];
  }
  try {
    const vad = new onnx.Vad({
      sileroVad: {
        model: vadModelPath,
        threshold: 0.45,
        minSilenceDuration: 0.45,
        minSpeechDuration: 0.25,
        maxSpeechDuration: 25,
        windowSize: 512,
      },
      sampleRate,
      debug: 0,
      numThreads: 1,
    }, 60);
    const windowSize = 512;
    const segments = [];
    for (let offset = 0; offset < samples.length; offset += windowSize) {
      const slice = samples.subarray(offset, Math.min(offset + windowSize, samples.length));
      vad.acceptWaveform(slice);
      while (!vad.isEmpty()) {
        const seg = vad.front();
        vad.pop();
        if (seg?.samples?.length) segments.push(seg.samples);
      }
    }
    vad.flush();
    while (!vad.isEmpty()) {
      const seg = vad.front();
      vad.pop();
      if (seg?.samples?.length) segments.push(seg.samples);
    }
    if (segments.length) return segments;
  } catch {
    // Fall back cleanly to fixed 25s slices if VAD fails on unusual audio
  }
  const chunks = [];
  for (let offset = 0; offset < samples.length; offset += maxChunkSamples) {
    chunks.push(samples.subarray(offset, Math.min(offset + maxChunkSamples, samples.length)));
  }
  return chunks;
}

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n');
}

function decodeWav(id, wavPath) {
  const t0 = Date.now();
  const rec = getRecognizer();
  const wave = onnx.readWave(wavPath);
  if (!wave?.samples?.length) {
    return { text: '', segments: 0, elapsed_ms: Date.now() - t0 };
  }
  const segments = segmentWithVad(wave.samples, wave.sampleRate);
  const texts = [];
  for (let i = 0; i < segments.length; i++) {
    emit({
      id,
      type: 'progress',
      percent: Math.round((i / segments.length) * 100),
      detail: `SenseVoice 常驻引擎：第 ${i + 1} / ${segments.length} 段`,
    });
    const stream = rec.createStream();
    stream.acceptWaveform({ sampleRate: wave.sampleRate, samples: segments[i] });
    rec.decode(stream);
    const res = rec.getResult(stream);
    const line = String(res?.text || '').trim();
    if (line) texts.push(line);
  }
  return {
    text: texts.join('\n'),
    segments: segments.length,
    elapsed_ms: Date.now() - t0,
  };
}

let idleTimer = null;
function bumpIdle() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => process.exit(0), IDLE_MS);
  idleTimer.unref?.();
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
bumpIdle();
emit({ type: 'ready' });

rl.on('line', line => {
  const trimmed = line.trim();
  if (!trimmed) return;
  bumpIdle();
  let req;
  try {
    req = JSON.parse(trimmed);
  } catch {
    emit({ type: 'error', error: 'Invalid JSON request' });
    return;
  }
  if (req.cmd === 'ping') {
    emit({ id: req.id, type: 'pong' });
    return;
  }
  if (req.cmd === 'shutdown') {
    emit({ id: req.id, type: 'bye' });
    process.exit(0);
  }
  try {
    const out = decodeWav(req.id, req.wav);
    emit({ id: req.id, type: 'result', ...out });
  } catch (err) {
    emit({ id: req.id, type: 'error', error: String(err?.message || err) });
  }
});

rl.on('close', () => process.exit(0));
