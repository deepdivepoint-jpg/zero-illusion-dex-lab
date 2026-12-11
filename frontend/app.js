const esc = value => String(value ?? "—").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
/* ZeroIllusion DEX Lab — Interactive Quant Terminal Logic */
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

/* Solana Wallet Connect (Phantom / Solflare / Backpack standard window.solana) */
document.getElementById("walletBtn").addEventListener("click", async () => {
  const btn = document.getElementById("walletBtn");
  const provider = window.solana || (window.phantom && window.phantom.solana) || window.solflare;
  if (!provider) {
    const manual = prompt("No injected Solana wallet extension detected in this browser.\nPaste any public Solana trader address to inspect in Wallet Autopsy:");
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
    ["Settlement drawdown", `${fmtPlainUsd(m.unreset_continuous_max_dd_usd)} (${m.unreset_continuous_max_dd_pct}%)`, highlightDanger && m.unreset_continuous_max_dd_pct > 25 ? "text-rose-400" : "text-slate-200"],
    ["Bootstrap below 35% (100 paths)", `${m.ruin_probability_pct}%`, m.ruin_probability_pct > 10 ? "text-rose-400" : "text-emerald-300"],
    ["Trades / Win Rate", `${m.total_trades} (${m.win_rate_pct}%)`, "text-slate-200"],
    ["Cash skips / unresolved exits", m.skipped_capital+" / "+m.unresolved_exits,"text-amber-300"],
    ["Snapshot distress", `${m.dead_pool_entries} entries`, m.dead_pool_entries > 0 ? "text-rose-400" : "text-emerald-300"],
  ];
  document.getElementById(elId).innerHTML = items
    .map(
      ([lbl, val, cls]) => `
      <div class="bg-[#0b101b] p-3 rounded-lg border border-slate-800/90">
        <div class="text-[11px] text-slate-400">${lbl}</div>
        <div class="mono font-bold text-sm mt-1 ${cls}">${val}</div>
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

  document.getElementById("btResBadge").textContent = `Resolution: ${res.candle_resolution_sec || "mixed "}s · gaps reported below`;
  document.getElementById("btHeadline").innerHTML =
    `Evaluated <strong class="mono text-white">${res.cohort_size}</strong> Solana pools (<strong class="mono text-rose-300">${res.dead_or_distressed_pools_count}</strong> collapsed/distressed included). ` +
    `Baseline yields <strong class="mono text-sky-300">${fmtUsd(res.naive_metrics.session_reset_net_pnl_usd)}</strong> while this stress scenario yields <strong class="mono ${res.reality_metrics.session_reset_net_pnl_usd >= 0 ? "text-emerald-300" : "text-rose-400"}">${fmtUsd(res.reality_metrics.session_reset_net_pnl_usd)}</strong>.`;

  document.getElementById("coverage").textContent=res.coverage.map(x=>x.name+" · "+(x.excluded || (x.bars+" bars at "+x.seconds+"s · max gap "+x.max_gap_sec+"s · rejected lookback/landing "+x.lookback_gaps+"/"+x.landing_gaps+" · "+x.sha16))).join("\n");
  renderTrackMetrics("naiveMetricsGrid", res.naive_metrics, false);
  renderTrackMetrics("realityMetricsGrid", res.reality_metrics, true);

  const d = res.illusion_decomposition;
  document.getElementById("totalGapBadge").textContent = `Total Illusion Gap: ${fmtPlainUsd(d.total_illusion_gap_usd)} (${d.total_illusion_gap_pct}%)`;
  const factors = [
    ["1. Selected sample expansion", d.survivorship_bias_gap_usd, "bg-amber-500"],
    ["2. Delayed bar landing", d.landing_latency_gap_usd, "bg-sky-500"],
    ["3. Reserve filter",d.reserve_guard_gap_usd,"bg-indigo-500"],
    ["4. CPMM Pool Reserve-Depth Slippage Impact", d.cpmm_depth_slippage_gap_usd, "bg-rose-500"],
    ["5. DEX Fees, Priority Fees & Failed-Tx Drag", d.fee_and_failed_tx_gap_usd, "bg-purple-500"],
  ];
  const maxAbs = Math.max(1, ...factors.map((f) => Math.abs(f[1])));
  document.getElementById("illusionBars").innerHTML = factors
    .map(([name, val, color]) => {
      const pct = Math.min(100, Math.max(2, (Math.abs(val) / maxAbs) * 100));
      return `
        <div>
          <div class="flex justify-between text-xs mb-1">
            <span class="text-slate-300">${name}</span>
            <span class="mono font-semibold text-slate-200">${fmtPlainUsd(val)}</span>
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
        <td><span class="badge ${t.survival_status === "active" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/20 text-rose-300"}">${t.survival_status}</span></td>
        <td class="text-slate-400">${new Date(t.signal_ts * 1000).toISOString().slice(11, 19)}</td>
        <td class="${t.naive_pnl_usd >= 0 ? "text-sky-300" : "text-slate-400"}">${t.naive_pnl_usd===null?"—":fmtUsd(t.naive_pnl_usd)}</td>
        <td class="${t.reality_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"} font-semibold">${fmtUsd(t.reality_pnl_usd)}</td>
        <td>${t.entry_impact_bps} bps</td>
        <td>${t.exit_impact_bps} bps</td>
        <td>${t.latency_drift_bps} bps</td>
        <td>${t.exit_reason_reality}</td>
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
      : res.verdict === "NO_PATTERN_OBSERVED"
      ? "border-l-emerald-500"
      : "border-l-amber-500"
  );
  document.getElementById("auVerdictTitle").textContent = res.verdict;
  document.getElementById("auRecommendation").textContent = res.recommendation + " Pool " + shortAddr(res.pool_address) + " · " + (res.tape_start || "unknown") + " to " + (res.tape_end || "unknown") + " · matched " + res.matched_count + ", unpriced in sample " + res.unpriced_count;
  document.getElementById("auSummaryStats").innerHTML = `
    <div><div class="text-[11px] text-slate-400">Swaps Audited</div><div class="font-bold text-white">${res.analyzed_swaps_count}</div></div>
    <div><div class="text-[11px] text-slate-400">Swap Volume</div><div class="font-bold text-white">${fmtPlainUsd(res.total_volume_usd)}</div></div>
    <div><div class="text-[11px] text-slate-400">Hidden Cost</div><div class="font-bold text-amber-300">${fmtPlainUsd(res.total_hidden_cost_usd)} (${res.weighted_avg_cost_bps} bps)</div></div>
    <div><div class="text-[11px] text-slate-400">Pattern candidates</div><div class="font-bold ${res.pattern_count > 0 ? "text-rose-400" : "text-emerald-300"}">${res.pattern_count}</div></div>
  `;

  const tot = Math.max(0.0001, res.cpmm_depth_share_usd + res.latency_drift_share_usd + res.unexplained_usd);
  const pDepth = ((res.cpmm_depth_share_usd / tot) * 100).toFixed(1);
  const pLat = ((res.latency_drift_share_usd / tot) * 100).toFixed(1);
  const pMev = ((res.unexplained_usd / tot) * 100).toFixed(1);
  document.getElementById("auStackedBar").innerHTML = `
    <div class="flex justify-between text-xs text-slate-300 mb-1 mono">
      <span>1. Modeled depth: ${fmtPlainUsd(res.cpmm_depth_share_usd)} (${pDepth}%)</span>
      <span>2. Slot Latency Drift: ${fmtPlainUsd(res.latency_drift_share_usd)} (${pLat}%)</span>
      <span class="text-rose-300">3. Unexplained: ${fmtPlainUsd(res.unexplained_usd)} (${pMev}%)</span>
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
          <td class="text-indigo-300">${s.slot}</td>
          <td class="${s.side === "buy" ? "text-emerald-400" : "text-amber-300"} uppercase font-bold">${s.side}</td>
          <td><button class="underline decoration-dotted text-slate-300 hover:text-white" data-wallet="${esc(s.wallet_address)}">${esc(shortAddr(s.wallet_address))}</button></td>
          <td>${fmtPlainUsd(s.volume_usd)}</td>
          <td class="font-semibold text-white">${s.total_execution_cost_bps} bps</td>
          <td>${s.pure_cpmm_depth_impact_bps} bps</td>
          <td>${s.landing_latency_drift_bps} bps</td>
          <td class="${s.unexplained_bps > 0 ? "text-rose-400 font-bold" : "text-slate-500"}">${s.unexplained_bps} bps</td>
          <td>${pBadge}${s.rpc_verified_fee_lamports ? ` <span class="text-[10px] text-emerald-300">RPC:${s.rpc_verified_fee_lamports}L</span>` : ""}</td>
        </tr>`;
    })
    .join("");
}

window.filterWallet = (w) => {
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
        <td><span class="badge ${p.asset_class.includes("rwa") ? "bg-emerald-500/20 text-emerald-300" : p.asset_class.includes("established") ? "bg-sky-500/20 text-sky-300" : "bg-slate-800 text-slate-300"}">${p.asset_class}</span></td>
        <td>${fmtPlainUsd(p.reserve_in_usd)}</td>
        <td class="text-emerald-400 font-bold">${fmtPlainUsd(p.optimal_clip_usd)}</td>
        <td>${fmtUsd(p.max_net_profit_per_trade_usd)}</td>
        <td class="font-semibold">${fmtPlainUsd(p.breakeven_capacity_ceiling_usd)}</td>
        <td>${p.recommended_max_slippage_guard_bps} bps</td>
      </tr>`
    )
    .join("");

  // Render clean SVG multi-line chart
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

/* Bootstrap */
(async function init() {
  try {
    const h = await apiGet("/api/v1/health?check_live_rpc=false");
    document.getElementById("tierBadge").textContent = `Tier: ${h.active_coingecko_tier}`;
    document.getElementById("slotBadge").textContent = `Solana Slot: ${h.current_solana_slot ? h.current_solana_slot.toLocaleString() : "Snapshot Mode"}`;

    const cohort = await apiGet("/api/v1/cohort");
    state.cohort = cohort;
    document.getElementById("auPoolSelect").innerHTML = cohort
      .map((p) => `<option value="${esc(p.pool_address)}">${esc(p.name)} ($${Math.round(p.reserve_in_usd).toLocaleString()} · ${p.survival_status})</option>`)
      .join("");

    await Promise.all([runBacktest(), runAutopsy(), runCapacity()]);
  } catch (err) {
    document.getElementById("btHeadline").textContent = `Startup error: ${err.message || err}`;
  }
})();

document.addEventListener("click",e=>{
    const node=e.target.closest("[data-wallet],[data-pool]");
    if(node?.dataset.wallet)filterWallet(node.dataset.wallet);
    if(node?.dataset.pool)jumpToPoolAutopsy(node.dataset.pool);
});
