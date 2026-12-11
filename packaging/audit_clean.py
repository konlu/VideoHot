#!/usr/bin/env python3
"""Pre-publish privacy, secret, and artifact cleanliness audit for VideoHot."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", ".venv-accounts",
    "dist", "build", "release", "runtime", "data", "installer_out",
}
FORBIDDEN_FILES = {
    "config.json",
    "collector-state.json",
    "accounts.sqlite3",
    "accounts.sqlite3.assets.sqlite3",
}
FORBIDDEN_SUFFIXES = {".sqlite3", ".bak", ".mp4", ".mkv", ".wav"}

SAFE_USER_PLACEHOLDERS = {"creator", "yourname", "username", "user", "example", "runneradmin"}
USER_HOME_RE = re.compile(r"[A-Za-z]:[/\\]Users[/\\]([^/\\\r\n\"'`\s]+)[/\\]")
CN_DESKTOP_RE = re.compile(r"[A-Za-z]:[/\\]桌面[/\\]")

SECRET_PATTERNS = [
    ("OpenAI/DeepSeek API key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("Douyin session cookie", re.compile(r"\bsessionid_ss=[A-Za-z0-9]{12,}")),
    ("Personal desktop path", CN_DESKTOP_RE),
]

TEXT_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".html", ".css",
    ".json", ".yaml", ".yml", ".md", ".txt", ".ps1", ".bat", ".iss", ".spec",
}


def run_audit() -> list[str]:
    issues: list[str] = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.is_dir():
            continue
        rel_str = rel.as_posix()
        if path.name in FORBIDDEN_FILES and not rel_str.endswith("config.example.json"):
            issues.append(f"[FORBIDDEN FILE] {rel_str}")
            continue
        if path.suffix.lower() in FORBIDDEN_SUFFIXES or ".sqlite3" in path.name.lower():
            issues.append(f"[FORBIDDEN ARTIFACT] {rel_str}")
            continue
        if path.suffix.lower() not in TEXT_EXTS:
            continue
        if rel_str == "packaging/audit_clean.py":
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pat in SECRET_PATTERNS:
            for match in pat.finditer(content):
                line_no = content.count("\n", 0, match.start()) + 1
                issues.append(f"[{label}] {rel_str}:{line_no}")
        for match in USER_HOME_RE.finditer(content):
            user_seg = match.group(1).strip("<>").lower()
            if user_seg not in SAFE_USER_PLACEHOLDERS:
                line_no = content.count("\n", 0, match.start()) + 1
                issues.append(f"[Hardcoded user home path] {rel_str}:{line_no}")
    return issues


def main() -> int:
    issues = run_audit()
    if issues:
        print("PRIVACY AUDIT FAILED:")
        for item in issues:
            print("  -", item)
        return 1
    print(f"PRIVACY AUDIT PASSED: {ROOT} is clean (0 secrets, 0 personal paths, 0 user databases).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
