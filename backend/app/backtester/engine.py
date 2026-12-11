"""Survivorship-Bias-Free Solana Long-Tail DEX Backtester (Naive vs. Physical Reality Engine)."""
from __future__ import annotations

import hashlib
import math
from typing import Optional

from app.coingecko.client import CoinGeckoOnchainClient
from app.models import (
    BacktestCompareResponse,
    BacktestRequest,
    DataProvenance,
    IllusionDecomposition,
    PoolSummary,
    StrategyTrackMetrics,
    TradeAuditRow,
)


def _cpmm_one_way_impact_frac(trade_usd: float, total_reserve_usd: float) -> float:
    """Exact constant-product one-way price impact against quote-side reserve R_quote = Reserve_total / 2."""
    quote_reserve = max(total_reserve_usd * 0.5, 250.0)
    return min(0.85, max(0.0, trade_usd / (quote_reserve + trade_usd)))


def _det_rand01(seed_key: str) -> float:
    h = int(hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:8], 16)
    return (h % 10_000) / 10_000.0


class ZeroIllusionBacktester:
    """Compares standard naive retail DEX backtests against physical Solana execution reality."""

    def __init__(self, cg_client: CoinGeckoOnchainClient) -> None:
        self.cg = cg_client

    def run_comparison(self, req: BacktestRequest) -> BacktestCompareResponse:
        cohort = self.cg.get_cohort_pools(prefer_live=req.prefer_live_api)
        if req.pool_addresses:
            wanted = set(req.pool_addresses)
            cohort = [p for p in cohort if p.pool_address in wanted]
            for addr in req.pool_addresses:
                if not any(p.pool_address == addr for p in cohort):
                    cohort.append(self.cg.get_pool_summary(addr, prefer_live=req.prefer_live_api))

        provenances: list[DataProvenance] = []
        pool_candles: list[tuple[PoolSummary, list[tuple[int, float, float, float, float, float]]]] = []
        resolution_sec = 60

        for pool in cohort:
            try:
                candles, prov = self.cg.get_pool_ohlcv(
                    pool.pool_address,
                    prefer_live=req.prefer_live_api,
                    prefer_second_timeframe=True,
                )
            except Exception:
                continue
            if len(candles) >= req.lookback_bars + 4:
                pool_candles.append((pool, candles))
                provenances.append(prov)
                if prov.candle_resolution_sec == 1:
                    resolution_sec = 1

        dead_count = sum(1 for p, _ in pool_candles if p.survival_status != "active")

        # 4 staged variants for exact additive illusion decomposition:
        # V0: Naive (survivors only if include_dead_pools else all, 0 latency, 0 CPMM impact, 0 fee/revert, per-pool DD reset)
        # V1: + Dead-Pool Inclusion (includes distressed & collapsed pools)
        # V2: + Slot Landing Latency (+d slots price drift)
        # V3: + CPMM Reserve-Depth Price Impact (amplified on distress/stop-loss exits)
        # V4 (Reality): + DEX Pool Fee, Solana Priority Fee & Failed-Tx Drag
        v0_rows = self._simulate_cohort(pool_candles, req, include_dead=False, apply_latency=False, apply_impact=False, apply_fees=False)
        v1_rows = self._simulate_cohort(pool_candles, req, include_dead=req.include_dead_pools, apply_latency=False, apply_impact=False, apply_fees=False)
        v2_rows = self._simulate_cohort(pool_candles, req, include_dead=req.include_dead_pools, apply_latency=True, apply_impact=False, apply_fees=False)
        v3_rows = self._simulate_cohort(pool_candles, req, include_dead=req.include_dead_pools, apply_latency=True, apply_impact=True, apply_fees=False)
        v4_rows = self._simulate_cohort(pool_candles, req, include_dead=req.include_dead_pools, apply_latency=True, apply_impact=True, apply_fees=True)

        naive_metrics = self._summarize_track("Naive Backtest (Survivors, 0-Latency, 0-Impact, Reset-DD)", v0_rows, req, reset_dd_per_pool=True)
        reality_metrics = self._summarize_track("Zero-Illusion Reality (Dead-Pools + Latency + CPMM + Unreset-DD)", v4_rows, req, reset_dd_per_pool=False)

        pnl_v0 = sum(r["pnl_usd"] for r in v0_rows)
        pnl_v1 = sum(r["pnl_usd"] for r in v1_rows)
        pnl_v2 = sum(r["pnl_usd"] for r in v2_rows)
        pnl_v3 = sum(r["pnl_usd"] for r in v3_rows)
        pnl_v4 = sum(r["pnl_usd"] for r in v4_rows)

        total_gap = round(pnl_v0 - pnl_v4, 4)
        decomp = IllusionDecomposition(
            total_illusion_gap_usd=total_gap,
            total_illusion_gap_pct=round((total_gap / req.initial_capital_usd) * 100.0, 3),
            survivorship_bias_gap_usd=round(pnl_v0 - pnl_v1, 4),
            landing_latency_gap_usd=round(pnl_v1 - pnl_v2, 4),
            cpmm_depth_slippage_gap_usd=round(pnl_v2 - pnl_v3, 4),
            fee_and_failed_tx_gap_usd=round(pnl_v3 - pnl_v4, 4),
        )

        # Pair up audit rows keyed by (pool_address, signal_ts)
        v0_map = {(r["pool"].pool_address, r["signal_ts"]): r for r in v0_rows}
        audit_rows: list[TradeAuditRow] = []
        for r4 in sorted(v4_rows, key=lambda x: x["signal_ts"]):
            key = (r4["pool"].pool_address, r4["signal_ts"])
            r0 = v0_map.get(key)
            audit_rows.append(
                TradeAuditRow(
                    pool_address=r4["pool"].pool_address,
                    pool_name=r4["pool"].name,
                    survival_status=r4["pool"].survival_status,
                    signal_ts=r4["signal_ts"],
                    entry_price_naive=round(r0["entry_px"] if r0 else r4["signal_px"], 8),
                    entry_price_reality=round(r4["entry_px"], 8),
                    exit_price_naive=round(r0["exit_px"] if r0 else r4["raw_exit_px"], 8),
                    exit_price_reality=round(r4["exit_px"], 8),
                    exit_reason_naive=r0["reason"] if r0 else "ExcludedDeadPool",
                    exit_reason_reality=r4["reason"],
                    naive_pnl_usd=round(r0["pnl_usd"] if r0 else 0.0, 4),
                    reality_pnl_usd=round(r4["pnl_usd"], 4),
                    entry_impact_bps=round(r4["entry_impact_bps"], 2),
                    exit_impact_bps=round(r4["exit_impact_bps"], 2),
                    latency_drift_bps=round(r4["latency_drift_bps"], 2),
                )
            )

        return BacktestCompareResponse(
            cohort_size=len(pool_candles),
            dead_or_distressed_pools_count=dead_count,
            candle_resolution_sec=resolution_sec,
            naive_metrics=naive_metrics,
            reality_metrics=reality_metrics,
            illusion_decomposition=decomp,
            sample_trades=audit_rows[:40],
            provenance=provenances[:12],
        )

    def _simulate_cohort(
        self,
        pool_candles: list[tuple[PoolSummary, list[tuple[int, float, float, float, float, float]]]],
        req: BacktestRequest,
        *,
        include_dead: bool,
        apply_latency: bool,
        apply_impact: bool,
        apply_fees: bool,
    ) -> list[dict]:
        trades: list[dict] = []
        lb = req.lookback_bars
        tp_mult = 1.0 + req.take_profit_pct / 100.0
        sl_mult = 1.0 - req.stop_loss_pct / 100.0
        # 1 Solana slot ~ 0.4s
        delay_sec = req.landing_latency_slots * 0.4 if apply_latency else 0.0

        for pool, candles in pool_candles:
            if not include_dead and pool.survival_status != "active":
                continue
            if apply_impact and req.min_reserve_guard_usd > 0 and pool.reserve_in_usd < req.min_reserve_guard_usd:
                continue

            res_sec = max(1, candles[1][0] - candles[0][0]) if len(candles) >= 2 else 60
            i = lb
            while i < len(candles) - 2:
                prev_close = candles[i - lb][4]
                sig_ts, _, sig_high, _, sig_close, _ = candles[i]
                if prev_close <= 0 or sig_close <= 0:
                    i += 1
                    continue

                mom_pct = ((sig_close / prev_close) - 1.0) * 100.0
                if mom_pct < req.momentum_entry_pct:
                    i += 1
                    continue

                # Determine landing price after slot latency
                next_ts, next_open, next_high, next_low, next_close, _ = candles[i + 1]
                if not apply_latency or delay_sec <= 0:
                    landed_mid_px = sig_close
                    start_bar = i + 1
                elif res_sec == 1:
                    bar_shift = min(len(candles) - 2 - i, max(1, int(round(delay_sec))))
                    landed_mid_px = candles[i + bar_shift][1]
                    start_bar = i + bar_shift
                else:
                    # Sub-minute interpolation of chase drift during breakout slot latency
                    frac = min(1.0, delay_sec / float(res_sec))
                    chase_anchor = max(next_open, sig_close + 0.35 * (sig_high - sig_close))
                    landed_mid_px = sig_close * (1.0 - frac) + chase_anchor * frac
                    start_bar = i + 1

                latency_drift_bps = ((landed_mid_px / sig_close) - 1.0) * 10_000.0

                # Apply CPMM reserve-depth buy impact
                entry_impact_frac = _cpmm_one_way_impact_frac(req.trade_size_usd, pool.reserve_in_usd) if apply_impact else 0.0
                entry_px = landed_mid_px * (1.0 + entry_impact_frac)

                # Walk forward to exit barrier
                raw_exit_px = candles[min(len(candles) - 1, start_bar + req.max_hold_bars)][4]
                reason = "TimeStop"
                exit_idx = min(len(candles) - 1, start_bar + req.max_hold_bars)

                for j in range(start_bar, exit_idx + 1):
                    _, b_open, b_high, b_low, b_close, _ = candles[j]
                    # Conservative check: stop-loss checked before take-profit within same bar
                    if b_low <= entry_px * sl_mult:
                        raw_exit_px = min(b_open, entry_px * sl_mult) if apply_latency else entry_px * sl_mult
                        reason = "StopLoss"
                        exit_idx = j
                        break
                    if b_high >= entry_px * tp_mult:
                        raw_exit_px = entry_px * tp_mult
                        reason = "TakeProfit"
                        exit_idx = j
                        break
                    raw_exit_px = b_close

                # Distress amplification: stop-loss exits in thin/collapsing pools face drained liquidity
                eff_reserve = pool.reserve_in_usd * (0.55 if (reason == "StopLoss" and pool.survival_status != "active") else 1.0)
                exit_impact_frac = _cpmm_one_way_impact_frac(req.trade_size_usd, eff_reserve) if apply_impact else 0.0
                exit_px = max(1e-12, raw_exit_px * (1.0 - exit_impact_frac))

                gross_ret = (exit_px / entry_px) - 1.0
                dex_fee_frac = (pool.dex_fee_bps / 10_000.0) * 2.0 if apply_fees else 0.0
                expected_fail_drag_usd = (
                    req.priority_fee_usd * (2.0 + (req.failed_tx_rate_pct / 100.0)) if apply_fees else 0.0
                )

                gross_no_friction_pnl = req.trade_size_usd * ((raw_exit_px / sig_close) - 1.0)
                net_pnl_usd = req.trade_size_usd * (gross_ret - dex_fee_frac) - expected_fail_drag_usd
                drag_usd = max(0.0, gross_no_friction_pnl - net_pnl_usd)

                trades.append(
                    {
                        "pool": pool,
                        "signal_ts": sig_ts,
                        "signal_px": sig_close,
                        "entry_px": entry_px,
                        "raw_exit_px": raw_exit_px,
                        "exit_px": exit_px,
                        "reason": reason,
                        "pnl_usd": net_pnl_usd,
                        "drag_usd": drag_usd,
                        "entry_impact_bps": entry_impact_frac * 10_000.0,
                        "exit_impact_bps": exit_impact_frac * 10_000.0,
                        "latency_drift_bps": latency_drift_bps,
                    }
                )
                i = exit_idx + 1

        trades.sort(key=lambda r: (r["signal_ts"], r["pool"].pool_address))
        return trades

    @staticmethod
    def _summarize_track(
        label: str,
        trades: list[dict],
        req: BacktestRequest,
        *,
        reset_dd_per_pool: bool,
    ) -> StrategyTrackMetrics:
        n = len(trades)
        if n == 0:
            return StrategyTrackMetrics(
                label=label,
                total_trades=0,
                win_rate_pct=0.0,
                session_reset_net_pnl_usd=0.0,
                session_reset_return_pct=0.0,
                outlier_ex_top2_net_pnl_usd=0.0,
                outlier_ex_top2_per_trade_usd=0.0,
                unreset_continuous_max_dd_usd=0.0,
                unreset_continuous_max_dd_pct=0.0,
                ruin_probability_pct=0.0,
                dead_pool_entries=0,
                total_slippage_and_fee_drag_usd=0.0,
            )

        pnls = [r["pnl_usd"] for r in trades]
        wins = sum(1 for x in pnls if x > 0)
        net_pnl = sum(pnls)
        sorted_desc = sorted(pnls, reverse=True)
        ex_top2 = sorted_desc[2:] if len(sorted_desc) > 2 else sorted_desc
        ex_top2_sum = sum(ex_top2) if len(sorted_desc) > 2 else 0.0
        ex_top2_avg = (ex_top2_sum / len(ex_top2)) if (len(sorted_desc) > 2 and ex_top2) else 0.0

        # Drawdown calculation: Naive resets high-water mark per pool; Reality keeps unreset continuous HWM!
        if reset_dd_per_pool:
            by_pool: dict[str, list[float]] = {}
            for r in trades:
                by_pool.setdefault(r["pool"].pool_address, []).append(r["pnl_usd"])
            max_dd = 0.0
            for p_pnls in by_pool.values():
                eq = req.initial_capital_usd
                peak = eq
                for dp in p_pnls:
                    eq += dp
                    peak = max(peak, eq)
                    max_dd = max(max_dd, peak - eq)
        else:
            eq = req.initial_capital_usd
            peak = eq
            max_dd = 0.0
            for dp in pnls:
                eq += dp
                peak = max(peak, eq)
                max_dd = max(max_dd, peak - eq)

        # 100-path deterministic block-bootstrap Monte Carlo ruin audit (equity < 35% of initial capital)
        ruin_floor = req.initial_capital_usd * 0.35
        ruined_paths = 0
        block_len = max(1, min(3, n))
        for seed_idx in range(100):
            eq_mc = req.initial_capital_usd
            drawn = 0
            step = 0
            while drawn < n:
                u = _det_rand01(f"{label}:{seed_idx}:{step}")
                start = int(u * n) % n
                for k in range(block_len):
                    if drawn >= n:
                        break
                    eq_mc += pnls[(start + k) % n]
                    drawn += 1
                    if eq_mc < ruin_floor:
                        break
                if eq_mc < ruin_floor:
                    ruined_paths += 1
                    break
                step += 1

        dead_entries = sum(1 for r in trades if r["pool"].survival_status != "active")
        drag_total = sum(r["drag_usd"] for r in trades)

        return StrategyTrackMetrics(
            label=label,
            total_trades=n,
            win_rate_pct=round((wins / n) * 100.0, 2),
            session_reset_net_pnl_usd=round(net_pnl, 2),
            session_reset_return_pct=round((net_pnl / req.initial_capital_usd) * 100.0, 2),
            outlier_ex_top2_net_pnl_usd=round(ex_top2_sum, 2),
            outlier_ex_top2_per_trade_usd=round(ex_top2_avg, 2),
            unreset_continuous_max_dd_usd=round(max_dd, 2),
            unreset_continuous_max_dd_pct=round((max_dd / max(req.initial_capital_usd, 1e-6)) * 100.0, 2),
            ruin_probability_pct=round(float(ruined_paths), 1),
            dead_pool_entries=dead_entries,
            total_slippage_and_fee_drag_usd=round(drag_total, 2),
        )
