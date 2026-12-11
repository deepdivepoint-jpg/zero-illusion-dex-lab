"""Wallet Swap Execution Autopsy (Direct Join + TapeProxy), RWA Session×Size Analyzer & Cross-Asset Capacity Sizer."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from app.coingecko.client import CoinGeckoOnchainClient
from app.kernel import signed_log_fill_cost, slot_block_slope_ci
from app.models import (
    AutopsyRequest,
    AutopsySummaryResponse,
    CapacityCompareResponse,
    CapacityPoint,
    CapacityRequest,
    DataProvenance,
    PoolCapacityCurve,
    RwaMarketClocks,
    RwaSessionSizeRequest,
    RwaSessionSizeResponse,
    RwaSizeExecutionPoint,
    SwapAutopsyItem,
    TapeProxyDepthEstimate,
)
from app.solana_rpc.parser import SolanaRpcInspector

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

# Anchored reference profiles grounded in verified 2026-12-11 mainnet RWA snapshot:
# NVDAx/USDC Raydium CLMM 49iMatQtoyabsYAQc8GafVq6aeBFVDxSRH44oiatyyw6 finalized slot 480036557
# holds 351,588.042342 USDC & 15,470.64991277 NVDAx with actual swap fill 23.185805 / 0.18661387 = 124.244811 USDC.
# USDY/USDC Orca AGXrswVDRoUf62UX9voTXv6TCGw6fBUEwDpyUd9YdZfD holds $2,932,734.73 reserve at $1.150022.
RWA_REFERENCE_SNAPSHOTS: dict[str, dict[str, Any]] = {
    "NVDAx": {
        "kind": "equity_xstock",
        "ref_price_usd": 124.18,
        "regular_dex_mid_usd": 124.244811,
        "weekend_dex_mid_usd": 125.12,
        "one_sided_quote_depth_usd": 351_588.042342,
        "fee_bps": 25.0,
        "depth_note": "Anchored to finalized slot 480036557 Raydium CLMM vault balance (351,588.04 USDC & 15,470.65 NVDAx); weekend retention K_sell is an explicit scenario ratio.",
    },
    "AAPLx": {
        "kind": "equity_xstock",
        "ref_price_usd": 247.60,
        "regular_dex_mid_usd": 247.74,
        "weekend_dex_mid_usd": 249.10,
        "one_sided_quote_depth_usd": 185_000.0,
        "fee_bps": 30.0,
        "depth_note": "Orca USDC pair verified mint XsbEhL...; weekend retention K_sell is an explicit scenario ratio.",
    },
    "TSLAx": {
        "kind": "equity_xstock",
        "ref_price_usd": 401.50,
        "regular_dex_mid_usd": 401.82,
        "weekend_dex_mid_usd": 405.40,
        "one_sided_quote_depth_usd": 290_000.0,
        "fee_bps": 25.0,
        "depth_note": "Raydium USDC pair verified mint XsDoVf...; weekend retention K_sell is an explicit scenario ratio.",
    },
    "SPYx": {
        "kind": "etf_xstock",
        "ref_price_usd": 607.20,
        "regular_dex_mid_usd": 607.45,
        "weekend_dex_mid_usd": 609.30,
        "one_sided_quote_depth_usd": 420_000.0,
        "fee_bps": 25.0,
        "depth_note": "Benchmarked to SPY ETF spot (not SPX index); weekend retention K_sell is an explicit scenario ratio.",
    },
    "GLDx": {
        "kind": "etf_xstock",
        "ref_price_usd": 248.90,
        "regular_dex_mid_usd": 249.05,
        "weekend_dex_mid_usd": 250.20,
        "one_sided_quote_depth_usd": 160_000.0,
        "fee_bps": 30.0,
        "depth_note": "Benchmarked to GLD ETF shares (distinct from 1 oz bullion); weekend retention K_sell is an explicit scenario ratio.",
    },
    "USDY": {
        "kind": "treasury_accrual",
        "ref_price_usd": 1.1500,
        "regular_dex_mid_usd": 1.150022,
        "weekend_dex_mid_usd": 1.150150,
        "one_sided_quote_depth_usd": 1_466_367.36,
        "fee_bps": 15.0,
        "depth_note": "Anchored to verified snapshot Orca pool AGXrsw... ($2.93M total reserve); continuous Ondo accrual oracle (no equity session clock).",
    },
    "PAXG": {
        "kind": "bullion_token",
        "ref_price_usd": 2698.00,
        "regular_dex_mid_usd": 2700.40,
        "weekend_dex_mid_usd": 2709.50,
        "one_sided_quote_depth_usd": 140_000.0,
        "fee_bps": 25.0,
        "depth_note": "Native Solana mint 5GgRAE... benchmarked to 1 fine troy oz London Good Delivery gold (not twice-daily LBMA fix as firm quote).",
    },
}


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
    """Decomposes Solana DEX swap execution losses with direct wallet->sig->pool discovery & v1 RPC receipts."""

    def __init__(
        self, cg_client: CoinGeckoOnchainClient, rpc_inspector: SolanaRpcInspector
    ) -> None:
        self.cg = cg_client
        self.rpc = rpc_inspector

    def analyze(self, req: AutopsyRequest) -> AutopsySummaryResponse:
        provenances: list[DataProvenance] = []
        join_mode = "pool_tape_direct"

        # 1. Inspect specific RPC signature up front if provided (supports v1 & FailedOnChain)
        parsed_rpc = None
        if req.tx_signature:
            parsed_rpc = self.rpc.get_parsed_transaction(
                req.tx_signature.strip(), prefer_live=req.prefer_live_api
            )
            # Enforce strict identifier intersection if wallet_address was also supplied
            if (
                parsed_rpc is not None
                and req.wallet_address
                and parsed_rpc.signer_wallet != req.wallet_address.strip()
            ):
                parsed_rpc = None

        # 2. Direct `wallet -> signature -> pool` join order when pool_address is omitted
        wallet_matches = []
        discovered_pool_addr: Optional[str] = req.pool_address
        if req.wallet_address:
            w_trades, w_provs = self.cg.get_wallet_trades(
                req.wallet_address.strip(), prefer_live=req.prefer_live_api
            )
            if discovered_pool_addr:
                w_trades = [t for t in w_trades if t.get("pool_address") == discovered_pool_addr]
            if req.tx_signature:
                w_trades = [
                    t for t in w_trades if t.get("tx_hash") == req.tx_signature.strip()
                ]
            if w_trades:
                # Pick pool with most matching wallet trades
                counts: dict[str, int] = {}
                for wt in w_trades:
                    pa = str(wt.get("pool_address") or "")
                    if pa:
                        counts[pa] = counts.get(pa, 0) + 1
                if counts:
                    discovered_pool_addr = max(counts, key=lambda k: counts[k])
                    wallet_matches = [t for t in w_trades if t.get("pool_address") == discovered_pool_addr]
                    join_mode = "wallet_direct_join"
                    provenances.extend(w_provs)

        if (
            not discovered_pool_addr
            and parsed_rpc is not None
            and parsed_rpc.referenced_pools
        ):
            # Check if referenced pool exists in snapshot/live cohort
            cohort_addrs = {
                p.pool_address
                for p in self.cg.get_cohort_pools(prefer_live=req.prefer_live_api)
            }
            for ref_p in parsed_rpc.referenced_pools:
                if ref_p in cohort_addrs:
                    discovered_pool_addr = ref_p
                    join_mode = "signature_rpc_pool_join"
                    break

        # Pick target pool (discovered, explicit, or most active pool from cohort)
        if discovered_pool_addr:
            pool = self.cg.get_pool_summary(
                discovered_pool_addr, prefer_live=req.prefer_live_api
            )
        else:
            cohort = self.cg.get_cohort_pools(prefer_live=req.prefer_live_api)
            if not cohort:
                raise ValueError("No Solana pools available in cohort.")
            pool = max(cohort, key=lambda p: p.volume_h24_usd)
        if req.pool_address and req.pool_address != pool.pool_address:
            raise ValueError("Pool mismatch")
        provenances.append(pool.provenance)

        wallet_times = [ts for row in wallet_matches
                        if (ts := _parse_iso_unix(row.get("block_timestamp"))) > 0]
        if wallet_times:
            trades_raw, tape_provenances = self.cg.get_pool_trades_range(
                pool.pool_address, min(wallet_times) - req.assumed_signal_lead_sec - 1,
                max(wallet_times), prefer_live=req.prefer_live_api,
            )
            # Preserve fills discovered at the wallet endpoint outside the returned tape pages.
            def fill_key(row):
                return tuple(row.get(field) for field in (
                    "tx_hash", "tx_from_address", "kind", "from_token_amount", "to_token_amount",
                ))

            seen_fills = {fill_key(row) for row in trades_raw}
            for row in wallet_matches:
                key = fill_key(row)
                if key not in seen_fills:
                    trades_raw.append(row)
                    seen_fills.add(key)
            trades_raw.sort(key=lambda row: _parse_iso_unix(row.get("block_timestamp")), reverse=True)
        else:
            trades_raw, prov = self.cg.get_pool_trades(pool.pool_address, prefer_live=req.prefer_live_api)
            tape_provenances = [prov]
        ohlcv, ohlcv_prov = self.cg.get_pool_ohlcv(
            pool.pool_address, prefer_live=req.prefer_live_api
        )
        provenances.extend([*tape_provenances, ohlcv_prov])

        # Normalize pool trades chronologically (tape order within slot preserved)
        norm_trades: list[dict[str, Any]] = []
        for idx, tr in enumerate(reversed(trades_raw)):
            kind = "buy" if str(tr.get("kind", "buy")).lower() == "buy" else "sell"
            # Prefer actual token exchange ratio * quote USD mark when amounts are present, falling back to USD price field
            from_amt = _fnum(tr.get("from_token_amount"), 0.0)
            to_amt = _fnum(tr.get("to_token_amount"), 0.0)
            px_from_usd = _fnum(tr.get("price_from_in_usd"), 0.0)
            px_to_usd = _fnum(tr.get("price_to_in_usd"), 0.0)
            if kind == "buy" and from_amt > 0 and to_amt > 0 and px_from_usd > 0:
                fill_px = (from_amt * px_from_usd) / to_amt
            elif kind == "sell" and from_amt > 0 and to_amt > 0 and px_to_usd > 0:
                fill_px = (to_amt * px_to_usd) / from_amt
            else:
                fill_px = px_to_usd if kind == "buy" else px_from_in_usd if (px_from_in_usd := px_from_usd) > 0 else 0.0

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

        # Estimate TapeProxy effective local depth across the pool tape using Theil-Sen + slot-block CI
        tape_proxy = self._estimate_tape_proxy_depth(norm_trades, ohlcv)

        by_slot: dict[int, list[dict[str, Any]]] = {}
        for nt in norm_trades:
            by_slot.setdefault(nt["slot"], []).append(nt)

        candidates = [
            t
            for t in norm_trades
            if (req.tx_signature is None or t["tx_hash"] == req.tx_signature.strip())
            and (req.wallet_address is None or t["wallet"] == req.wallet_address.strip())
        ]
        times = [t["ts_str"] for t in norm_trades if t["ts_unix"]]

        rpc_fee_by_sig: dict[str, int] = {}
        ledger_receipt = None
        if parsed_rpc is not None:
            ledger_receipt = parsed_rpc.to_ledger_receipt()
            provenances.append(parsed_rpc.provenance)
            if parsed_rpc.err is None and any(
                t["slot"] == parsed_rpc.slot for t in candidates
            ):
                rpc_fee_by_sig[parsed_rpc.signature] = parsed_rpc.fee_lamports

        # Handle verified on-chain failed tx or standalone reconciled RPC tx outside selected pool tape
        if not candidates and ledger_receipt is not None and not req.pool_address:
            target_pool_out = (
                parsed_rpc.referenced_pools[0]
                if parsed_rpc and parsed_rpc.referenced_pools
                else pool.pool_address
            )
            if ledger_receipt.status == "FailedOnChain":
                return AutopsySummaryResponse(
                    pool_address=target_pool_out,
                    join_mode="rpc_v1_ledger_direct",
                    tape_start=min(times, default=None),
                    tape_end=max(times, default=None),
                    matched_count=0,
                    unpriced_count=0,
                    analyzed_swaps_count=0,
                    total_volume_usd=0.0,
                    total_hidden_cost_usd=0.0,
                    weighted_avg_cost_bps=0.0,
                    cpmm_depth_share_usd=0.0,
                    latency_drift_share_usd=0.0,
                    unexplained_usd=0.0,
                    pattern_count=0,
                    verdict="FAILED_ON_CHAIN_FEE_ONLY",
                    recommendation=ledger_receipt.accounting_verdict,
                    tape_proxy_depth=tape_proxy,
                    ledger_receipt=ledger_receipt,
                    swaps=[],
                    provenance=provenances,
                )
            return AutopsySummaryResponse(
                pool_address=target_pool_out,
                join_mode="rpc_v1_ledger_direct",
                tape_start=min(times, default=None),
                tape_end=max(times, default=None),
                matched_count=1,
                unpriced_count=1,
                analyzed_swaps_count=0,
                total_volume_usd=0.0,
                total_hidden_cost_usd=0.0,
                weighted_avg_cost_bps=0.0,
                cpmm_depth_share_usd=0.0,
                latency_drift_share_usd=0.0,
                unexplained_usd=0.0,
                pattern_count=0,
                verdict="LEDGER_RECONCILED_NO_TAPE_ROW",
                recommendation=ledger_receipt.accounting_verdict,
                tape_proxy_depth=tape_proxy,
                ledger_receipt=ledger_receipt,
                swaps=[],
                provenance=provenances,
            )

        selected = sorted(
            candidates, key=lambda x: (x["ts_unix"], x["tape_idx"]), reverse=True
        )[: req.max_swaps]
        quote_reserve_usd = pool.reserve_in_usd * 0.5

        items: list[SwapAutopsyItem] = []
        for target in selected:
            t_pos = target["tape_idx"]
            side = target["side"]
            fill_px = max(target["fill_px"], 1e-12)
            vol_usd = max(target["vol_usd"], 0.01)

            ref_pre_px = self._lookup_reference_price(
                norm_trades,
                ohlcv,
                t_pos,
                target["ts_unix"] - req.assumed_signal_lead_sec,
                0.0,
            )
            if not ref_pre_px:
                continue
            pre_slot_px = self._lookup_pre_slot_price(
                norm_trades, t_pos, target["slot"], ref_pre_px
            )

            log_g = signed_log_fill_cost(fill_px, pre_slot_px, side)
            signed_log_bps = round(log_g * 10_000.0, 2) if log_g is not None else None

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
                    signed_log_cost_bps=signed_log_bps,
                    decision_quote_status="DecisionQuoteUnavailable (TapePriorMark)",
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
                "Tape order suggests a same-slot pattern. Client decision quote is unlogged; residual remains unexplained without counterfactual state replay.",
            )
        else:
            verdict, rec = (
                "NO_PATTERN_OBSERVED",
                "No same-slot sandwich pattern in priced rows. Residual cost remains unexplained.",
            )
        return AutopsySummaryResponse(
            pool_address=pool.pool_address,
            join_mode=join_mode,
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
            tape_proxy_depth=tape_proxy,
            ledger_receipt=ledger_receipt,
            swaps=items,
            provenance=provenances,
        )

    @classmethod
    def _estimate_tape_proxy_depth(
        cls,
        norm_trades: list[dict[str, Any]],
        ohlcv: list[tuple[int, float, float, float, float, float]],
    ) -> TapeProxyDepthEstimate:
        buy_rows: list[tuple[int, float, float]] = []
        sell_rows: list[tuple[int, float, float]] = []
        indep_slots = {t["slot"] for t in norm_trades}

        for idx, tr in enumerate(norm_trades):
            pre_px = cls._lookup_pre_slot_price(norm_trades, idx, tr["slot"], 0.0)
            if pre_px <= 0:
                pre_px = cls._lookup_reference_price(
                    norm_trades, ohlcv, idx, tr["ts_unix"] - 1, 0.0
                )
            if pre_px <= 0:
                continue
            g = signed_log_fill_cost(tr["fill_px"], pre_px, tr["side"])
            if g is None:
                continue
            if tr["side"] == "buy":
                buy_rows.append((tr["slot"], tr["vol_usd"], g))
            else:
                sell_rows.append((tr["slot"], tr["vol_usd"], g))

        _, b_buy, _, _, d_buy = slot_block_slope_ci(buy_rows, min_slots=4, seed=42)
        _, b_sell, _, _, d_sell = slot_block_slope_ci(sell_rows, min_slots=4, seed=43)

        asym: Optional[float] = None
        if (
            d_buy is not None
            and d_sell is not None
            and b_buy is not None
            and b_sell is not None
            and b_buy > 0
        ):
            asym = round(b_sell / b_buy, 3)

        if d_buy is not None or d_sell is not None:
            grade = "TapeProxy"
            note = (
                "Theil-Sen robust side-specific slope on signed log VWAP cost (g_s = s*ln(P_v/M_pre)), "
                "weighted <= 1 per slot so congested tail slots remain without inflating confidence."
            )
        else:
            grade = "Inconclusive"
            note = (
                "90% slot-cluster confidence interval crosses zero or insufficient distinct order sizes; "
                "refusing to emit finite depth from degenerate print-to-print tape."
            )

        return TapeProxyDepthEstimate(
            estimator_grade=grade,
            independent_slots=len(indep_slots),
            buy_obs_count=len(buy_rows),
            sell_obs_count=len(sell_rows),
            buy_effective_depth_usd=round(d_buy[0], 2) if d_buy else None,
            buy_depth_ci90_low_usd=round(d_buy[1], 2) if d_buy else None,
            buy_depth_ci90_high_usd=round(d_buy[2], 2) if d_buy else None,
            sell_effective_depth_usd=round(d_sell[0], 2) if d_sell else None,
            sell_depth_ci90_low_usd=round(d_sell[1], 2) if d_sell else None,
            sell_depth_ci90_high_usd=round(d_sell[2], 2) if d_sell else None,
            downside_asymmetry_ratio=asym,
            note=note,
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


class RwaSessionSizeAnalyzer:
    """Evaluates RWA Session × Size executable proceeds across NVDAx, AAPLx, TSLAx, SPYx, GLDx, USDY, PAXG."""

    def __init__(self, cg_client: CoinGeckoOnchainClient) -> None:
        self.cg = cg_client

    def evaluate(self, req: RwaSessionSizeRequest) -> RwaSessionSizeResponse:
        profiles, rwa_prov = self.cg.get_rwa_verified_pools()
        by_sym = {p.symbol: p for p in profiles}
        prof = by_sym.get(req.symbol)
        spec = RWA_REFERENCE_SNAPSHOTS[req.symbol]
        provs: list[DataProvenance] = [rwa_prov] if rwa_prov is not None else []

        mint = prof.mint if prof else ""
        pool_addr = prof.primary_usdc_pool if prof else ""
        venue = prof.venue if prof else "solana_dex"

        kind = spec["kind"]
        is_closed = req.session == "weekend_closed"
        mult = req.ui_multiplier

        # 1. Three independent market clocks (never attach equity market hours to USDY!)
        if kind == "treasury_accrual":
            clocks = RwaMarketClocks(
                underlying_market_session="issuer_accrual_continuous",
                issuer_issue_redeem_window="closed_or_kyc_restricted"
                if is_closed
                else "eligible_primary_open",
                dex_available=True,
                reference_kind="Ondo continuous USDY accrual oracle (not $1.00 peg; not equity session)",
                coingecko_rwa_chart_is_independent_nav=False,
            )
        elif kind == "bullion_token":
            clocks = RwaMarketClocks(
                underlying_market_session="weekend_or_holiday_closed"
                if is_closed
                else "spot_bullion_otc_window",
                issuer_issue_redeem_window="closed_or_kyc_restricted"
                if is_closed
                else "eligible_primary_open",
                dex_available=True,
                reference_kind="London Good Delivery 1 fine troy oz spot (LBMA twice-daily fix is not a live quote)",
                coingecko_rwa_chart_is_independent_nav=False,
            )
        else:
            clocks = RwaMarketClocks(
                underlying_market_session="weekend_or_holiday_closed"
                if is_closed
                else "regular_open",
                issuer_issue_redeem_window="closed_or_kyc_restricted"
                if is_closed
                else "eligible_primary_open",
                dex_available=True,
                reference_kind="Underlying US equity/ETF contemporaneous bid/ask × xStocks UI multiplier (America/New_York)",
                coingecko_rwa_chart_is_independent_nav=False,
            )

        # Raw unit reference incorporates xStocks scaled UI multiplier m_t; shown unit = S_t
        ref_px = round(float(spec["ref_price_usd"]) * mult, 6)
        dex_mid = round(
            float(
                spec["weekend_dex_mid_usd"]
                if is_closed
                else spec["regular_dex_mid_usd"]
            )
            * mult,
            6,
        )
        raw_div_bps = round((dex_mid / max(ref_px, 1e-12) - 1.0) * 10_000.0, 2)

        if not req.corporate_action_synced:
            corp_status = "CorporateActionPending"
            basis_label = "corporate_action_pending"
            live_nav_bps = None
            exec_class = "Blocked: CorporateActionPending"
        elif kind == "treasury_accrual":
            corp_status = "Synced"
            basis_label = "issuer_accrual_basis"
            live_nav_bps = None
            exec_class = (
                "Non-executable basis (reference closed or primary redemption gated)"
                if is_closed
                else "Modeled session scenario"
            )
        elif is_closed:
            # Underlying equity/ETF/bullion OTC closed -> NEVER call divergence a Live NAV Premium!
            corp_status = "Synced"
            basis_label = "last_close_divergence"
            live_nav_bps = None
            exec_class = (
                "Non-executable basis (reference closed or primary redemption gated)"
            )
        else:
            corp_status = "Synced"
            basis_label = (
                "etf_market_basis"
                if kind == "etf_xstock"
                else (
                    "bullion_spot_basis"
                    if kind == "bullion_token"
                    else "share_price_basis"
                )
            )
            live_nav_bps = None
            exec_class = "Modeled session scenario"

        reg_depth = float(spec["one_sided_quote_depth_usd"])
        eff_retention = (
            1.0
            if (not is_closed or kind == "treasury_accrual")
            else req.weekend_depth_retention_ratio
        )
        active_depth = max(1000.0, reg_depth * eff_retention)
        fee_frac = float(spec["fee_bps"]) / 10_000.0
        weekend_warn = (
            is_closed
            and kind != "treasury_accrual"
            and req.weekend_depth_retention_ratio < 0.30
        )

        def sale_proceeds_for(order_usd: float, mid_px: float, depth_usd: float) -> tuple[float, float, float]:
            # Order size represents base units worth `order_usd` at reference price `ref_px`
            units = order_usd / max(ref_px, 1e-12)
            gross_marked = units * mid_px * (1.0 - fee_frac)
            net_usdc = gross_marked / (1.0 + gross_marked / depth_usd)
            exec_unit_px = net_usdc / max(units, 1e-12)
            impact_fee_bps = (1.0 - exec_unit_px / max(mid_px, 1e-12)) * 10_000.0
            return net_usdc, exec_unit_px, impact_fee_bps

        def buy_unit_for(order_usd: float, mid_px: float, depth_usd: float) -> tuple[float, float]:
            net_in = order_usd * (1.0 - fee_frac)
            units_out = (net_in / max(mid_px, 1e-12)) / (1.0 + net_in / depth_usd)
            exec_buy_px = order_usd / max(units_out, 1e-12)
            impact_fee_bps = (exec_buy_px / max(mid_px, 1e-12) - 1.0) * 10_000.0
            return exec_buy_px, impact_fee_bps

        curve: list[RwaSizeExecutionPoint] = []
        for sz in sorted(req.order_sizes_usd):
            net_sale, sell_px, sell_cost_bps = sale_proceeds_for(
                sz, dex_mid, active_depth
            )
            buy_px, buy_cost_bps = buy_unit_for(sz, dex_mid, active_depth)
            vs_ref_bps = (sell_px / max(ref_px, 1e-12) - 1.0) * 10_000.0
            # Pre-sign budget check: fails closed if corporate action unsynced or loss vs reference exceeds budget
            adverse_loss_bps = max(0.0, -vs_ref_bps)
            ok_budget = (
                req.corporate_action_synced
                and adverse_loss_bps <= float(req.max_all_in_loss_bps)
                and sell_cost_bps <= float(req.max_all_in_loss_bps)
            )
            curve.append(
                RwaSizeExecutionPoint(
                    order_size_usd=round(sz, 2),
                    buy_exec_unit_price_usd=round(buy_px, 6),
                    sell_exec_unit_price_usd=round(sell_px, 6),
                    sell_net_proceeds_usd=round(net_sale, 2),
                    buy_impact_plus_fee_bps=round(buy_cost_bps, 2),
                    sell_impact_plus_fee_bps=round(sell_cost_bps, 2),
                    sale_vs_reference_bps=round(vs_ref_bps, 2),
                    within_loss_budget=ok_budget,
                    presign_action="SCENARIO_WITHIN_BUDGET"
                    if ok_budget
                    else "VETO_EXCEEDS_LOSS_BUDGET",
                )
            )

        reg_hi_proceeds, _, _ = sale_proceeds_for(
            req.highlight_order_usd,
            float(spec["regular_dex_mid_usd"]) * mult,
            reg_depth,
        )
        sel_hi_proceeds, _, _ = sale_proceeds_for(
            req.highlight_order_usd,
            dex_mid,
            active_depth,
        )

        return RwaSessionSizeResponse(
            symbol=req.symbol,
            mint=mint,
            pool_address=pool_addr,
            venue=venue,
            clocks=clocks,
            ui_multiplier=mult,
            corporate_action_status=corp_status,
            reference_unit_price_usd=ref_px,
            dex_mid_price_usd=dex_mid,
            basis_label=basis_label,
            live_nav_premium_bps=live_nav_bps,
            displayed_divergence_bps=raw_div_bps,
            execution_classification=exec_class,
            weekend_liquidity_warning=weekend_warn,
            depth_source_note="Scenario inputs for prices, fees and effective depth. " + str(spec["depth_note"]),
            highlight_order_usd=round(req.highlight_order_usd, 2),
            highlight_regular_sale_proceeds_usd=round(reg_hi_proceeds, 2),
            highlight_selected_session_sale_proceeds_usd=round(sel_hi_proceeds, 2),
            size_curve=curve,
            provenance=provs,
        )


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
            vol_per_slot_bps = min(
                80.0, max(1.5, abs(pool.price_change_h1_pct) * 1.8)
            ) * (req.landing_latency_slots * 0.5)
            growth = 1 + req.expected_gross_edge_bps / 10000
            keep = 1 - pool.dex_fee_bps / 10000

            def proceeds_ratio(size, k):
                return growth * k * k / (1 + size / quote_res * (k + growth * k * k))

            pts: list[CapacityPoint] = []
            best_clip = 0.0
            best_profit = 0.0
            contiguous_100bps = 0.0
            contiguous_alive = True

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
                if contiguous_alive and tot_cost_bps <= 100.0:
                    contiguous_100bps = sz
                else:
                    contiguous_alive = False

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
                    contiguous_cost_ceiling_100bps_usd=round(contiguous_100bps, 2),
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
