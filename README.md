# ZeroIllusion DEX Lab (`v0.3.1`)

**Track: Trading & Financial Markets with CoinGecko Data** · Start from a 1-lamport Solana `v1` transaction ledger receipt, inspect `Session × Size` modeled proceeds on tokenized RWAs, and veto under-buffered orders before signing.

## 60-Second Quickstart (Offline Verified Bundle + Optional Live Analyst Key)

```bash
./run_demo.sh
# Open http://127.0.0.1:8010
```

- **Zero-Key Reproducibility**: Runs out of the box against 36 cryptographically hashed CoinGecko Analyst Pro and finalized Solana Mainnet `v1` RPC responses (`bundle_sha256_16 = 5fa459dc0c94c0c0`, `synthetic = false`).
- **Live Analyst Mode**: Export `CG_PRO_API_KEY` (or place it in an ignored `.env`, see `.env.example`) and toggle **Live API Query** in the UI to query live CoinGecko Onchain Analyst endpoints and Solana Mainnet JSON-RPC.

## End-to-End Judge Walkthrough (`Receipt → RWA Session × Size → Pre-Sign Veto`)

1. **1-Lamport Solana `v1` Ledger Receipt (`POST /api/v1/autopsy/ledger-receipt`)**:
   - Reads finalized Solana `version: 1` transactions (`maxSupportedTransactionVersion: 1`) so modern routed swaps never silently drop with `-32015`.
   - Verifies exact native conservation $\sum_a (\text{postLamports}_a - \text{preLamports}_a) + \text{meta.fee} = 0$ on both succeeded (`slot 480036557`, `fee = 105,000`, `residual = 0`) and failed (`slot 480036565`, `FailedOnChain`, `fill = None, fee = 6,615`, `residual = 0`) mainnet envelopes referencing `NVDAx/USDC` (`49iMatQtoyabsYAQc8GafVq6aeBFVDxSRH44oiatyyw6`).
   - Deduplicates multi-hop transit transfers (`23,185,805` raw USDC routed twice through intermediate ATAs, net owner delta `0`) and propagates `null` for unlogged client decision quotes or unarchived intra-slot counterfactuals rather than fabricating MEV figures.
2. **RWA `Session × Size` Scenario Proceeds (`POST /api/v1/rwa/session-size`, `GET /api/v1/rwa/assets`)**:
   - Covers 7 verified Solana RWA mints and primary USDC pools (`NVDAx`, `AAPLx`, `TSLAx`, `SPYx`, `GLDx`, `USDY`, `PAXG`).
   - Separates three independent clocks (`underlying_market_session`, `issuer_issue_redeem_window`, `dex_available`) and applies xStocks `ui_multiplier` ($m_t$) with fail-closed `CorporateActionPending` protection.
   - Prices, effective depth, fees and session clocks are scenario inputs. The archived pool identities and activity are sourced separately. All sessions return `live_nav_premium_bps = null`. The default NVDAx $1,000 scenario returns $995.20 in modeled proceeds and a +5.22 bps modeled mid-price spread.
3. **Read-Only Pre-Sign Hard-Floor Guard (`POST /api/v1/guard/evaluate`)**:
   - Locks the user's minimum net output $T = \lceil B(1 - H/10^4) \rceil + F$ in atomic units **before** computing slippage tolerance (`hard_min`).
   - If remaining buffer $\lfloor 10^4(1 - T/J) \rfloor$ is below required tail buffer (e.g., `40 bps < 55 bps` on a `1,000 USDC` clip), or if `quote_state_slot_verified` is false, `ttl_slots` expired, or `lastValidBlockHeight` margin fails, the state machine vetoes deterministically without widening slippage (`signature_requested = false`, `broadcast_performed = false`).
   - Named demos carry explicit example inputs. Custom API requests require a decoded minOut, simulation outcome, slots, block heights and validation flags. The decoded minOut must meet the user cap and hard floor. Incomplete native balance arrays invalidate ledger receipts.
4. **16-Coalition Shapley Stress Replay & Direct Wallet Join (`POST /api/v1/backtest/compare`, `POST /api/v1/autopsy/analyze`)**:
   - Evaluates all $2^4 = 16$ realism switch coalitions under identical initial capital and closed-bar causality (`closed_bar_visible`), verifying $\sum_{i=1}^4 \phi_i = v(\emptyset) - v(N)$ while separating the `min_reserve_guard_usd` policy axis.
   - With the default API parameters, funded P&L is −$661.64 on $1,000 starting capital (7 trades). The bootstrap resamples common signal times and funds each path independently. At block length 4, 67/100 paths fell below 35% of starting capital (one-sided 95% Monte Carlo upper bound 74.77%). Counts at lengths 2/4/8 are 67/67/76. The baseline P&L is −$200.00 and the Shapley gap is $461.6447.
   - Supports direct `wallet → signature → pool` discovery and Theil-Sen side-specific `TapeProxy` effective local depth (`g_s = s * ln(P_vwap / M_pre)`), distinguishing average fill VWAP from terminal marginal price.

## How CoinGecko API Is Used

- `/onchain/pools/megafilter`, `/onchain/networks/solana/trending_pools`, `/onchain/networks/solana/new_pools` — cohort discovery including distressed and collapsed long-tail pools.
- `/onchain/networks/solana/pools/{address}/ohlcv/second` & `/ohlcv/minute` — 1-second Analyst Pro candles for sub-minute landing delay replay.
- `/onchain/networks/solana/wallets/{address}/trades` & `/pools/{address}/trades/range` (cursor-capable) — direct wallet-to-pool swap discovery and slot-ordered tape inspection.

## How Solana Is Used

- Finalized JSON-RPC `getTransaction` (`encoding: "jsonParsed"`, `maxSupportedTransactionVersion: 1`) for 1-lamport native conservation, failed-transaction fee accounting, and inner SPL/Token-2022 multi-hop transfer deduplication.
- Dual pre-sign freshness verification separating upstream `quote_slot` / `sim_slot` / `now_slot` TTL from `lastValidBlockHeight` expiry margins.

Recapture with `.venv/bin/python scripts/capture_verified_snapshots.py --output next.json`. The shipped archive supplies the historical v1 receipts and RWA identity evidence at their original timestamps. The collector validates the complete candidate file before publication.

## Verification

```bash
.venv/bin/python -m pytest -q
python3 scripts/check_no_secrets.py
```

See [CHANGELOG.md](CHANGELOG.md) for release notes and modeling boundaries.
