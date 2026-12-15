# ZeroIllusion DEX Lab | Long Tail · Trading & Financial Markets
See how much of a Solana backtest disappears after execution costs, reconcile a finalized swap fill to the 1-lamport ledger, and size liquidation-adjusted RWA collateral haircuts before signing.

[Build scope](BUILD-SCOPE.md) · [Changelog](CHANGELOG.md) · [Environment template](.env.example)

## Try it in 20 seconds
1. Run `./run_demo.sh` and open `http://127.0.0.1:8010`. **Replay** is default — no login, API key, or wallet needed.
2. Inspect **Step 1 · 1-Lamport v1 Receipt** (`slot 480036557`, `residual = 0`) and compare the default `$250` **Survivor-Only Baseline (`-$250.00`)** with **Capital-Constrained Execution (`-$836.68`, 4-factor Shapley gap `$586.68`; API empty-body `$200` default yields `-$200.00` vs. `-$661.64`, gap `$461.6447`)**.
3. Open **Tab 2 · RWA Collateral & Liquidity Lab** and drag the **Max Haircut Cap** slider from `17%` to `30%` on `NVDAx / USDC` (`CLOSED_STRESS`) to see why `$100k` remains locked when keeper feasibility fails (`shortfall > 476.19 bp` at `500 bp` bonus), while distressed long-tail or missing-depth pools evaluate to `0%` policy LTV.
4. Select **Show the API (X-Ray)** in the header to trace each panel to its CoinGecko endpoints, JSON Pointers, and formulas.

- **Input:** Solana pool cohort, candle window, clip size, fee/delay scenario + optional finalized `tx_signature` or `wallet_address` + RWA collateral grid (`$1k, $10k, $50k, $100k`).
- **Output:** 1-lamport native conservation receipt, 16-coalition Shapley PnL attribution, pre-sign `hard_min` veto verdict (`signature_requested = false`), and integer-bp collateral recovery ceiling & keeper feasibility table.
- **Boundary:** Never signs or broadcasts transactions, never fabricates unlogged decision quotes (`null` propagated), and never equates one-shot spot stress haircuts with lending-protocol or regulatory margin settings.

## Built during Long Tail (1–15 Dec 2026 UTC)
- **New since 1 Dec 2026:** Entire repository (`backend/app/solana_rpc`, `backend/app/backtester`, `backend/app/autopsy`, `backend/app/execution_guard`, `backend/app/collateral`, `frontend/`, and 45 automated tests).
- **Pre-existing or shared:** None pre-existing before 1 Dec; shares only a 50-line snapshot digest verifier pattern (`integrity.py`) disclosed in [BUILD-SCOPE.md](BUILD-SCOPE.md).

## How Coingecko API is used
- `/onchain/pools/megafilter`, `/onchain/networks/solana/trending_pools`, and `/new_pools` discover active, distressed, and collapsed Solana pools.
- `/onchain/networks/solana/pools/{pool}/ohlcv/second?aggregate=1`, `/ohlcv/minute`, and `/ohlcv/hour` provide reference price bars for sub-minute landing delay replay and non-regular session gap audits.
- `/onchain/networks/solana/pools/multi/{addresses}?include_composition=true` and `/rwas/{id}?tokens=true&tokenized_market_data=true` supply verified Solana RWA mint mappings and payout-side USDC inventory (`quote_token_liquidity_usd`) for collateral haircut sizing.
- `/onchain/networks/solana/wallets/{address}/trades` and `/pools/{pool}/trades` power direct `wallet -> signature -> pool` swap discovery and Theil-Sen `TapeProxy` effective local depth.
- On-chain data provided by [GeckoTerminal](https://www.geckoterminal.com) · Powered by [Coingecko API](https://www.coingecko.com/en/api/). Simulated returns, cost estimates, attribution, and scenario collateral haircuts are calculated by ZeroIllusion, not Coingecko fields.

## How Solana is used
- Finalized Solana Mainnet JSON-RPC `getTransaction` (`encoding: "jsonParsed"`, `maxSupportedTransactionVersion: 1`) verifies exact 1-lamport native conservation ($\sum \Delta \text{lamports} + \text{fee} = 0$) on succeeded (`slot 480036557`) and failed (`slot 480036565`) transactions and deduplicates multi-hop inner SPL/Token-2022 transit transfers.
- Finalized `getAccountInfo` (`jsonParsed`) verifies SPL / Token-2022 mint ownership and authorities across 7 canonical Solana RWA mints (`NVDAx`, `AAPLx`, `TSLAx`, `SPYx`, `GLDx`, `USDY`, `PAXG`), while pre-sign freshness separates `quote_slot / sim_slot / now_slot` TTL from `lastValidBlockHeight`.

## Setup steps
Python 3.11+ · [Environment template](.env.example) · Run from the repository root:

```bash
./run_demo.sh
# Or manually:
python3 -m venv .venv && . .venv/bin/activate && python -m pip install -e ".[dev]"
(test -e .env || cp .env.example .env) && python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

Open `http://127.0.0.1:8010`. Verified offline Replay (`bundle_sha256_16 = 7ab6cedab7d498c4`, 54 hashed payloads, `synthetic = false`) runs by default. For Live queries, set `COINGECKO_API_KEY` server-side in `.env` and restart. Run regression checks with `.venv/bin/python -m pytest -q` (`45/45` tests) and `python3 scripts/check_no_secrets.py`.

## v0.4.3 verification notes

Try the next mainnet RPC when a finalized transaction lookup returns null or a mismatched transaction. Show which attempt succeeded and label any archive fallback.

Check `provenance.rpc_attempts` for ordered outcomes and `snapshot_fallback` for archive use after a live miss. A failed on-chain transaction still counts as a valid RPC result.

Split verification requires separately sourced raw and adjusted observations tied to the same mint and event. The current archive has no such pair, so its status is unknown. Missing payout inventory stays unknown in comparisons. Coverage reports bars removed at both filtering stages. Queued requests recheck the circuit before dispatch.

## Screenshots

![ZeroIllusion Replay Walkthrough and 16-Coalition Shapley Backtest](docs/replay.png)
![Liquidation-Adjusted RWA Collateral Haircut Grid and Show the API X-Ray](docs/evidence.png)
