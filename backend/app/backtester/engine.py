"""Selected-pool stress replay with 16-coalition exact Shapley attribution, closed-bar causality & stationary bootstrap."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import datetime
from itertools import groupby
import heapq
import math

from app.kernel import (
    closed_bar_visible,
    max_dd,
    monte_carlo_ruin_upper_bound_pct,
    shapley4_usd,
    stationary_indices,
)
from app.models import (
    BacktestCompareResponse,
    BacktestRequest,
    IllusionDecomposition,
    Shapley4Decomposition,
    StrategyTrackMetrics,
    TradeAuditRow,
)


def buy_tokens(usd, spot, reserve, fee):
    net = usd * (1 - fee)
    return (net / spot) / (1 + net / (reserve / 2))


def sell_usd(tokens, spot, reserve, fee):
    marked = tokens * spot * (1 - fee)
    return marked / (1 + marked / (reserve / 2))


def depth_lookup(pool, req):
    if req.mode == "snapshot_stress":
        return (
            lambda ts: (pool.reserve_in_usd, pool.dex_fee_bps / 10000)
            if pool.reserve_in_usd > 0
            else None
        )
    samples = sorted(
        req.depth_history.get(pool.pool_address, []), key=lambda x: x.available_ts
    )
    times = [x.available_ts for x in samples]
    if len(set(times)) != len(times):
        raise ValueError("Duplicate depth observation time")

    def at(ts):
        i = bisect_right(times, ts) - 1
        if i < 0 or ts - times[i] > req.max_depth_age_sec:
            return None
        return samples[i].reserve_usd, samples[i].fee_bps / 10000

    return at


def _candidates_switches(
    pool,
    bars,
    sec,
    req,
    sw_dead: bool,
    sw_delay: bool,
    sw_guard: bool,
    sw_depth: bool,
    sw_fees: bool,
    counts: dict,
):
    if (
        req.mode == "snapshot_stress"
        and pool.survival_status != "active"
        and (not sw_dead or not req.include_dead_pools)
    ):
        return
    times = [b[0] for b in bars]
    depth = depth_lookup(pool, req)
    gap = req.max_gap_bars * sec
    size = req.trade_size_usd
    delay = req.landing_latency_slots * 0.4 if sw_delay else 0.0
    fixed = (
        req.priority_fee_usd * (2 + req.failed_tx_rate_pct / 100) if sw_fees else 0.0
    )
    for i in range(req.lookback_bars, len(bars)):
        start = i - req.lookback_bars
        if (bars[i][4] / bars[start][4] - 1) * 100 < req.momentum_entry_pct:
            continue
        if any(times[k] - times[k - 1] > gap for k in range(start + 1, i + 1)):
            counts["lookback_gaps"] += 1
            continue
        signal = times[i] + sec
        # Enforce strict closed-bar causality (no same-bar lookahead)
        if not closed_bar_visible(int(times[i]), int(sec), int(signal), int(signal)):
            continue
        known = depth(signal)
        if not known:
            counts["missing_depth"] += 1
            continue
        if sw_guard and known[0] < req.min_reserve_guard_usd:
            counts["guard_skips"] += 1
            continue
        target = signal + delay
        j = bisect_left(times, target, lo=i + 1)
        if j >= len(times) or times[j] - target > gap:
            counts["landing_gaps"] += 1
            continue
        landed = depth(times[j])
        if not landed:
            counts["missing_depth"] += 1
            continue
        spot = bars[j][1]
        fee = landed[1] if sw_fees else 0.0
        tokens = (
            buy_tokens(size, spot, landed[0], fee)
            if sw_depth
            else (size * (1.0 - fee)) / spot
        )
        entry = size / tokens
        stop = entry * (1 - req.stop_loss_pct / 100)
        take = entry * (1 + req.take_profit_pct / 100)
        raw = None
        reason = "UnobservedExit"
        exit_ts = times[-1] + sec
        for k in range(j, min(len(bars), j + req.max_hold_bars)):
            ts, op, hi, lo, close, _ = bars[k]
            if k > j and ts - times[k - 1] > gap:
                break
            if lo <= stop:
                raw = min(op, stop)
                reason = "StopLoss"
            elif hi >= take:
                raw = take
                reason = "TakeProfit"
            elif k == j + req.max_hold_bars - 1:
                raw = close
                reason = "TimeStop"
            if raw is not None:
                exit_ts = ts + sec
                break
        final = depth(exit_ts - sec) if raw is not None else None
        if not final:
            reason = "UnobservedExit"
            exit_ts = times[-1] + sec
            proceeds = 0.0
            exit_impact = 0.0
        elif sw_depth:
            exit_fee = final[1] if sw_fees else 0.0
            proceeds = sell_usd(tokens, raw, final[0], exit_fee)
            exit_impact = 1 - proceeds / (tokens * raw * (1 - exit_fee))
        else:
            exit_fee = final[1] if sw_fees else 0.0
            proceeds = tokens * raw * (1.0 - exit_fee)
            exit_impact = 0.0
        yield dict(
            pool=pool,
            signal_ts=signal,
            entry_ts=times[j],
            exit_ts=exit_ts,
            entry_px=entry,
            exit_px=proceeds / tokens,
            reason=reason,
            pnl_usd=proceeds - size - fixed,
            stake=size + fixed,
            proceeds=proceeds,
            drag_usd=max(0, size * ((raw or 0) / spot) - proceeds) + fixed
            if final
            else fixed,
            entry_impact_bps=(
                size * (1 - fee) / (landed[0] / 2) * 10000 if sw_depth else 0.0
            ),
            exit_impact_bps=exit_impact * 10000,
            latency_drift_bps=(spot / bars[i][4] - 1) * 10000,
        )


def candidates(pool, bars, sec, req, stage, counts):
    # Stage 0 selected baseline, 1 expanded sample, 2 delay, 3 guard, 4 depth, 5 fees.
    return _candidates_switches(
        pool,
        bars,
        sec,
        req,
        sw_dead=(stage >= 1),
        sw_delay=(stage >= 2),
        sw_guard=(stage >= 3),
        sw_depth=(stage >= 4),
        sw_fees=(stage >= 5),
        counts=counts,
    )


def fund(rows, capital):
    """Reserve cash at signal. Release only settled proceeds. One pending position per pool."""
    cash = capital
    pending = []
    busy = set()
    settled = []
    skipped = 0

    def settle(until):
        nonlocal cash
        while pending and pending[0][0] <= until:
            _, addr, row = heapq.heappop(pending)
            busy.remove(addr)
            cash += row["proceeds"]
            settled.append(row)

    for row in sorted(rows, key=lambda x: (x["signal_ts"], x["pool"].pool_address)):
        settle(row["signal_ts"])
        addr = row["pool"].pool_address
        if addr in busy:
            continue
        if cash < row["stake"]:
            skipped += 1
            continue
        cash -= row["stake"]
        busy.add(addr)
        heapq.heappush(pending, (row["exit_ts"], addr, row))
    settle(math.inf)
    return settled, skipped


def _signal_buckets(candidates):
    grouped = {}
    for row in candidates:
        grouped.setdefault(row["signal_ts"], []).append(row)
    times = sorted(grouped)
    gaps = [b - a for a, b in zip(times, times[1:])]
    wrap_gap = sorted(gaps)[len(gaps) // 2] if gaps else 1
    return [(grouped[ts], gap) for ts, gap in zip(times, [*gaps, wrap_gap])]


def _fund_sample_path(buckets, indices, capital):
    # Move each signal group together, preserving holding periods and inter-signal spacing.
    signals = []
    clock = 0
    for idx in indices:
        rows, gap = buckets[idx]
        for row in rows:
            holding = row["exit_ts"] - row["signal_ts"]
            signals.append(dict(row, signal_ts=clock, exit_ts=clock + holding))
        clock += gap
    settled, _ = fund(signals, capital)
    return settled


def _stationary_ruin_breaches(buckets, capital, expected_block_len, n_paths=100, base_seed=42):
    breaches = 0
    for path in range(n_paths):
        indices = stationary_indices(len(buckets), len(buckets), expected_block_len, base_seed + path * 131)
        if not indices:
            continue
        equity = capital
        for _, group in groupby(_fund_sample_path(buckets, indices, capital), key=lambda row: row["exit_ts"]):
            equity += sum(row["pnl_usd"] for row in group)
            if equity < 0.35 * capital:
                breaches += 1
                break
    return breaches


def summarize(label, rows, skipped, capital, base_block_len=4.0, *, candidates_for_bootstrap):
    pnls = [x["pnl_usd"] for x in rows]
    n = len(rows)
    trim = sorted(pnls, reverse=True)[2:]

    by_time: dict[float, list[dict]] = {}
    for r in rows:
        by_time.setdefault(r["exit_ts"], []).append(r)

    equity_curve = [float(capital)]
    running = float(capital)
    time_buckets = _signal_buckets(candidates_for_bootstrap)
    for ts in sorted(by_time.keys()):
        grp = by_time[ts]
        delta = sum(x["pnl_usd"] for x in grp)
        running = max(0.0, running + delta)
        equity_curve.append(running)

    dd_frac = max_dd(equity_curve) or 0.0
    # Recompute exact peak-to-trough USD drawdown alongside kernel fraction
    peak = float(capital)
    dd_usd = 0.0
    for eq in equity_curve:
        peak = max(peak, eq)
        dd_usd = max(dd_usd, peak - eq)

    n_paths = 100
    l_mid = max(1.0, float(base_block_len))
    l_half = max(1.0, l_mid * 0.5)
    l_double = max(1.0, l_mid * 2.0)

    breaches_mid = _stationary_ruin_breaches(
        time_buckets, capital, l_mid, n_paths=n_paths, base_seed=42
    )
    breaches_half = _stationary_ruin_breaches(
        time_buckets, capital, l_half, n_paths=n_paths, base_seed=42
    )
    breaches_double = _stationary_ruin_breaches(
        time_buckets, capital, l_double, n_paths=n_paths, base_seed=42
    )
    mc_upper_95 = monte_carlo_ruin_upper_bound_pct(breaches_mid, n_paths, alpha=0.05)

    return StrategyTrackMetrics(
        label=label,
        total_trades=n,
        skipped_capital=skipped,
        unresolved_exits=sum(r["reason"] == "UnobservedExit" for r in rows),
        win_rate_pct=round(100 * sum(p > 0 for p in pnls) / max(n, 1), 2),
        session_reset_net_pnl_usd=round(sum(pnls), 2),
        session_reset_return_pct=round(sum(pnls) * 100 / capital, 2),
        outlier_ex_top2_net_pnl_usd=round(sum(trim), 2),
        outlier_ex_top2_per_trade_usd=round(sum(trim) / max(1, len(trim)), 2),
        unreset_continuous_max_dd_usd=round(dd_usd, 2),
        unreset_continuous_max_dd_pct=round(dd_frac * 100.0, 2),
        ruin_probability_pct=float(breaches_mid),
        ruin_mc_upper_95_pct=mc_upper_95,
        bootstrap_block_sensitivity_pct={
            f"L={l_half:.1f}": float(breaches_half),
            f"L={l_mid:.1f}": float(breaches_mid),
            f"L={l_double:.1f}": float(breaches_double),
        },
        dead_pool_entries=sum(r["pool"].survival_status != "active" for r in rows),
        total_slippage_and_fee_drag_usd=round(sum(r["drag_usd"] for r in rows), 2),
    )


class ZeroIllusionBacktester:
    def __init__(self, cg_client):
        self.cg = cg_client

    def run_comparison(self, req: BacktestRequest):
        if req.mode == "as_of_depth" and (
            not req.pool_addresses or not req.depth_history
        ):
            raise ValueError(
                "Supply a preselected universe and timestamped depth history"
            )
        pools = (
            [
                self.cg.get_pool_summary(a, prefer_live=req.prefer_live_api)
                for a in dict.fromkeys(req.pool_addresses)
            ]
            if req.pool_addresses
            else self.cg.get_cohort_pools(prefer_live=req.prefer_live_api)
        )
        if req.pool_addresses and [p.pool_address for p in pools] != list(
            dict.fromkeys(req.pool_addresses)
        ):
            raise ValueError("Pool identity mismatch")
        tapes = []
        coverage = []
        provs = []
        for pool in pools:
            info = dict(pool=pool.pool_address, name=pool.name)
            coverage.append(info)
            try:
                bars, prov = self.cg.get_pool_ohlcv(
                    pool.pool_address,
                    prefer_live=req.prefer_live_api,
                    prefer_second_timeframe=True,
                )
            except Exception:
                info["excluded"] = "OHLCV unavailable"
                continue
            sec = prov.candle_resolution_sec
            raw_bar_count = len(bars)
            if sec and getattr(prov, "fetched_at_utc", None):
                try:
                    cutoff_ts = int(
                        datetime.fromisoformat(
                            str(prov.fetched_at_utc).replace("Z", "+00:00")
                        ).timestamp()
                    )
                    bars = [
                        b
                        for b in bars
                        if closed_bar_visible(int(b[0]), int(sec), cutoff_ts, cutoff_ts)
                    ]
                except ValueError:
                    pass
            unclosed_dropped = prov.unclosed_bars_dropped + raw_bar_count - len(bars)
            gaps = [b[0] - a[0] for a, b in zip(bars, bars[1:])]
            info.update(
                seconds=sec,
                bars=len(bars),
                unclosed_bars_dropped=unclosed_dropped,
                arrival_model="closed_bar_at_or_before_fetched_at_utc",
                max_gap_sec=max(gaps, default=None),
                sha16=prov.payload_sha256_16,
                assumed_reserve_usd=pool.reserve_in_usd
                if req.mode == "snapshot_stress"
                else None,
                observed_at=pool.provenance.fetched_at_utc,
                source=prov.source_tier,
            )
            if len(bars) < req.lookback_bars + 2:
                info["excluded"] = "Insufficient bars"
                continue
            if (
                not sec
                or any(g < sec for g in gaps)
                or any(
                    not all(math.isfinite(v) and v > 0 for v in b[1:5]) for b in bars
                )
            ):
                info["excluded"] = "Invalid bars"
                continue
            tapes.append((pool, bars, sec, info))
            provs.extend([pool.provenance, prov])
        if not tapes:
            raise ValueError("No usable OHLCV in requested universe")

        # 1. Sequential 6-stage replay (backward-compatible waterfall including policy guard stage)
        stages = []
        bootstrap_candidates = {}
        for stage in range(6):
            rows = []
            for pool, bars, sec, info in tapes:
                counts = dict(
                    lookback_gaps=0, landing_gaps=0, missing_depth=0, guard_skips=0
                )
                rows.extend(candidates(pool, bars, sec, req, stage, counts))
                if stage == 5:
                    info.update(counts)
            if stage in (0, 5):
                bootstrap_candidates[stage] = rows
            stages.append(fund(rows, req.initial_capital_usd))

        totals = [sum(r["pnl_usd"] for r in rows) for rows, _ in stages]
        gaps = [round(x - y, 4) for x, y in zip(totals, totals[1:])]
        diff = totals[0] - totals[-1]

        # 2. Exact 4-switch 16-coalition Shapley attribution (under identical policy guard setting)
        # Bit 0: dead_pool_expansion, Bit 1: slot_landing_delay, Bit 2: pool_depth_impact, Bit 3: fees_and_failed_tx
        guard_active = req.min_reserve_guard_usd > 0.0
        pnl_16: list[float] = []
        coalition_map: dict[str, float] = {}
        for mask in range(16):
            m_rows = []
            for pool, bars, sec, _ in tapes:
                c_dummy = dict(
                    lookback_gaps=0, landing_gaps=0, missing_depth=0, guard_skips=0
                )
                m_rows.extend(
                    _candidates_switches(
                        pool,
                        bars,
                        sec,
                        req,
                        sw_dead=bool(mask & 1),
                        sw_delay=bool(mask & 2),
                        sw_guard=guard_active,
                        sw_depth=bool(mask & 4),
                        sw_fees=bool(mask & 8),
                        counts=c_dummy,
                    )
                )
            settled_m, _ = fund(m_rows, req.initial_capital_usd)
            val = sum(r["pnl_usd"] for r in settled_m)
            pnl_16.append(val)
            coalition_map[f"{mask:04b}"] = round(val, 4)

        # Separate policy guard impact at full realism (mask=15 with guard ON vs guard OFF)
        if guard_active:
            unguarded_rows = []
            for pool, bars, sec, _ in tapes:
                c_dummy = dict(
                    lookback_gaps=0, landing_gaps=0, missing_depth=0, guard_skips=0
                )
                unguarded_rows.extend(
                    _candidates_switches(
                        pool,
                        bars,
                        sec,
                        req,
                        sw_dead=True,
                        sw_delay=True,
                        sw_guard=False,
                        sw_depth=True,
                        sw_fees=True,
                        counts=c_dummy,
                    )
                )
            unguarded_settled, _ = fund(unguarded_rows, req.initial_capital_usd)
            unguarded_pnl = sum(r["pnl_usd"] for r in unguarded_settled)
            guard_policy_effect = round(pnl_16[15] - unguarded_pnl, 4)
        else:
            guard_policy_effect = 0.0

        phi = shapley4_usd(pnl_16)
        phi_sum = sum(phi)
        exact_gap = pnl_16[0] - pnl_16[15]
        shapley_decomp = Shapley4Decomposition(
            baseline_no_realism_pnl_usd=round(pnl_16[0], 4),
            full_realism_pnl_usd=round(pnl_16[15], 4),
            total_realism_gap_usd=round(exact_gap, 4),
            dead_pool_expansion_shapley_usd=round(phi[0], 4),
            slot_landing_delay_shapley_usd=round(phi[1], 4),
            pool_depth_impact_shapley_usd=round(phi[2], 4),
            fees_and_failed_tx_shapley_usd=round(phi[3], 4),
            shapley_sum_check_usd=round(phi_sum, 4),
            identity_residual_usd=round(abs(phi_sum - exact_gap), 8),
            reserve_guard_policy_effect_usd=guard_policy_effect,
            coalition_pnls_16=coalition_map,
        )

        baseline = {(r["pool"].pool_address, r["signal_ts"]): r for r in stages[0][0]}
        sample = []
        for r in stages[-1][0][:40]:
            pool = r["pool"]
            b = baseline.get((pool.pool_address, r["signal_ts"]))
            sample.append(
                TradeAuditRow(
                    pool_address=pool.pool_address,
                    pool_name=pool.name,
                    survival_status=pool.survival_status,
                    signal_ts=r["signal_ts"],
                    entry_ts=r["entry_ts"],
                    exit_ts=r["exit_ts"],
                    entry_price_naive=b["entry_px"] if b else None,
                    entry_price_reality=r["entry_px"],
                    exit_price_naive=b["exit_px"] if b else None,
                    exit_price_reality=r["exit_px"],
                    exit_reason_naive=b["reason"] if b else "NoMatchedSignal",
                    exit_reason_reality=r["reason"],
                    naive_pnl_usd=round(b["pnl_usd"], 4) if b else None,
                    reality_pnl_usd=round(r["pnl_usd"], 4),
                    entry_impact_bps=round(r["entry_impact_bps"], 2),
                    exit_impact_bps=round(r["exit_impact_bps"], 2),
                    latency_drift_bps=round(r["latency_drift_bps"], 2),
                )
            )
        secs = {t[2] for t in tapes}
        return BacktestCompareResponse(
            mode=req.mode,
            coverage=coverage,
            cohort_size=len(tapes),
            dead_or_distressed_pools_count=sum(
                t[0].survival_status != "active" for t in tapes
            ),
            candle_resolution_sec=next(iter(secs)) if len(secs) == 1 else None,
            naive_metrics=summarize(
                "Selected baseline",
                *stages[0],
                req.initial_capital_usd,
                req.bootstrap_block_len,
                candidates_for_bootstrap=bootstrap_candidates[0],
            ),
            reality_metrics=summarize(
                "Funded stress replay",
                *stages[-1],
                req.initial_capital_usd,
                req.bootstrap_block_len,
                candidates_for_bootstrap=bootstrap_candidates[5],
            ),
            illusion_decomposition=IllusionDecomposition(
                total_illusion_gap_usd=round(diff, 4),
                total_illusion_gap_pct=round(100 * diff / req.initial_capital_usd, 3),
                survivorship_bias_gap_usd=gaps[0],
                landing_latency_gap_usd=gaps[1],
                reserve_guard_gap_usd=gaps[2],
                cpmm_depth_slippage_gap_usd=gaps[3],
                fee_and_failed_tx_gap_usd=gaps[4],
            ),
            shapley_4factor=shapley_decomp,
            sample_trades=sample,
            provenance=provs,
        )
