"""Solana Mainnet JSON-RPC Inspector — v1-capable 1-lamport integer swap accounting & ledger receipt verifier."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
import httpx

from app.integrity import load_verified
from app.kernel import cash_residual, waterfall
from app.models import (
    DataProvenance,
    IntermediateRehopWarning,
    LedgerReceiptRequest,
    LedgerReceiptResponse,
    RouteTransferLeg,
    TcaWaterfall6Stage,
    TokenDeltaItem,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SNAPSHOT_PATH = (
    REPO_ROOT
    / "fixtures"
    / "verified_coingecko_snapshots"
    / "solana_longtail_verified_cohort.json"
)
LAMPORTS_PER_SOL = 1_000_000_000

KNOWN_POOL_ADDRESSES = {
    "49iMatQtoyabsYAQc8GafVq6aeBFVDxSRH44oiatyyw6",
    "Djdm88bGU5NLHvMEWCZqsbLGd28vL8KeS2mxejTnPzoW",
    "8aDaBQkTrS6HVMjyc6EZebgdiaXhLYGriDWKWWp1NpFF",
    "4pCZCVEiYyT4efNdXUdL2tJF8VGMgiMXrZWq6FiNXhRw",
    "5tGLudhm9pHtqbtfymvdarbD59AyMyYimXXwbFfzETV9",
    "AGXrswVDRoUf62UX9voTXv6TCGw6fBUEwDpyUd9YdZfD",
    "64ynMUTTrJHswDAU6sc6cubjsxUxSxL788FC3NFY4SyG",
}


def _sha16(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()[:16]


class ParsedRpcSwap:
    """Exact 1-lamport integer representation of an on-chain Solana transaction (legacy, v0, or v1)."""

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
        tx_version: str = "legacy",
        transaction_index: Optional[int] = None,
        changed_lamport_accounts_count: int = 0,
        sum_account_lamport_deltas: int = 0,
        native_residual_lamports: int = 0,
        route_transfer_legs: Optional[list[RouteTransferLeg]] = None,
        intermediate_rehops: Optional[list[IntermediateRehopWarning]] = None,
        referenced_pools: Optional[list[str]] = None,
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
        self.tx_version = tx_version
        self.transaction_index = transaction_index
        self.changed_lamport_accounts_count = changed_lamport_accounts_count
        self.sum_account_lamport_deltas = sum_account_lamport_deltas
        self.native_residual_lamports = native_residual_lamports
        self.route_transfer_legs = route_transfer_legs or []
        self.intermediate_rehops = intermediate_rehops or []
        self.referenced_pools = referenced_pools or []

    def to_ledger_receipt(
        self, decision_benchmark_out_raw: Optional[int] = None
    ) -> LedgerReceiptResponse:
        failed = self.err is not None
        status = "FailedOnChain" if failed else "Succeeded"
        err_str = (
            json.dumps(self.err, separators=(",", ":"))
            if self.err is not None
            else None
        )

        owner_deltas = (
            []
            if failed
            else [
                TokenDeltaItem(
                    mint=m,
                    raw_delta=d_raw,
                    decimals=dec,
                    ui_delta=round(d_raw / (10**dec), min(dec, 9))
                    if dec > 0
                    else float(d_raw),
                )
                for m, (d_raw, dec) in sorted(self.token_deltas_raw.items())
            ]
        )
        fill_recognized = (not failed) and (
            len(owner_deltas) > 0
            or len(self.route_transfer_legs) > 0
            or (self.signer_sol_delta_lamports + self.fee_lamports) != 0
        )

        # Determine actual atomic output if identifiable, without inventing unobserved counterfactuals.
        actual_out_raw: Optional[int] = None
        if not failed:
            pos_tokens = [d.raw_delta for d in owner_deltas if d.raw_delta > 0]
            if pos_tokens:
                actual_out_raw = max(pos_tokens)
            elif self.signer_sol_delta_lamports > 0:
                # Net native SOL received after unwrapping WSOL & paying fees/tips
                actual_out_raw = self.signer_sol_delta_lamports

        stages_7: list[Optional[int]] = [
            decision_benchmark_out_raw if not failed else None,
            None,
            None,
            None,
            None,
            None,
            actual_out_raw,
        ]
        wf6 = waterfall(stages_7)
        tca = TcaWaterfall6Stage(
            decision_quote_available=decision_benchmark_out_raw is not None
            and not failed,
            counterfactual_replay_available=False,
            market_drift_raw=wf6[0],
            venue_basis_raw=wf6[1],
            pure_depth_impact_raw=wf6[2],
            swap_fee_raw=wf6[3],
            suspect_flow_increment_raw=wf6[4],
            unexplained_residual_raw=wf6[5],
        )

        if failed:
            verdict = (
                f"FailedOnChain: fill=None, fee={self.fee_lamports} lamports, "
                f"nativeResidual={self.native_residual_lamports}. Preserved as fee drag; never counted as a swap fill."
            )
        elif self.native_residual_lamports != 0:
            verdict = f"Unreconciled: native residual {self.native_residual_lamports} lamports."
        elif self.intermediate_rehops:
            rehop_desc = ", ".join(
                f"{r.mint[:6]}.. ({r.single_hop_raw_amount} raw x{r.hop_transfer_count} hops, ownerNet={r.owner_net_raw_delta})"
                for r in self.intermediate_rehops
            )
            verdict = (
                f"Reconciled (v{self.tx_version}): nativeResidual={self.native_residual_lamports} lamports across "
                f"{self.changed_lamport_accounts_count} changed accounts (fee={self.fee_lamports}). "
                f"Intermediate routing {rehop_desc} deduplicated at owner boundary; unlogged decision/MEV stages kept null."
            )
        else:
            verdict = (
                f"Reconciled (v{self.tx_version}): nativeResidual={self.native_residual_lamports} lamports "
                f"(fee={self.fee_lamports}). Unlogged decision/MEV counterfactual stages kept null."
            )

        return LedgerReceiptResponse(
            tx_signature=self.signature,
            slot=self.slot,
            transaction_index=self.transaction_index,
            tx_version=self.tx_version,
            block_time=self.block_time,
            status=status,
            err_detail=err_str,
            fee_payer_wallet=self.signer_wallet,
            fee_lamports=self.fee_lamports,
            fee_payer_sol_delta_lamports=self.signer_sol_delta_lamports,
            changed_lamport_accounts_count=self.changed_lamport_accounts_count,
            sum_account_lamport_deltas=self.sum_account_lamport_deltas,
            native_residual_lamports=self.native_residual_lamports,
            fill_recognized=fill_recognized,
            owner_net_token_deltas=owner_deltas,
            route_transfer_legs=self.route_transfer_legs,
            intermediate_rehops=self.intermediate_rehops,
            referenced_pools=self.referenced_pools,
            compute_units_consumed=self.compute_units_consumed,
            tca_waterfall=tca,
            accounting_verdict=verdict,
            provenance=self.provenance,
        )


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

    def _rpc_call(
        self, method: str, params: list[Any], *, attempts: list[str] | None = None
    ) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        outcomes = attempts if attempts is not None else []
        for url in dict.fromkeys(self.fallback_rpc_urls):
            try:
                with httpx.Client(
                    timeout=10.0,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "ZeroIllusionDexLab/0.4.3",
                    },
                ) as client:
                    resp = client.post(url, json=payload)
                    resp.raise_for_status()
                    body = resp.json()
                    if not isinstance(body, dict) or "error" in body or "result" not in body:
                        outcomes.append("error")
                        continue
                    result = body["result"]
                    if method == "getTransaction":
                        if result is None:
                            outcomes.append("null")
                            continue
                        # Bind the response to the requested finalized transaction.
                        tx = result.get("transaction") if isinstance(result, dict) else None
                        signatures = tx.get("signatures") if isinstance(tx, dict) else None
                        if (
                            not isinstance(signatures, list)
                            or not signatures
                            or signatures[0] != params[0]
                            or not isinstance(tx.get("message"), dict)
                            or not isinstance(result.get("meta"), dict)
                            or not isinstance(result.get("slot"), int)
                        ):
                            outcomes.append("invalid")
                            continue
                    outcomes.append("success")
                    return result
            except (httpx.HTTPError, ValueError, OSError):
                outcomes.append("error")
        if method == "getTransaction" and "null" in outcomes:
            return None
        raise RuntimeError(f"All Solana RPC endpoints failed for {method}")

    def get_current_slot(self) -> Optional[int]:
        try:
            res = self._rpc_call("getSlot", [{"commitment": "finalized"}])
            return int(res) if res is not None else None
        except Exception:
            return None

    def get_wallet_recent_signatures(
        self, wallet_address: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        res = self._rpc_call(
            "getSignaturesForAddress",
            [wallet_address, {"limit": limit, "commitment": "finalized"}],
        )
        return res if isinstance(res, list) else []

    def _lookup_snapshot_tx(
        self, signature: str
    ) -> Optional[tuple[dict[str, Any], DataProvenance]]:
        if not self.snapshot_path.is_file():
            return None
        snap = load_verified(self.snapshot_path)
        v1_map = snap.get("mainnet_v1_rpc_envelopes") or {}
        if signature in v1_map:
            entry = v1_map[signature]
            p_raw = {
                k: entry["provenance"][k]
                for k in (
                    "source_tier",
                    "endpoint_path",
                    "fetched_at_utc",
                    "payload_sha256_16",
                    "synthetic",
                )
                if k in entry["provenance"]
            }
            p_raw.setdefault("endpoint_path", f"getTransaction({signature[:16]})")
            return entry["result"], DataProvenance(**{**p_raw, "is_cached": True})

        sample = snap.get("sample_solana_rpc_tx")
        if sample and sample.get("provenance", {}).get("tx_signature") == signature:
            p_raw = {
                k: sample["provenance"][k]
                for k in (
                    "source_tier",
                    "endpoint_path",
                    "fetched_at_utc",
                    "payload_sha256_16",
                    "synthetic",
                )
                if k in sample["provenance"]
            }
            p_raw.setdefault("endpoint_path", f"getTransaction({signature[:16]})")
            return sample["result"], DataProvenance(**{**p_raw, "is_cached": True})
        return None

    def list_snapshot_signatures(self) -> list[str]:
        if not self.snapshot_path.is_file():
            return []
        snap = load_verified(self.snapshot_path)
        sigs = list((snap.get("mainnet_v1_rpc_envelopes") or {}).keys())
        sample = snap.get("sample_solana_rpc_tx")
        if sample:
            s_sig = (sample.get("provenance") or {}).get("tx_signature")
            if s_sig and s_sig not in sigs:
                sigs.append(s_sig)
        return sigs

    def get_parsed_transaction(
        self, signature: str, prefer_live: bool = True
    ) -> Optional[ParsedRpcSwap]:
        raw_result: Optional[dict[str, Any]] = None
        prov: Optional[DataProvenance] = None

        if not prefer_live:
            found = self._lookup_snapshot_tx(signature)
            if found is not None:
                raw_result, prov = found

        if raw_result is None and prefer_live:
            # Explicit maxSupportedTransactionVersion: 1 so Solana v1 envelopes never fail with -32015
            attempts: list[str] = []
            res = self._rpc_call(
                "getTransaction",
                [
                    signature,
                    {
                        "encoding": "jsonParsed",
                        "maxSupportedTransactionVersion": 1,
                        "commitment": "finalized",
                    },
                ],
                attempts=attempts,
            )
            if isinstance(res, dict):
                raw_result = res
                prov = DataProvenance(
                    source_tier="solana_mainnet_rpc",
                    endpoint_path=f"getTransaction(v1,finalized,{signature[:12]}...)",
                    fetched_at_utc=datetime.now(timezone.utc).isoformat(),
                    payload_sha256_16=_sha16(res),
                    is_cached=False,
                    rpc_attempts=attempts,
                    synthetic=False,
                )
            else:
                found = self._lookup_snapshot_tx(signature)
                if found is not None:
                    raw_result, prov = found
                    prov = prov.model_copy(update={"rpc_attempts": attempts, "snapshot_fallback": True})

        if raw_result is None or prov is None:
            return None

        return self.parse_raw_transaction(signature, raw_result, prov)

    def build_ledger_receipt(self, req: LedgerReceiptRequest) -> LedgerReceiptResponse:
        parsed = self.get_parsed_transaction(
            req.tx_signature.strip(), prefer_live=req.prefer_live_api
        )
        if parsed is None:
            raise ValueError(
                f"Transaction not found in verified snapshot (and live RPC disabled or returned null): {req.tx_signature}"
            )
        return parsed.to_ledger_receipt(
            decision_benchmark_out_raw=req.decision_benchmark_out_raw
        )

    @staticmethod
    def parse_raw_transaction(
        signature: str, raw_tx: dict[str, Any], prov: DataProvenance
    ) -> ParsedRpcSwap:
        slot = int(raw_tx.get("slot") or 0)
        block_time = int(raw_tx.get("blockTime") or 0)
        tx_idx_raw = raw_tx.get("transactionIndex")
        tx_index = int(tx_idx_raw) if tx_idx_raw is not None else None
        ver_raw = raw_tx.get("version")
        tx_version = "legacy" if ver_raw is None else str(ver_raw)

        meta = raw_tx.get("meta") or {}
        fee_lamports = int(meta.get("fee") or 0)
        cu = meta.get("computeUnitsConsumed")
        err = meta.get("err")

        msg = (raw_tx.get("transaction") or {}).get("message") or {}
        acct_keys = msg.get("accountKeys") or []
        signer_wallet = ""
        key_strings: list[str] = []
        for k in acct_keys:
            if isinstance(k, dict):
                pk = str(k.get("pubkey") or "")
                key_strings.append(pk)
                if k.get("signer") and not signer_wallet:
                    signer_wallet = pk
            elif isinstance(k, str):
                key_strings.append(k)
                if not signer_wallet:
                    signer_wallet = k
        if not signer_wallet and key_strings:
            signer_wallet = key_strings[0]

        loaded = meta.get("loadedAddresses") or {}
        if isinstance(loaded, dict):
            for grp in ("writable", "readonly"):
                for addr in loaded.get(grp) or []:
                    if isinstance(addr, str) and addr not in key_strings:
                        key_strings.append(addr)

        referenced_pools = [p for p in key_strings if p in KNOWN_POOL_ADDRESSES]

        pre_bals = [int(x) for x in (meta.get("preBalances") or [])]
        post_bals = [int(x) for x in (meta.get("postBalances") or [])]
        signer_sol_delta = 0
        if pre_bals and post_bals:
            signer_sol_delta = post_bals[0] - pre_bals[0]

        changed_accounts = sum(1 for a, b in zip(pre_bals, post_bals) if a != b)
        sum_deltas = sum(b - a for a, b in zip(pre_bals, post_bals))
        res_lamports = cash_residual(pre_bals, post_bals, fee_lamports, 0)
        if res_lamports is None:
            raise ValueError("Incomplete native balance evidence for reconciliation")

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
        if err is None:
            for m in all_mints:
                b0, d0 = pre_map.get(m, (0, post_map.get(m, (0, 0))[1]))
                b1, d1 = post_map.get(m, (0, d0))
                diff = b1 - b0
                if diff != 0:
                    deltas[m] = (diff, d1)

        # Parse inner token transfer legs and detect multi-hop intermediate re-transfers
        route_legs: list[RouteTransferLeg] = []
        if err is None:
            for inner_blk in meta.get("innerInstructions") or []:
                for ix in inner_blk.get("instructions") or []:
                    parsed = ix.get("parsed")
                    if not isinstance(parsed, dict):
                        continue
                    ix_type = parsed.get("type")
                    info = parsed.get("info") or {}
                    prog_id = str(ix.get("programId") or "")
                    if ix_type == "transferChecked" and "tokenAmount" in info:
                        ta = info.get("tokenAmount") or {}
                        amt = int(ta.get("amount") or 0)
                        dec = int(ta.get("decimals") or 0)
                        mint = str(info.get("mint") or "")
                        if amt > 0 and mint:
                            route_legs.append(
                                RouteTransferLeg(
                                    program_id=prog_id,
                                    mint=mint,
                                    raw_amount=amt,
                                    decimals=dec,
                                    ui_amount=round(amt / (10**dec), min(dec, 9))
                                    if dec > 0
                                    else float(amt),
                                    source=str(info.get("source") or ""),
                                    destination=str(info.get("destination") or ""),
                                )
                            )

        # Detect intermediate token accounts that both receive and send the same mint in one tx
        rehops: list[IntermediateRehopWarning] = []
        by_mint_legs: dict[str, list[RouteTransferLeg]] = {}
        for leg in route_legs:
            by_mint_legs.setdefault(leg.mint, []).append(leg)
        for mint, legs in by_mint_legs.items():
            dests = {lg.destination for lg in legs if lg.destination}
            srcs = {lg.source for lg in legs if lg.source}
            transit_accts = dests & srcs
            if transit_accts and len(legs) >= 2:
                # Track amount passing through transit accounts so it is never counted twice
                in_to_transit = sum(
                    lg.raw_amount for lg in legs if lg.destination in transit_accts
                )
                gross = sum(lg.raw_amount for lg in legs)
                owner_net = deltas.get(mint, (0, legs[0].decimals))[0]
                rehops.append(
                    IntermediateRehopWarning(
                        mint=mint,
                        hop_transfer_count=len(legs),
                        single_hop_raw_amount=in_to_transit,
                        gross_routed_raw_amount=gross,
                        owner_net_raw_delta=owner_net,
                        accounting_treatment="Counted once at owner boundary; intermediate routing hops excluded from wallet turnover",
                    )
                )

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
            tx_version=tx_version,
            transaction_index=tx_index,
            changed_lamport_accounts_count=changed_accounts,
            sum_account_lamport_deltas=sum_deltas,
            native_residual_lamports=res_lamports,
            route_transfer_legs=route_legs,
            intermediate_rehops=rehops,
            referenced_pools=referenced_pools,
        )
