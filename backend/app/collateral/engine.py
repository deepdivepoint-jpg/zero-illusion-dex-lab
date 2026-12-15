"""Exact Integer-BP Collateral Haircut, Empirical Tail Audit & Keeper Feasibility Engine (v0.4.0).

Implements auditable one-shot spot liquidation recovery ceilings and keeper participation gates
using verified CoinGecko Analyst Pro multi-pool payout composition, hourly OHLCV, and Solana RPC mint states.
"""

from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction
import math
from typing import Any, Optional
from zoneinfo import ZoneInfo

from app.coingecko.client import CoinGeckoOnchainClient
from app.integrity import sha16
from app.models import (
    CollateralComparisonRow,
    CollateralGridRow,
    CollateralHaircutRequest,
    CollateralHaircutResponse,
    DataProvenance,
    EmpiricalTailAudit,
)

B = 10_000
STANDARD_GRID_USD: tuple[int, ...] = (1_000, 10_000, 50_000, 100_000)
NY_TZ = ZoneInfo("America/New_York")
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def _parse_nonneg_finite(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v >= 0.0 else None


def stress_liquidation_bp(
    q_usd: int,
    g_bp: int,
    e_bp: Optional[int],
    b_bp: int = 500,
    fee_usd: int | Fraction = 0,
    bonus_bp: int = 500,
    r_min_bp: int = 0,
) -> Optional[tuple[int, int, bool]]:
    """Exact integer-bp recovery ceiling and keeper participation check.

    Returns (haircut_bp, cash_ceiling_ltv_bp, keeper_feasible), or None if e_bp is unknown.
    """
    if e_bp is None:
        return None
    if q_usd <= 0 or not (0 <= g_bp <= B) or not (0 <= e_bp <= B):
        raise ValueError("Invalid liquidation stress bounds")
    if min(b_bp, bonus_bp, r_min_bp) < 0 or Fraction(fee_usd) < 0:
        raise ValueError("Negative buffer or fee")

    v = Fraction(q_usd * (B - g_bp), B)
    net = max(Fraction(0), v * (B - e_bp) / B - Fraction(fee_usd))
    ltv_bp = int((net * B * B) // (q_usd * (B + b_bp)))
    haircut_bp = B - ltv_bp
    keeper_ok = bool(net > 0 and net * (B + bonus_bp) >= v * (B + r_min_bp))
    return (haircut_bp, ltv_bp, keeper_ok)


def prefix_grid_capacity_usd(
    rows: list[Optional[tuple[int, int, bool]]],
    max_haircut_bp: int,
    sizes: tuple[int, ...] = STANDARD_GRID_USD,
) -> int:
    """Strict contiguous prefix grid capacity C_grid(h). Stops at first unknown, keeper failure, 0 LTV, or H > cap."""
    if len(rows) != len(sizes):
        raise ValueError("Grid rows length mismatch")
    last = 0
    for q, row in zip(sizes, rows):
        if row is None or not row[2] or row[1] <= 0 or row[0] > max_haircut_bp:
            break
        last = q
    return last


def empirical_cvar_95_bp(losses_bp: list[int]) -> Optional[Fraction]:
    """Exact empirical top-5% CVaR (alpha=0.95) including fractional boundary mass."""
    if not losses_bp:
        return None
    k, r = divmod(len(losses_bp), 20)
    x = sorted(losses_bp, reverse=True)
    return Fraction(20 * sum(x[:k]) + (r * x[k] if r else 0), len(x))


def verify_split_observations(evidence: Any, mint: str) -> bool | None:
    """Compare separate raw and adjusted observations at one documented event."""
    try:
        docs = [evidence[key] for key in ("event", "raw", "adjusted")]
        event, raw, adjusted = (doc["payload"] for doc in docs)
        stamp = datetime.fromisoformat(event["effective_at_utc"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        for doc in docs:
            prov, payload = doc["provenance"], doc["payload"]
            fetched = datetime.fromisoformat(prov["fetched_at_utc"].replace("Z", "+00:00"))
            if (
                prov.get("synthetic") is not False
                or not prov.get("endpoint_path")
                or sha16(payload) != prov["payload_sha256_16"]
                or payload["mint"] != mint
                or not stamp <= fetched <= datetime.now(timezone.utc)
            ):
                return None
        if docs[1]["provenance"]["endpoint_path"] == docs[2]["provenance"]["endpoint_path"]:
            return None
        for obs in (raw, adjusted):
            if datetime.fromisoformat(obs["as_of_utc"].replace("Z", "+00:00")) != stamp:
                return None
        mult = Fraction(str(event["ui_multiplier"]))
        units, price, shown_units, shown_price = (
            Fraction(str(obs[key])) for obs in (raw, adjusted) for key in ("units", "unit_price")
        )
        if min(mult, units, price, shown_units, shown_price) <= 0 or mult == 1:
            return None
        return shown_units == units * mult and shown_price * mult == price
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None


def verify_raw_split_invariance(
    raw_units: int, raw_unit_price: Fraction, ui_multiplier: int | Fraction
) -> bool:
    """Confirm atomic valuation invariance across xStocks scaled-UI multiplier updates."""
    mult = Fraction(ui_multiplier)
    if mult <= 0:
        return False
    raw_val = Fraction(raw_units) * Fraction(raw_unit_price)
    shown_units = Fraction(raw_units) * mult
    shown_px = Fraction(raw_unit_price) / mult
    return raw_val == shown_units * shown_px


def _is_us_regular_hour(ts_unix: int) -> bool:
    dt = datetime.fromtimestamp(ts_unix, tz=timezone.utc).astimezone(NY_TZ)
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return 570 <= mins < 960  # [09:30, 16:00) America/New_York


def _audit_non_regular_tail_from_hourly(ohlcv_rows: list[list[Any]]) -> EmpiricalTailAudit:
    """Extract completed regular-close -> non-regular path -> next regular-open drawdowns from hourly DEX bars."""
    if not ohlcv_rows:
        return EmpiricalTailAudit(
            completed_windows_n=0,
            tail_mass_k_at_95=0.0,
            min_required_tail_mass_k=5.0,
            statistical_tail_gate_passed=False,
            observed_max_gap_bp=None,
            observed_max_path_drop_bp=None,
            empirical_cvar95_path_bp=None,
            note="No hourly DEX series loaded for this asset in the offline bundle; statistical LTV remains null.",
        )

    bars = sorted(
        [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in ohlcv_rows if len(r) >= 5 and float(r[4]) > 0],
        key=lambda x: x[0],
    )
    last_reg_close: Optional[float] = None
    in_closed = False
    closed_low: Optional[float] = None
    gap_bps: list[int] = []
    path_bps: list[int] = []

    for ts, o_px, _h_px, l_px, c_px in bars:
        reg = _is_us_regular_hour(ts)
        if reg:
            if in_closed and last_reg_close and last_reg_close > 0:
                gap = max(0.0, 1.0 - o_px / last_reg_close)
                low_ref = min(closed_low if closed_low is not None else o_px, o_px)
                path = max(0.0, 1.0 - low_ref / last_reg_close)
                gap_bps.append(int(round(gap * B)))
                path_bps.append(int(round(path * B)))
            in_closed = False
            closed_low = None
            last_reg_close = c_px
        else:
            if last_reg_close is not None:
                in_closed = True
                closed_low = l_px if closed_low is None else min(closed_low, l_px)

    n = len(path_bps)
    tail_k = round(n * 0.05, 3)
    gate_ok = tail_k >= 5.0
    cvar_frac = empirical_cvar_95_bp(path_bps) if n > 0 else None
    cvar_bp = int(round(float(cvar_frac))) if cvar_frac is not None else None
    return EmpiricalTailAudit(
        completed_windows_n=n,
        tail_mass_k_at_95=tail_k,
        min_required_tail_mass_k=5.0,
        statistical_tail_gate_passed=gate_ok,
        observed_max_gap_bp=max(gap_bps) if gap_bps else None,
        observed_max_path_drop_bp=max(path_bps) if path_bps else None,
        empirical_cvar95_path_bp=cvar_bp,
        note=(
            f"Observed {n} completed non-regular session windows (tail mass k={tail_k:.2f} < 5.0 minimum for 95% CVaR sign-off). "
            "Statistical recommended_ltv is withheld (null); table below evaluates explicit scenario stress."
            if not gate_ok
            else f"Observed {n} completed non-regular windows (k={tail_k:.2f} >= 5.0)."
        ),
    )


class CollateralHaircutEngine:
    """Computes liquidation-adjusted collateral haircuts and keeper feasibility across verified Solana RWAs & long-tail pools."""

    def __init__(self, cg_client: CoinGeckoOnchainClient) -> None:
        self.cg = cg_client

    def evaluate(self, req: CollateralHaircutRequest) -> CollateralHaircutResponse:
        snap = self.cg.load_verified_snapshot()
        bundle = snap.get("v040_rwa_collateral_bundle") or {}
        specs = {s["symbol"]: s for s in (bundle.get("rwa_specs") or [])}
        spec = specs.get(req.symbol)
        if not spec:
            raise ValueError(f"Unsupported RWA symbol: {req.symbol}")

        mint = spec["mint"]
        pool_addr = (bundle.get("primary_pool_by_symbol") or {}).get(req.symbol, "")
        comp_node = bundle.get("primary7_multi_composition") or {}
        provs: list[DataProvenance] = []
        pointers: list[dict[str, str]] = []
        if comp_node.get("provenance"):
            provs.append(DataProvenance(**comp_node["provenance"]))

        rwa_id = spec.get("rwa_id")
        if rwa_id:
            rwa_doc = (bundle.get("rwa_by_id") or {}).get(rwa_id) or {}
            if rwa_doc.get("provenance"):
                provs.append(DataProvenance(**rwa_doc["provenance"]))
            rwa_tokens = ((rwa_doc.get("payload") or {}).get("tokens")) or []
            tok_idx = next(
                (
                    i
                    for i, t in enumerate(rwa_tokens)
                    if (t.get("platforms") or {}).get("solana") == mint
                ),
                None,
            )
            if tok_idx is not None:
                pointers.append(
                    {
                        "source_id": f"coingecko_rwa_{rwa_id}",
                        "endpoint_path": (rwa_doc.get("provenance") or {}).get("endpoint_path", ""),
                        "doc_sha256_16": (rwa_doc.get("provenance") or {}).get("payload_sha256_16", ""),
                        "pointer": f"/tokens/{tok_idx}/platforms/solana",
                        "verified_mint": mint,
                    }
                )

        matched_row: Optional[dict[str, Any]] = None
        matched_idx: Optional[int] = None
        dex_id = "unknown-dex"
        for idx_row, row in enumerate((comp_node.get("payload") or {}).get("data") or []):
            attrs = row.get("attributes") or {}
            if pool_addr and attrs.get("address") == pool_addr:
                matched_row = row
                matched_idx = idx_row
                dex_id = (
                    (((row.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
                    or dex_id
                )
                break

        total_res_usd: Optional[float] = None
        payout_usdc_liq: Optional[float] = None
        base_liq_usd: Optional[float] = None
        composition_verified = False

        if matched_row is not None and matched_idx is not None:
            attrs = matched_row.get("attributes") or {}
            rels = matched_row.get("relationships") or {}
            bm = str((((rels.get("base_token") or {}).get("data") or {}).get("id")) or "").removeprefix("solana_")
            qm = str((((rels.get("quote_token") or {}).get("data") or {}).get("id")) or "").removeprefix("solana_")
            t_res = _parse_nonneg_finite(attrs.get("reserve_in_usd"))
            q_liq = _parse_nonneg_finite(attrs.get("quote_token_liquidity_usd"))
            b_liq = _parse_nonneg_finite(attrs.get("base_token_liquidity_usd"))

            if bm == mint and qm == USDC_MINT and t_res is not None and q_liq is not None:
                total_res_usd = t_res
                payout_usdc_liq = q_liq
                base_liq_usd = b_liq
                composition_verified = True
                pointers.append(
                    {
                        "source_id": "coingecko_pools_multi_composition",
                        "endpoint_path": (comp_node.get("provenance") or {}).get("endpoint_path", ""),
                        "doc_sha256_16": (comp_node.get("provenance") or {}).get("payload_sha256_16", ""),
                        "pointer": f"/data/{matched_idx}/attributes/quote_token_liquidity_usd",
                        "verified_mint": USDC_MINT,
                    }
                )
            elif qm == mint and bm == USDC_MINT and t_res is not None and b_liq is not None:
                total_res_usd = t_res
                payout_usdc_liq = b_liq
                base_liq_usd = q_liq
                composition_verified = True
                pointers.append(
                    {
                        "source_id": "coingecko_pools_multi_composition",
                        "endpoint_path": (comp_node.get("provenance") or {}).get("endpoint_path", ""),
                        "doc_sha256_16": (comp_node.get("provenance") or {}).get("payload_sha256_16", ""),
                        "pointer": f"/data/{matched_idx}/attributes/base_token_liquidity_usd",
                        "verified_mint": USDC_MINT,
                    }
                )

        rpc_node = (bundle.get("solana_rpc_rwa_mints") or {}).get(mint) or {}
        if rpc_node.get("provenance"):
            provs.append(DataProvenance(**rpc_node["provenance"]))
            pointers.append(
                {
                    "source_id": f"solana_rpc_mint_{req.symbol}",
                    "endpoint_path": rpc_node["provenance"].get("endpoint_path", ""),
                    "doc_sha256_16": rpc_node["provenance"].get("payload_sha256_16", ""),
                    "pointer": "/result/value/data/parsed/info/freezeAuthority",
                    "verified_mint": mint,
                }
            )
        rpc_val = (((rpc_node.get("payload") or {}).get("result") or {}).get("value")) or {}
        token_program = str(rpc_val.get("owner") or "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
        parsed_info = (((rpc_val.get("data") or {}).get("parsed") or {}).get("info")) or {}
        freeze_auth = parsed_info.get("freezeAuthority")

        oh_node = (bundle.get("rwa_hourly_ohlcv") or {}).get(req.symbol) or {}
        if oh_node.get("provenance"):
            provs.append(DataProvenance(**oh_node["provenance"]))
        oh_list = ((((oh_node.get("payload") or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
        tail_audit = _audit_non_regular_tail_from_hourly(oh_list)

        is_now_mode = req.stress_mode in ("NOW_OPEN", "NOW_CLOSED")
        g_bp = 0 if is_now_mode else req.closed_gap_shock_bp
        depth_factor = (
            1.0
            if (req.stress_mode == "NOW_OPEN" or req.symbol == "USDY")
            else req.closed_depth_retention_ratio
        )
        eff_payout_depth_usd: Optional[float] = (
            payout_usdc_liq * depth_factor
            if (composition_verified and payout_usdc_liq is not None)
            else None
        )
        fee_bp = 5 if req.symbol == "USDY" else 25

        splits = bundle.get("rwa_paired_raw_adjusted_splits")
        evidence = splits.get(req.symbol) if isinstance(splits, dict) else None
        split_verified = verify_split_observations(evidence, mint) if req.corporate_action_synced else None
        if not req.corporate_action_synced:
            split_note = "Withheld (null): corporate_action_synced is false."
        elif split_verified is None:
            split_note = "Withheld (null): missing independent raw, adjusted or event evidence."
        elif split_verified:
            split_note = "Raw and adjusted observations match the event multiplier."
        else:
            split_note = "Raw and adjusted observations conflict with the event multiplier."

        stress_tuples: list[Optional[tuple[int, int, bool]]] = []
        grid_rows: list[CollateralGridRow] = []

        for q_usd in STANDARD_GRID_USD:
            if not composition_verified or eff_payout_depth_usd is None:
                stress_tuples.append(None)
                grid_rows.append(
                    CollateralGridRow(
                        collateral_notional_usd=q_usd,
                        price_shock_bp=g_bp,
                        execution_shortfall_bp=None,
                        post_shock_fair_value_usd=round(q_usd * (B - g_bp) / B, 2),
                        net_liquidation_proceeds_usd=None,
                        implied_haircut_bp=None,
                        cash_ceiling_ltv_bp=None,
                        keeper_feasible=False,
                        policy_ltv_bp=0,
                        eligibility_state="UNKNOWN",
                        reason="MISSING_OR_UNVERIFIED_PAYOUT_COMPOSITION",
                    )
                )
                continue

            if not req.corporate_action_synced:
                stress_tuples.append(None)
                grid_rows.append(
                    CollateralGridRow(
                        collateral_notional_usd=q_usd,
                        price_shock_bp=g_bp,
                        execution_shortfall_bp=None,
                        post_shock_fair_value_usd=round(q_usd * (B - g_bp) / B, 2),
                        net_liquidation_proceeds_usd=None,
                        implied_haircut_bp=None,
                        cash_ceiling_ltv_bp=None,
                        keeper_feasible=False,
                        policy_ltv_bp=0,
                        eligibility_state="UNKNOWN",
                        reason="CORPORATE_ACTION_UNRESOLVED",
                    )
                )
                continue

            v_post = q_usd * (B - g_bp) / B
            if eff_payout_depth_usd <= 0.0:
                e_bp = B
            else:
                impact_frac = 1.0 - (1.0 - fee_bp / B) / (1.0 + v_post / eff_payout_depth_usd)
                e_bp = min(B, max(0, int(round(impact_frac * B))))

            st = stress_liquidation_bp(
                q_usd=q_usd,
                g_bp=g_bp,
                e_bp=e_bp,
                b_bp=req.cash_buffer_bp,
                fee_usd=req.fixed_fee_usd,
                bonus_bp=req.liquidation_bonus_bp,
            )
            stress_tuples.append(st)
            assert st is not None
            h_bp, ltv_bp, keeper_ok = st
            v_frac = Fraction(q_usd * (B - g_bp), B)
            net_frac = max(Fraction(0), v_frac * (B - e_bp) / B - Fraction(req.fixed_fee_usd))
            within_cap = h_bp <= req.max_haircut_cap_bp
            eligible = keeper_ok and ltv_bp > 0 and within_cap
            pol_ltv = ltv_bp if eligible else 0
            if not keeper_ok:
                el_state = "INELIGIBLE"
                rsn = f"KEEPER_UNPROFITABLE (e={e_bp}bp exceeds {req.liquidation_bonus_bp}bp bonus tolerance)"
            elif not within_cap:
                el_state = "EXCEEDS_HAIRCUT_CAP"
                rsn = f"HAIRCUT_{h_bp}BP_ABOVE_CAP_{req.max_haircut_cap_bp}BP"
            else:
                el_state = "ELIGIBLE_SCENARIO"
                rsn = "PASSES_KEEPER_AND_HAIRCUT_CAP"

            grid_rows.append(
                CollateralGridRow(
                    collateral_notional_usd=q_usd,
                    price_shock_bp=g_bp,
                    execution_shortfall_bp=e_bp,
                    post_shock_fair_value_usd=round(float(v_frac), 2),
                    net_liquidation_proceeds_usd=round(float(net_frac), 2),
                    implied_haircut_bp=h_bp,
                    cash_ceiling_ltv_bp=ltv_bp,
                    keeper_feasible=keeper_ok,
                    policy_ltv_bp=pol_ltv,
                    eligibility_state=el_state,
                    reason=rsn,
                )
            )

        cap_usd = prefix_grid_capacity_usd(stress_tuples, req.max_haircut_cap_bp)
        if not composition_verified:
            cap_label = "UNKNOWN_MISSING_PAYOUT_COMPOSITION"
        elif cap_usd == 100_000:
            cap_label = "AT_LEAST_100K_TESTED"
        elif cap_usd == 0:
            cap_label = "NO_APPROVED_GRID"
        else:
            cap_label = f"UP_TO_{cap_usd}_USD_TESTED"

        comparisons: list[CollateralComparisonRow] = [
            CollateralComparisonRow(
                label=f"{req.symbol} / USDC ({dex_id})",
                asset_class="verified_rwa_pool",
                total_reserve_usd=round(total_res_usd, 2) if total_res_usd is not None else None,
                payout_side_inventory_usd=round(payout_usdc_liq, 2) if payout_usdc_liq is not None else None,
                shortfall_at_1k_bp=grid_rows[0].execution_shortfall_bp,
                haircut_at_1k_bp=grid_rows[0].implied_haircut_bp,
                keeper_at_1k=grid_rows[0].keeper_feasible,
                policy_ltv_at_1k_bp=grid_rows[0].policy_ltv_bp,
                safe_grid_capacity_usd=cap_usd,
                verdict=cap_label,
            )
        ]

        cohort_pools = self.cg.get_cohort_pools(prefer_live=False)
        meme_candidates = [p for p in cohort_pools if p.asset_class == "long_tail_meme"]
        meme_candidates.sort(key=lambda p: p.reserve_in_usd)
        for mp in meme_candidates[:2]:
            m_payout = max(0.0, mp.reserve_in_usd * 0.5)
            v1k = 1_000.0 * (B - g_bp) / B
            m_e_bp = (
                B
                if m_payout <= 0.0
                else min(B, max(0, int(round((1.0 - (1.0 - mp.dex_fee_bps / B) / (1.0 + v1k / m_payout)) * B))))
            )
            m_rows = []
            for q_m in STANDARD_GRID_USD:
                vm = q_m * (B - g_bp) / B
                em = (
                    B
                    if m_payout <= 0.0
                    else min(B, max(0, int(round((1.0 - (1.0 - mp.dex_fee_bps / B) / (1.0 + vm / m_payout)) * B))))
                )
                m_rows.append(
                    stress_liquidation_bp(
                        q_m,
                        g_bp,
                        em,
                        b_bp=req.cash_buffer_bp,
                        fee_usd=req.fixed_fee_usd,
                        bonus_bp=req.liquidation_bonus_bp,
                    )
                )
            m0 = m_rows[0]
            assert m0 is not None
            m_cap = prefix_grid_capacity_usd(m_rows, req.max_haircut_cap_bp)
            m0_eligible = bool(m0[2] and m0[1] > 0 and m0[0] <= req.max_haircut_cap_bp)
            comparisons.append(
                CollateralComparisonRow(
                    label=f"{mp.name} ({mp.dex_id})",
                    asset_class="long_tail_meme",
                    total_reserve_usd=round(mp.reserve_in_usd, 2),
                    payout_side_inventory_usd=round(m_payout, 2),
                    shortfall_at_1k_bp=m_e_bp,
                    haircut_at_1k_bp=m0[0],
                    keeper_at_1k=m0[2],
                    policy_ltv_at_1k_bp=m0[1] if m0_eligible else 0,
                    safe_grid_capacity_usd=m_cap,
                    verdict="INELIGIBLE_KEEPER_FAIL" if not m0[2] else (
                        "NO_APPROVED_GRID" if m_cap == 0 else f"UP_TO_{m_cap}_USD_TESTED"
                    ),
                )
            )

        max_keeper_tol_bp = round((req.liquidation_bonus_bp / (B + req.liquidation_bonus_bp)) * B, 2)

        return CollateralHaircutResponse(
            symbol=req.symbol,
            mint=mint,
            pool_address=pool_addr,
            dex_id=dex_id,
            token_program=token_program,
            issuer_freeze_authority_present=bool(freeze_auth),
            evidence_grade=(
                "TAPE_AND_COMPOSITION_PROXY"
                if composition_verified
                else "INSUFFICIENT_COMPOSITION_DATA"
            ),
            stress_mode=req.stress_mode,
            input_shock_basis="USER_SCENARIO_INPUT",
            total_pool_reserve_usd=round(total_res_usd, 2) if total_res_usd is not None else None,
            verified_payout_usdc_inventory_usd=round(payout_usdc_liq, 2) if payout_usdc_liq is not None else None,
            verified_base_inventory_usd=round(base_liq_usd, 2) if base_liq_usd is not None else None,
            effective_stressed_payout_depth_usd=round(eff_payout_depth_usd, 2) if eff_payout_depth_usd is not None else None,
            max_haircut_cap_bp=req.max_haircut_cap_bp,
            cash_buffer_bp=req.cash_buffer_bp,
            liquidation_bonus_bp=req.liquidation_bonus_bp,
            keeper_max_tolerable_shortfall_bp=max_keeper_tol_bp,
            statistical_recommended_ltv_bp=None,
            safe_grid_capacity_usd=cap_usd,
            capacity_classification=cap_label,
            raw_split_invariance_verified=split_verified,
            raw_split_verification_note=split_note,
            rfc6901_pointers=pointers,
            empirical_tail_audit=tail_audit,
            grid=grid_rows,
            cross_pool_comparison=comparisons,
            methodology_disclaimer=(
                "Calculated by ZeroIllusion using user-input scenario shocks (closed_gap_shock_bp, cash_buffer_bp) on verified CoinGecko payout-side composition; "
                "statistical_recommended_ltv_bp is withheld (null). Not CoinGecko fields and not Kamino, Drift, Marginfi, or regulatory margin parameters."
            ),
            provenance=provs,
        )
