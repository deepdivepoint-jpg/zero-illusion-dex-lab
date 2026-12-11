"""Validate stored documents before use. Hashes check consistency, not authorship."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def sha16(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()[:16]


def date(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
        raise ValueError("Invalid capture time")


def check_nested(node):
    count = 0
    if isinstance(node, list):
        return sum(check_nested(x) for x in node)
    if not isinstance(node, dict):
        return 0
    if "synthetic" in node and node["synthetic"] is not False:
        raise ValueError("Invalid source flag")
    if "provenance" in node:
        p = node["provenance"]
        date(p["fetched_at_utc"])
        if p.get("synthetic") is not False or not p.get("endpoint_path"):
            raise ValueError("Missing provenance")
        payload = node.get("payload", node.get("result"))
        if payload is None or sha16(payload) != p["payload_sha256_16"]:
            raise ValueError("Source digest mismatch")
        count += 1
    return count + sum(check_nested(v) for v in node.values())


def load_verified(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    expected = raw.pop("bundle_sha256_16", None)
    if raw.get("synthetic") is not False or not expected or sha16(raw) != expected:
        raise ValueError("Invalid capture digest or source flag")
    date(raw["captured_at_utc"])
    if not check_nested(raw):
        raise ValueError("Empty source coverage")
    return dict(raw, bundle_sha256_16=expected)
