# Build scope | ZeroIllusion DEX Lab | Trading & Financial Markets
Window: 2026-12-01 through 2026-12-15 23:59:59 UTC
Unique user and task: Solana onchain traders and DeFi risk engineers reconciling swap execution costs to 1-lamport ledger receipts and sizing liquidation-adjusted collateral haircuts.
Standalone verification: `.venv/bin/python -m pytest -q && python3 scripts/check_no_secrets.py` (`45 passed`, `bundle_sha256_16 = 7ab6cedab7d498c4`, `0` violations).

## Before 1 December
None. All application code, tests, UI, and verified snapshot captures in this repository were created during the 1–15 December 2026 hackathon build window.

## Implemented during the window
| UTC date | New behavior | Key modules | Test / evidence |
|---|---|---|---|
| 2026-12-10 | Initial 4-factor execution-cost backtester, swap tape autopsy, and cross-asset capacity sizer | `backend/app/backtester/`, `backend/app/autopsy/` | `test_zero_illusion_core.py` |
| 2026-12-11 | Solana `v1` 1-lamport ledger receipt reconciler, pre-sign `hard_min` veto kernel, 7-RWA `Session × Size` model, and exact 16-coalition Shapley attribution | `backend/app/solana_rpc/parser.py`, `backend/app/kernel.py`, `backend/app/execution_guard/` | `32/32` regression tests |
| 2026-12-15 | `v0.4.0` Liquidation-adjusted collateral haircut & keeper feasibility engine on verified payout-side USDC composition, live quota circuit-breaker, and `Show the API (X-Ray)` manifest | `backend/app/collateral/engine.py`, `frontend/xray.json` | `test_v040_collateral_haircut.py` (`35/35` total) |
| 2026-12-15 | `v0.4.2` Source-backed split comparison, nullable inventory, dropped-bar accounting and circuit recheck | collateral, backtester and client | `test_v042.py` (40 total) |
| 2026-12-15 | `v0.4.3` Try the next mainnet RPC when a finalized transaction lookup returns null or a mismatched transaction. Show which attempt succeeded and label any archive fallback. | RPC parser and receipt UI | `test_v043_rpc.py` (45 total) |

## Shared components and boundaries
- **Reused across our team's separate track entries:** Only a minimal 51-line SHA-256 JSON digest loader (`backend/app/integrity.py`) and a secret-pattern scanner (`scripts/check_no_secrets.py`).
- **Unique to ZeroIllusion DEX Lab:** Solana `v1` 1-lamport transaction reconciler, 16-coalition funded Shapley backtester with stationary bootstrap capital locks, Theil-Sen `TapeProxy` effective local depth estimator, pre-sign `hard_min` buffer kernel, and integer-bp RWA collateral haircut & keeper feasibility engine.
- **Not submitted here:** Launchpad cohort survival journalism (`DualEye Launchpad Pulse`) and MCP pre-signing agent middleware (`AegisTail MCP Guard`). No runtime service, database, or import is shared.
- **Builder Kit material used:** Studied `KIT.md` attribution rules and the `xray.json` UI transparency concept; zero starter recipe code copied.

## Reproduction and limits
- **Replay:** Offline deterministic replay uses `fixtures/verified_coingecko_snapshots/solana_longtail_verified_cohort.json` (`bundle_sha256_16 = 7ab6cedab7d498c4`, 54 paired CoinGecko Analyst Pro and finalized Solana Mainnet RPC responses).
- **Live:** Server-side `COINGECKO_API_KEY` unlocks live `/onchain` queries protected by a 20-req/60s rolling budget and upstream `429/5xx` circuit breaker; failures never substitute another pool's data.
- **Evidence & No-Claim Boundary:** Unlogged decision quotes remain `null` (unexplained intra-slot residuals are never labeled confirmed MEV). Collateral haircuts model one-shot spot liquidation scenarios and do not represent Kamino, Drift, Marginfi, or regulated broker-dealer margin schedules.
