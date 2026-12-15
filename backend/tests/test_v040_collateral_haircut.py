"""v0.4.1 Contract & API Integration Tests for Liquidation-Adjusted Collateral Haircut, Fail-Closed Composition & Shapley Orthogonality."""

from __future__ import annotations

import copy
from fractions import Fraction
from unittest.mock import patch
from fastapi.testclient import TestClient

from app.backtester.engine import ZeroIllusionBacktester
from app.coingecko.client import CoinGeckoOnchainClient
from app.collateral.engine import (
    CollateralHaircutEngine,
    STANDARD_GRID_USD,
    empirical_cvar_95_bp,
    prefix_grid_capacity_usd,
    stress_liquidation_bp,
    verify_raw_split_invariance,
)
from app.main import app, cg_client
from app.models import BacktestRequest, CollateralHaircutRequest


def test_v040_01_closed_grid_integer_rounding_and_multiplier() -> None:
    """Exact parity with test_v040_contract.py test_01."""
    assert verify_raw_split_invariance(10, Fraction(110, 1), 4)
    assert Fraction(10) * Fraction(11, 10) * 100 == Fraction(10) * Fraction(44, 10) * 25 == 1100
    assert empirical_cvar_95_bp([1200, 600] + [0] * 28) == 1000

    rows = [
        stress_liquidation_bp(q, 1000, e)
        for q, e in zip(STANDARD_GRID_USD, (50, 200, 400, 1200))
    ]
    assert rows == [
        (1472, 8528, True),
        (1600, 8400, True),
        (1772, 8228, True),
        (2458, 7542, False),
    ]
    assert stress_liquidation_bp(10_000, 0, 200) == (667, 9333, True)
    assert prefix_grid_capacity_usd(rows, 1700) == prefix_grid_capacity_usd(rows, 1600) == 10_000
    assert prefix_grid_capacity_usd(rows, 1599) == 1_000
    assert prefix_grid_capacity_usd(rows, 3000) == 50_000
    with_fee = stress_liquidation_bp(10_000, 1000, 200, fee_usd=1)
    assert with_fee is not None and with_fee[1] < 8400


def test_v040_02_depth_cliff_ineligible_and_unknown_are_distinct() -> None:
    """Exact parity with test_v040_contract.py test_02."""
    rows = [
        stress_liquidation_bp(q, 1000, e)
        for q, e in zip(STANDARD_GRID_USD, (50, 200, None, 250))
    ]
    assert rows[2] is None and rows[3] is not None and rows[3][2]
    assert prefix_grid_capacity_usd(rows, 3000) == 10_000
    assert empirical_cvar_95_bp([]) is None
    assert prefix_grid_capacity_usd([None] * 4, 3000) == 0

    row_1k = stress_liquidation_bp(1000, 1000, 1200)
    assert row_1k is not None
    h, raw_ceiling, keeper = row_1k
    policy_ltv = raw_ceiling if keeper else 0
    assert (h, raw_ceiling, keeper, policy_ltv) == (2458, 7542, False, 0)
    assert (
        prefix_grid_capacity_usd(
            [stress_liquidation_bp(q, 1000, 1200) for q in STANDARD_GRID_USD], 3000
        )
        == 0
    )


def test_v041_collateral_haircut_cap_boundaries_pointers_and_fail_closed_missing_inventory() -> None:
    client = TestClient(app)

    xr = client.get("/static/xray.json")
    assert xr.status_code == 200
    assert "collateral-haircut" in xr.json()

    # NVDAx default haircut at $1,000 is 1521 bp (cash ceiling 8479 bp)
    for cap_bp, exp_state, exp_pol_ltv, exp_cap in (
        (1520, "EXCEEDS_HAIRCUT_CAP", 0, 0),
        (1521, "ELIGIBLE_SCENARIO", 8479, 1000),
        (1522, "ELIGIBLE_SCENARIO", 8479, 1000),
    ):
        resp = client.post(
            "/api/v1/rwa/collateral-haircut",
            json={"symbol": "NVDAx", "max_haircut_cap_bp": cap_bp},
        )
        assert resp.status_code == 200
        b = resp.json()
        assert b["grid"][0]["implied_haircut_bp"] == 1521
        assert b["grid"][0]["cash_ceiling_ltv_bp"] == 8479
        assert b["grid"][0]["eligibility_state"] == exp_state
        assert b["grid"][0]["policy_ltv_bp"] == exp_pol_ltv
        assert b["cross_pool_comparison"][0]["policy_ltv_at_1k_bp"] == exp_pol_ltv
        assert b["safe_grid_capacity_usd"] == exp_cap
        # Single-series offline bundle withholds empirical split invariance (P1-03)
        assert b["raw_split_invariance_verified"] is None
        assert b["statistical_recommended_ltv_bp"] is None

    # Dynamic RFC-6901 pointers resolve to each selected asset's exact mint index (P2-10)
    snap = cg_client.load_verified_snapshot()
    v4 = snap["v040_rwa_collateral_bundle"]
    for sp in v4["rwa_specs"]:
        sym = sp["symbol"]
        res_sym = client.post("/api/v1/rwa/collateral-haircut", json={"symbol": sym}).json()
        ptrs = res_sym["rfc6901_pointers"]
        if sp["rwa_id"]:
            rwa_ptr = next(p for p in ptrs if p["source_id"].startswith("coingecko_rwa_"))
            idx = int(rwa_ptr["pointer"].split("/")[2])
            tok = v4["rwa_by_id"][sp["rwa_id"]]["payload"]["tokens"][idx]
            assert tok["platforms"]["solana"] == sp["mint"]

    # Missing quote_token_liquidity_usd fails closed (UNKNOWN, 0 capacity, INSUFFICIENT_COMPOSITION_DATA) (P1-04)
    snap_missing = copy.deepcopy(snap)
    block = snap_missing["v040_rwa_collateral_bundle"]
    nvda_row = next(
        x
        for x in block["primary7_multi_composition"]["payload"]["data"]
        if x["attributes"]["address"] == block["primary_pool_by_symbol"]["NVDAx"]
    )
    del nvda_row["attributes"]["quote_token_liquidity_usd"]
    eng = CollateralHaircutEngine(cg_client)
    with patch.object(cg_client, "load_verified_snapshot", return_value=snap_missing):
        out_missing = eng.evaluate(CollateralHaircutRequest(symbol="NVDAx"))
        assert out_missing.evidence_grade == "INSUFFICIENT_COMPOSITION_DATA"
        assert out_missing.verified_payout_usdc_inventory_usd is None
        assert out_missing.safe_grid_capacity_usd == 0
        assert all(g.eligibility_state == "UNKNOWN" and g.policy_ltv_bp == 0 for g in out_missing.grid)


def test_v041_orthogonal_dex_fee_switch_and_closed_bar_fetched_cutoff(tmp_path) -> None:
    cg = CoinGeckoOnchainClient(pro_api_key="", demo_api_key="", cache_db_path=tmp_path / "c.db")
    bt = ZeroIllusionBacktester(cg)

    # 1. All returned bars from get_pool_ohlcv are strictly closed by fetched_at_utc (P2-09)
    from datetime import datetime
    for p in cg.get_cohort_pools(prefer_live=False):
        bars, prov = cg.get_pool_ohlcv(p.pool_address, prefer_live=False)
        cutoff = int(datetime.fromisoformat(prov.fetched_at_utc.replace("Z", "+00:00")).timestamp())
        assert all(b[0] + prov.candle_resolution_sec <= cutoff for b in bars)

    # 2. Default baseline (-200.0) and full realism (-661.6447) remain exact while DEX fee switch works with depth OFF (P2-08)
    res_default = bt.run_comparison(BacktestRequest())
    sh_def = res_default.shapley_4factor
    assert sh_def is not None
    assert (sh_def.baseline_no_realism_pnl_usd, sh_def.full_realism_pnl_usd, sh_def.total_realism_gap_usd) == (
        -200.0,
        -661.6447,
        461.6447,
    )
    res_zero_fixed = bt.run_comparison(BacktestRequest(priority_fee_usd=0.0, failed_tx_rate_pct=0.0))
    c16 = res_zero_fixed.shapley_4factor.coalition_pnls_16
    # Audit P2-08 exact counterexample: 0001 (-450.0) vs 1001 (-459.5) now reflects bilateral DEX fees with depth OFF
    assert c16["0001"] == -450.0 and c16["1001"] < c16["0001"]
    assert c16["1011"] < c16["0011"]

    # Constant-price observed TimeStop check: depth OFF + DEX fee f=0.0025 ON costs exact size * (1 - (1 - f)^2)
    from types import SimpleNamespace
    from app.backtester.engine import _candidates_switches

    flat_pool = SimpleNamespace(
        pool_address="FlatPool11111111111111111111111111111111",
        survival_status="active",
        reserve_in_usd=100_000.0,
        dex_fee_bps=25.0,
    )
    flat_bars = [
        (1000, 1.0, 1.0, 1.0, 1.0, 500.0),
        (1060, 1.0, 1.02, 1.0, 1.02, 500.0),  # +2% trigger at bar 1
        (1120, 1.0, 1.0, 1.0, 1.0, 500.0),    # landed at 1.0
        (1180, 1.0, 1.0, 1.0, 1.0, 500.0),    # TimeStop at 1.0
    ]
    flat_req = BacktestRequest(
        trade_size_usd=100.0,
        lookback_bars=1,
        momentum_entry_pct=1.0,
        max_hold_bars=2,
        take_profit_pct=50.0,
        stop_loss_pct=50.0,
        landing_latency_slots=0,
        priority_fee_usd=0.0,
        failed_tx_rate_pct=0.0,
    )
    rows_fee_only = list(
        _candidates_switches(
            flat_pool,
            flat_bars,
            60,
            flat_req,
            sw_dead=False,
            sw_delay=False,
            sw_guard=False,
            sw_depth=False,
            sw_fees=True,
            counts=dict(lookback_gaps=0, landing_gaps=0, missing_depth=0, guard_skips=0),
        )
    )
    assert len(rows_fee_only) == 1
    expected_roundtrip_fee = 100.0 * (1.0 - (1.0 - 0.0025) ** 2)
    assert abs(-rows_fee_only[0]["pnl_usd"] - expected_roundtrip_fee) < 1e-9

