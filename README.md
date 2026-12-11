# ZeroIllusion DEX Lab

> **Hackathon Track:** `Long Tail: Trading & Financial Markets with CoinGecko Data`
> **One-Line Pitch:** Survivorship-bias-free Solana long-tail DEX backtester, 1-lamport swap execution & same-slot MEV autopsy, and cross-asset RWA capacity sizer powered by CoinGecko Analyst `second`-level Pool OHLCV.

---

## Why ZeroIllusion Exists

90% of retail Solana DEX backtests report fictional `+200%` returns because they commit four silent errors:
1. **Survivorship Bias:** Testing rules only on pools that survived today while omitting dead/collapsed pools (`<$3,000` drained reserves).
2. **Zero Landing Latency:** Assuming instant fill at signal candle close instead of `+2` Solana slots (`~800ms`) chase drift.
3. **Zero CPMM Depth Impact:** Ignoring constant-product reserve slippage $\Delta p(q) = q / (R_{\text{quote}} + q)$, especially during distressed stop-loss exits.
4. **Reset Drawdown & Outlier Masking:** Resetting high-water marks per pool and letting 1–2 lucky outliers hide negative median expectancy.

**ZeroIllusion DEX Lab** exposes the exact dollar gap between **Naive Backtests** and **Physical Solana Execution Reality**, decomposes live wallet swap losses into **CPMM Depth vs. Slot Latency vs. Same-Slot Sandwich/Front-Run MEV**, and sizes positions across **Long-Tail Meme Pools vs. Tokenized RWAs (`USDY/USDC`)**.

---

## Judge 60-Second Quick Start

Runs immediately out-of-the-box in **Verified CoinGecko Analyst Pro Snapshot Mode (`1-second` OHLCV, zero synthetic data)**, and automatically upgrades to **Live CoinGecko Analyst Pro Queries** when `CG_PRO_API_KEY` is set.

```bash
# 1. Optional: configure your CoinGecko Analyst Pro key (never commit .env!)
cp .env.example .env

# 2. Launch full-stack terminal + FastAPI server (auto-creates .venv if needed)
chmod +x run_demo.sh
./run_demo.sh
```

Open **http://127.0.0.1:8010** (Interactive OpenAPI docs: **http://127.0.0.1:8010/docs**).

### Run Verification & Test Suite

```bash
.venv/bin/pytest -q
python3 scripts/check_no_secrets.py
```

---

## How CoinGecko API Powers the Product

- **`/api/v3/onchain/pools/megafilter`** (`networks=solana`): Builds survivorship-bias-free Solana cohorts spanning active, distressed, and collapsed pools across Raydium, PumpSwap, Meteora, and Orca.
- **`/api/v3/onchain/networks/solana/pools/{address}/ohlcv/second` & `/minute`**: Analyst-exclusive **1-second candlesticks** measure sub-minute breakout chase drift across `+2` Solana slots.
- **`/api/v3/onchain/networks/solana/pools/{address}/trades`**: 300-swap on-chain pool tape indexed by Solana `block_number` (slot) to detect same-slot sandwich attacks (`attacker front-run buy + victim fill + same attacker back-run sell`) and front-run clusters.
- **`/api/v3/onchain/search/pools` & `/pools/{address}`**: Cross-asset reserve depth calibration comparing Solana long-tail meme pools against tokenized RWAs (`USDY / USDC`).

## How Solana Powers the Product

- **Browser Wallet Adapter (`Phantom` / `Solflare` / `Backpack`)**: 1-click connect to inspect any Solana trader wallet.
- **`1-Lamport` Integer JSON-RPC Tx Parser (`getTransaction` + `getSlot`)**: Exact integer `preBalances`/`postBalances` and SPL token delta reconciliation with live slot-expiry guard recommendations (`max_valid_slot`).
