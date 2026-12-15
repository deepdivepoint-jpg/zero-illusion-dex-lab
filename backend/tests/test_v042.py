from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time

import httpx
import pytest

from app.backtester.engine import ZeroIllusionBacktester
from app.coingecko.client import CoinGeckoOnchainClient
from app.integrity import sha16
from app.collateral.engine import CollateralHaircutEngine, verify_split_observations
from app.models import BacktestRequest, CollateralHaircutRequest


@pytest.fixture
def client(tmp_path):
    return CoinGeckoOnchainClient(
        pro_api_key="", demo_api_key="", cache_db_path=tmp_path / "c.db"
    )


def test_split_requires_pair_and_event(client):
    b = client.load_verified_snapshot()["v040_rwa_collateral_bundle"]
    b["rwa_paired_raw_adjusted_splits"] = {
        "NVDAx": dict(
            raw_units=10, raw_unit_price_num=110, raw_unit_price_den=1, ui_multiplier=4
        )
    }
    assert (
        CollateralHaircutEngine(client)
        .evaluate(CollateralHaircutRequest())
        .raw_split_invariance_verified
        is None
    )
    t = "2026-01-01T00:00:00Z"

    def node(source, **fields):
        payload = dict(mint="unit-test", **fields)
        return dict(
            payload=payload,
            provenance=dict(
                endpoint_path=source,
                synthetic=False,
                fetched_at_utc=t,
                payload_sha256_16=sha16(payload),
            ),
        )

    docs = dict(
        event=node("event", effective_at_utc=t, ui_multiplier=4),
        raw=node("raw", as_of_utc=t, units=10, unit_price=110),
        adjusted=node("adjusted", as_of_utc=t, units=40, unit_price="27.5"),
    )
    assert verify_split_observations(docs, "unit-test") is True
    assert verify_split_observations(docs, "other") is None
    docs["adjusted"] = node("adjusted", as_of_utc=t, units=40, unit_price=27)
    assert verify_split_observations(docs, "unit-test") is False
    docs["adjusted"]["payload"]["unit_price"] = 28
    assert verify_split_observations(docs, "unit-test") is None


def test_missing_vs_zero_inventory(client):
    b = client.load_verified_snapshot()["v040_rwa_collateral_bundle"]
    attrs = next(
        x["attributes"]
        for x in b["primary7_multi_composition"]["payload"]["data"]
        if x["attributes"]["address"] == b["primary_pool_by_symbol"]["NVDAx"]
    )
    for value in (None, 0):
        attrs["quote_token_liquidity_usd"] = value
        out = CollateralHaircutEngine(client).evaluate(CollateralHaircutRequest())
        assert out.cross_pool_comparison[0].payout_side_inventory_usd == value
        assert out.safe_grid_capacity_usd == 0


def test_closed_bar_counts(client):
    out = ZeroIllusionBacktester(client).run_comparison(BacktestRequest())
    assert sorted(r["unclosed_bars_dropped"] for r in out.coverage) == [
        0,
        0,
        0,
        0,
        1,
        4,
        5,
    ]
    assert out.shapley_4factor.full_realism_pnl_usd == -661.6447


def test_paced_request_rechecks_circuit(client, monkeypatch):
    started, waiting, release = Event(), Event(), Event()
    sent = []

    def get(*args, **kwargs):
        sent.append(1)
        started.set()
        assert waiting.wait(5)
        return httpx.Response(429)

    def sleep(_):
        waiting.set()
        assert release.wait(5)

    monkeypatch.setattr(httpx.Client, "get", get)
    monkeypatch.setattr(time, "sleep", sleep)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(client.request_json, "/a")
        assert started.wait(5)
        second = pool.submit(client.request_json, "/b")
        with pytest.raises(ValueError):
            first.result(timeout=6)
        release.set()
        with pytest.raises(ValueError):
            second.result(timeout=6)
    assert len(sent) == len(client._recent_live_timestamps) == 1
