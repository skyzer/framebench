#!/usr/bin/env python3
"""Fail-closed PII, private path, hostname, and secret leak scrubber for FrameBench artifacts."""
from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERNS = [
    ("macos_home_path", re.compile(r"/Users/[A-Za-z0-9._-]+")),
    ("linux_home_path", re.compile(r"/home/[A-Za-z0-9._-]+")),
    ("ipv4_private", re.compile(r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b")),
    ("tailscale_host", re.compile(r"\.ts\.net\b", re.IGNORECASE)),
    ("mac_address", re.compile(r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b")),
    ("token_leak", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})\b")),
    ("private_host_alias", re.compile(r"\b(?:a-gpu-6000|mac-studio-256|megamozg)\b", re.IGNORECASE)),
]

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}
TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".yml", ".yaml", ".py", ".html", ".css", ".js", ".mjs", ".cjs", ".ts", ".txt", ".sh", ".log"}


def scan_text(text: str, source_label: str = "<memory>") -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in PATTERNS:
            if rx.search(line):
                findings.append(f"{source_label}:{lineno}: [{name}] matched")
    return findings


def scan_paths(roots: list[Path]) -> list[str]:
    findings: list[str] = []
    for root in roots:
        files = [root] if root.is_file() else sorted(root.rglob("*"))
        for path in files:
            if not path.is_file():
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES and path.name != "_headers":
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            findings.extend(scan_text(text, str(path)))
    return findings


def main() -> int:
    targets = [Path(arg) for arg in sys.argv[1:]] or [Path(".")]
    findings = scan_paths(targets)
    if findings:
        for f in findings:
            print(f"LEAK_DETECTED: {f}", file=sys.stderr)
        return 1
    print("SCRUBBER_OK: zero PII/path/secret leaks detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
