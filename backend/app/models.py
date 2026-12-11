"""ZeroIllusion DEX Lab — Pydantic v2 schemas with 100% traceable CoinGecko & Solana provenance."""

from __future__ import annotations

from typing import Annotated, Literal, Optional
from pydantic import BaseModel, Field


class DataProvenance(BaseModel):
    source_tier: str = Field(
        ...,
        description="coingecko_analyst_pro | coingecko_demo | coingecko_onchain_public_v2 | verified_snapshot | solana_mainnet_rpc",
    )
    endpoint_path: str
    fetched_at_utc: str
    payload_sha256_16: str
    is_cached: bool = False
    candle_resolution_sec: Optional[int] = None
    synthetic: bool = False


class PoolSummary(BaseModel):
    pool_address: str
    name: str
    dex_id: str
    base_token_address: str
    quote_token_address: str
    base_token_price_usd: float
    reserve_in_usd: float
    volume_h24_usd: float
    price_change_h1_pct: float
    price_change_h24_pct: float
    buys_h24: int
    sells_h24: int
    pool_created_at: Optional[str] = None
    asset_class: Literal[
        "long_tail_meme", "tokenized_rwa_or_reference", "established_solana"
    ] = "long_tail_meme"
    survival_status: Literal["active", "distressed", "dead_or_collapsed"] = "active"
    dex_fee_bps: float = 30.0
    provenance: DataProvenance


class DepthObservation(BaseModel, allow_inf_nan=False):
    available_ts: int = Field(gt=0)
    reserve_usd: float = Field(gt=0)
    fee_bps: float = Field(ge=0, lt=10000)


class BacktestRequest(BaseModel, allow_inf_nan=False):
    mode: Literal["snapshot_stress", "as_of_depth"] = "snapshot_stress"
    depth_history: dict[str, list[DepthObservation]] = Field(default_factory=dict)
    max_depth_age_sec: int = Field(60, ge=1, le=3600)
    max_gap_bars: int = Field(3, ge=1, le=10)
    pool_addresses: Optional[list[str]] = Field(
        default=None,
        description="Optional explicit Solana pool addresses; defaults to full cohort including dead/collapsed pools.",
    )
    include_dead_pools: bool = Field(
        default=True,
        description="Include collapsed/dead pools in physical reality backtest to expose survivorship bias.",
    )
    min_reserve_guard_usd: float = Field(
        default=0.0,
        ge=0.0,
        le=5_000_000.0,
        description="Optional pre-trade minimum pool reserve guard ($) to filter thin/collapsing pools.",
    )
    initial_capital_usd: float = Field(default=1000.0, ge=50.0, le=1_000_000.0)
    trade_size_usd: float = Field(default=200.0, ge=10.0, le=100_000.0)
    momentum_entry_pct: float = Field(
        default=2.5,
        ge=0.2,
        le=50.0,
        description="Breakout return threshold (%) over lookback bars.",
    )
    lookback_bars: int = Field(default=3, ge=1, le=30)
    take_profit_pct: float = Field(default=15.0, ge=1.0, le=500.0)
    stop_loss_pct: float = Field(default=10.0, ge=1.0, le=90.0)
    max_hold_bars: int = Field(default=15, ge=2, le=240)
    landing_latency_slots: int = Field(
        default=2, ge=0, le=20, description="Solana slot landing delay (~400ms/slot)."
    )
    priority_fee_usd: float = Field(default=0.12, ge=0.0, le=20.0)
    failed_tx_rate_pct: float = Field(default=6.0, ge=0.0, le=50.0)
    prefer_live_api: bool = Field(
        default=False,
        description="Query live CoinGecko API when true; use verified snapshots + cache by default for instant response.",
    )


class StrategyTrackMetrics(BaseModel):
    label: str
    skipped_capital: int = 0
    unresolved_exits: int = 0
    total_trades: int
    win_rate_pct: float
    session_reset_net_pnl_usd: float
    session_reset_return_pct: float
    outlier_ex_top2_net_pnl_usd: float
    outlier_ex_top2_per_trade_usd: float
    unreset_continuous_max_dd_usd: float
    unreset_continuous_max_dd_pct: float
    ruin_probability_pct: float
    dead_pool_entries: int
    total_slippage_and_fee_drag_usd: float


class IllusionDecomposition(BaseModel):
    reserve_guard_gap_usd: float
    total_illusion_gap_usd: float
    total_illusion_gap_pct: float
    survivorship_bias_gap_usd: float
    landing_latency_gap_usd: float
    cpmm_depth_slippage_gap_usd: float
    fee_and_failed_tx_gap_usd: float


class TradeAuditRow(BaseModel):
    pool_address: str
    pool_name: str
    survival_status: str
    entry_ts: int
    exit_ts: int
    signal_ts: int
    entry_price_naive: float | None
    entry_price_reality: float
    exit_price_naive: float | None
    exit_price_reality: float
    exit_reason_naive: str
    exit_reason_reality: str
    naive_pnl_usd: float | None
    reality_pnl_usd: float
    entry_impact_bps: float
    exit_impact_bps: float
    latency_drift_bps: float


class BacktestCompareResponse(BaseModel):
    mode: str
    coverage: list[dict]
    cohort_size: int
    dead_or_distressed_pools_count: int
    candle_resolution_sec: int | None
    naive_metrics: StrategyTrackMetrics
    reality_metrics: StrategyTrackMetrics
    illusion_decomposition: IllusionDecomposition
    sample_trades: list[TradeAuditRow]
    provenance: list[DataProvenance]


class AutopsyRequest(BaseModel):
    pool_address: Optional[str] = Field(
        default=None, description="Solana pool address to inspect swaps on."
    )
    wallet_address: Optional[str] = Field(
        default=None,
        description="Optional trader wallet address to filter on the selected pool tape.",
    )
    tx_signature: Optional[str] = Field(
        default=None,
        description="Optional specific Solana swap transaction signature for 1-lamport RPC autopsy.",
    )
    max_swaps: int = Field(default=25, ge=1, le=100)
    assumed_signal_lead_sec: int = Field(default=1, ge=0, le=15)
    prefer_live_api: bool = Field(default=False)


class SwapAutopsyItem(BaseModel):
    tx_signature: str
    slot: int
    timestamp_utc: str
    wallet_address: str
    pool_address: str
    pool_name: str
    side: Literal["buy", "sell"]
    volume_usd: float
    fill_price_usd: float
    reference_pre_price_usd: float
    total_execution_cost_bps: float
    total_execution_cost_usd: float
    pure_cpmm_depth_impact_bps: float
    pure_cpmm_depth_impact_usd: float
    landing_latency_drift_bps: float
    landing_latency_drift_usd: float
    unexplained_bps: float
    unexplained_usd: float
    same_slot_pattern: Literal[
        "no_pattern", "same_direction_cluster", "possible_sandwich"
    ]
    rpc_verified_fee_lamports: Optional[int] = None


class AutopsySummaryResponse(BaseModel):
    analyzed_swaps_count: int
    total_volume_usd: float
    total_hidden_cost_usd: float
    weighted_avg_cost_bps: float
    cpmm_depth_share_usd: float
    latency_drift_share_usd: float
    unexplained_usd: float
    pattern_count: int
    pool_address: str
    tape_start: Optional[str]
    tape_end: Optional[str]
    matched_count: int
    unpriced_count: int
    verdict: Literal[
        "NO_MATCH", "INSUFFICIENT_DATA", "REVIEW_SLOT_PATTERN", "NO_PATTERN_OBSERVED"
    ]
    recommendation: str
    swaps: list[SwapAutopsyItem]
    provenance: list[DataProvenance]


class CapacityRequest(BaseModel):
    pool_addresses: Optional[list[str]] = None
    expected_gross_edge_bps: float = Field(default=300.0, ge=10.0, le=5000.0)
    trade_sizes_usd: list[Annotated[float, Field(gt=0, le=1e9)]] = Field(
        min_length=1,
        max_length=100,
        default_factory=lambda: [
            25.0,
            50.0,
            100.0,
            250.0,
            500.0,
            1000.0,
            2500.0,
            5000.0,
            10000.0,
        ],
    )
    landing_latency_slots: int = Field(default=2, ge=0, le=10)
    prefer_live_api: bool = False


class CapacityPoint(BaseModel):
    trade_size_usd: float
    roundtrip_depth_impact_bps: float
    roundtrip_dex_fee_bps: float
    latency_volatility_drag_bps: float
    total_roundtrip_cost_bps: float
    expected_net_edge_bps: float
    expected_net_profit_usd: float


class PoolCapacityCurve(BaseModel):
    pool_address: str
    pool_name: str
    asset_class: str
    reserve_in_usd: float
    optimal_clip_usd: float
    max_net_profit_per_trade_usd: float
    breakeven_capacity_ceiling_usd: float
    recommended_max_slippage_guard_bps: int
    curve: list[CapacityPoint]


class CapacityCompareResponse(BaseModel):
    expected_gross_edge_bps: float
    current_solana_slot: Optional[int] = None
    recommended_max_valid_slot: Optional[int] = None
    pools: list[PoolCapacityCurve]
    provenance: list[DataProvenance]
