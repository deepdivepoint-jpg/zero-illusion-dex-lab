"""Selected-pool stress replay with explicit time, cash and depth assumptions."""

from bisect import bisect_left, bisect_right
import heapq
import math
import random
from app.models import (
    BacktestCompareResponse,
    BacktestRequest,
    IllusionDecomposition,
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


def candidates(pool, bars, sec, req, stage, counts):
    # Stage 0 selected baseline, 1 expanded sample, 2 delay, 3 guard, 4 depth, 5 fees.
    if (
        req.mode == "snapshot_stress"
        and pool.survival_status != "active"
        and (stage == 0 or not req.include_dead_pools)
    ):
        return
    times = [b[0] for b in bars]
    depth = depth_lookup(pool, req)
    gap = req.max_gap_bars * sec
    size = req.trade_size_usd
    delay = req.landing_latency_slots * 0.4 if stage >= 2 else 0
    fixed = (
        req.priority_fee_usd * (2 + req.failed_tx_rate_pct / 100) if stage >= 5 else 0.0
    )
    for i in range(req.lookback_bars, len(bars)):
        start = i - req.lookback_bars
        if (bars[i][4] / bars[start][4] - 1) * 100 < req.momentum_entry_pct:
            continue
        if any(times[k] - times[k - 1] > gap for k in range(start + 1, i + 1)):
            counts["lookback_gaps"] += 1
            continue
        signal = times[i] + sec
        known = depth(signal)
        if not known:
            counts["missing_depth"] += 1
            continue
        if stage >= 3 and known[0] < req.min_reserve_guard_usd:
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
        fee = landed[1] if stage >= 5 else 0
        tokens = buy_tokens(size, spot, landed[0], fee) if stage >= 4 else size / spot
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
        # Use depth available at the start of the exit bar. Never peek at a later update.
        final = depth(exit_ts - sec) if raw is not None else None
        if not final:
            # Keep the stake locked through the tape and explicitly stress a full loss.
            reason = "UnobservedExit"
            exit_ts = times[-1] + sec
            proceeds = 0.0
            exit_impact = 0.0
        elif stage >= 4:
            exit_fee = final[1] if stage >= 5 else 0.0
            proceeds = sell_usd(tokens, raw, final[0], exit_fee)
            exit_impact = 1 - proceeds / (tokens * raw * (1 - exit_fee))
        else:
            proceeds = tokens * raw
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
                size * (1 - fee) / (landed[0] / 2) * 10000 if stage >= 4 else 0
            ),
            exit_impact_bps=exit_impact * 10000,
            latency_drift_bps=(spot / bars[i][4] - 1) * 10000,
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


def summarize(label, rows, skipped, capital):
    pnls = [x["pnl_usd"] for x in rows]
    n = len(rows)
    trim = sorted(pnls, reverse=True)[2:]
    equity = peak = capital
    dd = pct = 0.0
    by_time = {}
    for r in rows:
        by_time[r["exit_ts"]] = by_time.get(r["exit_ts"], 0) + r["pnl_usd"]
    for change in by_time.values():
        equity += change
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
        pct = max(pct, 100 * (peak - equity) / peak)
    rng = random.Random(42)
    breaches = 0
    for _ in range(100):
        balance = capital
        drawn = 0
        while drawn < n and balance >= 0.35 * capital:
            first = rng.randrange(n)
            for k in range(min(3, n - drawn)):
                row = rows[(first + k) % n]
                drawn += 1
                if balance >= row["stake"]:
                    balance += row["pnl_usd"]
                if balance < 0.35 * capital:
                    break
        breaches += balance < 0.35 * capital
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
        unreset_continuous_max_dd_usd=round(dd, 2),
        unreset_continuous_max_dd_pct=round(pct, 2),
        ruin_probability_pct=breaches,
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
            gaps = [b[0] - a[0] for a, b in zip(bars, bars[1:])]
            info.update(
                seconds=sec,
                bars=len(bars),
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
        stages = []
        for stage in range(6):
            rows = []
            for pool, bars, sec, info in tapes:
                counts = dict(
                    lookback_gaps=0, landing_gaps=0, missing_depth=0, guard_skips=0
                )
                rows.extend(candidates(pool, bars, sec, req, stage, counts))
                if stage == 5:
                    info.update(counts)
            stages.append(fund(rows, req.initial_capital_usd))
        totals = [sum(r["pnl_usd"] for r in rows) for rows, _ in stages]
        gaps = [round(x - y, 4) for x, y in zip(totals, totals[1:])]
        diff = totals[0] - totals[-1]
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
                "Selected baseline", *stages[0], req.initial_capital_usd
            ),
            reality_metrics=summarize(
                "Funded stress replay", *stages[-1], req.initial_capital_usd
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
            sample_trades=sample,
            provenance=provs,
        )
