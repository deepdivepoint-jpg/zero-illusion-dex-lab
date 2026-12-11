"""Unit & integration test suite for ZeroIllusion DEX Lab backend core."""

from __future__ import annotations

import json
from pathlib import Path
from fastapi.testclient import TestClient

from app.autopsy.engine import CrossAssetCapacitySizer, WalletExecutionAutopsy
from app.backtester.engine import ZeroIllusionBacktester
from app.coingecko.client import CoinGeckoOnchainClient
import pytest
from app.main import app
from app.models import AutopsyRequest, BacktestRequest, CapacityRequest, DataProvenance
from app.solana_rpc.parser import SolanaRpcInspector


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
    """Create a realistic schema-accurate CoinGecko Onchain JSON:API test fixture for deterministic math assertions."""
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

    # Survivor active pool: steady breakout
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

    # Dead/collapsed pool: fake breakout followed by -75% liquidity rug crash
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

    # Tokenized RWA reference pool (deep $2.9M reserve)
    c_rwa = [
        [1796800000 + k * 60, 1.08, 1.081, 1.079, 1.0805, 85000.0] for k in range(30)
    ]

    # Trade tape with an explicit classic same-slot sandwich on slot 479500100 (reversed newest-first as CG returns)
    trades_newest_first = [
        # Back-run sell by attacker MEV_BOT_1 in same slot 479500100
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
        # Victim swap buy in slot 479500100 at inflated fill price 1.065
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
        # Front-run buy by attacker MEV_BOT_1 earlier in same slot 479500100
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
        # Clean prior slot trade at 1.000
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
                    "postBalances": [1_733_317_583],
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


def test_illusion_decomposition_and_survivorship_gap(tmp_path: Path) -> None:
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
    assert (
        res.naive_metrics.session_reset_net_pnl_usd
        > res.reality_metrics.session_reset_net_pnl_usd
    )

    # Exact additive 4-factor illusion decomposition check (within rounding 0.01 USD)
    d = res.illusion_decomposition
    sum_parts = (
        d.survivorship_bias_gap_usd
        + d.reserve_guard_gap_usd
        + d.landing_latency_gap_usd
        + d.cpmm_depth_slippage_gap_usd
        + d.fee_and_failed_tx_gap_usd
    )
    assert abs(d.total_illusion_gap_usd - sum_parts) <= 0.02
    assert d.survivorship_bias_gap_usd > 0.0
    assert d.cpmm_depth_slippage_gap_usd > 0.0


def test_wallet_autopsy_detects_same_slot_sandwich_and_rpc_1lamport(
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

    res = autopsy.analyze(
        AutopsyRequest(
            pool_address="POOL_ALIVE",
            wallet_address="VICTIM_TRADER_WALLET",
            tx_signature="sig_victim_swap",
            prefer_live_api=False,
        )
    )
    assert res.analyzed_swaps_count == 1
    sw = res.swaps[0]
    assert sw.same_slot_pattern == "possible_sandwich"
    assert sw.unexplained_bps > 100.0
    assert sw.rpc_verified_fee_lamports == 15750
    # 3-way cost components must sum exactly to total execution cost
    parts_bps = (
        sw.pure_cpmm_depth_impact_bps
        + sw.landing_latency_drift_bps
        + sw.unexplained_bps
    )
    assert abs(sw.total_execution_cost_bps - parts_bps) <= 0.05
    assert res.verdict == "REVIEW_SLOT_PATTERN"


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
        "meta": {
            "fee": 5750,
            "computeUnitsConsumed": 41200,
            "err": None,
            "preBalances": [928_740_729],
            "postBalances": [928_729_979],
            "preTokenBalances": [],
            "postTokenBalances": [],
        },
        "transaction": {
            "message": {"accountKeys": [{"pubkey": "WALLET_A", "signer": True}]}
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
    from types import SimpleNamespace
    from app.backtester.engine import buy_tokens, sell_usd, fund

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
    from types import SimpleNamespace
    from app.backtester.engine import depth_lookup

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
    from app.main import cg_client
    from app.backtester.engine import candidates
    from collections import Counter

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
