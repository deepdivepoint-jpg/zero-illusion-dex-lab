#!/usr/bin/env python3
"""Capture 100% authentic CoinGecko Analyst Pro (second-level OHLCV + Megafilter) + Solana RPC snapshots."""

from __future__ import annotations

import argparse
import tempfile
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.coingecko.client import load_env_key_safely  # noqa: E402

from app.integrity import load_verified  # noqa: E402

OUT_DIR = ROOT / "fixtures" / "verified_coingecko_snapshots"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def sha16(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def fnum(val: object, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def publish_capture(master, archive, destination):
    # Historical receipts, RWA identity evidence, and v0.4.x collateral addendum keep their original collection times.
    for key in ("mainnet_v1_rpc_envelopes", "rwa_verified_usdc_pools"):
        master[key] = archive[key]
    if "v040_rwa_collateral_bundle" in archive:
        master["v040_rwa_collateral_bundle"] = archive["v040_rwa_collateral_bundle"]
        v4_specs = {
            s.get("symbol")
            for s in (master["v040_rwa_collateral_bundle"].get("rwa_specs") or [])
            if s.get("mint")
        }
        if v4_specs != {"NVDAx", "AAPLx", "TSLAx", "SPYx", "GLDx", "USDY", "PAXG"}:
            raise ValueError("Incomplete v040_rwa_collateral_bundle specs")
    receipts = master["mainnet_v1_rpc_envelopes"]
    statuses = {entry["result"]["meta"]["err"] is None for entry in receipts.values()
                if entry["result"]["version"] == 1}
    assets = master["rwa_verified_usdc_pools"]["payload"]["pool_activity"]
    symbols = {asset["sym"] for asset in assets if asset.get("mint") and asset.get("pool")}
    if statuses != {True, False} or symbols != {"NVDAx", "AAPLx", "TSLAx", "SPYx", "GLDx", "USDY", "PAXG"}:
        raise ValueError("Incomplete archived release evidence")
    if not master.get("pools"):
        raise ValueError("Empty trading cohort")
    master["bundle_sha256_16"] = sha16(master)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        pending = Path(handle.name)
    try:
        pending.write_text(json.dumps(master, separators=(",", ":")), encoding="utf-8")
        load_verified(pending)
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)


def main() -> int:
    default_file = OUT_DIR / "solana_longtail_verified_cohort.json"
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=default_file)
    parser.add_argument("--output", type=Path, default=default_file)
    args = parser.parse_args()
    archive = load_verified(args.archive)
    pro_key = load_env_key_safely("CG_PRO_API_KEY")
    demo_key = load_env_key_safely("CG_DEMO_API_KEY")
    if pro_key:
        base_url = "https://pro-api.coingecko.com/api/v3/onchain"
        headers = {
            "Accept": "application/json",
            "x-cg-pro-api-key": pro_key,
            "User-Agent": "ZeroIllusionDexLab/0.1",
        }
        tier = "coingecko_analyst_pro"
        pace_sec = 0.25
    elif demo_key:
        base_url = "https://api.coingecko.com/api/v3/onchain"
        headers = {
            "Accept": "application/json",
            "x-cg-demo-api-key": demo_key,
            "User-Agent": "ZeroIllusionDexLab/0.1",
        }
        tier = "coingecko_demo"
        pace_sec = 1.5
    else:
        base_url = "https://api.geckoterminal.com/api/v2"
        headers = {"Accept": "application/json", "User-Agent": "ZeroIllusionDexLab/0.1"}
        tier = "coingecko_onchain_public_v2"
        pace_sec = 3.2

    now_iso = datetime.now(timezone.utc).isoformat()
    client = httpx.Client(timeout=15.0, headers=headers)

    def fetch(path: str) -> dict:
        for attempt in range(4):
            time.sleep(pace_sec if attempt == 0 else 6.0 * attempt)
            r = client.get(base_url + path)
            if r.status_code == 429 and attempt < 3:
                continue
            r.raise_for_status()
            payload = r.json()
            return {
                "provenance": {
                    "source_tier": tier,
                    "endpoint_path": path,
                    "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
                    "payload_sha256_16": sha16(payload),
                    "synthetic": False,
                },
                "payload": payload,
            }
        raise RuntimeError(f"Rate limit exhausted on {path}")

    print(f"[1/4] Fetching Solana long-tail pool cohorts via {tier}...")
    trending = fetch("/networks/solana/trending_pools?page=1")
    new_pools = fetch("/networks/solana/new_pools?page=1")
    megafilter = None
    if tier == "coingecko_analyst_pro":
        try:
            megafilter = fetch(
                "/pools/megafilter?page=1&networks=solana&dexes=pumpswap,raydium,meteora"
            )
        except Exception as exc:
            print(f"  Megafilter note: {exc}")

    all_raw = []
    seen: set[str] = set()
    for bundle in (megafilter, trending, new_pools):
        if not bundle:
            continue
        for item in bundle["payload"].get("data", []):
            addr = (item.get("attributes") or {}).get("address")
            if addr and addr not in seen:
                seen.add(addr)
                all_raw.append(item)

    crashing = sorted(
        all_raw,
        key=lambda x: (
            fnum(
                ((x.get("attributes") or {}).get("price_change_percentage") or {}).get(
                    "h24"
                ),
                0.0,
            ),
            fnum((x.get("attributes") or {}).get("reserve_in_usd"), 1e9),
        ),
    )
    active = sorted(
        all_raw,
        key=lambda x: fnum(
            ((x.get("attributes") or {}).get("volume_usd") or {}).get("h24"), 0.0
        ),
        reverse=True,
    )

    selected = []
    sel_addrs: set[str] = set()
    for grp, take in ((active, 3), (crashing, 3)):
        cnt = 0
        for it in grp:
            a = it["attributes"]["address"]
            if (
                a not in sel_addrs
                and fnum(it["attributes"].get("reserve_in_usd"), 0.0) > 400
            ):
                sel_addrs.add(a)
                selected.append(it)
                cnt += 1
                if cnt >= take:
                    break

    rwa_search = None
    for q in ("USDY", "xStock", "PAXG"):
        try:
            res = fetch(f"/search/pools?query={q}&network=solana")
            items = res["payload"].get("data", [])
            if items:
                rwa_search = res
                top_rwa = items[0]
                a = top_rwa["attributes"]["address"]
                if a not in sel_addrs:
                    sel_addrs.add(a)
                    selected.append(top_rwa)
                print(
                    f"  Added RWA reference pool ({q}): {top_rwa['attributes'].get('name')}"
                )
                break
        except Exception:
            pass

    print(
        f"[2/4] Capturing OHLCV (second + minute) & trade tapes for {len(selected)} Solana pools..."
    )
    pool_bundles = {}
    sample_tx_sig = None
    sample_tx_pool = None

    for idx, it in enumerate(selected, 1):
        addr = it["attributes"]["address"]
        name = it["attributes"].get("name", addr[:8])
        print(
            f"  ({idx}/{len(selected)}) {name} [{addr}] reserve=${fnum(it['attributes'].get('reserve_in_usd')):,.0f}"
        )
        try:
            info = fetch(f"/networks/solana/pools/{addr}")
            ohlcv_m1 = fetch(
                f"/networks/solana/pools/{addr}/ohlcv/minute?aggregate=1&limit=180"
            )
            ohlcv_s1 = None
            if tier == "coingecko_analyst_pro":
                try:
                    ohlcv_s1 = fetch(
                        f"/networks/solana/pools/{addr}/ohlcv/second?aggregate=1&limit=300"
                    )
                except Exception:
                    ohlcv_s1 = None
            trades = fetch(f"/networks/solana/pools/{addr}/trades")
            tr_list = trades["payload"].get("data", [])
            if sample_tx_sig is None and tr_list:
                sample_tx_sig = tr_list[0]["attributes"].get("tx_hash")
                sample_tx_pool = addr
            pool_bundles[addr] = {
                "summary": it,
                "pool_detail": info,
                "ohlcv_minute": ohlcv_m1,
                "ohlcv_second": ohlcv_s1,
                "trades": trades,
            }
        except Exception as exc:
            print(f"    WARN skipping {addr}: {exc}")

    print("[3/4] Capturing real Solana Mainnet RPC parsed swap transaction...")
    rpc_url = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    rpc_snapshot = None
    if sample_tx_sig:
        try:
            rr = httpx.post(
                rpc_url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "getTransaction",
                    "params": [
                        sample_tx_sig,
                        {
                            "encoding": "jsonParsed",
                            "maxSupportedTransactionVersion": 1,
                            "commitment": "finalized",
                        },
                    ],
                },
                timeout=15.0,
            )
            rr.raise_for_status()
            rpc_json = rr.json()
            if rpc_json.get("result"):
                rpc_snapshot = {
                    "provenance": {
                        "source_tier": "solana_mainnet_rpc",
                        "endpoint_path": f"rpc:getTransaction:{sample_tx_sig}",
                        "rpc_method": "getTransaction(jsonParsed)",
                        "tx_signature": sample_tx_sig,
                        "pool_address": sample_tx_pool,
                        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
                        "payload_sha256_16": sha16(rpc_json["result"]),
                        "synthetic": False,
                    },
                    "result": rpc_json["result"],
                }
        except Exception as exc:
            print(f"  WARN Solana RPC capture: {exc}")

    master = {
        "synthetic": False,
        "schema_version": 1,
        "captured_at_utc": now_iso,
        "source_tier": tier,
        "pool_count": len(pool_bundles),
        "cohort_feeds": {
            "megafilter": megafilter,
            "trending": trending,
            "new_pools": new_pools,
            "rwa_search": rwa_search,
        },
        "pools": pool_bundles,
        "sample_solana_rpc_tx": rpc_snapshot,
    }
    out_file = args.output
    publish_capture(master, archive, out_file)
    print(
        f"[4/4] Saved verified snapshot: {out_file} ({out_file.stat().st_size / 1024:.1f} KB, pools={len(pool_bundles)}, tier={tier})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
