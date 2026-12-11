# Change history

## 0.3.1 · 2026-12-11

- Label RWA prices and proceeds as scenarios. All seven instruments return null live NAV. The default NVDAx $1,000 scenario yields $995.20.
- Require explicit custom receipt evidence and validate the decoded slippage cap in integer units. Reject incomplete native balance arrays.
- Load the historical wallet trade window and retain discovered fills. Validate replacement captures with the release loader and retain the archived v1/RWA evidence.
- Re-fund resampled signals with shared cash and position locks. Default funded P&L is −$661.64, with 67/100 ruin paths and a 74.77% upper confidence bound.

## 0.3.0 · 2026-12-11

Added the standalone integer settlement and statistical reference kernel (`backend/app/kernel.py`), finalized Solana `v1` transaction ledger reconciliation (`POST /api/v1/autopsy/ledger-receipt`), read-only pre-sign hard-floor veto receipts (`POST /api/v1/guard/evaluate`), 7-asset RWA `Session × Size` execution analysis (`GET /api/v1/rwa/assets`, `POST /api/v1/rwa/session-size`), direct `wallet -> signature -> pool` discovery, side-specific Theil-Sen `TapeProxy` effective depth, and 4-switch 16-coalition exact Shapley backtest attribution.

- **Ledger & RPC (`v1`)**: `SolanaRpcInspector` now queries `maxSupportedTransactionVersion: 1` with `finalized` commitment, verifies exact 1-lamport conservation across all accounts, preserves `FailedOnChain` transactions (`fill = None`, fee retained), deduplicates intermediate multi-hop token transfers at the owner boundary, and keeps unobserved decision/MEV counterfactual stages `null`.
- **Verified Bundle**: Added two finalized mainnet `v1` RPC envelopes (`slot 480036557` and `slot 480036565`) and 7 verified Solana RWA USDC pool snapshots (`NVDAx`, `AAPLx`, `TSLAx`, `SPYx`, `GLDx`, `USDY`, `PAXG`) to the verified bundle (`36` paired payloads, `bundle_sha256_16 = 5fa459dc0c94c0c0`, `synthetic = false`). Weekend RWA depth retention `K_sell` is modeled as an explicit scenario parameter rather than an unmeasured cliff claim.
- **Statistical & Guard Contracts**: Ported all 13 reference kernel property tests (27 total `pytest` cases), enforced `closed_bar_visible`, added stationary bootstrap block sensitivity (`L/2, L, 2L`) with the 95% one-sided Monte Carlo upper bound (`2.95%` at `0/100` breaches), and separated policy reserve filtering from the 16-coalition Shapley sum.

## 0.2.0 · 2026-12-11

Wallet filters now intersect. NO_MATCH and INSUFFICIENT_DATA replace unsupported clean verdicts. Residual fields use unexplained and the decomposition includes reserve_guard_gap_usd. Mixed candle resolution and unmatched baseline values can be null. Use coverage and unresolved_exits alongside every result.

### Audit commits

- fc0e945  chore: preserve audited MVP and original capture before remediation
- 9a2ed7d  fix(autopsy): intersect identifiers, report misses and leave residual cost unattributed (T1, T5)
- f296364  fix(replay): fund positions, price both CPMM legs and separate depth, delay and guard effects (T2–T4)
- f372727  fix(ui): escape external metadata, restrict browser execution and bundle local styles (S1)
- 31fb071  fix(release): verify source and bundle hashes, scan staged blobs and history, publish captures atomically (G1, G2)
- 7273eda  test(replay): enforce as-of invariance and verify RPC sample integrity before attribution

The release also pins the demo dependencies, bundles Tailwind 3.4.17 styles and documents the limits of the evidence. Use git log for subsequent changes.

Clean-install check found ambiguous package discovery. The editable installer now selects only the application package.
