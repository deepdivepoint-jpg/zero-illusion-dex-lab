#!/usr/bin/env python3
"""Fail-closed pre-publish secret & key scanner for public hackathon submission."""
import re
import subprocess
import sys
from pathlib import Path

PATTERNS = [
    ("CoinGecko API Key", re.compile(r"CG-[A-Za-z0-9]{16,}")),
    ("Private Key Header", re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY")),
    ("Env Key Assignment", re.compile(r"(?:CG_PRO_API_KEY|CG_DEMO_API_KEY|HELIUS_API_KEY)\s*=\s*(?!YOUR_|REPLACE_|\"\")[A-Za-z0-9_-]{12,}")),
]

def main() -> int:
    root = Path(__file__).resolve().parents[1]
    files = subprocess.check_output(["git", "-C", str(root), "ls-files"], text=True).splitlines()
    hits = []
    for rel in files:
        p = root / rel
        if not p.is_file() or p.stat().st_size > 5_000_000:
            continue
        txt = p.read_text(errors="replace")
        for name, rx in PATTERNS:
            for m in rx.finditer(txt):
                hits.append(f"{rel}: {name} match ({m.group(0)[:8]}...)")
    if hits:
        print("SECRET SCAN FAILED:", file=sys.stderr)
        for h in hits:
            print("  -", h, file=sys.stderr)
        return 1
    print(f"SECRET SCAN OK ({len(files)} tracked files clean)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
