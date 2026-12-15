from copy import deepcopy

import httpx
import pytest

from app.models import LedgerReceiptRequest
from app.solana_rpc.parser import SolanaRpcInspector


@pytest.mark.parametrize("first", ["null", "error", "invalid", "success"])
def test_rpc_attempt_order_and_identity(first, monkeypatch):
    rpc = SolanaRpcInspector("https://solana-rpc.publicnode.com")
    req = LedgerReceiptRequest(prefer_live_api=True)
    raw, _ = rpc._lookup_snapshot_tx(req.tx_signature)
    calls = []

    def post(self, url, json):
        assert json["params"][0] == req.tx_signature
        assert json["params"][1]["commitment"] == "finalized"
        assert json["params"][1]["maxSupportedTransactionVersion"] == 1
        calls.append(url)
        result = deepcopy(raw)
        if len(calls) == 1:
            if first == "error":
                raise httpx.ConnectError("offline")
            if first == "invalid":
                result["transaction"]["signatures"][0] = "mismatch"
            if first == "null":
                result = None
        return httpx.Response(
            200, json={"result": result}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    monkeypatch.setattr(
        rpc, "_lookup_snapshot_tx", lambda _: pytest.fail("unexpected archive")
    )
    receipt = rpc.build_ledger_receipt(req)
    attempts = [first] if first == "success" else [first, "success"]
    assert calls == list(dict.fromkeys(rpc.fallback_rpc_urls))[: len(attempts)]
    assert receipt.provenance.rpc_attempts == attempts
    assert not receipt.provenance.is_cached and not receipt.provenance.snapshot_fallback
    assert receipt.native_residual_lamports == 0


def test_all_null_explicit_fallback_and_offline(monkeypatch):
    rpc = SolanaRpcInspector("https://solana-rpc.publicnode.com")

    def empty(self, url, json):
        return httpx.Response(
            200, json={"result": None}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx.Client, "post", empty)
    result = rpc.build_ledger_receipt(LedgerReceiptRequest(prefer_live_api=True))
    assert result.provenance.is_cached and result.provenance.snapshot_fallback
    assert result.provenance.rpc_attempts == ["null", "null"]
    assert rpc.get_parsed_transaction("absent") is None
    offline = rpc.build_ledger_receipt(LedgerReceiptRequest())
    assert offline.provenance.is_cached and not offline.provenance.snapshot_fallback
    assert offline.provenance.rpc_attempts == []
