"""Solana Mainnet JSON-RPC Inspector — 1-lamport integer swap accounting & slot guard planner."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
import httpx

from app.integrity import load_verified
from app.models import DataProvenance

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SNAPSHOT_PATH = (
    REPO_ROOT
    / "fixtures"
    / "verified_coingecko_snapshots"
    / "solana_longtail_verified_cohort.json"
)
LAMPORTS_PER_SOL = 1_000_000_000


def _sha16(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()[:16]


class ParsedRpcSwap:
    """Exact 1-lamport integer representation of an on-chain Solana swap transaction."""

    def __init__(
        self,
        signature: str,
        slot: int,
        block_time: int,
        signer_wallet: str,
        fee_lamports: int,
        signer_sol_delta_lamports: int,
        token_deltas_raw: dict[str, tuple[int, int]],
        compute_units_consumed: Optional[int],
        err: Any,
        provenance: DataProvenance,
    ) -> None:
        self.signature = signature
        self.slot = slot
        self.block_time = block_time
        self.signer_wallet = signer_wallet
        self.fee_lamports = fee_lamports
        self.signer_sol_delta_lamports = signer_sol_delta_lamports
        # mint -> (signed_raw_delta_int, decimals)
        self.token_deltas_raw = token_deltas_raw
        self.compute_units_consumed = compute_units_consumed
        self.err = err
        self.provenance = provenance


class SolanaRpcInspector:
    def __init__(
        self, rpc_url: Optional[str] = None, snapshot_path: Path = DEFAULT_SNAPSHOT_PATH
    ) -> None:
        self.rpc_url = (
            rpc_url
            or os.environ.get("SOLANA_RPC_URL")
            or "https://solana-rpc.publicnode.com"
        ).strip()
        self.fallback_rpc_urls = [
            self.rpc_url,
            "https://solana-rpc.publicnode.com",
            "https://api.mainnet-beta.solana.com",
        ]
        self.snapshot_path = snapshot_path

    def _rpc_call(self, method: str, params: list[Any]) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last_err: Optional[Exception] = None
        for url in dict.fromkeys(self.fallback_rpc_urls):
            try:
                with httpx.Client(
                    timeout=10.0,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "ZeroIllusionDexLab/0.1",
                    },
                ) as client:
                    resp = client.post(url, json=payload)
                    resp.raise_for_status()
                    body = resp.json()
                    if "error" in body:
                        raise RuntimeError(
                            f"Solana RPC error ({method}): {body['error']}"
                        )
                    return body.get("result")
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"All Solana RPC endpoints failed for {method}: {last_err}")

    def get_current_slot(self) -> Optional[int]:
        try:
            res = self._rpc_call("getSlot", [{"commitment": "confirmed"}])
            return int(res) if res is not None else None
        except Exception:
            return None

    def get_wallet_recent_signatures(
        self, wallet_address: str, limit: int = 15
    ) -> list[dict[str, Any]]:
        res = self._rpc_call(
            "getSignaturesForAddress",
            [wallet_address, {"limit": limit, "commitment": "confirmed"}],
        )
        return res if isinstance(res, list) else []

    def get_parsed_transaction(
        self, signature: str, prefer_live: bool = True
    ) -> Optional[ParsedRpcSwap]:
        raw_result: Optional[dict[str, Any]] = None
        prov: Optional[DataProvenance] = None

        # Check verified snapshot first if signature matches or live is disabled
        if not prefer_live and self.snapshot_path.is_file():
            snap = load_verified(self.snapshot_path)
            sample = snap.get("sample_solana_rpc_tx")
            if sample and (
                not prefer_live
                or sample.get("provenance", {}).get("tx_signature") == signature
            ):
                if sample.get("provenance", {}).get("tx_signature") == signature:
                    raw_result = sample["result"]
                    prov = DataProvenance(**{**sample["provenance"], "is_cached": True})

        if raw_result is None and prefer_live:
            res = self._rpc_call(
                "getTransaction",
                [
                    signature,
                    {
                        "encoding": "jsonParsed",
                        "maxSupportedTransactionVersion": 0,
                        "commitment": "confirmed",
                    },
                ],
            )
            if isinstance(res, dict):
                raw_result = res
                prov = DataProvenance(
                    source_tier="solana_mainnet_rpc",
                    endpoint_path=f"getTransaction({signature[:12]}...)",
                    fetched_at_utc=datetime.now(timezone.utc).isoformat(),
                    payload_sha256_16=_sha16(res),
                    is_cached=False,
                    synthetic=False,
                )

        if raw_result is None or prov is None:
            return None

        return self.parse_raw_transaction(signature, raw_result, prov)

    @staticmethod
    def parse_raw_transaction(
        signature: str, raw_tx: dict[str, Any], prov: DataProvenance
    ) -> ParsedRpcSwap:
        slot = int(raw_tx.get("slot") or 0)
        block_time = int(raw_tx.get("blockTime") or 0)
        meta = raw_tx.get("meta") or {}
        fee_lamports = int(meta.get("fee") or 0)
        cu = meta.get("computeUnitsConsumed")
        err = meta.get("err")

        msg = (raw_tx.get("transaction") or {}).get("message") or {}
        acct_keys = msg.get("accountKeys") or []
        signer_wallet = ""
        for k in acct_keys:
            if isinstance(k, dict):
                if k.get("signer"):
                    signer_wallet = str(k.get("pubkey") or "")
                    break
            elif isinstance(k, str) and not signer_wallet:
                signer_wallet = k
        if not signer_wallet and acct_keys:
            first = acct_keys[0]
            signer_wallet = str(
                first.get("pubkey") if isinstance(first, dict) else first
            )

        pre_bals = meta.get("preBalances") or []
        post_bals = meta.get("postBalances") or []
        signer_sol_delta = 0
        if pre_bals and post_bals:
            signer_sol_delta = int(post_bals[0]) - int(pre_bals[0])

        # Exact integer SPL token deltas owned by signer_wallet
        pre_map: dict[str, tuple[int, int]] = {}
        post_map: dict[str, tuple[int, int]] = {}
        for tbl, target in (
            (meta.get("preTokenBalances") or [], pre_map),
            (meta.get("postTokenBalances") or [], post_map),
        ):
            for entry in tbl:
                owner = str(entry.get("owner") or "")
                if signer_wallet and owner != signer_wallet:
                    continue
                mint = str(entry.get("mint") or "")
                ui_tok = entry.get("uiTokenAmount") or {}
                amt_raw = int(ui_tok.get("amount") or 0)
                dec = int(ui_tok.get("decimals") or 0)
                prev_amt, _ = target.get(mint, (0, dec))
                target[mint] = (prev_amt + amt_raw, dec)

        all_mints = set(pre_map.keys()) | set(post_map.keys())
        deltas: dict[str, tuple[int, int]] = {}
        for m in all_mints:
            b0, d0 = pre_map.get(m, (0, post_map.get(m, (0, 0))[1]))
            b1, d1 = post_map.get(m, (0, d0))
            diff = b1 - b0
            if diff != 0:
                deltas[m] = (diff, d1)

        return ParsedRpcSwap(
            signature=signature,
            slot=slot,
            block_time=block_time,
            signer_wallet=signer_wallet,
            fee_lamports=fee_lamports,
            signer_sol_delta_lamports=signer_sol_delta,
            token_deltas_raw=deltas,
            compute_units_consumed=int(cu) if cu is not None else None,
            err=err,
            provenance=prov,
        )
