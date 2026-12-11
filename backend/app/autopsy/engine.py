"""Wallet Swap Execution & Same-Slot MEV Autopsy + Cross-Asset Capacity Sizer."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from app.coingecko.client import CoinGeckoOnchainClient
from app.models import (
    AutopsyRequest,
    AutopsySummaryResponse,
    CapacityCompareResponse,
    CapacityPoint,
    CapacityRequest,
    DataProvenance,
    PoolCapacityCurve,
    SwapAutopsyItem,
)
from app.solana_rpc.parser import SolanaRpcInspector


def _fnum(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _parse_iso_unix(ts_str: Optional[str]) -> int:
    if not ts_str:
        return 0
    try:
        return int(datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


class WalletExecutionAutopsy:
    """Decomposes hidden Solana DEX swap execution losses into CPMM Depth, Latency Drift, and Same-Slot MEV."""

    def __init__(
        self, cg_client: CoinGeckoOnchainClient, rpc_inspector: SolanaRpcInspector
    ) -> None:
        self.cg = cg_client
        self.rpc = rpc_inspector

    def analyze(self, req: AutopsyRequest) -> AutopsySummaryResponse:
        provenances: list[DataProvenance] = []

        # Pick target pool (explicit or most active pool from cohort)
        if req.pool_address:
            pool = self.cg.get_pool_summary(
                req.pool_address, prefer_live=req.prefer_live_api
            )
        else:
            cohort = self.cg.get_cohort_pools(prefer_live=req.prefer_live_api)
            if not cohort:
                raise ValueError("No Solana pools available in cohort.")
            pool = max(cohort, key=lambda p: p.volume_h24_usd)
        if req.pool_address and req.pool_address != pool.pool_address:
            raise ValueError("Pool mismatch")
        provenances.append(pool.provenance)

        trades_raw, trades_prov = self.cg.get_pool_trades(
            pool.pool_address, prefer_live=req.prefer_live_api
        )
        ohlcv, ohlcv_prov = self.cg.get_pool_ohlcv(
            pool.pool_address, prefer_live=req.prefer_live_api
        )
        provenances.extend([trades_prov, ohlcv_prov])

        # Normalize pool trades chronologically (tape order within slot preserved)
        norm_trades: list[dict[str, Any]] = []
        # CoinGecko /trades returns newest first; reverse so earlier intra-slot trades come first!
        for idx, tr in enumerate(reversed(trades_raw)):
            kind = "buy" if str(tr.get("kind", "buy")).lower() == "buy" else "sell"
            fill_px = _fnum(
                tr.get("price_to_in_usd")
                if kind == "buy"
                else tr.get("price_from_in_usd"),
                0.0,
            )
            if fill_px <= 0 or not tr.get("tx_hash") or not tr.get("tx_from_address"):
                continue
            vol_usd = _fnum(tr.get("volume_in_usd"), 0.0)
            slot = int(tr.get("block_number") or 0)
            ts_str = str(tr.get("block_timestamp") or "")
            ts_unix = _parse_iso_unix(ts_str)
            if slot <= 0 or ts_unix <= 0 or vol_usd <= 0:
                continue
            norm_trades.append(
                {
                    "tape_idx": len(norm_trades),
                    "tx_hash": str(tr.get("tx_hash") or f"slot_{slot}_{idx}"),
                    "wallet": str(tr.get("tx_from_address") or "unknown_wallet"),
                    "slot": slot,
                    "ts_str": ts_str
                    or datetime.fromtimestamp(ts_unix, tz=timezone.utc).isoformat(),
                    "ts_unix": ts_unix,
                    "side": kind,
                    "vol_usd": vol_usd,
                    "fill_px": fill_px,
                }
            )

        # Index trades by Solana slot for same-slot front-run / sandwich detection
        by_slot: dict[int, list[dict[str, Any]]] = {}
        for nt in norm_trades:
            by_slot.setdefault(nt["slot"], []).append(nt)

        # Filter target swaps
        candidates = [
            t
            for t in norm_trades
            if (req.tx_signature is None or t["tx_hash"] == req.tx_signature)
            and (req.wallet_address is None or t["wallet"] == req.wallet_address)
        ]
        times = [t["ts_str"] for t in norm_trades if t["ts_unix"]]
        # Optional 1-lamport Solana RPC verification for specific tx_signature
        rpc_fee_by_sig: dict[str, int] = {}
        if req.tx_signature and candidates:
            parsed = self.rpc.get_parsed_transaction(
                req.tx_signature, prefer_live=req.prefer_live_api
            )
            if (
                parsed is not None
                and parsed.err is None
                and any(t["slot"] == parsed.slot for t in candidates)
            ):
                rpc_fee_by_sig[req.tx_signature] = parsed.fee_lamports
                provenances.append(parsed.provenance)

        # Take most meaningful recent swaps
        selected = sorted(
            candidates, key=lambda x: (x["ts_unix"], x["tape_idx"]), reverse=True
        )[: req.max_swaps]
        quote_reserve_usd = pool.reserve_in_usd * 0.5

        items: list[SwapAutopsyItem] = []
        for idx_t, target in enumerate(selected):
            t_pos = target["tape_idx"]
            side = target["side"]
            fill_px = max(target["fill_px"], 1e-12)
            vol_usd = max(target["vol_usd"], 0.01)

            # 1. Pre-signal reference price (from prior trade >= assumed_signal_lead_sec earlier or candle open)
            ref_pre_px = self._lookup_reference_price(
                norm_trades,
                ohlcv,
                t_pos,
                target["ts_unix"] - req.assumed_signal_lead_sec,
                0.0,
            )
            if not ref_pre_px:
                continue
            # 2. Pre-slot price (last trade strictly before this slot)
            pre_slot_px = self._lookup_pre_slot_price(
                norm_trades, t_pos, target["slot"], ref_pre_px
            )

            # Adverse total execution cost vs pre-signal reference (positive = adverse slippage paid by trader)
            if side == "buy":
                total_cost_frac = max(
                    0.0, (fill_px - ref_pre_px) / max(ref_pre_px, 1e-12)
                )
                latency_frac = max(
                    0.0, (pre_slot_px - ref_pre_px) / max(ref_pre_px, 1e-12)
                )
            else:
                total_cost_frac = max(
                    0.0, (ref_pre_px - fill_px) / max(ref_pre_px, 1e-12)
                )
                latency_frac = max(
                    0.0, (ref_pre_px - pre_slot_px) / max(ref_pre_px, 1e-12)
                )

            latency_frac = min(latency_frac, total_cost_frac)
            pure_depth_frac = min(
                max(0.0, total_cost_frac - latency_frac),
                (
                    vol_usd / quote_reserve_usd
                    if side == "buy"
                    else vol_usd / (quote_reserve_usd + vol_usd)
                )
                if quote_reserve_usd > 0
                else 0,
            )
            residual_mev_frac = max(
                0.0, total_cost_frac - latency_frac - pure_depth_frac
            )

            # Inspect same-slot ordering for front-run / classic sandwich pattern
            slot_peers = by_slot.get(target["slot"], [])
            earlier_same_dir = [
                p
                for p in slot_peers
                if p["tape_idx"] < t_pos
                and p["side"] == side
                and p["wallet"] != target["wallet"]
            ]
            later_opp_dir = [
                p
                for p in slot_peers
                if p["tape_idx"] > t_pos
                and p["side"] != side
                and p["wallet"] != target["wallet"]
            ]
            # Check if any single attacker wallet sits on BOTH sides in the same slot (classic sandwich)
            earlier_wallets = {p["wallet"] for p in earlier_same_dir}
            later_wallets = {p["wallet"] for p in later_opp_dir}
            if earlier_wallets & later_wallets:
                pattern = "possible_sandwich"
            elif earlier_same_dir and residual_mev_frac > 0.0005:
                pattern = "same_direction_cluster"
            else:
                pattern = "no_pattern"
            items.append(
                SwapAutopsyItem(
                    tx_signature=target["tx_hash"],
                    slot=target["slot"],
                    timestamp_utc=target["ts_str"],
                    wallet_address=target["wallet"],
                    pool_address=pool.pool_address,
                    pool_name=pool.name,
                    side=side,
                    volume_usd=round(vol_usd, 2),
                    fill_price_usd=round(fill_px, 8),
                    reference_pre_price_usd=round(ref_pre_px, 8),
                    total_execution_cost_bps=round(total_cost_frac * 10_000.0, 2),
                    total_execution_cost_usd=round(vol_usd * total_cost_frac, 4),
                    pure_cpmm_depth_impact_bps=round(pure_depth_frac * 10_000.0, 2),
                    pure_cpmm_depth_impact_usd=round(vol_usd * pure_depth_frac, 4),
                    landing_latency_drift_bps=round(latency_frac * 10_000.0, 2),
                    landing_latency_drift_usd=round(vol_usd * latency_frac, 4),
                    unexplained_bps=round(residual_mev_frac * 10_000.0, 2),
                    unexplained_usd=round(vol_usd * residual_mev_frac, 4),
                    same_slot_pattern=pattern,
                    rpc_verified_fee_lamports=rpc_fee_by_sig.get(target["tx_hash"]),
                )
            )

        tot_vol = sum(i.volume_usd for i in items)
        tot_cost = sum(i.total_execution_cost_usd for i in items)
        depth_usd = sum(i.pure_cpmm_depth_impact_usd for i in items)
        lat_usd = sum(i.landing_latency_drift_usd for i in items)
        mev_usd = sum(i.unexplained_usd for i in items)
        mev_hits = sum(1 for i in items if i.same_slot_pattern != "no_pattern")
        w_avg_bps = (tot_cost / max(tot_vol, 1e-6)) * 10_000.0

        if not candidates:
            verdict, rec = (
                "NO_MATCH",
                "No matching swaps on this pool tape. Check the pool, identifiers and coverage.",
            )
        elif not items:
            verdict, rec = (
                "INSUFFICIENT_DATA",
                "No pre-signal reference. Execution quality is unknown.",
            )
        elif mev_hits:
            verdict, rec = (
                "REVIEW_SLOT_PATTERN",
                "Tape order suggests a pattern. Check block order and flows before attributing any cost.",
            )
        else:
            verdict, rec = (
                "NO_PATTERN_OBSERVED",
                "No pattern in priced rows. Residual cost is unexplained.",
            )
        return AutopsySummaryResponse(
            pool_address=pool.pool_address,
            tape_start=min(times, default=None),
            tape_end=max(times, default=None),
            matched_count=len(candidates),
            unpriced_count=len(selected) - len(items),
            analyzed_swaps_count=len(items),
            total_volume_usd=round(tot_vol, 2),
            total_hidden_cost_usd=round(tot_cost, 4),
            weighted_avg_cost_bps=round(w_avg_bps, 2),
            cpmm_depth_share_usd=round(depth_usd, 4),
            latency_drift_share_usd=round(lat_usd, 4),
            unexplained_usd=round(mev_usd, 4),
            pattern_count=mev_hits,
            verdict=verdict,
            recommendation=rec,
            swaps=items,
            provenance=provenances,
        )

    @staticmethod
    def _lookup_reference_price(
        norm_trades: list[dict[str, Any]],
        ohlcv: list[tuple[int, float, float, float, float, float]],
        t_pos: int,
        target_ts: int,
        fallback_px: float,
    ) -> float:
        for k in range(t_pos - 1, -1, -1):
            if norm_trades[k]["ts_unix"] <= target_ts and norm_trades[k]["fill_px"] > 0:
                return norm_trades[k]["fill_px"]
        for c_ts, c_open, _, _, _, _ in reversed(ohlcv):
            if c_ts <= target_ts and c_open > 0:
                return c_open
        return fallback_px

    @staticmethod
    def _lookup_pre_slot_price(
        norm_trades: list[dict[str, Any]],
        t_pos: int,
        slot: int,
        fallback_px: float,
    ) -> float:
        for k in range(t_pos - 1, -1, -1):
            if norm_trades[k]["slot"] < slot and norm_trades[k]["fill_px"] > 0:
                return norm_trades[k]["fill_px"]
        return fallback_px


class CrossAssetCapacitySizer:
    """Computes round-trip slippage vs gross edge across Solana long-tail meme pools & tokenized RWA pools."""

    def __init__(
        self, cg_client: CoinGeckoOnchainClient, rpc_inspector: SolanaRpcInspector
    ) -> None:
        self.cg = cg_client
        self.rpc = rpc_inspector

    def compare_capacity(self, req: CapacityRequest) -> CapacityCompareResponse:
        cohort = self.cg.get_cohort_pools(prefer_live=req.prefer_live_api)
        if req.pool_addresses:
            wanted = set(req.pool_addresses)
            pools = [p for p in cohort if p.pool_address in wanted]
            for addr in req.pool_addresses:
                if not any(p.pool_address == addr for p in pools):
                    pools.append(
                        self.cg.get_pool_summary(addr, prefer_live=req.prefer_live_api)
                    )
        else:
            # Always include RWA/reference + established + active & dead long-tail meme pools
            rwas = [p for p in cohort if p.asset_class != "long_tail_meme"]
            memes = [p for p in cohort if p.asset_class == "long_tail_meme"]
            pools = (rwas + memes)[:7]

        cur_slot = self.rpc.get_current_slot() if req.prefer_live_api else None
        max_valid_slot = (
            (cur_slot + max(2, req.landing_latency_slots + 2))
            if cur_slot is not None
            else None
        )

        provenances: list[DataProvenance] = [p.provenance for p in pools[:8]]
        curves: list[PoolCapacityCurve] = []

        for pool in pools:
            quote_res = pool.reserve_in_usd / 2
            if quote_res <= 0:
                continue
            # Estimate per-slot volatility drag from 1h move
            vol_per_slot_bps = min(
                80.0, max(1.5, abs(pool.price_change_h1_pct) * 1.8)
            ) * (req.landing_latency_slots * 0.5)
            # Independent balanced entry/exit pools. Exit spot moves by gross edge.
            growth = 1 + req.expected_gross_edge_bps / 10000
            keep = 1 - pool.dex_fee_bps / 10000

            def proceeds_ratio(size, k):
                return growth * k * k / (1 + size / quote_res * (k + growth * k * k))

            pts: list[CapacityPoint] = []
            best_clip = 0.0
            best_profit = 0.0

            for sz in sorted(req.trade_sizes_usd):
                no_fee = proceeds_ratio(sz, 1)
                rt_depth_bps = (growth - no_fee) * 10000
                rt_fee_bps = (no_fee - proceeds_ratio(sz, keep)) * 10000
                tot_cost_bps = rt_depth_bps + rt_fee_bps + vol_per_slot_bps
                net_edge_bps = req.expected_gross_edge_bps - tot_cost_bps
                net_profit_usd = sz * (net_edge_bps / 10_000.0)
                if net_profit_usd > best_profit:
                    best_profit = net_profit_usd
                    best_clip = sz
                pts.append(
                    CapacityPoint(
                        trade_size_usd=round(sz, 2),
                        roundtrip_depth_impact_bps=round(rt_depth_bps, 2),
                        roundtrip_dex_fee_bps=round(rt_fee_bps, 2),
                        latency_volatility_drag_bps=round(vol_per_slot_bps, 2),
                        total_roundtrip_cost_bps=round(tot_cost_bps, 2),
                        expected_net_edge_bps=round(net_edge_bps, 2),
                        expected_net_profit_usd=round(net_profit_usd, 4),
                    )
                )

            required = 1 + vol_per_slot_bps / 10000
            ceiling_usd = (
                quote_res
                * max(0, growth * keep * keep / required - 1)
                / (keep + growth * keep * keep)
            )
            opt_one_way_bps = best_clip * keep / quote_res * 10000
            guard_bps = int(
                min(1500, max(25, round(opt_one_way_bps + vol_per_slot_bps + 25.0)))
            )

            curves.append(
                PoolCapacityCurve(
                    pool_address=pool.pool_address,
                    pool_name=pool.name,
                    asset_class=pool.asset_class,
                    reserve_in_usd=round(pool.reserve_in_usd, 2),
                    optimal_clip_usd=round(best_clip, 2),
                    max_net_profit_per_trade_usd=round(best_profit, 4),
                    breakeven_capacity_ceiling_usd=round(ceiling_usd, 2),
                    recommended_max_slippage_guard_bps=guard_bps,
                    curve=pts,
                )
            )

        return CapacityCompareResponse(
            expected_gross_edge_bps=req.expected_gross_edge_bps,
            current_solana_slot=cur_slot,
            recommended_max_valid_slot=max_valid_slot,
            pools=curves,
            provenance=provenances,
        )
