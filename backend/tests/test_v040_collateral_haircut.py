"""v0.4.0 Contract & API Integration Tests for Liquidation-Adjusted Collateral Haircut & Keeper Feasibility."""

from __future__ import annotations

from fractions import Fraction
from fastapi.testclient import TestClient

from app.collateral.engine import (
    STANDARD_GRID_USD,
    empirical_cvar_95_bp,
    prefix_grid_capacity_usd,
    stress_liquidation_bp,
    verify_raw_split_invariance,
)
from app.main import app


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


def test_v040_collateral_haircut_endpoint_and_xray_manifest() -> None:
    client = TestClient(app)

    xr = client.get("/static/xray.json")
    assert xr.status_code == 200
    assert "collateral-haircut" in xr.json()

    r_nvda = client.post(
        "/api/v1/rwa/collateral-haircut",
        json={
            "symbol": "NVDAx",
            "stress_mode": "CLOSED_STRESS",
            "closed_gap_shock_bp": 1000,
            "max_haircut_cap_bp": 1700,
        },
    )
    assert r_nvda.status_code == 200
    body = r_nvda.json()
    assert body["mint"] == "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh"
    assert body["verified_payout_usdc_inventory_usd"] < body["total_pool_reserve_usd"]
    assert body["statistical_recommended_ltv_bp"] is None
    assert body["raw_split_invariance_verified"] is True
    assert len(body["grid"]) == 4

    # Distressed long-tail meme benchmark in cross_pool_comparison fails keeper gate at $1,000 -> policy_ltv = 0
    meme_cmp = [c for c in body["cross_pool_comparison"] if c["asset_class"] == "long_tail_meme"]
    assert meme_cmp
    assert meme_cmp[0]["keeper_at_1k"] is False
    assert meme_cmp[0]["policy_ltv_at_1k_bp"] == 0

    # Unsynced corporate action yields UNKNOWN (null shortfall/haircut, 0 approved capacity) rather than 100% loss
    r_unsync = client.post(
        "/api/v1/rwa/collateral-haircut",
        json={"symbol": "NVDAx", "corporate_action_synced": False},
    )
    assert r_unsync.status_code == 200
    u_body = r_unsync.json()
    assert u_body["safe_grid_capacity_usd"] == 0
    assert all(g["eligibility_state"] == "UNKNOWN" and g["execution_shortfall_bp"] is None for g in u_body["grid"])
