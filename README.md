# ZeroIllusion DEX Lab

Trading & Financial Markets · Compare a selected baseline with a funded Solana stress replay. Inspect wallet matches and model order capacity.

Run `./run_demo.sh` with Python 3.11+ and open http://127.0.0.1:8010. The first install needs internet. The included capture and styles work offline afterward. An optional CG_PRO_API_KEY enables paid requests when live mode is selected.

## Reading the replay

The seven selected cases include high-volume and distressed pools. Six have enough usable bars in the bundled demonstration. The default **snapshot_stress** scenario deliberately holds capture-time reserve and estimated DEX fees fixed. It uses hindsight and cannot estimate population survival or realized wallet returns.

The five sequential changes expand the sample, delay entry, filter reserves, apply depth, then charge fees. Marginal differences include changes to later trade eligibility. Check coverage for skipped signals, excluded pools, bar spacing and source digests.

A signal becomes known at candle close. Entry uses the first observed open at or after the target, with 0.4 seconds per requested slot. Gaps beyond the configured tolerance exclude signals or leave exits unresolved. The model checks stops first, reserves cash through settlement and allows one open trade per pool. Unresolved exits lock capital until the tape ends and receive a full-loss stress mark. Inspect that count before reading PnL. Drawdown uses settled equity. The bootstrap reports paths crossing 35% of initial capital under simplified sequential resampling.

The depth model assumes independently balanced constant-product reserves on each leg. It carries acquired units to exit. Concentrated liquidity, routing, transfer taxes, actual priority markets and block ordering can differ.

## Timestamped depth

POST to `/api/v1/backtest/compare` with `mode=as_of_depth`, an explicitly selected `pool_addresses` list and `depth_history` keyed by pool. Supply arrays of objects containing `available_ts` (Unix seconds when knowable), `reserve_usd` and `fee_bps`. Only previously available depth within max_depth_age_sec is eligible. Capture-time status is descriptive in this mode. Historical depth and a prospectively defined universe must be supplied separately.

## Wallet and provenance

Filters intersect within the selected pool tape. NO_MATCH gives no wallet verdict. A same-slot pattern is a lead for further block review. Unexplained costs stay separate. RPC verification covers a matching transaction fee. No wallet rotation or order submission is performed.

The original capture in commit fc0e945 has digest 9f4b5ce786766913. Adding the aggregate source flag after checking all 33 stored responses changed the canonical bundle digest to 395df9ccf644d092. All market and RPC values are identical.

See [change history](CHANGELOG.md). Run `.venv/bin/python -m pytest -q` and `python3 scripts/check_no_secrets.py`.
