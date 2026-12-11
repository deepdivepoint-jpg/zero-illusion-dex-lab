"""Unit & integration test suite for ZeroIllusion DEX Lab v0.3.1 backend & reference kernel."""

from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
from types import SimpleNamespace
from fastapi.testclient import TestClient
import pytest

from app.autopsy.engine import CrossAssetCapacitySizer, WalletExecutionAutopsy
from app.backtester.engine import (
    ZeroIllusionBacktester,
    buy_tokens,
    candidates,
    depth_lookup,
    fund,
    sell_usd,
)
from app.coingecko.client import CoinGeckoOnchainClient
from app.kernel import (
    PreSignReceipt,
    U64_MAX,
    cash_residual,
    closed_bar_visible,
    cp_out,
    cpmm_equivalent_depth_usd,
    hard_min,
    local_slope,
    max_dd,
    monte_carlo_ruin_upper_bound_pct,
    pass_receipt,
    shapley4_exact_num,
    signed_log_fill_cost,
    slope_depth,
    stationary_indices,
    waterfall,
)
from app.main import app, cg_client
from app.models import AutopsyRequest, BacktestRequest, CapacityRequest, DataProvenance
from app.solana_rpc.parser import SolanaRpcInspector

SIG_SUCCESS_V1 = "63BJMpiyLrNKF6jFjtGb6XtrhfDGrUPPVmQv8T4J4ALMpwpvQtPzKAWzuZs2hiXWn6ZdXFBJ2N4GLHtWvee4peVJ"
SIG_FAIL_V1 = "2BSy3mGDaNaAdCvrpid2jrm8NduxvWTxbjd3DTTJg45J7PboXqZ1Hv1B7PsConGCt54TV65HWKttpLBZhY72oJuT"


@pytest.fixture(autouse=True)
def isolated_test_data(monkeypatch, tmp_path):
    # Synthetic unit data never enters the verified loader or any release capture.
    from app.coingecko import client

    original = client.load_verified

    def load(path):
        if path == tmp_path / "cohort.json":
            return json.loads(path.read_text())
        return original(path)

    monkeypatch.setattr(client, "load_verified", load)
    monkeypatch.setattr("app.solana_rpc.parser.load_verified", load)


def _build_fixture_snapshot(tmp_path: Path) -> Path:
    """Create a schema-accurate CoinGecko Onchain JSON:API test fixture for deterministic assertions."""
    prov = {
        "source_tier": "coingecko_analyst_pro",
        "endpoint_path": "/networks/solana/pools/test",
        "fetched_at_utc": "2026-12-10T10:00:00+00:00",
        "payload_sha256_16": "abcdef0123456789",
        "synthetic": True,
    }

    def make_pool(
        addr: str,
        name: str,
        dex: str,
        reserve_usd: float,
        chg24: float,
        candles: list,
        trades: list,
    ) -> dict:
        item = {
            "id": f"solana_{addr}",
            "type": "pool",
            "attributes": {
                "address": addr,
                "name": name,
                "base_token_price_usd": str(candles[-1][4]),
                "reserve_in_usd": str(reserve_usd),
                "price_change_percentage": {"h1": str(chg24 * 0.2), "h24": str(chg24)},
                "transactions": {"h24": {"buys": 420, "sells": 380}},
                "volume_usd": {"h24": str(reserve_usd * 2.5)},
                "pool_created_at": "2026-12-09T00:00:00Z",
            },
            "relationships": {
                "base_token": {"data": {"id": f"solana_BASE_{addr}"}},
                "quote_token": {
                    "data": {"id": "solana_So11111111111111111111111111111111111111112"}
                },
                "dex": {"data": {"id": dex}},
            },
        }
        return {
            "summary": item,
            "pool_detail": {"provenance": prov, "payload": {"data": item}},
            "ohlcv_minute": {
                "provenance": prov,
                "payload": {"data": {"attributes": {"ohlcv_list": candles}}},
            },
            "trades": {
                "provenance": prov,
                "payload": {"data": [{"attributes": t} for t in trades]},
            },
        }

    c_alive = []
    px = 1.00
    for k in range(30):
        mult = 1.03 if k in (4, 5, 14, 15) else 1.005
        nxt = round(px * mult, 6)
        c_alive.append(
            [
                1796800000 + k * 60,
                px,
                round(nxt * 1.02, 6),
                round(px * 0.995, 6),
                nxt,
                12000.0,
            ]
        )
        px = nxt

    c_dead = []
    px_d = 1.00
    for k in range(30):
        if k in (4, 5):
            nxt = round(px_d * 1.04, 6)
        elif k >= 6:
            nxt = round(px_d * 0.72, 6)
        else:
            nxt = px_d
        hi = round(max(px_d, nxt) * 1.03, 6)
        lo = round(min(px_d, nxt) * 0.96, 6)
        c_dead.append([1796800000 + k * 60, px_d, hi, lo, nxt, 3500.0])
        px_d = nxt

    c_rwa = [
        [1796800000 + k * 60, 1.08, 1.081, 1.079, 1.0805, 85000.0] for k in range(30)
    ]

    trades_newest_first = [
        {
            "block_number": 479500100,
            "block_timestamp": "2026-12-10T09:50:02Z",
            "tx_hash": "sig_attacker_backrun",
            "tx_from_address": "MEV_ATTACKER_WALLET",
            "kind": "sell",
            "volume_in_usd": "1450.0",
            "price_from_in_usd": "1.062",
            "price_to_in_usd": "150.0",
        },
        {
            "block_number": 479500100,
            "block_timestamp": "2026-12-10T09:50:02Z",
            "tx_hash": "sig_victim_swap",
            "tx_from_address": "VICTIM_TRADER_WALLET",
            "kind": "buy",
            "volume_in_usd": "400.0",
            "price_from_in_usd": "150.0",
            "price_to_in_usd": "1.065",
        },
        {
            "block_number": 479500100,
            "block_timestamp": "2026-12-10T09:50:02Z",
            "tx_hash": "sig_attacker_frontrun",
            "tx_from_address": "MEV_ATTACKER_WALLET",
            "kind": "buy",
            "volume_in_usd": "1400.0",
            "price_from_in_usd": "150.0",
            "price_to_in_usd": "1.038",
        },
        {
            "block_number": 479500098,
            "block_timestamp": "2026-12-10T09:50:00Z",
            "tx_hash": "sig_prior_clean",
            "tx_from_address": "ORGANIC_WALLET",
            "kind": "buy",
            "volume_in_usd": "120.0",
            "price_from_in_usd": "150.0",
            "price_to_in_usd": "1.000",
        },
    ]

    snap = {
        "schema_version": 1,
        "captured_at_utc": "2026-12-10T10:00:00+00:00",
        "source_tier": "coingecko_analyst_pro",
        "bundle_sha256_16": "feedfacecafebeef",
        "pools": {
            "POOL_ALIVE": make_pool(
                "POOL_ALIVE",
                "MEME_ALIVE / SOL",
                "raydium",
                140000.0,
                42.0,
                c_alive,
                trades_newest_first,
            ),
            "POOL_DEAD": make_pool(
                "POOL_DEAD",
                "MEME_RUGGED / SOL",
                "pumpswap",
                3200.0,
                -84.0,
                c_dead,
                trades_newest_first,
            ),
            "POOL_USDY": make_pool(
                "POOL_USDY",
                "USDY / USDC",
                "orca",
                2900000.0,
                0.2,
                c_rwa,
                trades_newest_first,
            ),
        },
        "sample_solana_rpc_tx": {
            "provenance": {
                **prov,
                "source_tier": "solana_mainnet_rpc",
                "tx_signature": "sig_victim_swap",
            },
            "result": {
                "slot": 479500100,
                "blockTime": 1796800202,
                "meta": {
                    "fee": 15750,
                    "computeUnitsConsumed": 84210,
                    "err": None,
                    "preBalances": [2_000_000_000],
                    "postBalances": [1_999_984_250],
                    "preTokenBalances": [
                        {
                            "owner": "VICTIM_TRADER_WALLET",
                            "mint": "BASE_MINT",
                            "uiTokenAmount": {"amount": "0", "decimals": 6},
                        }
                    ],
                    "postTokenBalances": [
                        {
                            "owner": "VICTIM_TRADER_WALLET",
                            "mint": "BASE_MINT",
                            "uiTokenAmount": {"amount": "375586854", "decimals": 6},
                        }
                    ],
                },
                "transaction": {
                    "message": {
                        "accountKeys": [
                            {"pubkey": "VICTIM_TRADER_WALLET", "signer": True}
                        ]
                    }
                },
            },
        },
    }
    out = tmp_path / "cohort.json"
    out.write_text(json.dumps(snap), encoding="utf-8")
    return out


# ==============================================================================
# 1. Port of All 13 Standalone Rust Reference Kernel Invariant Tests
# ==============================================================================


def test_kernel_01_fixed_state_properties() -> None:
    for x in (9, 1000, 1_000_000):
        for y in (13, 10_000):
            last = 0
            for a in range(150):
                out = cp_out(x, y, a, 30)
                assert out is not None
                assert out >= last and out < y
                assert out <= (cp_out(x, y, a, 0) or 0)
                assert (x + a) * (y - out) >= x * y
                last = out
    assert cp_out(0, 5, 10, 0) is None
    assert cp_out(U64_MAX, U64_MAX, U64_MAX, 0) == U64_MAX // 2


def test_kernel_02_fill_is_not_terminal_mid() -> None:
    r = 100.0
    q = 1.0
    avg = 1.0 + q / r
    end = avg * avg
    assert abs((avg - 1.0) * 10000.0 - 100.0) < 1e-8
    assert abs((end - 1.0) * 10000.0 - 201.0) < 1e-8
    g = signed_log_fill_cost(avg, 1.0, "buy")
    assert g is not None
    req = cpmm_equivalent_depth_usd(q, g)
    assert req is not None and abs(req - r) < 1e-10


def test_kernel_03_splitting_without_refill_is_not_a_free_improvement() -> None:
    x, y = 10_000, 20_000
    a = cp_out(x, y, 500, 0)
    assert a is not None
    b = cp_out(x + 500, y - a, 500, 0)
    one = cp_out(x, y, 1000, 0)
    assert b is not None and one is not None
    assert a + b <= one and (one - a - b) <= 1


def test_kernel_04_robust_side_slope_and_flat_bin() -> None:
    xs = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]
    rows = [(q, 0.01 + q / 1000.0) for q in xs]
    rows[3] = (4.0, 10.0)  # Outlier corruption
    est = local_slope(rows, 6)
    assert est is not None
    a, b = est
    assert abs(b - 0.001) < 1e-12 and abs(a - 0.01) < 1e-12
    assert slope_depth(0.0, 0.0, 0.0) is None
    assert slope_depth(0.001, -0.001, 0.002) is None
    assert local_slope([(1.0, 0.0)] * 5, 3) is None


def test_kernel_05_signed_waterfall_and_missing_propagation() -> None:
    a = waterfall([100, 103, 103, 100, 98, 97, 96])
    assert a == [-3, 0, 3, 2, 1, 1]
    assert sum(x for x in a if x is not None) == 4
    b = waterfall([None, 103, None, None, None, None, 96])
    assert b == [None] * 6


def test_kernel_06_real_mainnet_success_and_failure_residuals() -> None:
    pre = [0, 0, 399494558, 0]
    post = [395294613, 3994945, 0, 100000]
    assert cash_residual(pre, post, 105000, 0) == 0
    assert cash_residual([6615], [0], 6615, 0) == 0
    assert 4_724 + 4_725 + 188_977 + 18_661_387 == 18_859_813
    assert cash_residual(pre, post, 210000, 0) == 105000


def test_kernel_07_negative_control_survivorship() -> None:
    # Adding a dead pool is NOT guaranteed to worsen mean return when survivor lost more!
    survivor = -0.75
    marginal_dead = -0.50
    assert (survivor + marginal_dead) / 2.0 > survivor
    assert (0.2 - 1.0) / 2.0 < 0.2


def test_kernel_08_dd_never_resets() -> None:
    assert max_dd([100.0, 120.0, 108.0, 72.0, 130.0]) == pytest.approx(0.4)
    assert max_dd([100.0, 0.0]) == pytest.approx(1.0)


def test_kernel_09_no_same_bar_lookahead() -> None:
    assert not closed_bar_visible(120, 60, 180, 121)
    assert closed_bar_visible(120, 60, 181, 181)
    assert not closed_bar_visible(120, 1, 125, 124)
    assert not closed_bar_visible(U64_MAX, 1, 0, 1)


def test_kernel_10_switch_interactions_are_split_not_counted_twice() -> None:
    pnl = [100 - 5 * (m & 1) - 8 * int((m & 3) == 3) for m in range(16)]
    sh = shapley4_exact_num(pnl)
    assert sh == [24 * 9, 24 * 4, 0, 0]
    assert sum(sh) == 24 * (pnl[0] - pnl[15])


def _ok_receipt(**overrides) -> PreSignReceipt:
    base = dict(
        built_min=990,
        hard_min=990,
        simulated_user_out=992,
        quote_slot=50,
        sim_slot=52,
        now_slot=52,
        ttl_slots=2,
        now_height=40,
        last_valid_height=45,
        margin_blocks=1,
        sim_ok=True,
        instruction_policy_ok=True,
        same_message=True,
        quote_state_slot_verified=True,
    )
    base.update(overrides)
    return PreSignReceipt(**base)


def test_kernel_11_gate_fails_closed() -> None:
    assert pass_receipt(_ok_receipt())
    assert not pass_receipt(_ok_receipt(quote_state_slot_verified=False))
    for bad in (
        _ok_receipt(built_min=989),
        _ok_receipt(simulated_user_out=None),
        _ok_receipt(simulated_user_out=989),
        _ok_receipt(now_slot=53),
        _ok_receipt(sim_slot=49),
        _ok_receipt(now_height=44),
        _ok_receipt(same_message=False),
        _ok_receipt(sim_ok=False),
        _ok_receipt(instruction_policy_ok=False),
    ):
        assert not pass_receipt(bad)


def test_kernel_12_policy_rounds_up_and_worked_example() -> None:
    assert hard_min(101, 100, 2) == 102
    assert hard_min(U64_MAX, 0, 1) is None
    # Prompt worked example: B=1,000,000, H=100 bps, F=1,000 => T=991,000
    assert hard_min(1_000_000, 100, 1_000) == 991_000


def test_kernel_13_bootstrap_seed_index_bounds_and_mc_upper_bound() -> None:
    a = stationary_indices(11, 1000, 5.0, 19)
    assert a is not None
    assert a == stationary_indices(11, 1000, 5.0, 19)
    assert all(0 <= x < 11 for x in a)
    cont_count = sum(1 for u, v in zip(a, a[1:]) if v == (u + 1) % 11)
    assert cont_count > 650
    assert stationary_indices(0, 1, 1.0, 1) is None
    # 0 breaches in 100 paths => one-sided 95% Monte Carlo upper bound = 2.95%
    assert monte_carlo_ruin_upper_bound_pct(0, 100, 0.05) == 2.95


# ==============================================================================
# 2. Backend & FastAPI E2E Integration Tests (v0.2.0 + v0.3.0 Upgrades)
# ==============================================================================


def test_illusion_decomposition_and_exact_16way_shapley_identity(
    tmp_path: Path,
) -> None:
    snap_file = _build_fixture_snapshot(tmp_path)
    cg = CoinGeckoOnchainClient(
        pro_api_key="",
        demo_api_key="",
        snapshot_path=snap_file,
        cache_db_path=tmp_path / "cache.db",
    )
    bt = ZeroIllusionBacktester(cg)

    res = bt.run_comparison(
        BacktestRequest(
            include_dead_pools=True,
            initial_capital_usd=1000.0,
            trade_size_usd=250.0,
            momentum_entry_pct=2.0,
            lookback_bars=2,
            take_profit_pct=12.0,
            stop_loss_pct=10.0,
            max_hold_bars=8,
            landing_latency_slots=2,
            prefer_live_api=False,
        )
    )
    assert res.cohort_size == 3
    assert res.dead_or_distressed_pools_count == 1
    assert res.naive_metrics.dead_pool_entries == 0
    assert res.reality_metrics.dead_pool_entries >= 1

    # Sequential decomposition adds up
    d = res.illusion_decomposition
    sum_parts = (
        d.survivorship_bias_gap_usd
        + d.reserve_guard_gap_usd
        + d.landing_latency_gap_usd
        + d.cpmm_depth_slippage_gap_usd
        + d.fee_and_failed_tx_gap_usd
    )
    assert abs(d.total_illusion_gap_usd - sum_parts) <= 0.02

    # Exact 16-coalition Shapley identity check
    sh = res.shapley_4factor
    assert sh is not None
    assert len(sh.coalition_pnls_16) == 16
    assert sh.identity_residual_usd < 1e-6
    assert abs(sh.shapley_sum_check_usd - sh.total_realism_gap_usd) <= 1e-3


def test_wallet_autopsy_detects_same_slot_sandwich_and_direct_wallet_join(
    tmp_path: Path,
) -> None:
    snap_file = _build_fixture_snapshot(tmp_path)
    cg = CoinGeckoOnchainClient(
        pro_api_key="",
        demo_api_key="",
        snapshot_path=snap_file,
        cache_db_path=tmp_path / "cache.db",
    )
    rpc = SolanaRpcInspector(snapshot_path=snap_file)
    autopsy = WalletExecutionAutopsy(cg, rpc)

    # Direct wallet -> signature -> pool discovery WITHOUT passing pool_address
    res = autopsy.analyze(
        AutopsyRequest(
            pool_address=None,
            wallet_address="VICTIM_TRADER_WALLET",
            tx_signature="sig_victim_swap",
            prefer_live_api=False,
        )
    )
    assert res.join_mode == "wallet_direct_join"
    assert res.analyzed_swaps_count == 1
    sw = res.swaps[0]
    assert sw.same_slot_pattern == "possible_sandwich"
    assert sw.rpc_verified_fee_lamports == 15750
    assert res.ledger_receipt is not None
    assert res.ledger_receipt.native_residual_lamports == 0
    parts_bps = (
        sw.pure_cpmm_depth_impact_bps
        + sw.landing_latency_drift_bps
        + sw.unexplained_bps
    )
    assert abs(sw.total_execution_cost_bps - parts_bps) <= 0.05
    assert res.verdict == "REVIEW_SLOT_PATTERN"


def test_mainnet_v1_rpc_envelopes_zero_residual_and_failed_tx_preservation() -> None:
    client = TestClient(app)

    # 1. Succeeded v1 multi-hop swap referencing NVDAx/USDC (slot 480036557)
    r_ok = client.post(
        "/api/v1/autopsy/ledger-receipt",
        json={"tx_signature": SIG_SUCCESS_V1, "prefer_live_api": False},
    )
    assert r_ok.status_code == 200
    b_ok = r_ok.json()
    assert b_ok["slot"] == 480036557
    assert b_ok["tx_version"] == "1"
    assert b_ok["status"] == "Succeeded"
    assert b_ok["fee_lamports"] == 105000
    assert b_ok["changed_lamport_accounts_count"] == 4
    assert b_ok["sum_account_lamport_deltas"] == -105000
    assert b_ok["native_residual_lamports"] == 0
    assert b_ok["fill_recognized"] is True
    # Intermediate 23,185,805 raw USDC moved twice through transit ATA, net owner delta = 0
    usdc_rehops = [
        x
        for x in b_ok["intermediate_rehops"]
        if x["mint"] == "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    ]
    assert len(usdc_rehops) == 1
    assert usdc_rehops[0]["single_hop_raw_amount"] == 23_185_805
    assert usdc_rehops[0]["hop_transfer_count"] == 2
    assert usdc_rehops[0]["owner_net_raw_delta"] == 0
    # Unlogged decision quote & MEV replay stages stay strictly null
    assert b_ok["tca_waterfall"]["decision_quote_available"] is False
    assert b_ok["tca_waterfall"]["market_drift_raw"] is None
    assert b_ok["tca_waterfall"]["suspect_flow_increment_raw"] is None

    # 2. Failed v1 transaction referencing NVDAx/USDC (slot 480036565)
    r_fail = client.post(
        "/api/v1/autopsy/ledger-receipt",
        json={"tx_signature": SIG_FAIL_V1, "prefer_live_api": False},
    )
    assert r_fail.status_code == 200
    b_fail = r_fail.json()
    assert b_fail["slot"] == 480036565
    assert b_fail["tx_version"] == "1"
    assert b_fail["status"] == "FailedOnChain"
    assert b_fail["fill_recognized"] is False
    assert b_fail["owner_net_token_deltas"] == []
    assert b_fail["fee_lamports"] == 6615
    assert b_fail["native_residual_lamports"] == 0

    # Also verify autopsy endpoint returns FAILED_ON_CHAIN_FEE_ONLY for failed v1 tx
    au_fail = client.post(
        "/api/v1/autopsy/analyze",
        json={"tx_signature": SIG_FAIL_V1, "prefer_live_api": False},
    ).json()
    assert au_fail["verdict"] == "FAILED_ON_CHAIN_FEE_ONLY"
    assert au_fail["ledger_receipt"]["fee_lamports"] == 6615


def test_presign_execution_guard_vetoes_and_passes_deterministically() -> None:
    client = TestClient(app)

    # Worked example: B=1,000,000, H=100 bps, F=1,000 => T=991,000; J=995,000 => 40 bps < 55 bps => VETO
    veto_buf = client.post(
        "/api/v1/guard/evaluate",
        json={"preset_scenario": "nvdax_1000_veto_insufficient_buffer"},
    ).json()
    assert veto_buf["hard_min_out_raw"] == 991_000
    assert veto_buf["remaining_slippage_budget_bps"] == 40
    assert veto_buf["verdict"] == "VETO_INSUFFICIENT_SLIPPAGE_BUFFER"
    assert veto_buf["pass_all_checks"] is False
    assert veto_buf["signature_requested"] is False
    assert veto_buf["broadcast_performed"] is False

    # Unverified quote state slot fails closed even when numbers look healthy
    veto_slot = client.post(
        "/api/v1/guard/evaluate",
        json={"preset_scenario": "nvdax_unverified_quote_slot_veto"},
    ).json()
    assert veto_slot["pass_all_checks"] is False
    assert veto_slot["verdict"] == "VETO_UNVERIFIED_OR_STALE_SLOT"
    assert "UNVERIFIED_QUOTE_STATE_SLOT" in veto_slot["failed_reasons"]

    # Regular 250 USDC order within budget passes read-only pre-sign check
    ok_res = client.post(
        "/api/v1/guard/evaluate",
        json={"preset_scenario": "nvdax_250_pass_regular"},
    ).json()
    assert ok_res["pass_all_checks"] is True
    assert ok_res["verdict"] == "PASS_PRE_SIGN"
    assert ok_res["built_min_out_raw"] >= ok_res["hard_min_out_raw"]
    assert ok_res["signature_requested"] is False


def test_rwa_session_size_clocks_nav_hiding_and_multiplier_guard() -> None:
    client = TestClient(app)
    assets = client.get("/api/v1/rwa/assets").json()
    assert len(assets) == 7
    syms = {a["symbol"] for a in assets}
    assert syms == {"AAPLx", "NVDAx", "TSLAx", "SPYx", "GLDx", "USDY", "PAXG"}

    # NVDAx regular vs weekend closed: weekend MUST hide live_nav_premium_bps
    reg = client.post(
        "/api/v1/rwa/session-size",
        json={"symbol": "NVDAx", "session": "regular_open", "highlight_order_usd": 1000.0},
    ).json()
    wknd = client.post(
        "/api/v1/rwa/session-size",
        json={"symbol": "NVDAx", "session": "weekend_closed", "highlight_order_usd": 1000.0},
    ).json()
    assert reg["live_nav_premium_bps"] is None
    assert reg["execution_classification"] == "Modeled session scenario"
    assert reg["basis_label"] == "share_price_basis"
    assert wknd["live_nav_premium_bps"] is None
    assert wknd["basis_label"] == "last_close_divergence"
    assert wknd["weekend_liquidity_warning"] is True

    # USDY uses continuous accrual oracle clock, never equity weekend close
    usdy = client.post(
        "/api/v1/rwa/session-size",
        json={"symbol": "USDY", "session": "weekend_closed"},
    ).json()
    assert usdy["clocks"]["underlying_market_session"] == "issuer_accrual_continuous"
    assert usdy["basis_label"] == "issuer_accrual_basis"

    # Unsynced corporate action blocks all size points
    unsynced = client.post(
        "/api/v1/rwa/session-size",
        json={"symbol": "NVDAx", "corporate_action_synced": False},
    ).json()
    assert unsynced["corporate_action_status"] == "CorporateActionPending"
    assert all(not pt["within_loss_budget"] for pt in unsynced["size_curve"])


def test_cross_asset_capacity_rwa_vs_thin_meme(tmp_path: Path) -> None:
    snap_file = _build_fixture_snapshot(tmp_path)
    cg = CoinGeckoOnchainClient(
        pro_api_key="",
        demo_api_key="",
        snapshot_path=snap_file,
        cache_db_path=tmp_path / "cache.db",
    )
    rpc = SolanaRpcInspector(snapshot_path=snap_file)
    sizer = CrossAssetCapacitySizer(cg, rpc)

    res = sizer.compare_capacity(
        CapacityRequest(expected_gross_edge_bps=220.0, prefer_live_api=False)
    )
    by_addr = {p.pool_address: p for p in res.pools}
    assert by_addr["POOL_USDY"].asset_class == "tokenized_rwa_or_reference"
    assert (
        by_addr["POOL_USDY"].breakeven_capacity_ceiling_usd
        > by_addr["POOL_ALIVE"].breakeven_capacity_ceiling_usd
    )
    assert (
        by_addr["POOL_ALIVE"].breakeven_capacity_ceiling_usd
        > by_addr["POOL_DEAD"].breakeven_capacity_ceiling_usd
    )


def test_solana_rpc_1lamport_integer_parser() -> None:
    raw_tx = {
        "slot": 479412549,
        "blockTime": 1796821500,
        "version": 1,
        "meta": {
            "fee": 5750,
            "computeUnitsConsumed": 41200,
            "err": None,
            "preBalances": [928_740_729, 0],
            "postBalances": [928_729_979, 5000],
            "preTokenBalances": [],
            "postTokenBalances": [],
        },
        "transaction": {
            "message": {"accountKeys": [{"pubkey": "WALLET_A", "signer": True}, "DEST_B"]}
        },
    }
    prov = DataProvenance(
        source_tier="solana_mainnet_rpc",
        endpoint_path="getTransaction",
        fetched_at_utc="2026-12-10T10:00:00Z",
        payload_sha256_16="0123456789abcdef",
    )
    parsed = SolanaRpcInspector.parse_raw_transaction("sig_test", raw_tx, prov)
    assert parsed.signer_sol_delta_lamports == -10750
    assert parsed.fee_lamports == 5750
    assert parsed.tx_version == "1"
    assert parsed.native_residual_lamports == 0


def test_fastapi_health_and_real_analyst_snapshot_e2e() -> None:
    client = TestClient(app)
    ui = client.get("/")
    assert ui.status_code == 200
    assert "ZeroIllusion DEX Lab" in ui.text

    js = client.get("/static/app.js")
    assert js.status_code == 200

    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["verified_snapshot_pool_count"] >= 6
    assert body["verified_v1_rpc_envelopes_count"] == 2
    assert body["verified_rwa_mints_count"] == 7

    bt_unguarded = client.post(
        "/api/v1/backtest/compare",
        json={"momentum_entry_pct": 1.2, "min_reserve_guard_usd": 0.0},
    ).json()
    bt_guarded = client.post(
        "/api/v1/backtest/compare",
        json={"momentum_entry_pct": 1.2, "min_reserve_guard_usd": 15000.0},
    ).json()
    assert bt_unguarded["candle_resolution_sec"] == 1
    assert bt_guarded["reality_metrics"]["dead_pool_entries"] == 0
    assert (
        bt_guarded["reality_metrics"]["session_reset_net_pnl_usd"]
        > bt_unguarded["reality_metrics"]["session_reset_net_pnl_usd"]
    )
    assert bt_guarded["shapley_4factor"]["identity_residual_usd"] < 1e-6

    cap = client.post(
        "/api/v1/capacity/compare", json={"expected_gross_edge_bps": 300.0}
    ).json()
    names = [p["pool_name"] for p in cap["pools"]]
    assert any("USDY" in n for n in names)


def test_filters_never_broaden_to_unrelated_swaps():
    client = TestClient(app)
    url = "/api/v1/autopsy/analyze"
    sample = client.post(url, json={}).json()["swaps"][0]
    for query in (
        {"wallet_address": "missing"},
        {"tx_signature": "missing"},
        {"wallet_address": "wrong", "tx_signature": sample["tx_signature"]},
    ):
        result = client.post(url, json=query).json()
        assert result["verdict"] == "NO_MATCH"
        assert result["matched_count"] == 0 and not result["swaps"]
        assert result["pool_address"] and result["tape_start"] and result["tape_end"]


def test_reference_never_uses_a_later_trade():
    assert (
        WalletExecutionAutopsy._lookup_reference_price(
            [{"ts_unix": 11, "fill_px": 10}], [], 1, 10, 0
        )
        == 0
    )


def test_constant_product_and_locked_capital():
    assert buy_tokens(250, 1, 500, 0) == 125
    assert sell_usd(125, 2, 500, 0) == 125

    def trade(addr, start, end):
        return dict(
            pool=SimpleNamespace(pool_address=addr),
            signal_ts=start,
            exit_ts=end,
            stake=100,
            proceeds=100,
        )

    settled, skipped = fund([trade("a", 1, 5), trade("b", 2, 3), trade("c", 5, 6)], 100)
    assert skipped == 1 and [r["pool"].pool_address for r in settled] == ["a", "c"]


def test_depth_is_as_of_availability_and_expires():
    q = BacktestRequest(
        mode="as_of_depth",
        depth_history={
            "p": [
                dict(available_ts=t, reserve_usd=v, fee_bps=30)
                for t, v in [(10, 100), (100, 500)]
            ]
        },
    )
    at = depth_lookup(SimpleNamespace(pool_address="p"), q)
    assert at(9) is None and at(10)[0] == 100 and at(71) is None and at(100)[0] == 500


def test_replay_cash_time_coverage_and_guard_attribution():
    c = TestClient(app)
    r = c.post(
        "/api/v1/backtest/compare",
        json=dict(momentum_entry_pct=1.2, min_reserve_guard_usd=15000),
    ).json()
    assert len(r["coverage"]) == 7 and any("excluded" in x for x in r["coverage"])
    assert r["reality_metrics"]["unreset_continuous_max_dd_pct"] <= 100
    assert r["reality_metrics"]["ruin_mc_upper_95_pct"] >= 2.95
    assert all(t["entry_ts"] >= t["signal_ts"] + 0.8 for t in r["sample_trades"])
    d = r["illusion_decomposition"]
    assert (
        abs(
            sum(
                v
                for k, v in d.items()
                if k.endswith("_usd") and not k.startswith("total")
            )
            - d["total_illusion_gap_usd"]
        )
        < 0.001
    )
    assert d["reserve_guard_gap_usd"] != 0


def test_asof_replay_ignores_snapshot_and_future_depth(tmp_path):
    pool = cg_client.get_cohort_pools()[0]
    bars = [(100 + i, 1.0, 1.25, 0.9, 1.0 if i == 0 else 1.1, 10.0) for i in range(7)]
    q = BacktestRequest(
        mode="as_of_depth",
        lookback_bars=1,
        pool_addresses=[pool.pool_address],
        depth_history={
            pool.pool_address: [
                dict(available_ts=100, reserve_usd=20000, fee_bps=30),
                dict(available_ts=999, reserve_usd=1, fee_bps=30),
            ]
        },
    )
    before = list(candidates(pool, bars, 1, q, 5, Counter()))
    q.depth_history[pool.pool_address][-1].reserve_usd = 1e7
    changed = pool.model_copy(
        update=dict(reserve_in_usd=10, survival_status="dead_or_collapsed")
    )
    after = list(candidates(changed, bars, 1, q, 5, Counter()))
    assert before and [(r["entry_ts"], r["pnl_usd"]) for r in before] == [
        (r["entry_ts"], r["pnl_usd"]) for r in after
    ]
    assert before[0]["entry_ts"] == 103


def test_custom_guard_requires_evidence_and_enforces_decoded_cap():
    from app.execution_guard.presets import PRESET_OVERRIDES

    client = TestClient(app)
    custom = dict(PRESET_OVERRIDES["nvdax_250_pass_regular"], built_min_out_raw=995000)
    for field in ("quote_slot", "now_block_height", "simulated_user_out_raw", "same_message", "sim_ok",
                  "instruction_policy_ok", "quote_state_slot_verified", "built_min_out_raw"):
        partial = custom.copy()
        del partial[field]
        assert client.post("/api/v1/guard/evaluate", json=partial).status_code == 422
    custom.update(user_slippage_cap_bps=25, built_min_out_raw=994009)
    ok = client.post("/api/v1/guard/evaluate", json=custom).json()
    assert ok["pass_all_checks"] and ok["allocated_slippage_bps"] == 25
    custom["built_min_out_raw"] -= 1
    denied = client.post("/api/v1/guard/evaluate", json=custom).json()
    assert not denied["pass_all_checks"] and denied["allocated_slippage_bps"] == 26
    assert "BUILT_MIN_EXCEEDS_USER_SLIPPAGE_CAP" in denied["failed_reasons"]


def test_incomplete_balance_arrays_cannot_reconcile():
    from app.main import rpc_inspector

    raw, prov = rpc_inspector._lookup_snapshot_tx(SIG_SUCCESS_V1)
    for missing in ([], raw["meta"]["postBalances"][:-1]):
        partial = {**raw, "meta": {**raw["meta"], "postBalances": missing}}
        with pytest.raises(ValueError, match="balance evidence"):
            SolanaRpcInspector.parse_raw_transaction(SIG_SUCCESS_V1, partial, prov)


def test_simultaneous_bootstrap_entries_share_the_same_capital():
    from app.backtester.engine import _fund_sample_path, _signal_buckets

    rows = [dict(pool=SimpleNamespace(pool_address=name), signal_ts=0, exit_ts=2,
                 stake=100, proceeds=90, pnl_usd=-10) for name in ("a", "b")]
    buckets = _signal_buckets(rows)
    assert len(_fund_sample_path(buckets, [0, 0], 100)) == 1
    assert len(_fund_sample_path(buckets, [0, 0], 200)) == 2


def test_recapture_preserves_archived_evidence_and_rejects_invalid_output(tmp_path):
    import runpy
    from app.integrity import load_verified
    from app.main import cg_client

    publish = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/capture_verified_snapshots.py"))["publish_capture"]
    archive = cg_client.load_verified_snapshot()
    master = {k: v for k, v in archive.items() if k not in (
        "bundle_sha256_16", "mainnet_v1_rpc_envelopes", "rwa_verified_usdc_pools")}
    dest = tmp_path / "release.json"
    publish(master.copy(), archive, dest)
    verified = load_verified(dest)
    assert verified["mainnet_v1_rpc_envelopes"] == archive["mainnet_v1_rpc_envelopes"]
    assert verified["rwa_verified_usdc_pools"] == archive["rwa_verified_usdc_pools"]
    before = dest.read_bytes()
    sample = dict(master["sample_solana_rpc_tx"])
    sample["provenance"] = {k: v for k, v in sample["provenance"].items() if k != "endpoint_path"}
    with pytest.raises(ValueError):
        publish(dict(master, sample_solana_rpc_tx=sample), archive, dest)
    assert dest.read_bytes() == before


def test_wallet_discovery_uses_historical_tape(tmp_path, monkeypatch):
    snapshot = _build_fixture_snapshot(tmp_path)
    cg = CoinGeckoOnchainClient(pro_api_key="", demo_api_key="", snapshot_path=snapshot,
                                cache_db_path=tmp_path / "cache.db")
    wallet = "VICTIM_TRADER_WALLET"
    hits, _ = cg.get_wallet_trades(wallet)
    address = hits[0]["pool_address"]
    rows, prov = cg.get_pool_trades(address)
    windows = []
    def historical(pool, start, end, prefer_live):
        windows.append((pool, start, end))
        # A different fill in the same transaction must not hide the discovered wallet fill.
        return [{**row, "tx_from_address": "OTHER_WALLET"}
                if row.get("tx_hash") == "sig_victim_swap" else row for row in rows], [prov]
    monkeypatch.setattr(cg, "get_pool_trades_range", historical)
    monkeypatch.setattr(cg, "get_pool_trades", lambda *a, **kw: ([], prov))
    res = WalletExecutionAutopsy(cg, SolanaRpcInspector(snapshot_path=snapshot)).analyze(
        AutopsyRequest(wallet_address=wallet, tx_signature="sig_victim_swap"))
    assert res.matched_count == 1 and res.join_mode == "wallet_direct_join"
    assert windows[0][0] == address and windows[0][1] < windows[0][2]
