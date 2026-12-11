#!/usr/bin/env python3
"""One-click environment setup CLI for Video Copy Analyzer open-source users.

Usage:
    python setup_env.py            # Install/verify all dependencies
    python setup_env.py asr douyin # Install specific targets (ffmpeg, asr, douyin, vault)
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'webapp'))
sys.path.insert(0, str(ROOT))

import env_setup  # noqa: E402
import notes  # noqa: E402


def main():
    targets = sys.argv[1:] or ['ffmpeg', 'asr', 'douyin', 'vault']
    print('=== Video Copy Analyzer · 一键环境配置 ===')
    handlers = {
        'ffmpeg': env_setup.setup_ffmpeg,
        'asr': env_setup.setup_asr,
        'douyin': env_setup.setup_douyin,
        'vault': lambda: env_setup.setup_vault(notes.VAULT),
    }
    failed = 0
    for key in targets:
        if key not in handlers:
            print(f'[skip] 未知目标：{key}')
            continue
        print(f'\n>>> 配置 {key} ...')
        res = handlers[key]()
        mark = 'OK' if res.get('ok') else 'WARN'
        print(f'[{mark}] {res.get("msg", "")}')
        if not res.get('ok'):
            failed += 1
    print('\n全部配置步骤执行完毕。现在可运行：python webapp/server.py')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
