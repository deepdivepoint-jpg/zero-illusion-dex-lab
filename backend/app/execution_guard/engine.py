"""Pre-Sign Hard-Floor & Simulation Execution Guard (Read-Only Veto Receipt State Machine).

Enforces user minimum net output T = ceil(B * (1 - H/10000)) + F BEFORE computing slippageBps,
and fails closed on insufficient tail buffer, unverified quote state slots, simulation shortfalls,
or blockhash height expiry. Never signs or broadcasts transactions.
"""

from __future__ import annotations

import hashlib
import json

from app.kernel import PreSignReceipt, evaluate_receipt, hard_min
from app.models import ExecutionGuardReceiptResponse, ExecutionGuardRequest


PRESET_OVERRIDES: dict[str, dict] = {
    "nvdax_1000_veto_insufficient_buffer": {
        "pair_label": "NVDAx / USDC (1,000 USDC Clip)",
        "input_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "output_mint": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
        "amount_in_raw": 1_000_000_000,
        "benchmark_out_raw": 1_000_000,
        "max_all_in_loss_bps": 100,
        "external_cost_out_raw": 1_000,
        "quoted_out_raw": 995_000,
        "required_tail_buffer_bps": 55,
        "user_slippage_cap_bps": 75,
        "built_min_out_raw": None,
        "simulated_user_out_raw": 994_200,
        "quote_slot": 480036557,
        "sim_slot": 480036558,
        "now_slot": 480036559,
        "ttl_slots": 4,
        "now_block_height": 442100120,
        "last_valid_block_height": 442100250,
        "margin_blocks": 15,
        "sim_ok": True,
        "instruction_policy_ok": True,
        "same_message": True,
        "quote_state_slot_verified": True,
    },
    "nvdax_250_pass_regular": {
        "pair_label": "NVDAx / USDC (250 USDC Regular Session)",
        "input_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "output_mint": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
        "amount_in_raw": 250_000_000,
        "benchmark_out_raw": 1_000_000,
        "max_all_in_loss_bps": 100,
        "external_cost_out_raw": 1_000,
        "quoted_out_raw": 996_500,
        "required_tail_buffer_bps": 25,
        "user_slippage_cap_bps": 50,
        "built_min_out_raw": None,
        "simulated_user_out_raw": 995_800,
        "quote_slot": 480036557,
        "sim_slot": 480036558,
        "now_slot": 480036559,
        "ttl_slots": 4,
        "now_block_height": 442100120,
        "last_valid_block_height": 442100250,
        "margin_blocks": 15,
        "sim_ok": True,
        "instruction_policy_ok": True,
        "same_message": True,
        "quote_state_slot_verified": True,
    },
    "nvdax_stale_slot_veto": {
        "pair_label": "NVDAx / USDC (Stale Quote TTL Expired)",
        "input_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "output_mint": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
        "amount_in_raw": 250_000_000,
        "benchmark_out_raw": 1_000_000,
        "max_all_in_loss_bps": 100,
        "external_cost_out_raw": 1_000,
        "quoted_out_raw": 996_500,
        "required_tail_buffer_bps": 25,
        "user_slippage_cap_bps": 50,
        "built_min_out_raw": None,
        "simulated_user_out_raw": 995_800,
        "quote_slot": 480036550,
        "sim_slot": 480036558,
        "now_slot": 480036562,
        "ttl_slots": 4,
        "now_block_height": 442100120,
        "last_valid_block_height": 442100250,
        "margin_blocks": 15,
        "sim_ok": True,
        "instruction_policy_ok": True,
        "same_message": True,
        "quote_state_slot_verified": True,
    },
    "nvdax_unverified_quote_slot_veto": {
        "pair_label": "NVDAx / USDC (Unverified Upstream Quote Slot)",
        "input_mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "output_mint": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
        "amount_in_raw": 250_000_000,
        "benchmark_out_raw": 1_000_000,
        "max_all_in_loss_bps": 100,
        "external_cost_out_raw": 1_000,
        "quoted_out_raw": 996_500,
        "required_tail_buffer_bps": 25,
        "user_slippage_cap_bps": 50,
        "built_min_out_raw": None,
        "simulated_user_out_raw": 995_800,
        "quote_slot": 480036557,
        "sim_slot": 480036558,
        "now_slot": 480036559,
        "ttl_slots": 4,
        "now_block_height": 442100120,
        "last_valid_block_height": 442100250,
        "margin_blocks": 15,
        "sim_ok": True,
        "instruction_policy_ok": True,
        "same_message": True,
        "quote_state_slot_verified": False,
    },
}


class PreSignExecutionGuard:
    """Deterministic read-only pre-sign execution controller."""

    def evaluate(self, req: ExecutionGuardRequest) -> ExecutionGuardReceiptResponse:
        if req.preset_scenario and req.preset_scenario in PRESET_OVERRIDES:
            eff = ExecutionGuardRequest(**PRESET_OVERRIDES[req.preset_scenario])
        else:
            eff = req

        t_floor = hard_min(
            eff.benchmark_out_raw,
            eff.max_all_in_loss_bps,
            eff.external_cost_out_raw,
        )
        if t_floor is None:
            raise ValueError("Invalid hard_min parameters (u64 overflow or range error)")

        j_quote = eff.quoted_out_raw
        if j_quote < t_floor:
            rem_budget_bps = -int(((t_floor - j_quote) * 10_000 + j_quote - 1) // j_quote)
        else:
            # b_budget = floor(10000 * (1 - T / J)) = ((J - T) * 10000) // J
            rem_budget_bps = ((j_quote - t_floor) * 10_000) // j_quote

        allowed_cap_bps = min(max(0, rem_budget_bps), eff.user_slippage_cap_bps)
        buffer_sufficient = (
            j_quote >= t_floor and eff.required_tail_buffer_bps <= allowed_cap_bps
        )

        if eff.built_min_out_raw is not None:
            built_min = eff.built_min_out_raw
            alloc_bps = allowed_cap_bps if buffer_sufficient else None
        elif not buffer_sufficient:
            # Never widen tolerance beyond hard_min; fail closed before building permissive payload.
            alloc_bps = None
            built_min = (j_quote * (10_000 - min(10_000, eff.required_tail_buffer_bps))) // 10_000
        else:
            alloc_bps = eff.required_tail_buffer_bps
            built_min = max(
                t_floor,
                (j_quote * (10_000 - alloc_bps)) // 10_000,
            )

        receipt = PreSignReceipt(
            built_min=built_min,
            hard_min=t_floor,
            simulated_user_out=eff.simulated_user_out_raw,
            quote_slot=eff.quote_slot,
            sim_slot=eff.sim_slot,
            now_slot=eff.now_slot,
            ttl_slots=eff.ttl_slots,
            now_height=eff.now_block_height,
            last_valid_height=eff.last_valid_block_height,
            margin_blocks=eff.margin_blocks,
            sim_ok=eff.sim_ok,
            instruction_policy_ok=eff.instruction_policy_ok,
            same_message=eff.same_message,
            quote_state_slot_verified=eff.quote_state_slot_verified,
        )
        kernel_ok, failed_reasons = evaluate_receipt(receipt)
        if not buffer_sufficient and "INSUFFICIENT_SLIPPAGE_BUFFER_FOR_TAIL_RISK" not in failed_reasons:
            failed_reasons.insert(0, "INSUFFICIENT_SLIPPAGE_BUFFER_FOR_TAIL_RISK")

        overall_ok = kernel_ok and buffer_sufficient

        checks = {
            "quote_above_hard_min": j_quote >= t_floor,
            "tail_buffer_within_budget": buffer_sufficient,
            "built_min_ge_hard_min": built_min >= t_floor,
            "simulated_out_ge_built_min": eff.simulated_user_out_raw is not None
            and eff.simulated_user_out_raw >= built_min,
            "quote_state_slot_verified": eff.quote_state_slot_verified,
            "slot_ttl_fresh": (0 <= eff.quote_slot <= eff.sim_slot <= eff.now_slot)
            and ((eff.now_slot - eff.quote_slot) <= eff.ttl_slots),
            "blockhash_height_margin_ok": (eff.now_block_height + eff.margin_blocks)
            < eff.last_valid_block_height,
            "same_unsigned_message_simulated": eff.same_message and eff.sim_ok,
            "instruction_allowlist_policy_ok": eff.instruction_policy_ok,
        }

        if overall_ok:
            verdict = "PASS_PRE_SIGN"
            explanation = (
                f"Pre-sign receipt PASSED at slot {eff.now_slot}: hard floor T={t_floor:,} raw, "
                f"remaining budget {rem_budget_bps} bps >= required {eff.required_tail_buffer_bps} bps, "
                f"decoded minOut={built_min:,} raw, simulated net={eff.simulated_user_out_raw:,} raw. "
                f"(Read-only check: no signature requested and future block landing is not guaranteed.)"
            )
        elif j_quote < t_floor:
            verdict = "VETO_QUOTE_BELOW_HARD_FLOOR"
            explanation = (
                f"VETO before build: quoted output J={j_quote:,} raw is already below user hard floor "
                f"T={t_floor:,} raw (benchmark {eff.benchmark_out_raw:,}, all-in budget {eff.max_all_in_loss_bps} bps, "
                f"external cost {eff.external_cost_out_raw:,} raw)."
            )
        elif not buffer_sufficient:
            verdict = "VETO_INSUFFICIENT_SLIPPAGE_BUFFER"
            explanation = (
                f"VETO before signing: hard floor T={t_floor:,} raw leaves only {rem_budget_bps} bps buffer "
                f"from quote J={j_quote:,} raw, below required p90 adverse fill buffer {eff.required_tail_buffer_bps} bps. "
                f"Refusing to widen slippage tolerance; resize clip or refresh quote."
            )
        elif not checks["quote_state_slot_verified"] or not checks["slot_ttl_fresh"] or not checks["blockhash_height_margin_ok"]:
            verdict = "VETO_UNVERIFIED_OR_STALE_SLOT"
            explanation = (
                f"VETO on freshness/provenance: {', '.join(failed_reasons)}. "
                f"Wallclock HTTP arrival does not prove upstream quote slot freshness."
            )
        else:
            verdict = "VETO_SIMULATION_OR_POLICY_FAIL"
            explanation = (
                f"VETO on simulation or instruction policy: {', '.join(failed_reasons)}."
            )

        msg_digest_input = {
            "input_mint": eff.input_mint,
            "output_mint": eff.output_mint,
            "amount_in_raw": eff.amount_in_raw,
            "built_min": built_min,
            "quote_slot": eff.quote_slot,
            "last_valid_block_height": eff.last_valid_block_height,
        }
        msg_sha16 = hashlib.sha256(
            json.dumps(msg_digest_input, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()[:16]

        return ExecutionGuardReceiptResponse(
            pair_label=eff.pair_label,
            input_mint=eff.input_mint,
            output_mint=eff.output_mint,
            amount_in_raw=eff.amount_in_raw,
            benchmark_out_raw=eff.benchmark_out_raw,
            max_all_in_loss_bps=eff.max_all_in_loss_bps,
            external_cost_out_raw=eff.external_cost_out_raw,
            hard_min_out_raw=t_floor,
            quoted_out_raw=j_quote,
            remaining_slippage_budget_bps=rem_budget_bps,
            required_tail_buffer_bps=eff.required_tail_buffer_bps,
            user_slippage_cap_bps=eff.user_slippage_cap_bps,
            allocated_slippage_bps=alloc_bps,
            built_min_out_raw=built_min,
            simulated_user_out_raw=eff.simulated_user_out_raw,
            quote_slot=eff.quote_slot,
            sim_slot=eff.sim_slot,
            now_slot=eff.now_slot,
            ttl_slots=eff.ttl_slots,
            now_block_height=eff.now_block_height,
            last_valid_block_height=eff.last_valid_block_height,
            margin_blocks=eff.margin_blocks,
            verdict=verdict,
            pass_all_checks=overall_ok,
            signature_requested=False,
            broadcast_performed=False,
            message_sha256_16=msg_sha16,
            failed_reasons=failed_reasons,
            checks=checks,
            explanation=explanation,
        )
