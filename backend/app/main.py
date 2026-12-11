"""FastAPI Server for ZeroIllusion DEX Lab (Track: Trading & Financial Markets with CoinGecko Data)."""

from __future__ import annotations

from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.autopsy.engine import CrossAssetCapacitySizer, WalletExecutionAutopsy
from app.backtester.engine import ZeroIllusionBacktester
from app.coingecko.client import CoinGeckoOnchainClient
from app.models import (
    AutopsyRequest,
    AutopsySummaryResponse,
    BacktestCompareResponse,
    BacktestRequest,
    CapacityCompareResponse,
    CapacityRequest,
    PoolSummary,
)
from app.solana_rpc.parser import SolanaRpcInspector

app = FastAPI(
    title="ZeroIllusion DEX Lab API",
    version="0.2.0",
    description="Selected-pool stress replay, swap tape analysis, and cross-asset capacity sizer powered by CoinGecko Onchain API.",
)

app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
)

cg_client = CoinGeckoOnchainClient()
rpc_inspector = SolanaRpcInspector()
backtester = ZeroIllusionBacktester(cg_client)
autopsy_engine = WalletExecutionAutopsy(cg_client, rpc_inspector)
capacity_sizer = CrossAssetCapacitySizer(cg_client, rpc_inspector)


FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_terminal_ui() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/api/v1/health")
def get_health(check_live_rpc: bool = Query(default=False)) -> dict:
    snap = cg_client.load_verified_snapshot()
    slot = rpc_inspector.get_current_slot() if check_live_rpc else None
    return {
        "status": "ok",
        "service": "zero-illusion-dex-lab",
        "active_coingecko_tier": cg_client.active_tier,
        "analyst_pro_key_configured": bool(cg_client.pro_api_key),
        "verified_snapshot_loaded": bool(snap.get("pools")),
        "verified_snapshot_pool_count": len(snap.get("pools") or {}),
        "verified_snapshot_sha256_16": snap.get("bundle_sha256_16"),
        "verified_snapshot_captured_at_utc": snap.get("captured_at_utc"),
        "current_solana_slot": slot,
    }


@app.get("/api/v1/cohort", response_model=list[PoolSummary])
def get_cohort(prefer_live: bool = Query(default=False)) -> list[PoolSummary]:
    try:
        return cg_client.get_cohort_pools(prefer_live=prefer_live)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Request failed. Check inputs, mode and data availability.",
        ) from exc


@app.post("/api/v1/backtest/compare", response_model=BacktestCompareResponse)
def compare_backtest(req: BacktestRequest) -> BacktestCompareResponse:
    try:
        return backtester.run_comparison(req)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Request failed. Check inputs, mode and data availability.",
        ) from exc


@app.post("/api/v1/autopsy/analyze", response_model=AutopsySummaryResponse)
def analyze_autopsy(req: AutopsyRequest) -> AutopsySummaryResponse:
    try:
        return autopsy_engine.analyze(req)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Request failed. Check inputs, mode and data availability.",
        ) from exc


@app.post("/api/v1/capacity/compare", response_model=CapacityCompareResponse)
def compare_capacity(req: CapacityRequest) -> CapacityCompareResponse:
    try:
        return capacity_sizer.compare_capacity(req)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Request failed. Check inputs, mode and data availability.",
        ) from exc


@app.get("/api/v1/provenance")
def get_snapshot_provenance() -> dict:
    snap = cg_client.load_verified_snapshot()
    pools_meta = {}
    for addr, b in (snap.get("pools") or {}).items():
        bars, selected = cg_client.get_pool_ohlcv(addr)
        pools_meta[addr] = {
            "bar_count": len(bars),
            "seconds": selected.candle_resolution_sec,
            "name": ((b.get("summary") or {}).get("attributes") or {}).get("name"),
            "pool_detail_sha16": (
                (b.get("pool_detail") or {}).get("provenance") or {}
            ).get("payload_sha256_16"),
            "ohlcv_sha16": selected.payload_sha256_16,
            "trades_sha16": ((b.get("trades") or {}).get("provenance") or {}).get(
                "payload_sha256_16"
            ),
        }
    return {
        "bundle_sha256_16": snap.get("bundle_sha256_16"),
        "captured_at_utc": snap.get("captured_at_utc"),
        "source_tier": snap.get("source_tier"),
        "synthetic": snap.get("synthetic"),
        "pools": pools_meta,
        "sample_solana_rpc_tx": (snap.get("sample_solana_rpc_tx") or {}).get(
            "provenance"
        ),
    }


@app.middleware("http")
async def browser_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path not in ("/docs", "/redoc", "/docs/oauth2-redirect"):
        frames = "*" if request.url.path == "/embed/survival" else "'none'"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors "
            + frames
        )
    return response
