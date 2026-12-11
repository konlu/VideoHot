<div align="center">
  <img src="webapp/brand.svg" width="84" height="84" alt="VideoHot Logo" />
  <h1>VideoHot</h1>
  <p><strong>A local-first native Windows desktop workbench for short-video creator benchmarking, velocity radar, offline speech transcription, and Obsidian knowledge archiving.</strong></p>

  <p>
    <a href="https://github.com/konlu/VideoHot/releases/latest">
      <img src="https://img.shields.io/github/v/release/konlu/VideoHot?style=flat-square&color=FF584C&label=Download" alt="Latest Release" />
    </a>
    <a href="https://github.com/konlu/VideoHot/actions/workflows/ci.yml">
      <img src="https://img.shields.io/github/actions/workflow/status/konlu/VideoHot/ci.yml?style=flat-square&label=CI" alt="CI Status" />
    </a>
    <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0EA5E9?style=flat-square" alt="Windows x64" />
    <a href="LICENSE">
      <img src="https://img.shields.io/badge/License-MIT-22C55E?style=flat-square" alt="MIT License" />
    </a>
  </p>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong> · <a href="https://github.com/konlu/VideoHot/releases/latest">Download Windows Installer (.exe)</a>
  </p>
</div>

---

## Highlights

- **Native Windows Desktop Client**: Built with Edge WebView2 (`pywebview`) and a system tray icon (`pystray`) — frameless integrated titlebar, dark & light themes, and background tray persistence with zero console window flashes.
- **Benchmark Accounts & Category CRUD**: Track Douyin and WeChat Channels creators with category create/rename/merge/delete, batch recategorization, starring, full-text search, and custom local media directory management.
- **Velocity & Breakout Radar**: Computes 24h / 7d like-velocity and breakout ratios from historical snapshots, supports category filtering/grouping with a quick-jump rail, and runs unattended scheduled scans.
- **Offline ASR + AI Commerce Review & Contextual Proofreading**: Runs a persistent local SenseVoice Small INT8 + Silero VAD engine offline, plus optional OpenAI-compatible LLM review (commercial signals + homophone typo proofreading), one-click transcript copy, and Obsidian Markdown export.
- **Single-Link Batch Collector**: Paste Douyin, Bilibili, or YouTube links / share texts to extract local transcripts with a unified slide-over reader.
- **Strict Local Data Isolation**: Installed builds store SQLite databases, settings, cookies, and media cache under `%APPDATA%\VideoHot\`; portable builds use `./data`. Nothing is uploaded to any third-party cloud.
- **Built-in Local MCP Server**: Expose your local creator archive and velocity radar to Claude Code, Cursor, or other MCP-compatible agents via `mcp_server.py`.

## Download & Install (Windows)

Download from **[GitHub Releases](https://github.com/konlu/VideoHot/releases/latest)**:
- **Installer (Recommended)**: `VideoHot-vX.Y.Z-Setup.exe` (bundles native client, Node.js, FFmpeg, and `local-asr` runtime; no admin rights required).
- **Portable ZIP**: `VideoHot-vX.Y.Z-Portable-win64.zip`.

## Development & Packaging

```powershell
# Run desktop client from source (Python 3.11+, Node.js 20+, FFmpeg)
pip install -r requirements-desktop.txt
python desktop_app.py

# Privacy & cleanliness audit before commit
python packaging/audit_clean.py

# Build local desktop bundle, Portable ZIP, and Setup.exe (requires Inno Setup 6)
.\packaging\build_exe.ps1
```

Pushing a `vX.Y.Z` tag triggers `.github/workflows/release.yml` to automatically run audit + tests, bundle portable runtimes, build `Setup.exe` & `Portable-win64.zip`, generate `SHA256SUMS.txt`, and publish a GitHub Release.

## License

MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
