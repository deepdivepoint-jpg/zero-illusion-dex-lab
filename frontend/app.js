const esc = (value) =>
  String(value ?? "—").replace(
    /[&<>"']/g,
    (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch])
  );

const SIG_SUCCESS_V1 = "63BJMpiyLrNKF6jFjtGb6XtrhfDGrUPPVmQv8T4J4ALMpwpvQtPzKAWzuZs2hiXWn6ZdXFBJ2N4GLHtWvee4peVJ";
const SIG_FAIL_V1 = "2BSy3mGDaNaAdCvrpid2jrm8NduxvWTxbjd3DTTJg45J7PboXqZ1Hv1B7PsConGCt54TV65HWKttpLBZhY72oJuT";

const state = {
  cohort: [],
  lastBacktest: null,
  connectedWallet: null,
};

const fmtUsd = (v) => {
  const n = Number(v || 0);
  const sign = n < 0 ? "-" : n > 0 ? "+" : "";
  return `${sign}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
};
const fmtPlainUsd = (v) =>
  `$${Number(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const fmtCompactUsd = (v) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "Unknown";
  const n = Number(v);
  if (Math.abs(n) >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
  if (Math.abs(n) >= 10_000) return `$${(n / 1_000).toFixed(1)}K`;
  return fmtPlainUsd(n);
};
const shortAddr = (a) => (!a || a.length < 12 ? a : `${a.slice(0, 5)}…${a.slice(-4)}`);

const VERIFIED_RWA_PREFIXES = ["NVDAX", "AAPLX", "TSLAX", "SPYX", "GLDX", "USDY", "PAXG"];

const isCanonicalRwaPool = (c, poolName = "") => {
  const s = String(c || "").toLowerCase();
  if (s === "verified_rwa") return true;
  if (!s.includes("rwa") || s.includes("non_rwa")) return false;
  const baseSym = String(poolName || "").split("/")[0].trim().toUpperCase();
  return VERIFIED_RWA_PREFIXES.includes(baseSym);
};

const humanAssetClass = (c, poolName = "") => {
  const s = String(c || "").toLowerCase();
  if (s.includes("non_rwa") || s.includes("custom")) return "Custom Quote";
  if (isCanonicalRwaPool(c, poolName)) return "Verified RWA";
  if (s.includes("reference") || s.includes("rwa")) return "Reference Pair";
  if (s.includes("established")) return "Liquid DEX";
  return "Long-Tail Meme";
};

const humanEligibility = (code, ltvPct) => {
  if (code === "ELIGIBLE_SCENARIO") return `${ltvPct}% LTV`;
  if (code === "EXCEEDS_HAIRCUT_CAP") return "0% (Cap)";
  if (code === "INELIGIBLE_KEEPER_FAIL") return "0% (No Keeper)";
  if (code === "INSUFFICIENT_COMPOSITION_DATA") return "0% (No Depth)";
  return `${ltvPct}% LTV`;
};

const humanCapacityCap = (code, usd) => {
  if (usd > 0) return `Up to ${fmtCompactUsd(usd)}`;
  if (String(code).includes("KEEPER")) return "$0 (No Keeper)";
  if (String(code).includes("COMPOSITION")) return "$0 (No Depth)";
  return "$0 (Blocked)";
};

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

/* Card 1: 1-Lamport Solana Swap Receipt */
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
    const sourceLabel = src.snapshot_fallback
      ? "Snapshot Fallback"
      : src.is_cached
      ? "Pinned Snapshot"
      : `Live RPC #${src.rpc_attempts.length}`;
    const isFail = res.status === "FailedOnChain";
    badge.textContent = isFail ? `${sourceLabel} · Reverted (0L Err)` : `${sourceLabel} · 0-Lamport Exact`;
    badge.className =
      "badge " +
      (isFail
        ? "bg-amber-500/20 text-amber-300 border border-amber-500/30"
        : okRes
        ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
        : "bg-rose-500/20 text-rose-300 border border-rose-500/30");

    const hopsCount = (res.intermediate_rehops || []).reduce((acc, r) => acc + (r.hop_transfer_count || 0), 0);
    const feeSol = (res.fee_lamports / 1e9).toFixed(6);

    document.getElementById("lrSummaryBox").innerHTML = `
      <div class="flex justify-between"><span>Finalized Slot:</span><span class="mono text-white font-semibold">${Number(res.slot).toLocaleString()} (v${esc(res.tx_version)})</span></div>
      <div class="flex justify-between"><span>Swap Outcome:</span><span class="font-semibold ${res.fill_recognized ? "text-emerald-300" : "text-amber-300"}">${res.fill_recognized ? "Executed Fill" : "Reverted (Fee Burn Only)"}</span></div>
      <div class="flex justify-between"><span>Network Fee / Error:</span><span class="mono text-slate-200">${feeSol} SOL · <strong class="text-emerald-300">${res.native_residual_lamports}L residual</strong></span></div>
      <div class="flex justify-between text-[11px] text-slate-400 pt-1 border-t border-slate-800">
        <span>Routing Dedup: ${hopsCount > 0 ? `${hopsCount} transit hops stripped` : "Direct swap"}</span>
        <span>Pre-quote: Not fabricated</span>
      </div>
    `;
  } catch (err) {
    document.getElementById("lrStatusBadge").textContent = "Unavailable";
    document.getElementById("lrSummaryBox").textContent = `Lookup unavailable: ${err.message || err}`;
  }
}

/* Card 2: RWA Session x Size */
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
  const isClosed = res.live_nav_premium_bps === null;
  bBadge.textContent = isClosed ? "Underlying Closed" : "Market Open";
  bBadge.className =
    "badge " +
    (isClosed
      ? "bg-amber-500/20 text-amber-300 border border-amber-500/30"
      : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30");

  const navText = isClosed
    ? `Suppressed (Last close ${res.displayed_divergence_bps > 0 ? "+" : ""}${res.displayed_divergence_bps} bps)`
    : `${res.live_nav_premium_bps > 0 ? "+" : ""}${res.live_nav_premium_bps} bps`;

  document.getElementById("rwaSummaryBox").innerHTML = `
    <div class="flex justify-between"><span>Market Status:</span><span class="text-white font-semibold">${isClosed ? "Off-Hours · 24/7 DEX Only" : "NYSE/Primary Open · 24/7 DEX"}</span></div>
    <div class="flex justify-between"><span>Live NAV Spread:</span><span class="mono ${isClosed ? "text-amber-300" : "text-emerald-300"}">${esc(navText)}</span></div>
    <div class="flex justify-between"><span>$1,000 Regular Exit:</span><span class="mono text-white">${fmtPlainUsd(res.highlight_regular_sale_proceeds_usd)}</span></div>
    <div class="flex justify-between"><span>$1,000 Selected Exit:</span><span class="mono font-semibold ${res.weekend_liquidity_warning ? "text-amber-300" : "text-emerald-300"}">${fmtPlainUsd(res.highlight_selected_session_sale_proceeds_usd)}</span></div>
  `;

  document.getElementById("rwaCurveCaption").textContent =
    `${res.symbol} (${res.venue} pool ${shortAddr(res.pool_address)}) · ${res.depth_source_note}`;
  document.getElementById("rwaSizeTableBody").innerHTML = res.size_curve
    .map(
      (pt) => `
      <tr>
        <td class="font-semibold text-white">${fmtPlainUsd(pt.order_size_usd)}</td>
        <td>$${pt.buy_exec_unit_price_usd.toFixed(2)}</td>
        <td>$${pt.sell_exec_unit_price_usd.toFixed(2)}</td>
        <td class="font-semibold text-emerald-300">${fmtPlainUsd(pt.sell_net_proceeds_usd)}</td>
        <td>${pt.sell_impact_plus_fee_bps} bps</td>
        <td class="${pt.sale_vs_reference_bps >= 0 ? "text-emerald-300" : "text-amber-300"}">${pt.sale_vs_reference_bps} bps</td>
        <td><span class="badge ${pt.within_loss_budget ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${pt.within_loss_budget ? "Within Budget" : "Blocked (>Budget)"}</span></td>
      </tr>`
    )
    .join("");
}

/* Card 3: Pre-Sign Hard-Floor Guard */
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
  badge.textContent = res.pass_all_checks ? "Approved (Read-Only)" : "Blocked · No Signature";
  badge.className =
    "badge " +
    (res.pass_all_checks
      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
      : "bg-rose-500/20 text-rose-300 border border-rose-500/30");

  const floorUsd = (res.hard_min_out_raw / 1000).toFixed(2);
  const quoteUsd = (res.quoted_out_raw / 1000).toFixed(2);

  document.getElementById("gdSummaryBox").innerHTML = `
    <div class="flex justify-between"><span>Quoted Payout:</span><span class="mono text-white font-semibold">$${quoteUsd} USDC</span></div>
    <div class="flex justify-between"><span>Hard Minimum Floor:</span><span class="mono text-white">$${floorUsd} USDC</span></div>
    <div class="flex justify-between"><span>Slippage Buffer:</span><span class="mono font-bold ${res.remaining_slippage_budget_bps >= res.required_tail_buffer_bps ? "text-emerald-300" : "text-rose-400"}">${res.remaining_slippage_budget_bps} bps left (${res.required_tail_buffer_bps} bps req)</span></div>
    <div class="text-[11px] text-slate-400 pt-1 border-t border-slate-800">${res.pass_all_checks ? "Sufficient buffer above user hard floor." : "Blocked: refuses to widen slippage below user floor."}</div>
  `;
}

/* Wallet Inspect */
document.getElementById("walletBtn").addEventListener("click", async () => {
  const btn = document.getElementById("walletBtn");
  const provider = window.solana || (window.phantom && window.phantom.solana) || window.solflare;
  if (!provider) {
    const manual = prompt("Paste any public Solana wallet address to inspect swaps (read-only, no signing):");
    if (manual && manual.trim().length >= 32) {
      state.connectedWallet = manual.trim();
      document.getElementById("auWalletInput").value = state.connectedWallet;
      btn.textContent = `Wallet: ${shortAddr(state.connectedWallet)}`;
      document.querySelector('[data-tab="autopsy"]').click();
      runAutopsy();
    }
    return;
  }
  try {
    const resp = await provider.connect();
    const pubkey = resp && resp.publicKey ? resp.publicKey.toString() : provider.publicKey.toString();
    state.connectedWallet = pubkey;
    document.getElementById("auWalletInput").value = pubkey;
    btn.textContent = `Wallet: ${shortAddr(pubkey)}`;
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

function renderTrackMetrics(elId, m, highlightDanger) {
  const items = [
    ["Net P&L ($1K Start)", fmtUsd(m.session_reset_net_pnl_usd), m.session_reset_net_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"],
    ["Max Drawdown", `${fmtPlainUsd(m.unreset_continuous_max_dd_usd)} (${m.unreset_continuous_max_dd_pct}%)`, highlightDanger && m.unreset_continuous_max_dd_pct > 25 ? "text-rose-400" : "text-slate-200"],
    ["Ruin Risk (95% Bound)", `${m.ruin_probability_pct}% (≤${m.ruin_mc_upper_95_pct}%)`, m.ruin_probability_pct > 10 ? "text-rose-400" : "text-emerald-300"],
    ["Executed Trades", `${m.total_trades} (${m.win_rate_pct}% win)`, "text-slate-200"],
    ["Ex-Top-2 Outliers", fmtUsd(m.outlier_ex_top2_net_pnl_usd), "text-slate-300"],
    ["Collapsed Pool Fills", `${m.dead_pool_entries} fills`, m.dead_pool_entries > 0 ? "text-rose-400" : "text-emerald-300"],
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

  document.getElementById("btResBadge").textContent = `${res.candle_resolution_sec || 1}s Closed Candles`;
  document.getElementById("btHeadline").innerHTML =
    `Across <strong class="mono text-white">${esc(res.cohort_size)}</strong> Solana pools (<strong class="mono text-rose-300">${esc(res.dead_or_distressed_pools_count)}</strong> collapsed included), ` +
    `naive survivor-only P&amp;L reports <strong class="mono text-sky-300">${esc(fmtUsd(res.naive_metrics.session_reset_net_pnl_usd))}</strong> while realistic execution yields <strong class="mono ${res.reality_metrics.session_reset_net_pnl_usd >= 0 ? "text-emerald-300" : "text-rose-400"}">${esc(fmtUsd(res.reality_metrics.session_reset_net_pnl_usd))}</strong>.`;

  document.getElementById("coverage").textContent = res.coverage
    .map((x) => `${x.name} · ${x.excluded || `${x.bars} bars (${x.seconds}s)`}`)
    .join("\n");
  renderTrackMetrics("naiveMetricsGrid", res.naive_metrics, false);
  renderTrackMetrics("realityMetricsGrid", res.reality_metrics, true);

  if (res.shapley_4factor) {
    const sh = res.shapley_4factor;
    document.getElementById("shapleyCheckBadge").textContent = `Gap: ${fmtPlainUsd(sh.shapley_sum_check_usd)}`;
    const shItems = [
      ["1. Collapsed Pools Included (Survivorship)", sh.dead_pool_expansion_shapley_usd, "#f59e0b"],
      ["2. Pool Depth & Slippage Impact", sh.pool_depth_impact_shapley_usd, "#f43f5e"],
      ["3. 2-Slot Landing Delay", sh.slot_landing_delay_shapley_usd, "#38bdf8"],
      ["4. DEX & Priority Fees", sh.fees_and_failed_tx_shapley_usd, "#a855f7"],
    ];
    const shMax = Math.max(1, ...shItems.map((x) => Math.abs(x[1])));
    document.getElementById("shapleyBars").innerHTML = shItems
      .map(([name, val, col]) => {
        const pct = Math.min(100, Math.max(3, (Math.abs(val) / shMax) * 100));
        return `
          <div>
            <div class="flex justify-between text-xs mb-1">
              <span class="text-slate-300">${esc(name)}</span>
              <span class="mono font-semibold text-white">${esc(fmtUsd(-val))}</span>
            </div>
            <div class="w-full h-2.5 bg-slate-900 rounded-full overflow-hidden">
              <div class="h-full rounded-full" style="width:${pct}%;background:${col}"></div>
            </div>
          </div>`;
      })
      .join("");
  }

  const d = res.illusion_decomposition;
  document.getElementById("totalGapBadge").textContent = `Sequential Total Gap: ${fmtPlainUsd(d.total_illusion_gap_usd)}`;
  const factors = [
    ["Dead-pool sample expansion", d.survivorship_bias_gap_usd],
    ["Delayed slot landing", d.landing_latency_gap_usd],
    ["Pool depth slippage", d.cpmm_depth_slippage_gap_usd],
    ["DEX & priority fees", d.fee_and_failed_tx_gap_usd],
  ];
  document.getElementById("illusionBars").innerHTML = factors
    .map(
      ([name, val]) =>
        `<div class="flex justify-between text-xs"><span>${esc(name)}</span><span class="mono text-slate-200">${esc(fmtPlainUsd(val))}</span></div>`
    )
    .join("");

  document.getElementById("btTradesBody").innerHTML = res.sample_trades
    .map(
      (t) => `
      <tr class="cursor-pointer" data-pool="${esc(t.pool_address)}">
        <td class="font-semibold text-white">${esc(t.pool_name)}</td>
        <td><span class="badge ${t.survival_status === "active" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${t.survival_status === "active" ? "Active" : "Collapsed"}</span></td>
        <td class="text-slate-400">${esc(new Date(t.signal_ts * 1000).toISOString().slice(11, 19))}</td>
        <td class="text-slate-400">${t.naive_pnl_usd === null ? "—" : esc(fmtUsd(t.naive_pnl_usd))}</td>
        <td class="${t.reality_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"} font-semibold">${esc(fmtUsd(t.reality_pnl_usd))}</td>
        <td>${Math.round(t.entry_impact_bps)} / ${Math.round(t.exit_impact_bps)} bps</td>
        <td class="text-slate-300">${esc(String(t.exit_reason_reality).replace(/([a-z])([A-Z])/g, "$1 $2"))}</td>
      </tr>`
    )
    .join("");
}

document.getElementById("btTradesBody").addEventListener("click", (e) => {
  const row = e.target.closest("[data-pool]");
  if (row) {
    document.getElementById("auPoolSelect").value = row.dataset.pool;
    document.querySelector('[data-tab="autopsy"]').click();
    runAutopsy();
  }
});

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

  const humanVerdictMap = {
    REVIEW_SLOT_PATTERN: "Same-Slot Ordering Clustering Detected",
    NO_PATTERN_OBSERVED: "Clean Execution — No Same-Slot Clustering",
    LEDGER_RECONCILED_NO_TAPE_ROW: "On-Chain Receipt Verified (Outside Trade Tape Window)",
    NO_MATCH: "No Matching Swaps Found (NO_MATCH)",
  };
  document.getElementById("auVerdictTitle").textContent = humanVerdictMap[res.verdict] || res.verdict;
  document.getElementById("auRecommendation").textContent = res.recommendation;
  document.getElementById("auSummaryStats").innerHTML = `
    <div><div class="text-[11px] text-slate-400">Swaps</div><div class="font-bold text-white">${esc(res.analyzed_swaps_count)}</div></div>
    <div><div class="text-[11px] text-slate-400">Volume</div><div class="font-bold text-white">${esc(fmtCompactUsd(res.total_volume_usd))}</div></div>
    <div><div class="text-[11px] text-slate-400">Est. Slippage</div><div class="font-bold text-amber-300">${esc(fmtPlainUsd(res.total_hidden_cost_usd))} (${Math.round(res.weighted_avg_cost_bps)} bps)</div></div>
  `;

  if (res.tape_proxy_depth) {
    const tp = res.tape_proxy_depth;
    const buyStr = tp.buy_effective_depth_usd ? fmtCompactUsd(tp.buy_effective_depth_usd) : "Inconclusive";
    const sellStr = tp.sell_effective_depth_usd ? fmtCompactUsd(tp.sell_effective_depth_usd) : "Inconclusive";
    document.getElementById("auTapeProxyBox").textContent =
      `Estimated Local Tape Depth (${tp.independent_slots} slots): Buy ${buyStr} · Sell ${sellStr}`;
  }

  const tot = Math.max(0.0001, res.cpmm_depth_share_usd + res.latency_drift_share_usd + res.unexplained_usd);
  const pDepth = ((res.cpmm_depth_share_usd / tot) * 100).toFixed(1);
  const pLat = ((res.latency_drift_share_usd / tot) * 100).toFixed(1);
  const pMev = ((res.unexplained_usd / tot) * 100).toFixed(1);
  document.getElementById("auStackedBar").innerHTML = `
    <div class="flex flex-wrap justify-between text-xs text-slate-300 mb-1.5">
      <span>Pool Depth Impact: <strong class="mono text-emerald-300">${pDepth}%</strong></span>
      <span>Landing Delay: <strong class="mono text-sky-300">${pLat}%</strong></span>
      <span>Same-Slot Residual: <strong class="mono text-rose-300">${pMev}%</strong></span>
    </div>
    <div class="w-full h-3 bg-slate-900 rounded-full overflow-hidden flex">
      <div class="h-full" style="width:${pDepth}%;background:#10b981"></div>
      <div class="h-full" style="width:${pLat}%;background:#38bdf8"></div>
      <div class="h-full" style="width:${pMev}%;background:#f43f5e"></div>
    </div>
  `;

  document.getElementById("auSwapsBody").innerHTML = res.swaps
    .map((s) => {
      const pBadge =
        s.same_slot_pattern === "possible_sandwich"
          ? '<span class="badge bg-rose-500/20 text-rose-300">Sandwich Candidate</span>'
          : s.same_slot_pattern === "same_direction_cluster"
          ? '<span class="badge bg-amber-500/20 text-amber-300">Slot Cluster</span>'
          : '<span class="badge bg-slate-800 text-slate-400">Normal</span>';
      return `
        <tr>
          <td class="text-indigo-300">${esc(s.slot)}</td>
          <td class="${s.side === "buy" ? "text-emerald-400" : "text-amber-300"} uppercase font-bold">${esc(s.side)}</td>
          <td><button class="underline text-slate-300 hover:text-white" data-wallet="${esc(s.wallet_address)}">${esc(shortAddr(s.wallet_address))}</button></td>
          <td>${esc(fmtPlainUsd(s.volume_usd))}</td>
          <td class="font-semibold text-white">${Math.round(s.total_execution_cost_bps)} bps</td>
          <td>${Math.round(s.pure_cpmm_depth_impact_bps)} bps</td>
          <td>${Math.round(s.landing_latency_drift_bps)} bps</td>
          <td class="${s.unexplained_bps > 0 ? "text-rose-400 font-bold" : "text-slate-500"}">${Math.round(s.unexplained_bps)} bps</td>
          <td>${pBadge}</td>
        </tr>`;
    })
    .join("");
}

document.getElementById("auSwapsBody").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-wallet]");
  if (btn) {
    document.getElementById("auPoolSelect").value = "";
    document.getElementById("auWalletInput").value = btn.dataset.wallet;
    runAutopsy();
  }
});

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
        <td><span class="badge ${isCanonicalRwaPool(p.asset_class, p.pool_name) ? "bg-emerald-500/20 text-emerald-300" : p.asset_class.includes("established") || p.asset_class.includes("reference") ? "bg-sky-500/20 text-sky-300" : "bg-slate-800 text-slate-300"}">${esc(humanAssetClass(p.asset_class, p.pool_name))}</span></td>
        <td>${esc(fmtCompactUsd(p.reserve_in_usd))}</td>
        <td class="text-sky-300 font-semibold">${p.contiguous_cost_ceiling_100bps_usd > 0 ? esc(fmtCompactUsd(p.contiguous_cost_ceiling_100bps_usd)) : "Under $25"}</td>
        <td class="text-emerald-400 font-bold">${esc(fmtCompactUsd(p.optimal_clip_usd))}</td>
        <td>${esc(fmtUsd(p.max_net_profit_per_trade_usd))}</td>
        <td class="font-semibold">${esc(fmtCompactUsd(p.breakeven_capacity_ceiling_usd))}</td>
      </tr>`
    )
    .join("");

  const colors = ["#10b981", "#38bdf8", "#f59e0b", "#f43f5e", "#a855f7", "#eab308", "#94a3b8"];
  const W = 820, H = 230, padL = 60, padR = 165, padT = 18, padB = 34;
  const allPts = res.pools.flatMap((p) => p.curve.map((c) => c.expected_net_profit_usd));
  const yMax = Math.max(10, ...allPts);
  const yMin = Math.min(-50, ...allPts);
  const sizes = res.pools[0] ? res.pools[0].curve.map((c) => c.trade_size_usd) : [25, 10000];
  const xPos = (i) => padL + (i / Math.max(1, sizes.length - 1)) * (W - padL - padR);
  const yPos = (v) => padT + ((yMax - Math.max(yMin, Math.min(yMax, v))) / Math.max(1, yMax - yMin)) * (H - padT - padB);
  const zeroY = yPos(0);

  let linesSvg = `<line x1="${padL}" y1="${zeroY}" x2="${W - padR}" y2="${zeroY}" stroke="#475569" stroke-dasharray="4 3" />`;
  sizes.forEach((sz, idx) => {
    linesSvg += `<text x="${xPos(idx)}" y="${H - 10}" fill="#94a3b8" font-size="10.5" text-anchor="middle">$${sz >= 1000 ? sz / 1000 + "K" : sz}</text>`;
  });
  res.pools.forEach((p, pIdx) => {
    const col = colors[pIdx % colors.length];
    const d = p.curve.map((c, idx) => `${idx === 0 ? "M" : "L"}${xPos(idx).toFixed(1)},${yPos(c.expected_net_profit_usd).toFixed(1)}`).join(" ");
    linesSvg += `<path d="${d}" fill="none" stroke="${col}" stroke-width="2.2" />`;
    linesSvg += `<text x="${W - padR + 10}" y="${padT + 13 + pIdx * 22}" fill="${col}" font-size="11" font-weight="600">${esc(p.pool_name.slice(0, 18))}</text>`;
  });

  const showZeroLbl = Math.abs(zeroY - (padT + 8)) >= 16 && Math.abs(zeroY - (H - padB)) >= 16;
  document.getElementById("capSvgContainer").innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" class="w-full h-auto mono bg-[#080c14] rounded-lg border border-slate-800">
      <text x="${padL - 8}" y="${padT + 8}" fill="#10b981" font-size="10.5" text-anchor="end">+$${yMax.toFixed(0)}</text>
      ${showZeroLbl ? `<text x="${padL - 8}" y="${zeroY + 3}" fill="#94a3b8" font-size="10.5" text-anchor="end">$0</text>` : ""}
      <text x="${padL - 8}" y="${H - padB}" fill="#f43f5e" font-size="10.5" text-anchor="end">${yMin.toFixed(0)}$</text>
      ${linesSvg}
    </svg>`;
}

async function runCollateralHaircut() {
  const symbol = document.getElementById("chSymbolSelect").value || "NVDAx";
  const stressMode = document.getElementById("chModeSelect").value || "CLOSED_STRESS";
  const shockBp = Number(document.getElementById("chShockBp").value || 1000);
  const capBp = Number(document.getElementById("chHaircutCapBp").value || 1700);
  document.getElementById("chCapLabel").textContent = `${(capBp / 100).toFixed(0)}% (${capBp.toLocaleString()} bp)`;

  const res = await apiPost("/api/v1/rwa/collateral-haircut", {
    symbol,
    stress_mode: stressMode,
    closed_gap_shock_bp: shockBp,
    max_haircut_cap_bp: capBp,
  });

  document.getElementById("chSummaryBar").innerHTML = `
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Total Pool Reserve</div>
      <div class="font-bold text-white mono text-sm mt-0.5">${fmtCompactUsd(res.total_pool_reserve_usd)}</div>
    </div>
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Verified USDC Payout Depth</div>
      <div class="font-bold text-emerald-300 mono text-sm mt-0.5">${fmtCompactUsd(res.verified_payout_usdc_inventory_usd)}</div>
    </div>
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Liquidator Break-Even Limit</div>
      <div class="font-bold text-sky-300 mono text-sm mt-0.5">${(res.keeper_max_tolerable_shortfall_bp / 100).toFixed(2)}% max slippage</div>
    </div>
    <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800">
      <div class="text-[11px] text-slate-400">Safe Approved Capacity</div>
      <div class="font-bold ${res.safe_grid_capacity_usd > 0 ? "text-emerald-300" : "text-rose-400"} mono text-sm mt-0.5">${humanCapacityCap(res.capacity_classification, res.safe_grid_capacity_usd)}</div>
    </div>
  `;

  const ta = res.empirical_tail_audit;
  document.getElementById("chTailAuditNote").textContent =
    `Scenario shock input (${shockBp} bps) · Off-hours sample: n=${ta.completed_windows_n} closures (${ta.note})`;

  const chXray = document.querySelector('[data-xray="collateral-haircut"] > .xray-trace');
  if (chXray && Array.isArray(res.rfc6901_pointers) && res.rfc6901_pointers.length > 0) {
    chXray.textContent = [
      `[X-RAY] ZeroIllusion · Dynamic Provenance for ${res.symbol} (${res.mint})`,
      ...res.rfc6901_pointers.map(
        (p) => `  -> ${p.endpoint_path} | JSON Pointer: ${p.pointer} | SHA16: ${p.doc_sha256_16}`
      ),
    ].join("\n");
  }

  document.getElementById("chGridBody").innerHTML = res.grid
    .map((r) => {
      const ltvPct = (r.policy_ltv_bp / 100).toFixed(1);
      const hcPct = r.implied_haircut_bp !== null ? `${(r.implied_haircut_bp / 100).toFixed(1)}%` : "N/A";
      const sfPct = r.execution_shortfall_bp !== null ? `${(r.execution_shortfall_bp / 100).toFixed(2)}%` : "N/A";
      return `
      <tr>
        <td class="font-semibold text-white">${fmtCompactUsd(r.collateral_notional_usd)}</td>
        <td>${sfPct}</td>
        <td class="text-emerald-300">${r.net_liquidation_proceeds_usd !== null ? fmtCompactUsd(r.net_liquidation_proceeds_usd) : "N/A"}</td>
        <td>${hcPct}</td>
        <td><span class="badge ${r.keeper_feasible ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${r.keeper_feasible ? "Profitable" : "No Keeper"}</span></td>
        <td><span class="badge ${r.eligibility_state === "ELIGIBLE_SCENARIO" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${esc(humanEligibility(r.eligibility_state, ltvPct))}</span></td>
      </tr>`;
    })
    .join("");

  document.getElementById("chCompareBody").innerHTML = res.cross_pool_comparison
    .map(
      (c) => `
      <tr>
        <td class="font-semibold text-white">${esc(c.label)}</td>
        <td>${fmtCompactUsd(c.payout_side_inventory_usd)}</td>
        <td><span class="badge ${c.keeper_at_1k ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${c.keeper_at_1k ? "Profitable" : "Fails"}</span></td>
        <td class="${c.policy_ltv_at_1k_bp > 0 ? "text-emerald-300 font-bold" : "text-rose-400"}">${(c.policy_ltv_at_1k_bp / 100).toFixed(1)}%</td>
        <td><span class="badge ${c.safe_grid_capacity_usd > 0 ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${esc(humanCapacityCap(c.verdict, c.safe_grid_capacity_usd))}</span></td>
      </tr>`
    )
    .join("");
}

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
document.getElementById("runCollateralBtn").addEventListener("click", runCollateralHaircut);
document.getElementById("chSymbolSelect").addEventListener("change", runCollateralHaircut);
document.getElementById("chModeSelect").addEventListener("change", runCollateralHaircut);
document.getElementById("chHaircutCapBp").addEventListener("input", runCollateralHaircut);

async function setupXray() {
  const btn = document.getElementById("xrayBtn");
  if (!btn) return;
  try {
    const map = await apiGet("/static/xray.json");
    const panels = [...document.querySelectorAll("[data-xray]")];
    for (const el of panels) {
      const item = map[el.dataset.xray];
      const box = el.querySelector(":scope > .xray-trace");
      if (!box) continue;
      box.textContent = item
        ? [
            `[X-RAY] ${item.title}`,
            `Why: ${item.why}`,
            ...item.calls.map((c) => `  -> ${c.path} | JSON Pointer: ${c.pointer} | Docs: ${c.docs}`),
          ].join("\n")
        : "X-Ray mapping unavailable";
    }
    btn.addEventListener("click", () => {
      const on = btn.getAttribute("aria-pressed") !== "true";
      btn.setAttribute("aria-pressed", String(on));
      btn.textContent = on ? "Hide the API (X-Ray ON)" : "Show the API (X-Ray)";
      for (const el of panels) {
        const box = el.querySelector(":scope > .xray-trace");
        if (box) box.classList.toggle("hidden", !on);
      }
    });
  } catch (_e) {
    btn.classList.add("hidden");
  }
}

async function init() {
  const health = await apiGet("/api/v1/health");
  const tierEl = document.getElementById("tierBadge");
  tierEl.textContent =
    health.active_coingecko_tier === "coingecko_analyst_pro"
      ? "CoinGecko Analyst Pro"
      : "Pinned Snapshot Mode";

  const pools = await apiGet("/api/v1/cohort");
  state.cohort = pools;
  const sel = document.getElementById("auPoolSelect");
  sel.innerHTML =
    '<option value="">All Snapshot Pools</option>' +
    pools.map((p) => `<option value="${esc(p.pool_address)}">${esc(p.pool_name || p.name)} (${esc(p.dex_id)})</option>`).join("");

  await Promise.all([
    runLedgerReceipt(SIG_SUCCESS_V1),
    runRwaSessionSize(),
    runGuard("nvdax_1000_veto_insufficient_buffer"),
    runBacktest(),
    runAutopsy(),
    runCapacity(),
    runCollateralHaircut(),
    setupXray(),
  ]);
}

init();
