"""ZeroIllusion DEX Lab — Verified Integer Settlement & Statistical Reference Kernel.

Clean-room Python port of the standalone Rust audit reference kernel.
All settlement quantities use exact integers; floats are strictly for statistical estimators.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Literal, Optional, Sequence

U64_MAX = (1 << 64) - 1


def cp_out(x: int, y: int, input_raw: int, fee_bps: int) -> Optional[int]:
    """Exact integer CPMM quote with input fee truncated down and output rounded down."""
    if (
        x <= 0
        or y <= 0
        or input_raw < 0
        or fee_bps < 0
        or fee_bps > 10_000
        or x > U64_MAX
        or y > U64_MAX
        or input_raw > U64_MAX
    ):
        return None
    a = (input_raw * (10_000 - fee_bps)) // 10_000
    return (a * y) // (x + a)


def signed_log_fill_cost(
    fill_vwap: float, pre_mid: float, side: Literal["buy", "sell"]
) -> Optional[float]:
    """Signed log execution cost g_s = s * ln(P_vwap / M_pre), distinct from terminal mid."""
    if (
        not (math.isfinite(fill_vwap) and math.isfinite(pre_mid))
        or fill_vwap <= 0.0
        or pre_mid <= 0.0
    ):
        return None
    s = 1.0 if side == "buy" else -1.0
    return s * math.log(fill_vwap / pre_mid)


def cpmm_equivalent_depth_usd(notional_usd: float, log_cost: float) -> Optional[float]:
    """CPMM equivalent one-sided reserve depth R_eq(q) = q / expm1(g)."""
    if (
        not (math.isfinite(notional_usd) and math.isfinite(log_cost))
        or notional_usd <= 0.0
        or log_cost <= 1e-12
    ):
        return None
    denom = math.expm1(log_cost)
    if denom <= 0.0 or not math.isfinite(denom):
        return None
    res = notional_usd / denom
    return res if math.isfinite(res) else None


def median(values: Sequence[float]) -> Optional[float]:
    if not values or any(not math.isfinite(v) for v in values):
        return None
    s = sorted(float(v) for v in values)
    m = len(s) // 2
    if len(s) % 2 == 0:
        return s[m - 1] / 2.0 + s[m] / 2.0
    return s[m]


def local_slope(
    rows: Sequence[tuple[float, float]], min_obs: int = 6
) -> Optional[tuple[float, float]]:
    """Theil-Sen robust estimator for single-side local regime: (fee-net USD, signed log cost)."""
    req_n = max(min_obs, 3)
    if len(rows) < req_n or any(
        not (math.isfinite(x) and x > 0.0 and math.isfinite(y)) for x, y in rows
    ):
        return None
    slopes: list[float] = []
    for i, (x, y) in enumerate(rows):
        for j in range(i):
            u, v = rows[j]
            if x != u:
                slopes.append((y - v) / (x - u))
    b = median(slopes)
    if b is None:
        return None
    a = median([y - b * x for x, y in rows])
    if a is None:
        return None
    return (a, b)


def slope_depth(
    beta: float, lower: float, upper: float
) -> Optional[tuple[float, float, float]]:
    """Return (depth_mid, depth_low, depth_high) only when the CI strictly excludes zero."""
    if (
        not all(math.isfinite(v) for v in (beta, lower, upper))
        or lower <= 0.0
        or beta < lower
        or beta > upper
    ):
        return None
    d = (1.0 / beta, 1.0 / upper, 1.0 / lower)
    return d if all(math.isfinite(v) for v in d) else None


def slot_block_slope_ci(
    slot_rows: Sequence[tuple[int, float, float]],
    min_slots: int = 4,
    n_boot: int = 160,
    seed: int = 42,
) -> tuple[
    Optional[float],
    Optional[float],
    Optional[float],
    Optional[float],
    Optional[tuple[float, float, float]],
]:
    """Aggregate congested same-slot observations (total weight <= 1 per slot) and block-resample CI.

    Inputs: sequence of (slot, notional_usd, signed_log_cost).
    Returns: (intercept, beta, ci_low, ci_high, depth_triple_or_none).
    """
    by_slot: dict[int, list[tuple[float, float]]] = {}
    for slot, q, g in slot_rows:
        if math.isfinite(q) and q > 0.0 and math.isfinite(g):
            by_slot.setdefault(int(slot), []).append((q, g))
    if len(by_slot) < max(min_slots, 3):
        return (None, None, None, None, None)

    # One representative median pair per independent slot so congested slots are kept, not dropped,
    # while bounding per-slot weight to 1.
    ordered_slots = sorted(by_slot.keys())
    collapsed: list[tuple[float, float]] = []
    for sl in ordered_slots:
        qs = [p[0] for p in by_slot[sl]]
        gs = [p[1] for p in by_slot[sl]]
        mq = median(qs)
        mg = median(gs)
        if mq is not None and mg is not None and mq > 0.0:
            collapsed.append((mq, mg))

    est = local_slope(collapsed, min_obs=max(min_slots, 3))
    if est is None:
        return (None, None, None, None, None)
    intercept, beta = est

    rng = random.Random(seed)
    boot_betas: list[float] = []
    m = len(collapsed)
    for _ in range(n_boot):
        sample = [collapsed[rng.randrange(m)] for _ in range(m)]
        b_est = local_slope(sample, min_obs=3)
        if b_est is not None and math.isfinite(b_est[1]):
            boot_betas.append(b_est[1])
    if len(boot_betas) < 20:
        return (intercept, beta, None, None, None)
    boot_betas.sort()
    lo_idx = max(0, int(0.05 * (len(boot_betas) - 1)))
    hi_idx = min(len(boot_betas) - 1, int(0.95 * (len(boot_betas) - 1)))
    ci_lo = min(boot_betas[lo_idx], beta)
    ci_hi = max(boot_betas[hi_idx], beta)
    depths = slope_depth(beta, ci_lo, ci_hi)
    return (intercept, beta, ci_lo, ci_hi, depths)


def waterfall(v: Sequence[Optional[int]]) -> list[Optional[int]]:
    """Six adjacent differences in OUTPUT atomic units. None propagates; price improvement < 0 kept.

    Sequence of 7 benchmarks:
    [0] decision_out, [1] arrival_external_out, [2] no_suspect_marginal_out,
    [3] no_suspect_nofee_finite_out, [4] no_suspect_with_fees_out,
    [5] observed_order_model_out, [6] actual_user_out.
    """
    if len(v) != 7:
        raise ValueError("waterfall requires exactly 7 benchmark stages")
    out: list[Optional[int]] = []
    for i in range(6):
        left, right = v[i], v[i + 1]
        if left is None or right is None:
            out.append(None)
        else:
            out.append(int(left) - int(right))
    return out


def cash_residual(
    pre_lamports: Sequence[int],
    post_lamports: Sequence[int],
    fee_lamports: int,
    exogenous_inflow: int = 0,
) -> Optional[int]:
    """Exact 1-lamport conservation residual: sum(post - pre) + meta.fee - exogenous_inflow."""
    if len(pre_lamports) != len(post_lamports) or not pre_lamports or fee_lamports < 0:
        return None
    delta = sum(int(b) - int(a) for a, b in zip(pre_lamports, post_lamports))
    return (delta + int(fee_lamports)) - int(exogenous_inflow)


def hard_min(
    benchmark_out: int, loss_bps: int, external_cost_out: int
) -> Optional[int]:
    """Compute user's hard minimum net output T = ceil(B * (1 - H/10000)) + F in atomic units."""
    if (
        loss_bps < 0
        or loss_bps > 10_000
        or benchmark_out <= 0
        or benchmark_out > U64_MAX
        or external_cost_out < 0
        or external_cost_out > U64_MAX
    ):
        return None
    numer = int(benchmark_out) * (10_000 - int(loss_bps))
    keep = (numer + 9_999) // 10_000
    total = keep + int(external_cost_out)
    if total > U64_MAX:
        return None
    return total


@dataclass(frozen=True)
class PreSignReceipt:
    built_min: int
    hard_min: int
    simulated_user_out: Optional[int]
    quote_slot: int
    sim_slot: int
    now_slot: int
    ttl_slots: int
    now_height: int
    last_valid_height: int
    margin_blocks: int
    sim_ok: bool
    instruction_policy_ok: bool
    same_message: bool
    quote_state_slot_verified: bool


def evaluate_receipt(r: PreSignReceipt) -> tuple[bool, list[str]]:
    """Fail-closed pre-sign verification matching Rust kernel `pass(&Receipt)`."""
    reasons: list[str] = []
    if not r.quote_state_slot_verified:
        reasons.append("UNVERIFIED_QUOTE_STATE_SLOT")
    if not r.instruction_policy_ok:
        reasons.append("INSTRUCTION_POLICY_VIOLATION")
    if not r.same_message:
        reasons.append("MESSAGE_MISMATCH_BETWEEN_BUILD_AND_SIM")
    if not r.sim_ok:
        reasons.append("SIMULATION_EXECUTION_ERROR")
    if r.hard_min <= 0:
        reasons.append("INVALID_HARD_MIN_FLOOR")
    if r.built_min < r.hard_min:
        reasons.append("BUILT_MIN_BELOW_HARD_FLOOR")
    if r.simulated_user_out is None:
        reasons.append("SIMULATED_USER_OUT_UNVERIFIABLE")
    elif r.simulated_user_out < r.built_min:
        reasons.append("SIMULATED_OUT_BELOW_BUILT_MIN")
    if not (0 <= r.quote_slot <= r.sim_slot <= r.now_slot):
        reasons.append("SLOT_CAUSALITY_VIOLATION")
    elif (r.now_slot - r.quote_slot) > r.ttl_slots:
        reasons.append("QUOTE_SLOT_TTL_EXPIRED")
    if (
        r.now_height < 0
        or r.margin_blocks < 0
        or (r.now_height + r.margin_blocks) > U64_MAX
        or (r.now_height + r.margin_blocks) >= r.last_valid_height
    ):
        reasons.append("BLOCKHASH_EXPIRY_MARGIN_INSUFFICIENT")
    return (len(reasons) == 0, reasons)


def pass_receipt(r: PreSignReceipt) -> bool:
    ok, _ = evaluate_receipt(r)
    return ok


def max_dd(equity_curve: Sequence[float]) -> Optional[float]:
    """Unreset continuous drawdown fraction in [0.0, 1.0]. Ruin (0.0) => 1.0."""
    if (
        not equity_curve
        or not math.isfinite(equity_curve[0])
        or equity_curve[0] <= 0.0
        or any(not math.isfinite(x) or x < 0.0 for x in equity_curve)
    ):
        return None
    peak = float(equity_curve[0])
    dd = 0.0
    for v in equity_curve:
        vf = float(v)
        if vf > peak:
            peak = vf
        dd = max(dd, 1.0 - vf / peak)
    return dd


def closed_bar_visible(
    open_time: int, width: int, received: int, decision: int
) -> bool:
    """Bars span [open_time, open_time + width) and cannot be used before close & receipt."""
    if (
        width <= 0
        or open_time < 0
        or received < 0
        or decision < 0
        or open_time > U64_MAX
        or width > U64_MAX
        or (open_time + width) > U64_MAX
    ):
        return False
    end = open_time + width
    return end <= decision and end <= received and received <= decision


def shapley4_exact_num(pnl_16: Sequence[int]) -> list[int]:
    """Exact Shapley numerators across 4 switches (16 masks); divide by 4! = 24."""
    if len(pnl_16) != 16:
        raise ValueError("shapley4 requires 16 coalition evaluations (masks 0..15)")
    weights = (6, 2, 2, 6)  # |S|! * (3 - |S|)!
    out: list[int] = []
    for i in range(4):
        bit = 1 << i
        acc = 0
        for m in range(16):
            if (m & bit) == 0:
                s_size = m.bit_count()
                acc += weights[s_size] * (int(pnl_16[m]) - int(pnl_16[m | bit]))
        out.append(acc)
    return out


def shapley4_usd(pnl_16: Sequence[float]) -> list[float]:
    """Exact 4-switch Shapley attribution in USD; sum(phi) == pnl[0] - pnl[15]."""
    if len(pnl_16) != 16:
        raise ValueError("shapley4_usd requires 16 coalition evaluations")
    weights = (6.0, 2.0, 2.0, 6.0)
    out: list[float] = []
    for i in range(4):
        bit = 1 << i
        acc = 0.0
        for m in range(16):
            if (m & bit) == 0:
                acc += weights[m.bit_count()] * (
                    float(pnl_16[m]) - float(pnl_16[m | bit])
                )
        out.append(acc / 24.0)
    return out


def stationary_indices(
    n: int, length: int, expected_block_len: float, seed: int
) -> Optional[list[int]]:
    """Deterministic SplitMix64 stationary bootstrap index generator with circular wrap."""
    if (
        n <= 0
        or length < 0
        or not math.isfinite(expected_block_len)
        or expected_block_len < 1.0
    ):
        return None
    mask64 = U64_MAX
    st = int(seed) & mask64

    def draw() -> int:
        nonlocal st
        st = (st + 0x9E3779B97F4A7C15) & mask64
        z = st
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & mask64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & mask64
        return (z ^ (z >> 31)) & mask64

    j = 0
    out: list[int] = []
    inv_l = 1.0 / expected_block_len
    denom53 = float(1 << 53)
    for i in range(length):
        u = float(draw() >> 11) / denom53
        if i == 0 or u < inv_l:
            j = (draw() * n) >> 64
        else:
            j = 0 if (j + 1 == n) else (j + 1)
        out.append(j)
    return out


def monte_carlo_ruin_upper_bound_pct(
    breaches: int, n_paths: int, alpha: float = 0.05
) -> float:
    """One-sided (1 - alpha) Clopper-Pearson binomial upper bound (%) for Monte Carlo ruin rate.

    For 0 breaches out of 100 independent paths at 95% confidence (alpha=0.05):
    1 - 0.05**(1/100) = 2.9522% -> 2.95%.
    """
    if n_paths <= 0:
        return 100.0
    if breaches >= n_paths:
        return 100.0
    if breaches <= 0:
        return round((1.0 - (alpha ** (1.0 / n_paths))) * 100.0, 2)

    # Exact bisection on cumulative binomial tail P(X <= breaches | n_paths, p) == alpha
    k = int(breaches)
    lo, hi = float(k) / float(n_paths), 1.0
    for _ in range(48):
        mid = 0.5 * (lo + hi)
        cdf = 0.0
        for j in range(k + 1):
            cdf += math.comb(n_paths, j) * (mid**j) * ((1.0 - mid) ** (n_paths - j))
        if cdf > alpha:
            lo = mid
        else:
            hi = mid
    return round(hi * 100.0, 2)
