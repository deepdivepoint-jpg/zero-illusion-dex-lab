"""ZeroIllusion DEX Lab v0.3.1 — Pydantic v2 schemas with 100% traceable CoinGecko & Solana provenance."""

from __future__ import annotations

from typing import Annotated, Literal, Optional
from pydantic import BaseModel, Field, model_validator

from app.execution_guard.presets import PRESET_OVERRIDES


class DataProvenance(BaseModel):
    source_tier: str = Field(
        ...,
        description="coingecko_analyst_pro | coingecko_demo | coingecko_onchain_public_v2 | verified_snapshot | solana_mainnet_rpc | solana_mainnet_dex_pairs",
    )
    endpoint_path: str
    fetched_at_utc: str
    payload_sha256_16: str
    is_cached: bool = False
    rpc_attempts: list[Literal["null", "invalid", "error", "success"]] = Field(default_factory=list)
    snapshot_fallback: bool = False
    candle_resolution_sec: Optional[int] = None
    unclosed_bars_dropped: int = Field(default=0, ge=0)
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
    bootstrap_block_len: float = Field(default=4.0, ge=1.0, le=30.0)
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
    ruin_mc_upper_95_pct: float = 2.95
    bootstrap_block_sensitivity_pct: dict[str, float] = Field(default_factory=dict)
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


class Shapley4Decomposition(BaseModel):
    """Exact 4-switch 16-coalition Shapley attribution under fixed capital & opportunity calendar."""

    baseline_no_realism_pnl_usd: float
    full_realism_pnl_usd: float
    total_realism_gap_usd: float
    dead_pool_expansion_shapley_usd: float
    slot_landing_delay_shapley_usd: float
    pool_depth_impact_shapley_usd: float
    fees_and_failed_tx_shapley_usd: float
    shapley_sum_check_usd: float
    identity_residual_usd: float
    reserve_guard_policy_effect_usd: float
    coalition_pnls_16: dict[str, float]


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
    shapley_4factor: Optional[Shapley4Decomposition] = None
    sample_trades: list[TradeAuditRow]
    provenance: list[DataProvenance]


class TokenDeltaItem(BaseModel):
    mint: str
    raw_delta: int
    decimals: int
    ui_delta: float


class RouteTransferLeg(BaseModel):
    program_id: str
    mint: str
    raw_amount: int
    decimals: int
    ui_amount: float
    source: str
    destination: str


class IntermediateRehopWarning(BaseModel):
    mint: str
    hop_transfer_count: int
    single_hop_raw_amount: int
    gross_routed_raw_amount: int
    owner_net_raw_delta: int
    accounting_treatment: str


class TcaWaterfall6Stage(BaseModel):
    """6-stage atomic output waterfall. Unobserved decision/counterfactual benchmarks remain None."""

    decision_quote_available: bool = False
    counterfactual_replay_available: bool = False
    market_drift_raw: Optional[int] = None
    venue_basis_raw: Optional[int] = None
    pure_depth_impact_raw: Optional[int] = None
    swap_fee_raw: Optional[int] = None
    suspect_flow_increment_raw: Optional[int] = None
    unexplained_residual_raw: Optional[int] = None


class LedgerReceiptRequest(BaseModel):
    tx_signature: str = Field(
        default="63BJMpiyLrNKF6jFjtGb6XtrhfDGrUPPVmQv8T4J4ALMpwpvQtPzKAWzuZs2hiXWn6ZdXFBJ2N4GLHtWvee4peVJ",
        description="Solana mainnet transaction signature (supports v0/v1 finalized envelopes).",
    )
    decision_benchmark_out_raw: Optional[int] = Field(
        default=None,
        description="Optional opt-in client decision benchmark in output atomic units; None for historical ledger lookups.",
    )
    prefer_live_api: bool = False


class LedgerReceiptResponse(BaseModel):
    tx_signature: str
    slot: int
    transaction_index: Optional[int] = None
    tx_version: str
    block_time: int
    status: Literal["Succeeded", "FailedOnChain"]
    err_detail: Optional[str] = None
    fee_payer_wallet: str
    fee_lamports: int
    fee_payer_sol_delta_lamports: int
    changed_lamport_accounts_count: int
    sum_account_lamport_deltas: int
    native_residual_lamports: int
    fill_recognized: bool
    owner_net_token_deltas: list[TokenDeltaItem]
    route_transfer_legs: list[RouteTransferLeg]
    intermediate_rehops: list[IntermediateRehopWarning]
    referenced_pools: list[str]
    compute_units_consumed: Optional[int] = None
    tca_waterfall: TcaWaterfall6Stage
    accounting_verdict: str
    provenance: DataProvenance


class TapeProxyDepthEstimate(BaseModel):
    estimator_grade: Literal["TapeProxy", "Inconclusive"]
    independent_slots: int
    buy_obs_count: int
    sell_obs_count: int
    buy_effective_depth_usd: Optional[float] = None
    buy_depth_ci90_low_usd: Optional[float] = None
    buy_depth_ci90_high_usd: Optional[float] = None
    sell_effective_depth_usd: Optional[float] = None
    sell_depth_ci90_low_usd: Optional[float] = None
    sell_depth_ci90_high_usd: Optional[float] = None
    downside_asymmetry_ratio: Optional[float] = None
    note: str


class AutopsyRequest(BaseModel):
    pool_address: Optional[str] = Field(
        default=None, description="Solana pool address to inspect swaps on."
    )
    wallet_address: Optional[str] = Field(
        default=None,
        description="Optional trader wallet address (joins wallet -> signature -> pool directly when pool omitted).",
    )
    tx_signature: Optional[str] = Field(
        default=None,
        description="Optional specific Solana swap transaction signature for 1-lamport v1 RPC autopsy.",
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
    signed_log_cost_bps: Optional[float] = None
    decision_quote_status: str = "TapePriorTradeProxy"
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
    join_mode: str = "pool_tape_direct"
    tape_start: Optional[str]
    tape_end: Optional[str]
    matched_count: int
    unpriced_count: int
    verdict: Literal[
        "NO_MATCH",
        "INSUFFICIENT_DATA",
        "REVIEW_SLOT_PATTERN",
        "NO_PATTERN_OBSERVED",
        "FAILED_ON_CHAIN_FEE_ONLY",
        "LEDGER_RECONCILED_NO_TAPE_ROW",
    ]
    recommendation: str
    tape_proxy_depth: Optional[TapeProxyDepthEstimate] = None
    ledger_receipt: Optional[LedgerReceiptResponse] = None
    swaps: list[SwapAutopsyItem]
    provenance: list[DataProvenance]


class ExecutionGuardRequest(BaseModel, allow_inf_nan=False):
    preset_scenario: Optional[
        Literal[
            "nvdax_1000_veto_insufficient_buffer",
            "nvdax_250_pass_regular",
            "nvdax_stale_slot_veto",
            "nvdax_unverified_quote_slot_veto",
            "nvdax_budget_scenario",
            "custom",
        ]
    ] = None
    pair_label: str = "Custom pair"
    input_mint: str = Field(min_length=1)
    output_mint: str = Field(min_length=1)
    amount_in_raw: int = Field(gt=0)
    benchmark_out_raw: int = Field(gt=0)
    max_all_in_loss_bps: int = Field(ge=0, le=5000)
    external_cost_out_raw: int = Field(ge=0)
    quoted_out_raw: int = Field(gt=0)
    required_tail_buffer_bps: int = Field(ge=0, le=5000)
    user_slippage_cap_bps: int = Field(ge=0, le=5000)
    built_min_out_raw: Optional[int] = Field(default=None, ge=0)
    simulated_user_out_raw: Optional[int] = Field(ge=0)
    quote_slot: int = Field(ge=0)
    sim_slot: int = Field(ge=0)
    now_slot: int = Field(ge=0)
    ttl_slots: int = Field(default=4, ge=1, le=150)
    now_block_height: int = Field(ge=0)
    last_valid_block_height: int = Field(ge=0)
    margin_blocks: int = Field(default=15, ge=1, le=300)
    sim_ok: bool
    instruction_policy_ok: bool
    same_message: bool
    quote_state_slot_verified: bool

    @model_validator(mode="before")
    @classmethod
    def expand_demonstration(cls, data):
        if not isinstance(data, dict):
            return data
        name = data.get("preset_scenario")
        if name == "nvdax_budget_scenario":
            values = PRESET_OVERRIDES["nvdax_1000_veto_insufficient_buffer"].copy()
            for key in ("quoted_out_raw", "required_tail_buffer_bps", "max_all_in_loss_bps"):
                if key in data:
                    values[key] = data[key]
            return {**values, "preset_scenario": name}
        if isinstance(name, str) and name in PRESET_OVERRIDES:
            return {**PRESET_OVERRIDES[name], "preset_scenario": name}
        if data.get("built_min_out_raw") is None:
            raise ValueError("Custom evaluation requires a decoded built_min_out_raw")
        return data


class ExecutionGuardReceiptResponse(BaseModel):
    policy_version: str = "zero-illusion-presign-v0.3"
    pair_label: str
    input_mint: str
    output_mint: str
    amount_in_raw: int
    benchmark_out_raw: int
    max_all_in_loss_bps: int
    external_cost_out_raw: int
    hard_min_out_raw: int
    quoted_out_raw: int
    remaining_slippage_budget_bps: int
    required_tail_buffer_bps: int
    user_slippage_cap_bps: int
    allocated_slippage_bps: Optional[int]
    built_min_out_raw: int
    simulated_user_out_raw: Optional[int]
    quote_slot: int
    sim_slot: int
    now_slot: int
    ttl_slots: int
    now_block_height: int
    last_valid_block_height: int
    margin_blocks: int
    verdict: Literal[
        "PASS_PRE_SIGN",
        "VETO_QUOTE_BELOW_HARD_FLOOR",
        "VETO_INSUFFICIENT_SLIPPAGE_BUFFER",
        "VETO_UNVERIFIED_OR_STALE_SLOT",
        "VETO_SIMULATION_OR_POLICY_FAIL",
    ]
    pass_all_checks: bool
    signature_requested: bool = False
    broadcast_performed: bool = False
    message_sha256_16: str
    failed_reasons: list[str]
    checks: dict[str, bool]
    explanation: str


class RwaMarketClocks(BaseModel):
    underlying_market_session: Literal[
        "regular_open",
        "extended_hours",
        "weekend_or_holiday_closed",
        "issuer_accrual_continuous",
        "spot_bullion_otc_window",
    ]
    issuer_issue_redeem_window: Literal[
        "eligible_primary_open", "closed_or_kyc_restricted"
    ]
    dex_available: bool = True
    reference_kind: str
    coingecko_rwa_chart_is_independent_nav: bool = False


class RwaSizeExecutionPoint(BaseModel):
    order_size_usd: float
    buy_exec_unit_price_usd: float
    sell_exec_unit_price_usd: float
    sell_net_proceeds_usd: float
    buy_impact_plus_fee_bps: float
    sell_impact_plus_fee_bps: float
    sale_vs_reference_bps: float
    within_loss_budget: bool
    presign_action: Literal["SCENARIO_WITHIN_BUDGET", "VETO_EXCEEDS_LOSS_BUDGET"]


class RwaAssetProfile(BaseModel):
    symbol: str
    mint: str
    primary_usdc_pool: str
    venue: str
    underlying_description: str
    h24_buys: int
    h24_sells: int
    alternative_usdc_pools: int


class RwaSessionSizeRequest(BaseModel, allow_inf_nan=False):
    symbol: Literal["NVDAx", "AAPLx", "TSLAx", "SPYx", "GLDx", "USDY", "PAXG"] = "NVDAx"
    session: Literal["regular_open", "weekend_closed"] = "regular_open"
    highlight_order_usd: float = Field(default=1000.0, ge=10.0, le=100_000.0)
    max_all_in_loss_bps: int = Field(default=100, ge=10, le=2000)
    ui_multiplier: float = Field(default=1.0, gt=0.01, le=100.0)
    corporate_action_synced: bool = True
    weekend_depth_retention_ratio: float = Field(
        default=0.28,
        ge=0.05,
        le=1.0,
        description="Scenario depth ratio K_sell vs regular session (policy warning when K_sell < 0.30).",
    )
    order_sizes_usd: list[Annotated[float, Field(gt=0, le=1e7)]] = Field(
        default_factory=lambda: [25.0, 100.0, 250.0, 1000.0, 2500.0, 10000.0]
    )


class RwaSessionSizeResponse(BaseModel):
    symbol: str
    mint: str
    pool_address: str
    venue: str
    clocks: RwaMarketClocks
    ui_multiplier: float
    corporate_action_status: Literal["Synced", "CorporateActionPending"]
    reference_unit_price_usd: float
    dex_mid_price_usd: float
    basis_label: Literal[
        "share_price_basis",
        "etf_market_basis",
        "last_close_divergence",
        "issuer_accrual_basis",
        "bullion_spot_basis",
        "corporate_action_pending",
    ]
    live_nav_premium_bps: Optional[float]
    displayed_divergence_bps: float
    execution_classification: Literal[
        "Modeled session scenario",
        "Non-executable basis (reference closed or primary redemption gated)",
        "Blocked: CorporateActionPending",
    ]
    weekend_liquidity_warning: bool
    depth_source_note: str
    highlight_order_usd: float
    highlight_regular_sale_proceeds_usd: float
    highlight_selected_session_sale_proceeds_usd: float
    size_curve: list[RwaSizeExecutionPoint]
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
    contiguous_cost_ceiling_100bps_usd: float = 0.0
    recommended_max_slippage_guard_bps: int
    curve: list[CapacityPoint]


class CapacityCompareResponse(BaseModel):
    expected_gross_edge_bps: float
    current_solana_slot: Optional[int] = None
    recommended_max_valid_slot: Optional[int] = None
    pools: list[PoolCapacityCurve]
    provenance: list[DataProvenance]


class CollateralHaircutRequest(BaseModel, allow_inf_nan=False):
    symbol: Literal["NVDAx", "AAPLx", "TSLAx", "SPYx", "GLDx", "USDY", "PAXG"] = "NVDAx"
    stress_mode: Literal["NOW_OPEN", "CLOSED_STRESS"] = "CLOSED_STRESS"
    closed_gap_shock_bp: int = Field(default=1000, ge=0, le=5000)
    closed_depth_retention_ratio: float = Field(default=0.28, ge=0.05, le=1.0)
    max_haircut_cap_bp: int = Field(default=1700, ge=100, le=9000)
    cash_buffer_bp: int = Field(default=500, ge=0, le=3000)
    liquidation_bonus_bp: int = Field(default=500, ge=0, le=3000)
    fixed_fee_usd: int = Field(default=0, ge=0, le=500)
    corporate_action_synced: bool = True


class EmpiricalTailAudit(BaseModel):
    completed_windows_n: int
    tail_mass_k_at_95: float
    min_required_tail_mass_k: float
    statistical_tail_gate_passed: bool
    observed_max_gap_bp: Optional[int] = None
    observed_max_path_drop_bp: Optional[int] = None
    empirical_cvar95_path_bp: Optional[int] = None
    note: str


class CollateralGridRow(BaseModel):
    collateral_notional_usd: int
    price_shock_bp: int
    execution_shortfall_bp: Optional[int] = None
    post_shock_fair_value_usd: float
    net_liquidation_proceeds_usd: Optional[float] = None
    implied_haircut_bp: Optional[int] = None
    cash_ceiling_ltv_bp: Optional[int] = None
    keeper_feasible: bool
    policy_ltv_bp: int
    eligibility_state: Literal[
        "ELIGIBLE_SCENARIO",
        "EXCEEDS_HAIRCUT_CAP",
        "INELIGIBLE",
        "UNKNOWN",
    ]
    reason: str


class CollateralComparisonRow(BaseModel):
    label: str
    asset_class: str
    total_reserve_usd: float | None
    payout_side_inventory_usd: float | None
    shortfall_at_1k_bp: Optional[int] = None
    haircut_at_1k_bp: Optional[int] = None
    keeper_at_1k: bool
    policy_ltv_at_1k_bp: int
    safe_grid_capacity_usd: int
    verdict: str


class CollateralHaircutResponse(BaseModel):
    symbol: str
    mint: str
    pool_address: str
    dex_id: str
    token_program: str
    issuer_freeze_authority_present: bool
    evidence_grade: Literal[
        "TAPE_AND_COMPOSITION_PROXY",
        "QUOTE_SNAPSHOT",
        "SIMULATED_FULL_FILL",
        "INSUFFICIENT_COMPOSITION_DATA",
    ]
    stress_mode: str
    input_shock_basis: str = "USER_SCENARIO_INPUT"
    total_pool_reserve_usd: Optional[float] = None
    verified_payout_usdc_inventory_usd: Optional[float] = None
    verified_base_inventory_usd: Optional[float] = None
    effective_stressed_payout_depth_usd: Optional[float] = None
    max_haircut_cap_bp: int
    cash_buffer_bp: int
    liquidation_bonus_bp: int
    keeper_max_tolerable_shortfall_bp: float
    statistical_recommended_ltv_bp: Optional[int] = None
    safe_grid_capacity_usd: int
    capacity_classification: str
    raw_split_invariance_verified: Optional[bool] = None
    raw_split_verification_note: str = ""
    rfc6901_pointers: list[dict[str, str]] = Field(default_factory=list)
    empirical_tail_audit: EmpiricalTailAudit
    grid: list[CollateralGridRow]
    cross_pool_comparison: list[CollateralComparisonRow]
    methodology_disclaimer: str
    provenance: list[DataProvenance]
