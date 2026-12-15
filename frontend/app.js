const esc = value => String(value ?? "—").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));

/* ZeroIllusion DEX Lab v0.3 — Interactive Receipt-to-Veto Terminal Logic */
const SIG_SUCCESS_V1 = "63BJMpiyLrNKF6jFjtGb6XtrhfDGrUPPVmQv8T4J4ALMpwpvQtPzKAWzuZs2hiXWn6ZdXFBJ2N4GLHtWvee4peVJ";
const SIG_FAIL_V1 = "2BSy3mGDaNaAdCvrpid2jrm8NduxvWTxbjd3DTTJg45J7PboXqZ1Hv1B7PsConGCt54TV65HWKttpLBZhY72oJuT";

const state = {
  cohort: [],
  lastBacktest: null,
  connectedWallet: null,
};

const fmtUsd = (v) => {
  const n = Number(v || 0);
  const sign = n < 0 ? "-" : (n > 0 ? "+" : "");
  return `${sign}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
};
const fmtPlainUsd = (v) => `$${Number(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const shortAddr = (a) => (!a || a.length < 12 ? a : `${a.slice(0, 5)}…${a.slice(-4)}`);

async function apiGet(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}
async function apiPost(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function preferLive() {
  return document.getElementById("preferLiveToggle").checked;
}

/* Tabs */
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const target = btn.dataset.tab;
    ["backtest", "autopsy", "capacity"].forEach((t) => {
      document.getElementById(`tab-${esc(t)}`).classList.toggle("hidden", t !== target);
    });
  });
});

/* Stage 1: 1-Lamport v1 Ledger Receipt */
async function runLedgerReceipt(sigOverride) {
  const input = document.getElementById("lrSigInput");
  if (sigOverride) input.value = sigOverride;
  const sig = input.value.trim();
  if (!sig) return;
  try {
    const res = await apiPost("/api/v1/autopsy/ledger-receipt", {
      tx_signature: sig,
      prefer_live_api: preferLive(),
    });
    const badge = document.getElementById("lrStatusBadge");
    const okRes = res.native_residual_lamports === 0;
    const src = res.provenance;
    const sourceLabel = src.snapshot_fallback ? "SNAPSHOT FALLBACK"
      : src.is_cached ? "SNAPSHOT" : `LIVE RPC #${src.rpc_attempts.length}`;
    badge.textContent = `${sourceLabel} · ${res.status} · Residual ${res.native_residual_lamports}L`;
    badge.className = "badge mono " + (
      src.snapshot_fallback || res.status === "FailedOnChain"
        ? "bg-amber-500/20 text-amber-300"
        : okRes
        ? "bg-emerald-500/15 text-emerald-300"
        : "bg-rose-500/20 text-rose-300"
    );
    const rehopLine = res.intermediate_rehops && res.intermediate_rehops.length
      ? res.intermediate_rehops.map(r => `${shortAddr(r.mint)}: ${r.single_hop_raw_amount.toLocaleString()} raw ×${r.hop_transfer_count} hops → ownerNet ${r.owner_net_raw_delta}`).join("; ")
      : "None (single-hop or no transit token account)";
    document.getElementById("lrSummaryBox").innerHTML = `
      <div class="flex justify-between"><span>Slot / Version:</span><span class="text-white">${esc(res.slot)} (v${esc(res.tx_version)})</span></div>
      <div class="flex justify-between"><span>Changed Accts ΣΔ + Fee:</span><span class="text-emerald-300">${res.sum_account_lamport_deltas.toLocaleString()} + ${res.fee_lamports.toLocaleString()} = ${res.native_residual_lamports}</span></div>
      <div class="flex justify-between"><span>Fill Recognized:</span><span class="${res.fill_recognized ? "text-emerald-300" : "text-amber-300"}">${res.fill_recognized ? "Yes (Owner Net)" : "None (Fee Only)"}</span></div>
      <div class="flex justify-between"><span>Decision / MEV Replay:</span><span class="text-slate-400">null (not fabricated)</span></div>
      <div class="text-[11px] text-slate-400 pt-1 border-t border-slate-800">Dedup: ${esc(rehopLine)}</div>
    `;
  } catch (err) {
    document.getElementById("lrStatusBadge").textContent = "UNAVAILABLE";
    document.getElementById("lrSummaryBox").textContent = `Lookup unavailable in current mode: ${err.message || err}`;
  }
}

/* Stage 2: RWA Session x Size */
async function runRwaSessionSize() {
  const symbol = document.getElementById("rwaSymbolSelect").value || "NVDAx";
  const session = document.getElementById("rwaSessionSelect").value || "regular_open";
  const lossBps = Number(document.getElementById("gdLossBps").value || 100);
  const res = await apiPost("/api/v1/rwa/session-size", {
    symbol,
    session,
    highlight_order_usd: 1000.0,
    max_all_in_loss_bps: lossBps,
  });

  const bBadge = document.getElementById("rwaBasisBadge");
  bBadge.textContent = res.basis_label;
  bBadge.className = "badge mono " + (res.live_nav_premium_bps === null ? "bg-amber-500/20 text-amber-300" : "bg-emerald-500/15 text-emerald-300");

  const navText = res.live_nav_premium_bps === null
    ? `Unavailable · Scenario spread ( ${res.displayed_divergence_bps > 0 ? "+" : ""}${res.displayed_divergence_bps} bps)`
    : `${res.live_nav_premium_bps > 0 ? "+" : ""}${res.live_nav_premium_bps} bps`;

  document.getElementById("rwaSummaryBox").innerHTML = `
    <div class="flex justify-between"><span>Clocks (Ref / Redeem / DEX):</span><span class="text-white">${esc(res.clocks.underlying_market_session)} / ${res.clocks.issuer_issue_redeem_window === "eligible_primary_open" ? "Open" : "Gated"} / 24x7</span></div>
    <div class="flex justify-between"><span>Live NAV Premium:</span><span class="${res.live_nav_premium_bps === null ? "text-amber-300" : "text-emerald-300"}">${esc(navText)}</span></div>
    <div class="flex justify-between"><span>$1,000 Regular Sale:</span><span class="text-white">${fmtPlainUsd(res.highlight_regular_sale_proceeds_usd)}</span></div>
    <div class="flex justify-between"><span>$1,000 Selected Session:</span><span class="${res.weekend_liquidity_warning ? "text-amber-300 font-bold" : "text-emerald-300"}">${fmtPlainUsd(res.highlight_selected_session_sale_proceeds_usd)}</span></div>
    <div class="text-[11px] text-slate-400 pt-1 border-t border-slate-800">${esc(res.execution_classification)} · mult=${res.ui_multiplier}x</div>
  `;

  document.getElementById("rwaCurveCaption").textContent =
    `${res.symbol} (${res.venue} pool ${shortAddr(res.pool_address)}) · ${res.depth_source_note}`;
  document.getElementById("rwaSizeTableBody").innerHTML = res.size_curve
    .map(pt => `
      <tr>
        <td class="font-semibold text-white">${fmtPlainUsd(pt.order_size_usd)}</td>
        <td>$${pt.buy_exec_unit_price_usd.toFixed(4)}</td>
        <td>$${pt.sell_exec_unit_price_usd.toFixed(4)}</td>
        <td class="font-semibold text-emerald-300">${fmtPlainUsd(pt.sell_net_proceeds_usd)}</td>
        <td>${pt.sell_impact_plus_fee_bps} bps</td>
        <td class="${pt.sale_vs_reference_bps >= 0 ? "text-emerald-300" : "text-amber-300"}">${pt.sale_vs_reference_bps} bps</td>
        <td><span class="badge ${pt.within_loss_budget ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${esc(pt.presign_action)}</span></td>
      </tr>
    `).join("");
}

/* Stage 3: Pre-Sign Hard-Floor Execution Guard */
async function runGuard(presetName) {
  const body = presetName
    ? { preset_scenario: presetName }
    : {
        preset_scenario: "nvdax_budget_scenario",
        max_all_in_loss_bps: Number(document.getElementById("gdLossBps").value),
        quoted_out_raw: Number(document.getElementById("gdQuoteRaw").value),
        required_tail_buffer_bps: Number(document.getElementById("gdNeedBps").value),
      };
  const res = await apiPost("/api/v1/guard/evaluate", body);
  if (presetName) {
    document.getElementById("gdLossBps").value = res.max_all_in_loss_bps;
    document.getElementById("gdQuoteRaw").value = res.quoted_out_raw;
    document.getElementById("gdNeedBps").value = res.required_tail_buffer_bps;
  }
  const badge = document.getElementById("gdVerdictBadge");
  badge.textContent = res.verdict;
  badge.className = "badge mono " + (res.pass_all_checks ? "bg-emerald-500/20 text-emerald-300" : "bg-rose-500/20 text-rose-300");

  document.getElementById("gdSummaryBox").innerHTML = `
    <div class="flex justify-between"><span>Hard Floor T (raw):</span><span class="text-white font-bold">${res.hard_min_out_raw.toLocaleString()}</span></div>
    <div class="flex justify-between"><span>Budget vs. Needed:</span><span class="${res.remaining_slippage_budget_bps >= res.required_tail_buffer_bps ? "text-emerald-300" : "text-rose-400 font-bold"}">${res.remaining_slippage_budget_bps} bps vs ${res.required_tail_buffer_bps} bps</span></div>
    <div class="flex justify-between"><span>Built minOut / Sim Net:</span><span class="text-slate-200">${res.built_min_out_raw.toLocaleString()} / ${(res.simulated_user_out_raw ?? 0).toLocaleString()}</span></div>
    <div class="text-[11px] text-slate-400 pt-1 border-t border-slate-800">${esc(res.explanation)}</div>
  `;
}

/* Solana Wallet Connect */
document.getElementById("walletBtn").addEventListener("click", async () => {
  const btn = document.getElementById("walletBtn");
  const provider = window.solana || (window.phantom && window.phantom.solana) || window.solflare;
  if (!provider) {
    const manual = prompt("No injected Solana wallet extension detected.\nPaste any public Solana trader address to inspect (no signing required):");
    if (manual && manual.trim().length >= 32) {
      state.connectedWallet = manual.trim();
      document.getElementById("auWalletInput").value = state.connectedWallet;
      btn.textContent = `Inspecting ${shortAddr(state.connectedWallet)}`;
    }
    return;
  }
  try {
    const resp = await provider.connect();
    const pubkey = (resp && resp.publicKey ? resp.publicKey.toString() : provider.publicKey.toString());
    state.connectedWallet = pubkey;
    document.getElementById("auWalletInput").value = pubkey;
    btn.textContent = `Connected: ${shortAddr(pubkey)}`;
    btn.classList.replace("bg-emerald-600", "bg-indigo-600");
  } catch (err) {
    alert(`Wallet connection cancelled: ${err.message || err}`);
  }
});

/* Provenance Modal */
document.getElementById("provenanceBtn").addEventListener("click", async () => {
  const data = await apiGet("/api/v1/provenance");
  document.getElementById("provJsonBox").textContent = JSON.stringify(data, null, 2);
  const m = document.getElementById("provModal");
  m.classList.remove("hidden");
  m.classList.add("flex");
});
document.getElementById("closeProvBtn").addEventListener("click", () => {
  const m = document.getElementById("provModal");
  m.classList.add("hidden");
  m.classList.remove("flex");
});

/* Render Metric Cards */
function renderTrackMetrics(elId, m, highlightDanger) {
  const items = [
    ["Funded PnL", fmtUsd(m.session_reset_net_pnl_usd), m.session_reset_net_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"],
    ["Ex-Top-2 Outlier PnL", fmtUsd(m.outlier_ex_top2_net_pnl_usd), m.outlier_ex_top2_net_pnl_usd >= 0 ? "text-emerald-300" : "text-amber-300"],
    ["Unreset Continuous DD", `${fmtPlainUsd(m.unreset_continuous_max_dd_usd)} (${m.unreset_continuous_max_dd_pct}%)`, highlightDanger && m.unreset_continuous_max_dd_pct > 25 ? "text-rose-400" : "text-slate-200"],
    ["Bootstrap Ruin (95% MC ≤)", `${m.ruin_probability_pct}% (≤${m.ruin_mc_upper_95_pct}%)`, m.ruin_probability_pct > 10 ? "text-rose-400" : "text-emerald-300"],
    ["Trades / Win Rate", `${m.total_trades} (${m.win_rate_pct}%)`, "text-slate-200"],
    ["Cash skips / unresolved", `${m.skipped_capital} / ${m.unresolved_exits}`, "text-amber-300"],
    ["Snapshot distress", `${m.dead_pool_entries} entries`, m.dead_pool_entries > 0 ? "text-rose-400" : "text-emerald-300"],
  ];
  document.getElementById(elId).innerHTML = items
    .map(
      ([lbl, val, cls]) => `
      <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800/90">
        <div class="text-[11px] text-slate-400">${esc(lbl)}</div>
        <div class="mono font-bold text-sm mt-1 ${cls}">${esc(val)}</div>
      </div>`
    )
    .join("");
}

/* Run Backtest Comparison */
async function runBacktest() {
  const payload = {
    initial_capital_usd: Number(document.getElementById("btCapital").value || 1000),
    trade_size_usd: Number(document.getElementById("btClip").value || 250),
    momentum_entry_pct: Number(document.getElementById("btMom").value || 1.2),
    take_profit_pct: Number(document.getElementById("btTp").value || 12),
    stop_loss_pct: Number(document.getElementById("btSl").value || 10),
    landing_latency_slots: Number(document.getElementById("btLatency").value || 2),
    min_reserve_guard_usd: Number(document.getElementById("btReserveGuard").value || 0),
    include_dead_pools: true,
    prefer_live_api: preferLive(),
  };
  const res = await apiPost("/api/v1/backtest/compare", payload);
  state.lastBacktest = res;

  document.getElementById("btResBadge").textContent = `Resolution: ${res.candle_resolution_sec || "mixed "}s · closed-bar verified`;
  document.getElementById("btHeadline").innerHTML =
    `Evaluated <strong class="mono text-white">${esc(res.cohort_size)}</strong> Solana pools (<strong class="mono text-rose-300">${esc(res.dead_or_distressed_pools_count)}</strong> collapsed/distressed included). ` +
    `Baseline yields <strong class="mono text-sky-300">${esc(fmtUsd(res.naive_metrics.session_reset_net_pnl_usd))}</strong> while this stress scenario yields <strong class="mono ${res.reality_metrics.session_reset_net_pnl_usd >= 0 ? "text-emerald-300" : "text-rose-400"}">${esc(fmtUsd(res.reality_metrics.session_reset_net_pnl_usd))}</strong>.`;

  document.getElementById("coverage").textContent = res.coverage
    .map(x => x.name + " · " + (x.excluded || (x.bars + " bars at " + x.seconds + "s · max gap " + x.max_gap_sec + "s · rejected lookback/landing " + x.lookback_gaps + "/" + x.landing_gaps + " · " + x.sha16)))
    .join("\n");
  renderTrackMetrics("naiveMetricsGrid", res.naive_metrics, false);
  renderTrackMetrics("realityMetricsGrid", res.reality_metrics, true);

  if (res.shapley_4factor) {
    const sh = res.shapley_4factor;
    document.getElementById("shapleyCheckBadge").textContent =
      `Σφ = ${fmtPlainUsd(sh.shapley_sum_check_usd)} · Err $${sh.identity_residual_usd.toFixed(6)}`;
    const shItems = [
      ["φ1. Cohort Expansion (Dead/Distressed)", sh.dead_pool_expansion_shapley_usd, "bg-amber-500"],
      ["φ2. Slot Landing Delay", sh.slot_landing_delay_shapley_usd, "bg-sky-500"],
      ["φ3. Bidirectional Pool Depth Impact", sh.pool_depth_impact_shapley_usd, "bg-rose-500"],
      ["φ4. DEX + Priority + Failed-Tx Fees", sh.fees_and_failed_tx_shapley_usd, "bg-purple-500"],
      ["Policy Axis: Min-Reserve Guard Effect", sh.reserve_guard_policy_effect_usd, "bg-emerald-500"],
    ];
    const shMax = Math.max(1, ...shItems.map(x => Math.abs(x[1])));
    document.getElementById("shapleyBars").innerHTML = shItems
      .map(([name, val, col]) => {
        const pct = Math.min(100, Math.max(2, (Math.abs(val) / shMax) * 100));
        return `
          <div>
            <div class="flex justify-between text-xs mb-1">
              <span class="text-slate-300">${esc(name)}</span>
              <span class="mono font-semibold text-slate-200">${esc(fmtUsd(-val))}</span>
            </div>
            <div class="w-full h-2.5 bg-slate-900 rounded-full overflow-hidden">
              <div class="h-full ${col}" style="width:${pct}%"></div>
            </div>
          </div>`;
      })
      .join("");
  }

  const d = res.illusion_decomposition;
  document.getElementById("totalGapBadge").textContent = `Total Gap: ${fmtPlainUsd(d.total_illusion_gap_usd)} (${d.total_illusion_gap_pct}%)`;
  const factors = [
    ["1. Selected sample expansion", d.survivorship_bias_gap_usd, "bg-amber-500"],
    ["2. Delayed bar landing", d.landing_latency_gap_usd, "bg-sky-500"],
    ["3. Reserve filter", d.reserve_guard_gap_usd, "bg-indigo-500"],
    ["4. CPMM Pool Reserve-Depth Slippage", d.cpmm_depth_slippage_gap_usd, "bg-rose-500"],
    ["5. DEX Fees, Priority Fees & Failed-Tx Drag", d.fee_and_failed_tx_gap_usd, "bg-purple-500"],
  ];
  const maxAbs = Math.max(1, ...factors.map((f) => Math.abs(f[1])));
  document.getElementById("illusionBars").innerHTML = factors
    .map(([name, val, color]) => {
      const pct = Math.min(100, Math.max(2, (Math.abs(val) / maxAbs) * 100));
      return `
        <div>
          <div class="flex justify-between text-xs mb-1">
            <span class="text-slate-300">${esc(name)}</span>
            <span class="mono font-semibold text-slate-200">${esc(fmtPlainUsd(val))}</span>
          </div>
          <div class="w-full h-2.5 bg-slate-900 rounded-full overflow-hidden">
            <div class="h-full ${color}" style="width:${pct}%"></div>
          </div>
        </div>`;
    })
    .join("");

  document.getElementById("btTradesBody").innerHTML = res.sample_trades
    .map(
      (t) => `
      <tr class="cursor-pointer" data-pool="${esc(t.pool_address)}">
        <td class="font-semibold text-white">${esc(t.pool_name)}</td>
        <td><span class="badge ${t.survival_status === "active" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${esc(t.survival_status)}</span></td>
        <td class="text-slate-400">${esc(new Date(t.signal_ts * 1000).toISOString().slice(11, 19))}</td>
        <td class="${t.naive_pnl_usd >= 0 ? "text-sky-300" : "text-slate-400"}">${t.naive_pnl_usd === null ? "—" : esc(fmtUsd(t.naive_pnl_usd))}</td>
        <td class="${t.reality_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"} font-semibold">${esc(fmtUsd(t.reality_pnl_usd))}</td>
        <td>${esc(t.entry_impact_bps)} bps</td>
        <td>${esc(t.exit_impact_bps)} bps</td>
        <td>${esc(t.latency_drift_bps)} bps</td>
        <td>${esc(t.exit_reason_reality)}</td>
      </tr>`
    )
    .join("");
}

window.jumpToPoolAutopsy = (poolAddr) => {
  document.getElementById("auPoolSelect").value = poolAddr;
  document.querySelector('[data-tab="autopsy"]').click();
  runAutopsy();
};

/* Run Wallet & MEV Autopsy */
async function runAutopsy() {
  const poolAddr = document.getElementById("auPoolSelect").value || null;
  const wallet = document.getElementById("auWalletInput").value.trim() || null;
  const tx = document.getElementById("auTxInput").value.trim() || null;
  const res = await apiPost("/api/v1/autopsy/analyze", {
    pool_address: poolAddr,
    wallet_address: wallet,
    tx_signature: tx,
    max_swaps: 30,
    prefer_live_api: preferLive(),
  });

  const vc = document.getElementById("auVerdictCard");
  vc.className = "card p-5 border-l-4 " + (
    res.verdict === "REVIEW_SLOT_PATTERN"
      ? "border-l-rose-500"
      : res.verdict === "NO_PATTERN_OBSERVED" || res.verdict === "LEDGER_RECONCILED_NO_TAPE_ROW"
      ? "border-l-emerald-500"
      : "border-l-amber-500"
  );
  document.getElementById("auVerdictTitle").textContent = res.verdict;
  document.getElementById("auRecommendation").textContent =
    `${res.recommendation} Join=${res.join_mode} · Pool ${shortAddr(res.pool_address)} · ${res.tape_start || "unknown"} to ${res.tape_end || "unknown"} · matched ${res.matched_count}, unpriced ${res.unpriced_count}`;
  document.getElementById("auSummaryStats").innerHTML = `
    <div><div class="text-[11px] text-slate-400">Swaps Audited</div><div class="font-bold text-white">${esc(res.analyzed_swaps_count)}</div></div>
    <div><div class="text-[11px] text-slate-400">Swap Volume</div><div class="font-bold text-white">${esc(fmtPlainUsd(res.total_volume_usd))}</div></div>
    <div><div class="text-[11px] text-slate-400">Hidden Cost</div><div class="font-bold text-amber-300">${esc(fmtPlainUsd(res.total_hidden_cost_usd))} (${esc(res.weighted_avg_cost_bps)} bps)</div></div>
    <div><div class="text-[11px] text-slate-400">Pattern leads</div><div class="font-bold ${res.pattern_count > 0 ? "text-rose-400" : "text-emerald-300"}">${esc(res.pattern_count)}</div></div>
  `;

  if (res.tape_proxy_depth) {
    const tp = res.tape_proxy_depth;
    const buyStr = tp.buy_effective_depth_usd ? fmtPlainUsd(tp.buy_effective_depth_usd) : "Inconclusive (CI crosses 0)";
    const sellStr = tp.sell_effective_depth_usd ? fmtPlainUsd(tp.sell_effective_depth_usd) : "Inconclusive (CI crosses 0)";
    document.getElementById("auTapeProxyBox").textContent =
      `Effective Local Depth [${tp.estimator_grade}] · Independent Slots: ${tp.independent_slots} · Buy Depth: ${buyStr} (n=${tp.buy_obs_count}) · Sell Depth: ${sellStr} (n=${tp.sell_obs_count})`;
  }

  const tot = Math.max(0.0001, res.cpmm_depth_share_usd + res.latency_drift_share_usd + res.unexplained_usd);
  const pDepth = ((res.cpmm_depth_share_usd / tot) * 100).toFixed(1);
  const pLat = ((res.latency_drift_share_usd / tot) * 100).toFixed(1);
  const pMev = ((res.unexplained_usd / tot) * 100).toFixed(1);
  document.getElementById("auStackedBar").innerHTML = `
    <div class="flex justify-between text-xs text-slate-300 mb-1 mono">
      <span>1. Modeled depth: ${esc(fmtPlainUsd(res.cpmm_depth_share_usd))} (${pDepth}%)</span>
      <span>2. Slot Latency Drift: ${esc(fmtPlainUsd(res.latency_drift_share_usd))} (${pLat}%)</span>
      <span class="text-rose-300">3. Unexplained: ${esc(fmtPlainUsd(res.unexplained_usd))} (${pMev}%)</span>
    </div>
    <div class="w-full h-3 bg-slate-900 rounded-full overflow-hidden flex">
      <div class="bg-emerald-500 h-full" style="width:${pDepth}%"></div>
      <div class="bg-sky-500 h-full" style="width:${pLat}%"></div>
      <div class="bg-rose-500 h-full" style="width:${pMev}%"></div>
    </div>
  `;

  document.getElementById("auSwapsBody").innerHTML = res.swaps
    .map((s) => {
      const pBadge =
        s.same_slot_pattern === "possible_sandwich"
          ? '<span class="badge bg-rose-500/20 text-rose-300 border border-rose-500/40">POSSIBLE SANDWICH</span>'
          : s.same_slot_pattern === "same_direction_cluster"
          ? '<span class="badge bg-amber-500/20 text-amber-300 border border-amber-500/40">SAME-DIRECTION CLUSTER</span>'
          : '<span class="badge bg-slate-800 text-slate-400">no_pattern</span>';
      return `
        <tr>
          <td class="text-indigo-300">${esc(s.slot)}</td>
          <td class="${s.side === "buy" ? "text-emerald-400" : "text-amber-300"} uppercase font-bold">${esc(s.side)}</td>
          <td><button class="underline decoration-dotted text-slate-300 hover:text-white" data-wallet="${esc(s.wallet_address)}">${esc(shortAddr(s.wallet_address))}</button></td>
          <td>${esc(fmtPlainUsd(s.volume_usd))}</td>
          <td class="text-slate-300">${s.signed_log_cost_bps === null ? "—" : esc(s.signed_log_cost_bps) + " bps"}</td>
          <td class="font-semibold text-white">${esc(s.total_execution_cost_bps)} bps</td>
          <td>${esc(s.pure_cpmm_depth_impact_bps)} bps</td>
          <td>${esc(s.landing_latency_drift_bps)} bps</td>
          <td class="${s.unexplained_bps > 0 ? "text-rose-400 font-bold" : "text-slate-500"}">${esc(s.unexplained_bps)} bps</td>
          <td>${pBadge}${s.rpc_verified_fee_lamports ? ` <span class="text-[10px] text-emerald-300">RPC:${esc(s.rpc_verified_fee_lamports)}L</span>` : ""}</td>
        </tr>`;
    })
    .join("");
}

window.filterWallet = (w) => {
  document.getElementById("auPoolSelect").value = "";
  document.getElementById("auWalletInput").value = w;
  runAutopsy();
};

/* Run Cross-Asset Capacity Sizer */
async function runCapacity() {
  const res = await apiPost("/api/v1/capacity/compare", {
    expected_gross_edge_bps: Number(document.getElementById("capEdgeBps").value || 300),
    landing_latency_slots: Number(document.getElementById("capLatency").value || 2),
    prefer_live_api: preferLive(),
  });

  document.getElementById("capTableBody").innerHTML = res.pools
    .map(
      (p) => `
      <tr>
        <td class="font-semibold text-white">${esc(p.pool_name)}</td>
        <td><span class="badge ${p.asset_class.includes("rwa") ? "bg-emerald-500/20 text-emerald-300" : p.asset_class.includes("established") ? "bg-sky-500/20 text-sky-300" : "bg-slate-800 text-slate-300"}">${esc(p.asset_class)}</span></td>
        <td>${esc(fmtPlainUsd(p.reserve_in_usd))}</td>
        <td class="text-sky-300 font-semibold">${p.contiguous_cost_ceiling_100bps_usd > 0 ? esc(fmtPlainUsd(p.contiguous_cost_ceiling_100bps_usd)) : "Below $25"}</td>
        <td class="text-emerald-400 font-bold">${esc(fmtPlainUsd(p.optimal_clip_usd))}</td>
        <td>${esc(fmtUsd(p.max_net_profit_per_trade_usd))}</td>
        <td class="font-semibold">${esc(fmtPlainUsd(p.breakeven_capacity_ceiling_usd))}</td>
      </tr>`
    )
    .join("");

  const colors = ["#10b981", "#38bdf8", "#f59e0b", "#f43f5e", "#a855f7", "#eab308", "#94a3b8"];
  const W = 860, H = 260, padL = 65, padR = 170, padT = 20, padB = 38;
  const allPts = res.pools.flatMap((p) => p.curve.map((c) => c.expected_net_profit_usd));
  const yMax = Math.max(10, ...allPts);
  const yMin = Math.min(-50, ...allPts);
  const sizes = res.pools[0] ? res.pools[0].curve.map((c) => c.trade_size_usd) : [25, 10000];
  const xPos = (i) => padL + (i / Math.max(1, sizes.length - 1)) * (W - padL - padR);
  const yPos = (v) => {
    const clamped = Math.max(yMin, Math.min(yMax, v));
    return padT + ((yMax - clamped) / Math.max(1, yMax - yMin)) * (H - padT - padB);
  };
  const zeroY = yPos(0);

  let linesSvg = `<line x1="${padL}" y1="${zeroY}" x2="${W - padR}" y2="${zeroY}" stroke="#475569" stroke-dasharray="4 3" />`;
  sizes.forEach((sz, idx) => {
    const x = xPos(idx);
    linesSvg += `<text x="${x}" y="${H - 12}" fill="#94a3b8" font-size="10" text-anchor="middle">$${sz >= 1000 ? sz / 1000 + "k" : sz}</text>`;
  });

  res.pools.forEach((p, pIdx) => {
    const col = colors[pIdx % colors.length];
    const d = p.curve
      .map((c, idx) => `${idx === 0 ? "M" : "L"}${xPos(idx).toFixed(1)},${yPos(c.expected_net_profit_usd).toFixed(1)}`)
      .join(" ");
    linesSvg += `<path d="${d}" fill="none" stroke="${col}" stroke-width="2.2" />`;
    linesSvg += `<text x="${W - padR + 10}" y="${padT + 14 + pIdx * 20}" fill="${col}" font-size="11" font-weight="600">${esc(p.pool_name.slice(0, 18))}</text>`;
  });

  document.getElementById("capSvgContainer").innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" class="w-full max-w-4xl mono bg-[#080c14] rounded-lg border border-slate-800">
      <text x="${padL - 8}" y="${padT + 8}" fill="#10b981" font-size="10" text-anchor="end">+${yMax.toFixed(0)}$</text>
      <text x="${padL - 8}" y="${zeroY + 3}" fill="#94a3b8" font-size="10" text-anchor="end">$0</text>
      <text x="${padL - 8}" y="${H - padB}" fill="#f43f5e" font-size="10" text-anchor="end">${yMin.toFixed(0)}$</text>
      ${linesSvg}
    </svg>`;
}

/* Export JSON */
document.getElementById("exportBtJsonBtn").addEventListener("click", () => {
  if (!state.lastBacktest) return;
  const blob = new Blob([JSON.stringify(state.lastBacktest, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "zero_illusion_backtest_audit.json";
  a.click();
});

document.getElementById("runBacktestBtn").addEventListener("click", runBacktest);
document.getElementById("btReserveGuard").addEventListener("change", runBacktest);
document.getElementById("runAutopsyBtn").addEventListener("click", runAutopsy);
document.getElementById("clearAutopsyFilterBtn").addEventListener("click", () => {
  document.getElementById("auWalletInput").value = "";
  document.getElementById("auTxInput").value = "";
  runAutopsy();
});
document.getElementById("runCapacityBtn").addEventListener("click", runCapacity);

document.getElementById("lrPresetSuccessBtn").addEventListener("click", () => runLedgerReceipt(SIG_SUCCESS_V1));
document.getElementById("lrPresetFailBtn").addEventListener("click", () => runLedgerReceipt(SIG_FAIL_V1));
document.getElementById("lrVerifyBtn").addEventListener("click", () => runLedgerReceipt());

document.getElementById("rwaSymbolSelect").addEventListener("change", runRwaSessionSize);
document.getElementById("rwaSessionSelect").addEventListener("change", runRwaSessionSize);

document.getElementById("gdEvalBtn").addEventListener("click", () => runGuard(null));
document.querySelectorAll(".gd-preset").forEach((btn) => {
  btn.addEventListener("click", () => runGuard(btn.dataset.preset));
});

/* v0.4.0: Liquidation-Adjusted Collateral Haircut & Keeper Feasibility */
async function runCollateralHaircut() {
  const symbol = document.getElementById("chSymbolSelect").value || "NVDAx";
  const stressMode = document.getElementById("chModeSelect").value || "CLOSED_STRESS";
  const shockBp = Number(document.getElementById("chShockBp").value || 1000);
  const capBp = Number(document.getElementById("chHaircutCapBp").value || 1700);
  document.getElementById("chCapLabel").textContent = `${capBp.toLocaleString()} bp (${(capBp / 100).toFixed(0)}%)`;

  const res = await apiPost("/api/v1/rwa/collateral-haircut", {
    symbol,
    stress_mode: stressMode,
    closed_gap_shock_bp: shockBp,
    max_haircut_cap_bp: capBp,
  });

  document.getElementById("chSummaryBar").innerHTML = `
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Total Reserve vs. USDC Payout Side</div>
      <div class="font-bold text-white mt-1">${res.total_pool_reserve_usd !== null ? fmtPlainUsd(res.total_pool_reserve_usd) : "UNKNOWN"} / <span class="text-emerald-300">${res.verified_payout_usdc_inventory_usd !== null ? fmtPlainUsd(res.verified_payout_usdc_inventory_usd) : "UNKNOWN"}</span></div>
    </div>
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Stressed Payout Depth (${esc(res.stress_mode)} · Scenario Input)</div>
      <div class="font-bold text-amber-300 mt-1">${res.effective_stressed_payout_depth_usd !== null ? fmtPlainUsd(res.effective_stressed_payout_depth_usd) : "UNKNOWN"}</div>
    </div>
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Keeper Max Tolerable Shortfall</div>
      <div class="font-bold text-sky-300 mt-1">${res.keeper_max_tolerable_shortfall_bp} bp (at ${res.liquidation_bonus_bp} bp bonus)</div>
    </div>
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Approved Prefix Grid Capacity</div>
      <div class="font-bold ${res.safe_grid_capacity_usd > 0 ? "text-emerald-300" : "text-rose-400"} mt-1">${fmtPlainUsd(res.safe_grid_capacity_usd)} (${esc(res.capacity_classification)})</div>
    </div>
  `;

  const ta = res.empirical_tail_audit;
  document.getElementById("chTailAuditNote").textContent =
    `User-Input Scenario Shock Basis (${res.input_shock_basis}) · Empirical Tail Gate: n=${ta.completed_windows_n} non-regular closures · max observed path drop=${ta.observed_max_path_drop_bp ?? "N/A"} bp · statistical_recommended_ltv=${res.statistical_recommended_ltv_bp ?? "null"} · raw_split_verified=${res.raw_split_invariance_verified ?? "null (unpaired)"} · ${ta.note}`;

  const chXray = document.querySelector('[data-xray="collateral-haircut"] .xray-trace');
  if (chXray && Array.isArray(res.rfc6901_pointers) && res.rfc6901_pointers.length > 0) {
    chXray.textContent = [
      `[X-RAY] ZeroIllusion · Dynamic Provenance for ${res.symbol} (${res.mint})`,
      ...res.rfc6901_pointers.map(
        p => `  -> ${p.endpoint_path} | JSON Pointer: ${p.pointer} | SHA16: ${p.doc_sha256_16}`
      ),
    ].join("\n");
  }

  document.getElementById("chGridBody").innerHTML = res.grid
    .map(r => `
      <tr>
        <td class="font-semibold text-white">${fmtPlainUsd(r.collateral_notional_usd)}</td>
        <td>${r.price_shock_bp} bp</td>
        <td>${r.execution_shortfall_bp ?? "null"} bp</td>
        <td class="text-emerald-300">${r.net_liquidation_proceeds_usd !== null ? fmtPlainUsd(r.net_liquidation_proceeds_usd) : "null"}</td>
        <td class="font-semibold ${r.implied_haircut_bp !== null && r.implied_haircut_bp <= res.max_haircut_cap_bp ? "text-emerald-300" : "text-amber-300"}">${r.implied_haircut_bp ?? "null"} bp</td>
        <td>${r.cash_ceiling_ltv_bp !== null ? `${(r.cash_ceiling_ltv_bp / 100).toFixed(2)}% (${r.cash_ceiling_ltv_bp} bp)` : "null"}</td>
        <td><span class="badge ${r.keeper_feasible ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${r.keeper_feasible ? "PASS" : "FAIL"}</span></td>
        <td><span class="badge ${r.eligibility_state === "ELIGIBLE_SCENARIO" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${(r.policy_ltv_bp / 100).toFixed(2)}% · ${esc(r.eligibility_state)}</span></td>
      </tr>
    `).join("");

  document.getElementById("chCompareBody").innerHTML = res.cross_pool_comparison
    .map(c => `
      <tr>
        <td class="font-semibold text-white">${esc(c.label)}</td>
        <td>${c.total_reserve_usd == null ? "UNKNOWN" : fmtPlainUsd(c.total_reserve_usd)}</td>
        <td>${c.payout_side_inventory_usd == null ? "UNKNOWN" : fmtPlainUsd(c.payout_side_inventory_usd)}</td>
        <td>${c.shortfall_at_1k_bp ?? "null"} bp</td>
        <td><span class="badge ${c.keeper_at_1k ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${c.keeper_at_1k ? "PASS" : "FAIL"}</span></td>
        <td class="${c.policy_ltv_at_1k_bp > 0 ? "text-emerald-300" : "text-rose-400"}">${(c.policy_ltv_at_1k_bp / 100).toFixed(2)}%</td>
        <td><span class="badge ${c.safe_grid_capacity_usd > 0 ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${fmtPlainUsd(c.safe_grid_capacity_usd)} · ${esc(c.verdict)}</span></td>
      </tr>
    `).join("");
}

document.getElementById("runCollateralBtn").addEventListener("click", runCollateralHaircut);
document.getElementById("chSymbolSelect").addEventListener("change", runCollateralHaircut);
document.getElementById("chModeSelect").addEventListener("change", runCollateralHaircut);
document.getElementById("chHaircutCapBp").addEventListener("input", runCollateralHaircut);

/* Show the API (X-Ray) Overlay */
async function setupXray() {
  const btn = document.getElementById("xrayBtn");
  if (!btn) return;
  try {
    const map = await apiGet("/static/xray.json");
    const panels = [...document.querySelectorAll("[data-xray]")];
    for (const el of panels) {
      const item = map[el.dataset.xray];
      const box = el.querySelector(".xray-trace");
      if (!box) continue;
      box.textContent = item
        ? [
            `[X-RAY] ${item.title}`,
            `Why: ${item.why}`,
            ...item.calls.map(c => `  -> ${c.path} | JSON Pointer: ${c.pointer} | Docs: ${c.docs}`),
          ].join("\n")
        : "X-Ray mapping unavailable";
    }
    btn.addEventListener("click", () => {
      const on = btn.getAttribute("aria-pressed") !== "true";
      btn.setAttribute("aria-pressed", String(on));
      btn.textContent = on ? "Hide the API (X-Ray ON)" : "Show the API (X-Ray)";
      for (const el of panels) {
        const box = el.querySelector(".xray-trace");
        if (box) box.classList.toggle("hidden", !on);
      }
    });
  } catch (_e) {
    btn.classList.add("hidden");
  }
}

/* Bootstrap */
(async function init() {
  try {
    await setupXray();
    const h = await apiGet("/api/v1/health?check_live_rpc=false");
    const snapTs = (h.verified_snapshot_captured_at_utc || "").slice(0, 19);
    document.getElementById("tierBadge").textContent = preferLive()
      ? `Live · ${h.active_coingecko_tier}`
      : `Replay · ${snapTs}Z`;
    document.getElementById("slotBadge").textContent = `Solana Slot: ${h.current_solana_slot ? h.current_solana_slot.toLocaleString() : "Snapshot Mode"}`;

    const cohort = await apiGet("/api/v1/cohort");
    state.cohort = cohort;
    document.getElementById("auPoolSelect").innerHTML =
      `<option value="">Auto-discover pool (or top cohort)</option>` +
      cohort
        .map((p) => `<option value="${esc(p.pool_address)}">${esc(p.name)} ($${Math.round(p.reserve_in_usd).toLocaleString()} · ${esc(p.survival_status)})</option>`)
        .join("");

    await Promise.all([
      runLedgerReceipt(SIG_SUCCESS_V1),
      runRwaSessionSize(),
      runGuard("nvdax_1000_veto_insufficient_buffer"),
      runBacktest(),
      runAutopsy(),
      runCapacity(),
      runCollateralHaircut(),
    ]);
  } catch (err) {
    document.getElementById("btHeadline").textContent = `Startup error: ${err.message || err}`;
  }
})();

document.addEventListener("click", e => {
  const node = e.target.closest("[data-wallet],[data-pool]");
  if (node?.dataset.wallet) filterWallet(node.dataset.wallet);
  if (node?.dataset.pool) jumpToPoolAutopsy(node.dataset.pool);
});
