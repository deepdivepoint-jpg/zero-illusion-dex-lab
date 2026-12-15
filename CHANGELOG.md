# Change history

## 0.4.3 · 2026-12-16

- Try the next mainnet RPC when a finalized transaction lookup returns null or a mismatched transaction. Show which attempt succeeded and label any archive fallback.

## 0.4.2 · 2026-12-16

Split verification requires separately sourced raw and adjusted observations tied to the same mint and event. The current archive has no such pair, so its status is unknown. Missing payout inventory stays unknown in comparisons. Coverage reports bars removed at both filtering stages. Queued requests recheck the circuit before dispatch.

## 0.4.1 · 2026-12-15

- **Fail-Closed Payout Composition & Policy LTV Cap Enforcement (`backend/app/collateral/engine.py`)**: Removed 50% reserve and `$500` floor fallbacks when `quote_token_liquidity_usd` or `(mint, USDC)` pair evidence is missing (`UNKNOWN`, `safe_grid_capacity_usd = 0`, `evidence_grade = INSUFFICIENT_COMPOSITION_DATA`), enforced `within_cap` on `policy_ltv_bp` (`0` on `EXCEEDS_HAIRCUT_CAP` while preserving `cash_ceiling_ltv_bp`), withheld `raw_split_invariance_verified` (`null`) unless paired raw/adjusted corporate-action series are present, and added dynamic per-asset `rfc6901_pointers`.
- **Orthogonal DEX Fee Switch & Closed-Bar `fetched_at_utc` Cutoff (`backend/app/backtester/engine.py`, `coingecko/client.py`)**: Applied bilateral DEX pool fees independently of `sw_depth` in the 16-coalition Shapley decomposition (preserving baseline `-$200.00`, full realism `-$661.6447`, and total gap `$461.6447`), filtered unclosed trailing bars past `fetched_at_utc`, added `threading.Lock` around live 20-call/60s budget reservation, preserved `v040_rwa_collateral_bundle` in recapture scripts, and cleared all `ruff check` findings (`0` errors).

## 0.4.0 · 2026-12-15

- **RWA Collateral Haircut & Stress Liquidation Lab (`POST /api/v1/rwa/collateral-haircut`)**: Computes conservative DEX stress haircuts (`H_bp`), monotonic prefix-grid capacity under a haircut cap, empirical worst-5% downside `CVaR_95`, raw corporate-action split invariance (`raw=true` vs adjusted candles), and explicit `NON_REGULAR_HOURS_TAIL` audit across 7 verified Solana RWAs (`NVDAx`, `AAPLx`, `TSLAx`, `SPYx`, `GLDx`, `USDY`, `PAXG`) plus long-tail benchmarks.
- **Verified Snapshot Addendum (`7ab6cedab7d498c4`)**: Seals Dec 15 CoinGecko Pro hourly raw/adjusted OHLCV and pool snapshots (`54` paired payloads total) while keeping primary `v0.3.1` Shapley and `v1` ledger proofs untouched.
- **Builder-Kit Operational Hardening**: Supports both `COINGECKO_API_KEY` and `CG_PRO_API_KEY`, enforces a rolling 20-request/60s upstream budget with `429/5xx/401` circuit breaking, adds offline `frontend/xray.json` Endpoint X-Ray inspection, `PUBLIC_ORIGIN` URL generation, `BUILD-SCOPE.md`, and real UI screenshots (`docs/replay.png`, `docs/evidence.png`).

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
