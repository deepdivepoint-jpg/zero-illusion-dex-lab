#!/usr/bin/env python3
"""Scan the working tree, staged blobs and reachable history. Never print matches."""

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = [
    (
        "provider credential",
        re.compile(
            r"(?<![A-Za-z0-9])CG-[A-Za-z0-9_-]{16,}|xox[baprs]-[\w-]{15,}|gh[pousr]_[\w]{20,}|AKIA[A-Z0-9]{16}|https://hooks[.]slack[.]com/services/[A-Za-z0-9/]+"
        ),
    ),
    ("private key", re.compile(r"BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY")),
    (
        "secret assignment",
        re.compile(
            r"""(?i)(?:COINGECKO_API_KEY|CG_PRO_API_KEY|CG_DEMO_API_KEY|HELIUS_API_KEY|PATROL_DISPATCH_TOKEN|ALERT_WEBHOOK_URL)["']?[ \t]*[:=][ \t]*["']?(?!YOUR_|REPLACE_)[a-z0-9_:/.-]{12,}"""
        ),
    ),
]


def scan(root, extra=()):
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=root, stderr=subprocess.DEVNULL
        )

    patterns = PATTERNS + list(extra)
    hits = set()

    def inspect(label, raw):
        content = raw.decode("utf-8", "replace")
        for name, rx in patterns:
            if rx.search(content):
                hits.add(f"{label} / {name}")

    staged = git("ls-files", "--stage", "-z").split(b"\0")[:-1]
    if not staged:
        hits.add("empty index")
    blobs = set()
    for entry in staged:
        meta, name = entry.split(b"\t", 1)
        mode, oid, stage = meta.split()
        if stage != b"0" or mode not in (b"100644", b"100755"):
            hits.add("invalid index entry")
        blobs.add(oid)
    files = set(
        git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split(
            b"\0"
        )[:-1]
    )

    def filename(name):
        p = Path(name.decode())
        if (
            (p.name.startswith(".env") and p.name != ".env.example")
            or p.suffix in (".key", ".pem")
            or p.name == "id.json"
        ):
            hits.add("sensitive filename")
        inspect("filename", name)
        return p

    for name in files:
        p = root / filename(name)
        if p.is_symlink() or not p.is_file():
            hits.add("missing or linked file")
            continue
        inspect("working tree", p.read_bytes())
    commits = git("rev-list", "--all").splitlines()
    for commit in commits:
        inspect("commit message", git("show", "-s", "--format=%B", commit))
        for row in git("ls-tree", "-rz", commit).split(b"\0")[:-1]:
            meta, name = row.split(b"\t", 1)
            filename(name)
            if meta.split()[1] == b"blob":
                blobs.add(meta.split()[2])
    for oid in blobs:
        inspect("object " + oid[:10].decode(), git("cat-file", "blob", oid))
    return dict(
        files=len(files),
        staged=len(staged),
        commits=len(commits),
        objects=len(blobs),
        violations=sorted(hits),
    )


if __name__ == "__main__":
    result = scan(Path(__file__).resolve().parents[1])
    print(result)
    sys.exit(int(bool(result["violations"])))
