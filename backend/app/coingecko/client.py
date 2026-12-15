"""3-Tier CoinGecko Onchain API Client (Analyst Pro -> Demo -> Public Onchain -> Verified Snapshot) with SQLite TTL Cache."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote
import httpx
from app.integrity import load_verified

from app.models import DataProvenance, PoolSummary, RwaAssetProfile

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SNAPSHOT_PATH = (
    REPO_ROOT
    / "fixtures"
    / "verified_coingecko_snapshots"
    / "solana_longtail_verified_cohort.json"
)
DEFAULT_CACHE_DB = REPO_ROOT / ".cache_coingecko.sqlite3"


def load_env_key_safely(var_name: str) -> str:
    """Read credential from environment, project .env, or ~/.env without logging its value."""
    val = os.environ.get(var_name, "").strip()
    if val and not val.startswith(("YOUR_", "REPLACE_")):
        return val
    for env_path in (REPO_ROOT / ".env", Path.home() / ".env"):
        if env_path.is_file():
            for raw_line in env_path.read_text(
                encoding="utf-8", errors="ignore"
            ).splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                if k.strip() == var_name:
                    cleaned = v.strip().strip('"').strip("'")
                    if cleaned and not cleaned.startswith(("YOUR_", "REPLACE_")):
                        return cleaned
    return ""


KNOWN_RWA_KEYWORDS = (
    "usdy",
    "paxg",
    "xstock",
    "aaplx",
    "nvdax",
    "tslax",
    "spyx",
    "gldx",
    "ondo",
    "buidl",
    "xaut",
    "wbtc",
)
KNOWN_MAJOR_MINTS = {
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}

RWA_UNDERLYING_DESCRIPTIONS = {
    "AAPLx": "Apple Inc. equity tracker (xStocks) · benchmarked to contemporaneous AAPL bid/ask & multiplier",
    "NVDAx": "NVIDIA Corp. equity tracker (xStocks) · benchmarked to contemporaneous NVDA bid/ask & multiplier",
    "TSLAx": "Tesla Inc. equity tracker (xStocks) · benchmarked to contemporaneous TSLA bid/ask & multiplier",
    "SPYx": "SPDR S&P 500 ETF Trust tracker (xStocks) · SPY ETF spot (distinct from SPX index)",
    "GLDx": "SPDR Gold Shares ETF tracker (xStocks) · GLD ETF spot (distinct from 1 oz bullion)",
    "USDY": "Ondo yield-bearing short-term US Treasuries token · continuous issuer price (not $1.00 peg)",
    "PAXG": "Paxos native Solana gold token · 1 fine troy oz London Good Delivery gold bullion",
}


def _sha16(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()[:16]


def _fnum(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _inum(val: Any, default: int = 0) -> int:
    try:
        return int(val) if val is not None else default
    except (TypeError, ValueError):
        return default


class CoinGeckoOnchainClient:
    """Grounded CoinGecko Onchain client ensuring 60s judge runnability with or without an API key."""

    def __init__(
        self,
        pro_api_key: Optional[str] = None,
        demo_api_key: Optional[str] = None,
        snapshot_path: Path = DEFAULT_SNAPSHOT_PATH,
        cache_db_path: Path = DEFAULT_CACHE_DB,
        cache_ttl_sec: int = 300,
    ) -> None:
        raw_pro = (
            pro_api_key
            if pro_api_key is not None
            else (
                load_env_key_safely("COINGECKO_API_KEY")
                or load_env_key_safely("CG_PRO_API_KEY")
            )
        ).strip()
        raw_demo = (
            demo_api_key
            if demo_api_key is not None
            else load_env_key_safely("CG_DEMO_API_KEY")
        ).strip()
        self.pro_api_key = "" if raw_pro.startswith(("YOUR_", "REPLACE_")) else raw_pro
        self.demo_api_key = (
            "" if raw_demo.startswith(("YOUR_", "REPLACE_")) else raw_demo
        )
        self.snapshot_path = snapshot_path
        self.cache_db_path = cache_db_path
        self.cache_ttl_sec = cache_ttl_sec
        self._last_live_call_ts = 0.0
        self._recent_live_timestamps: list[float] = []
        self._circuit_open_until: float = 0.0
        self._live_lock = threading.Lock()
        self._snapshot_cache: Optional[dict[str, Any]] = None
        self._init_sqlite()

    @property
    def active_tier(self) -> str:
        if self.pro_api_key:
            return "coingecko_analyst_pro"
        if self.demo_api_key:
            return "coingecko_demo"
        return "coingecko_onchain_public_v2"

    def _base_url_and_headers(self) -> tuple[str, dict[str, str], float]:
        if self.pro_api_key:
            return (
                "https://pro-api.coingecko.com/api/v3/onchain",
                {
                    "Accept": "application/json",
                    "x-cg-pro-api-key": self.pro_api_key,
                    "User-Agent": "ZeroIllusionDexLab/0.3",
                },
                0.15,
            )
        if self.demo_api_key:
            return (
                "https://api.coingecko.com/api/v3/onchain",
                {
                    "Accept": "application/json",
                    "x-cg-demo-api-key": self.demo_api_key,
                    "User-Agent": "ZeroIllusionDexLab/0.3",
                },
                1.2,
            )
        return (
            "https://api.geckoterminal.com/api/v2",
            {"Accept": "application/json", "User-Agent": "ZeroIllusionDexLab/0.3"},
            2.1,
        )

    def _init_sqlite(self) -> None:
        try:
            with sqlite3.connect(self.cache_db_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS http_cache (
                        cache_key TEXT PRIMARY KEY,
                        tier TEXT NOT NULL,
                        endpoint_path TEXT NOT NULL,
                        fetched_at_utc TEXT NOT NULL,
                        fetched_unix REAL NOT NULL,
                        payload_json TEXT NOT NULL
                    )
                    """
                )
        except sqlite3.Error:
            pass

    def load_verified_snapshot(self) -> dict[str, Any]:
        if self._snapshot_cache is None:
            if not self.snapshot_path.is_file():
                raise FileNotFoundError("Missing cohort")
            self._snapshot_cache = load_verified(self.snapshot_path)
        return self._snapshot_cache

    def _get_cached(self, path: str) -> Optional[tuple[dict[str, Any], DataProvenance]]:
        key = f"{self.active_tier}:{path}"
        try:
            with sqlite3.connect(self.cache_db_path) as conn:
                row = conn.execute(
                    "SELECT tier, endpoint_path, fetched_at_utc, fetched_unix, payload_json FROM http_cache WHERE cache_key = ?",
                    (key,),
                ).fetchone()
                if row and (time.time() - float(row[3])) <= self.cache_ttl_sec:
                    payload = json.loads(row[4])
                    prov = DataProvenance(
                        source_tier=row[0],
                        endpoint_path=row[1],
                        fetched_at_utc=row[2],
                        payload_sha256_16=_sha16(payload),
                        is_cached=True,
                        synthetic=False,
                    )
                    return payload, prov
        except Exception:
            pass
        return None

    def _put_cached(
        self, path: str, tier: str, fetched_at_utc: str, payload: dict[str, Any]
    ) -> None:
        key = f"{tier}:{path}"
        try:
            with sqlite3.connect(self.cache_db_path) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO http_cache VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        key,
                        tier,
                        path,
                        fetched_at_utc,
                        time.time(),
                        json.dumps(payload, separators=(",", ":")),
                    ),
                )
        except Exception:
            pass

    def request_json(
        self, path: str, prefer_live: bool = True
    ) -> tuple[dict[str, Any], DataProvenance]:
        if prefer_live:
            cached = self._get_cached(path)
            if cached is not None:
                return cached

            base_url, headers, min_interval = self._base_url_and_headers()
            with self._live_lock:
                now_mono = time.monotonic()
                if now_mono < self._circuit_open_until:
                    raise ValueError(
                        "Live circuit paused to protect quota. Select snapshot mode explicitly."
                    )
                now_wall = time.time()
                self._recent_live_timestamps = [
                    t for t in self._recent_live_timestamps if now_wall - t < 60.0
                ]
                if len(self._recent_live_timestamps) >= 20:
                    raise ValueError(
                        "Live rolling 60s budget reached (20 outbound attempts). Select snapshot mode explicitly."
                    )
                wait = min_interval - (now_wall - self._last_live_call_ts)
                reserved_wall = now_wall + (wait if wait > 0 else 0.0)
                self._last_live_call_ts = reserved_wall
                self._recent_live_timestamps.append(reserved_wall)

            if wait > 0:
                time.sleep(wait)

            try:
                with httpx.Client(timeout=10.0, headers=headers, follow_redirects=False) as client:
                    # A different request may have opened the circuit during pacing.
                    # Convert the reserved slot to an actual attempt only at dispatch.
                    with self._live_lock:
                        if reserved_wall in self._recent_live_timestamps:
                            self._recent_live_timestamps.remove(reserved_wall)
                        if time.monotonic() < self._circuit_open_until:
                            if self._last_live_call_ts == reserved_wall:
                                self._last_live_call_ts = max(self._recent_live_timestamps, default=0.0)
                            raise ValueError("Live circuit paused")
                        if len(self._recent_live_timestamps) >= 20:
                            raise ValueError("Live rolling 60s budget reached")
                        self._recent_live_timestamps.append(time.time())
                    resp = client.get(base_url + path)
                    with self._live_lock:
                        if resp.status_code == 429:
                            self._circuit_open_until = time.monotonic() + 60.0
                            raise ValueError("Upstream 429")
                        if resp.status_code in (401, 403):
                            self._circuit_open_until = float("inf")
                            raise ValueError("Upstream auth error")
                        if resp.status_code >= 500:
                            self._circuit_open_until = time.monotonic() + 15.0
                            raise ValueError("Upstream 5xx")
                    resp.raise_for_status()
                    payload = resp.json()
                    now_iso = datetime.now(timezone.utc).isoformat()
                    tier = self.active_tier
                    self._put_cached(path, tier, now_iso, payload)
                    return payload, DataProvenance(
                        source_tier=tier,
                        endpoint_path=path,
                        fetched_at_utc=now_iso,
                        payload_sha256_16=_sha16(payload),
                        is_cached=False,
                        synthetic=False,
                    )
            except Exception:
                raise ValueError(
                    "Live request failed. Select snapshot mode explicitly."
                ) from None

        return self._lookup_in_snapshot(path)

    def _lookup_in_snapshot(self, path: str) -> tuple[dict[str, Any], DataProvenance]:
        snap = self.load_verified_snapshot()
        pools = snap.get("pools", {})
        for addr, bundle in pools.items():
            if f"/pools/{addr}/ohlcv/second" in path and bundle.get("ohlcv_second"):
                b = bundle["ohlcv_second"]
                return b["payload"], DataProvenance(
                    **{
                        **b["provenance"],
                        "source_tier": "verified_snapshot",
                        "is_cached": True,
                        "candle_resolution_sec": 1,
                    }
                )
            if f"/pools/{addr}/ohlcv/" in path:
                b = bundle["ohlcv_minute"]
                return b["payload"], DataProvenance(
                    **{
                        **b["provenance"],
                        "source_tier": "verified_snapshot",
                        "is_cached": True,
                        "candle_resolution_sec": 60,
                    }
                )
            if f"/pools/{addr}/trades" in path:
                b = bundle["trades"]
                return b["payload"], DataProvenance(
                    **{
                        **b["provenance"],
                        "source_tier": "verified_snapshot",
                        "is_cached": True,
                    }
                )
            if path.endswith(f"/pools/{addr}"):
                b = bundle["pool_detail"]
                return b["payload"], DataProvenance(
                    **{
                        **b["provenance"],
                        "source_tier": "verified_snapshot",
                        "is_cached": True,
                    }
                )

        feeds = snap.get("cohort_feeds", {})
        if "trending_pools" in path and feeds.get("trending"):
            b = feeds["trending"]
            return b["payload"], DataProvenance(
                **{
                    **b["provenance"],
                    "source_tier": "verified_snapshot",
                    "is_cached": True,
                }
            )
        if "new_pools" in path and feeds.get("new_pools"):
            b = feeds["new_pools"]
            return b["payload"], DataProvenance(
                **{
                    **b["provenance"],
                    "source_tier": "verified_snapshot",
                    "is_cached": True,
                }
            )

        raise ValueError(
            f"Path not available in verified snapshot and live query disabled/failed: {path}"
        )

    @staticmethod
    def parse_pool_item(item: dict[str, Any], prov: DataProvenance) -> PoolSummary:
        attrs = item.get("attributes") or {}
        rels = item.get("relationships") or {}
        base_id = ((rels.get("base_token") or {}).get("data") or {}).get("id", "")
        quote_id = ((rels.get("quote_token") or {}).get("data") or {}).get("id", "")
        dex_id = ((rels.get("dex") or {}).get("data") or {}).get("id", "solana_dex")
        base_addr = base_id.replace("solana_", "")
        quote_addr = quote_id.replace("solana_", "")

        name = str(attrs.get("name") or "UNKNOWN/SOL")
        reserve_usd = _fnum(attrs.get("reserve_in_usd"), 0.0)
        vol_h24 = _fnum((attrs.get("volume_usd") or {}).get("h24"), 0.0)
        chg_h1 = _fnum((attrs.get("price_change_percentage") or {}).get("h1"), 0.0)
        chg_h24 = _fnum((attrs.get("price_change_percentage") or {}).get("h24"), 0.0)
        tx_h24 = (attrs.get("transactions") or {}).get("h24") or {}
        buys = _inum(tx_h24.get("buys"), 0)
        sells = _inum(tx_h24.get("sells"), 0)

        lower_name = name.lower()
        if any(k in lower_name for k in KNOWN_RWA_KEYWORDS):
            asset_class = "tokenized_rwa_or_reference"
        elif base_addr in KNOWN_MAJOR_MINTS and quote_addr in KNOWN_MAJOR_MINTS:
            asset_class = "established_solana"
        elif reserve_usd >= 500_000:
            asset_class = "established_solana"
        else:
            asset_class = "long_tail_meme"

        if (
            reserve_usd < 8_000
            or chg_h24 <= -65.0
            or (buys + sells < 15 and reserve_usd < 25_000)
        ):
            survival = "dead_or_collapsed"
        elif chg_h24 <= -30.0 or reserve_usd < 25_000:
            survival = "distressed"
        else:
            survival = "active"

        fee_bps = (
            25.0
            if "raydium" in dex_id
            else (
                30.0 if "pumpswap" in dex_id else (100.0 if "pump" in dex_id else 30.0)
            )
        )

        return PoolSummary(
            pool_address=str(
                attrs.get("address") or item.get("id", "").replace("solana_", "")
            ),
            name=name,
            dex_id=dex_id,
            base_token_address=base_addr,
            quote_token_address=quote_addr,
            base_token_price_usd=_fnum(attrs.get("base_token_price_usd"), 0.0),
            reserve_in_usd=reserve_usd,
            volume_h24_usd=vol_h24,
            price_change_h1_pct=chg_h1,
            price_change_h24_pct=chg_h24,
            buys_h24=buys,
            sells_h24=sells,
            pool_created_at=attrs.get("pool_created_at"),
            asset_class=asset_class,
            survival_status=survival,
            dex_fee_bps=fee_bps,
            provenance=prov,
        )

    def get_cohort_pools(self, prefer_live: bool = False) -> list[PoolSummary]:
        """Return Solana long-tail cohort explicitly containing active, distressed, dead, and RWA/reference pools."""
        if prefer_live and self.pro_api_key:
            payload, prov = self.request_json(
                "/pools/megafilter?page=1&networks=solana&dexes=pumpswap,raydium,meteora",
                prefer_live=True,
            )
            return [self.parse_pool_item(it, prov) for it in payload.get("data", [])]

        snap = self.load_verified_snapshot()
        pools_map = snap.get("pools", {})
        if not prefer_live and pools_map:
            out: list[PoolSummary] = []
            for addr, bundle in pools_map.items():
                detail = bundle["pool_detail"]
                prov = DataProvenance(
                    **{
                        **detail["provenance"],
                        "source_tier": "verified_snapshot",
                        "is_cached": True,
                    }
                )
                out.append(self.parse_pool_item(detail["payload"]["data"], prov))
            return out

        seen: set[str] = set()
        merged: list[PoolSummary] = []
        for path in (
            "/networks/solana/trending_pools?page=1",
            "/networks/solana/new_pools?page=1",
        ):
            payload, prov = self.request_json(path, prefer_live=prefer_live)
            for it in payload.get("data", []):
                ps = self.parse_pool_item(it, prov)
                if ps.pool_address and ps.pool_address not in seen:
                    seen.add(ps.pool_address)
                    merged.append(ps)
        return merged

    def get_pool_summary(
        self, pool_address: str, prefer_live: bool = False
    ) -> PoolSummary:
        payload, prov = self.request_json(
            f"/networks/solana/pools/{pool_address}", prefer_live=prefer_live
        )
        return self.parse_pool_item(payload["data"], prov)

    @staticmethod
    def _filter_closed_candles(
        candles: list[tuple[int, float, float, float, float, float]],
        sec: int,
        fetched_at_utc: Optional[str],
    ) -> list[tuple[int, float, float, float, float, float]]:
        if not fetched_at_utc or sec <= 0:
            return candles
        try:
            cutoff = int(
                datetime.fromisoformat(str(fetched_at_utc).replace("Z", "+00:00")).timestamp()
            )
        except ValueError:
            return candles
        return [c for c in candles if c[0] + sec <= cutoff]

    def get_pool_ohlcv(
        self,
        pool_address: str,
        prefer_live: bool = False,
        prefer_second_timeframe: bool = True,
        limit: int = 180,
    ) -> tuple[list[tuple[int, float, float, float, float, float]], DataProvenance]:
        """Fetch sorted (ts, open, high, low, close, volume_usd) closed candles up to fetched_at_utc."""
        if prefer_second_timeframe and (self.pro_api_key or not prefer_live):
            try:
                payload, prov = self.request_json(
                    f"/networks/solana/pools/{pool_address}/ohlcv/second?aggregate=1&limit={limit}",
                    prefer_live=prefer_live,
                )
                raw = ((payload.get("data") or {}).get("attributes") or {}).get(
                    "ohlcv_list"
                ) or []
                if len(raw) >= 20 and prov.candle_resolution_sec in (None, 1):
                    candles = sorted(
                        [
                            (
                                int(r[0]),
                                float(r[1]),
                                float(r[2]),
                                float(r[3]),
                                float(r[4]),
                                float(r[5]),
                            )
                            for r in raw
                            if len(r) >= 6
                        ],
                        key=lambda x: x[0],
                    )
                    prov.candle_resolution_sec = 1
                    original_count = len(candles)
                    candles = self._filter_closed_candles(candles, 1, prov.fetched_at_utc)
                    prov.unclosed_bars_dropped = original_count - len(candles)
                    return candles, prov
            except Exception:
                pass

        payload, prov = self.request_json(
            f"/networks/solana/pools/{pool_address}/ohlcv/minute?aggregate=1&limit={limit}",
            prefer_live=prefer_live,
        )
        raw = ((payload.get("data") or {}).get("attributes") or {}).get(
            "ohlcv_list"
        ) or []
        candles = sorted(
            [
                (
                    int(r[0]),
                    float(r[1]),
                    float(r[2]),
                    float(r[3]),
                    float(r[4]),
                    float(r[5]),
                )
                for r in raw
                if len(r) >= 6
            ],
            key=lambda x: x[0],
        )
        prov.candle_resolution_sec = 60
        original_count = len(candles)
        candles = self._filter_closed_candles(candles, 60, prov.fetched_at_utc)
        prov.unclosed_bars_dropped = original_count - len(candles)
        return candles, prov

    def get_pool_trades(
        self, pool_address: str, prefer_live: bool = False
    ) -> tuple[list[dict[str, Any]], DataProvenance]:
        payload, prov = self.request_json(
            f"/networks/solana/pools/{pool_address}/trades", prefer_live=prefer_live
        )
        rows = []
        for item in payload.get("data", []):
            attrs = item.get("attributes") or {}
            rows.append(attrs)
        return rows, prov

    def get_pool_trades_range(
        self,
        pool_address: str,
        from_ts: Optional[int] = None,
        to_ts: Optional[int] = None,
        max_pages: int = 2,
        prefer_live: bool = False,
    ) -> tuple[list[dict[str, Any]], list[DataProvenance]]:
        """Analyst `/pools/{pool_address}/trades/range` with cursor pagination; falls back to snapshot tape."""
        if (
            prefer_live
            and self.pro_api_key
            and from_ts is not None
            and to_ts is not None
        ):
            rows: list[dict[str, Any]] = []
            provs: list[DataProvenance] = []
            cursor: Optional[str] = None
            for _ in range(max(1, max_pages)):
                q = f"/networks/solana/pools/{pool_address}/trades/range?from={int(from_ts)}&to={int(to_ts)}&per_page=300&include_anomalous=true"
                if cursor:
                    q += f"&cursor={quote(cursor, safe='')}"
                payload, prov = self.request_json(q, prefer_live=True)
                provs.append(prov)
                for item in payload.get("data", []):
                    rows.append(item.get("attributes") or {})
                cursor = (payload.get("meta") or {}).get("next_cursor")
                if not cursor:
                    break
            return rows, provs

        rows, prov = self.get_pool_trades(pool_address, prefer_live=prefer_live)
        if from_ts is not None or to_ts is not None:
            filtered = []
            for tr in rows:
                ts_raw = tr.get("block_timestamp")
                if not ts_raw:
                    continue
                try:
                    unix = int(
                        datetime.fromisoformat(
                            str(ts_raw).replace("Z", "+00:00")
                        ).timestamp()
                    )
                except Exception:
                    continue
                if (from_ts is None or unix >= from_ts) and (
                    to_ts is None or unix <= to_ts
                ):
                    filtered.append(tr)
            return filtered, [prov]
        return rows, [prov]

    def get_wallet_trades(
        self,
        wallet_address: str,
        prefer_live: bool = False,
    ) -> tuple[list[dict[str, Any]], list[DataProvenance]]:
        """Direct `wallet -> signature -> pool` discovery via Analyst `/wallets/{address}/trades` or snapshot index."""
        if prefer_live and self.pro_api_key:
            path = f"/networks/solana/wallets/{wallet_address}/trades?trading_period=7d&per_page=100"
            payload, prov = self.request_json(path, prefer_live=True)
            rows = []
            for item in payload.get("data", []):
                attrs = dict(item.get("attributes") or {})
                rels = item.get("relationships") or {}
                pool_id = ((rels.get("pool") or {}).get("data") or {}).get("id", "")
                if not attrs.get("pool_address") and pool_id:
                    attrs["pool_address"] = pool_id.replace("solana_", "")
                rows.append(attrs)
            return rows, [prov]

        snap = self.load_verified_snapshot()
        matched_rows: list[dict[str, Any]] = []
        provs: list[DataProvenance] = []
        for addr, bundle in (snap.get("pools") or {}).items():
            tr_bundle = bundle.get("trades")
            if not tr_bundle:
                continue
            pool_hits = []
            for item in (tr_bundle.get("payload") or {}).get("data", []):
                attrs = item.get("attributes") or {}
                if attrs.get("tx_from_address") == wallet_address:
                    enriched = dict(attrs)
                    enriched["pool_address"] = addr
                    pool_hits.append(enriched)
            if pool_hits:
                matched_rows.extend(pool_hits)
                provs.append(
                    DataProvenance(
                        **{
                            **tr_bundle["provenance"],
                            "source_tier": "verified_snapshot",
                            "is_cached": True,
                        }
                    )
                )
        return matched_rows, provs

    def get_rwa_verified_pools(
        self,
    ) -> tuple[list[RwaAssetProfile], Optional[DataProvenance]]:
        snap = self.load_verified_snapshot()
        rwa_bundle = snap.get("rwa_verified_usdc_pools")
        if not rwa_bundle:
            return [], None
        prov = DataProvenance(
            **{
                **rwa_bundle["provenance"],
                "is_cached": True,
            }
        )
        items: list[RwaAssetProfile] = []
        for entry in (rwa_bundle.get("payload") or {}).get("pool_activity", []):
            sym = str(entry.get("sym") or "")
            h24 = entry.get("h24") or {}
            items.append(
                RwaAssetProfile(
                    symbol=sym,
                    mint=str(entry.get("mint") or ""),
                    primary_usdc_pool=str(entry.get("pool") or ""),
                    venue=str(entry.get("venue") or ""),
                    underlying_description=RWA_UNDERLYING_DESCRIPTIONS.get(
                        sym, f"{sym} tokenized RWA"
                    ),
                    h24_buys=_inum(h24.get("buys"), 0),
                    h24_sells=_inum(h24.get("sells"), 0),
                    alternative_usdc_pools=_inum(entry.get("alternatives"), 0),
                )
            )
        return items, prov
