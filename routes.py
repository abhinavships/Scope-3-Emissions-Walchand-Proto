"""
GreenScope — FastAPI Application
Calculation Engine API routes.

Endpoints:
  POST /api/v1/calculate          — Single data point
  POST /api/v1/calculate/batch    — Batch (up to 5000 data points)
  POST /api/v1/factors/search     — Search emission factors
  GET  /api/v1/factors/{activity} — Get factor for activity
  GET  /api/v1/health             — Health check
"""

import os
from contextlib import asynccontextmanager
from typing import Optional

import structlog
from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis, from_url
from pydantic import BaseModel

from calculation_engine.models.schemas import (
    ActivityDataPoint,
    BatchCalculationRequest,
    CalculationResult,
    EmissionFactor,
    EmissionLineItem,
    Scope3Category,
    ActivityUnit,
    CalculationMethod,
)
from calculation_engine.services.engine import CalculationEngine
from calculation_engine.services.cache import EmissionFactorCache
from calculation_engine.services.climatiq_client import ClimatiqClient
from calculation_engine.data.emission_factors_india import (
    get_grid_factor, get_fuel_factor, get_transport_factor, get_material_factor,
    FUEL_FACTORS, TRANSPORT_FACTORS, MATERIAL_FACTORS,
)

log = structlog.get_logger()

# ──────────────────────────────────────────────
# APP LIFECYCLE
# ──────────────────────────────────────────────

redis_client: Optional[Redis] = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup / shutdown."""
    global redis_client

    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    redis_client = from_url(redis_url, encoding="utf-8", decode_responses=True)
    log.info("redis_connected", url=redis_url)

    yield

    if redis_client:
        await redis_client.aclose()
    log.info("redis_disconnected")


app = FastAPI(
    title="GreenScope Calculation Engine",
    description="Scope 3 GHG emission calculation API — BRSR & CSRD compliant",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ──────────────────────────────────────────────
# DEPENDENCY INJECTION
# ──────────────────────────────────────────────

def get_cache() -> Optional[EmissionFactorCache]:
    if redis_client:
        ttl = int(os.getenv("EF_CACHE_TTL", "86400"))
        return EmissionFactorCache(redis_client, ttl=ttl)
    return None


def get_climatiq() -> Optional[ClimatiqClient]:
    api_key = os.getenv("CLIMATIQ_API_KEY")
    if api_key and api_key != "your_climatiq_api_key_here":
        return ClimatiqClient(api_key)
    log.warning("climatiq_api_key_not_set", msg="Using local emission factors only")
    return None


def get_engine(
    cache: Optional[EmissionFactorCache] = Depends(get_cache),
    climatiq: Optional[ClimatiqClient] = Depends(get_climatiq),
) -> CalculationEngine:
    return CalculationEngine(climatiq=climatiq, cache=cache)


# ──────────────────────────────────────────────
# ROUTES
# ──────────────────────────────────────────────

@app.get("/api/v1/health")
async def health():
    """Health check — includes Redis and Climatiq status."""
    cache = get_cache()
    redis_ok = await cache.health_check() if cache else False
    climatiq_ok = os.getenv("CLIMATIQ_API_KEY", "") not in ("", "your_climatiq_api_key_here")

    return {
        "status": "healthy",
        "redis": "connected" if redis_ok else "disconnected",
        "climatiq": "configured" if climatiq_ok else "not configured (using local factors)",
        "version": "1.0.0",
    }


@app.post(
    "/api/v1/calculate",
    response_model=EmissionLineItem,
    summary="Calculate emissions for a single activity",
)
async def calculate_single(
    data_point: ActivityDataPoint,
    engine: CalculationEngine = Depends(get_engine),
):
    """
    Calculate CO2e for a single activity data point.

    Example body:
    ```json
    {
      "company_id": "tata-steel-001",
      "description": "Electricity consumption — Jamshedpur plant Q1",
      "scope3_category": 3,
      "activity_type": "electricity",
      "quantity": 500000,
      "unit": "kWh",
      "region": "IN-JH",
      "reporting_period_start": "2024-01-01",
      "reporting_period_end": "2024-03-31"
    }
    ```
    """
    try:
        return await engine.calculate_single(data_point)
    except Exception as e:
        log.error("single_calculation_error", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@app.post(
    "/api/v1/calculate/batch",
    response_model=CalculationResult,
    summary="Calculate emissions for a full batch (up to 5000 data points)",
)
async def calculate_batch(
    request: BatchCalculationRequest,
    engine: CalculationEngine = Depends(get_engine),
):
    """
    Full batch calculation — returns aggregated CalculationResult with:
    - Per-category breakdown
    - BRSR / CSRD readiness flags
    - Completeness assessment
    - Uncertainty ranges
    """
    try:
        return await engine.calculate_batch(request)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        log.error("batch_calculation_error", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ──────────────────────────────────────────────
# EMISSION FACTOR LOOKUP ROUTES
# ──────────────────────────────────────────────

class FactorLookupResponse(BaseModel):
    activity_type: str
    region: str
    factor: EmissionFactor
    source_priority: str


@app.get(
    "/api/v1/factors/electricity",
    response_model=FactorLookupResponse,
    summary="Get grid electricity emission factor for a region",
)
async def get_electricity_factor(
    region: str = Query(default="IN", description="ISO region code e.g. IN, IN-MH, EU")
):
    ef = get_grid_factor(region)
    return FactorLookupResponse(
        activity_type="electricity",
        region=region,
        factor=ef,
        source_priority="CEA India (2023) → IEA → IPCC AR6",
    )


@app.get(
    "/api/v1/factors/fuel/{fuel_type}",
    response_model=FactorLookupResponse,
    summary="Get emission factor for a fuel type",
)
async def get_fuel_factor_route(
    fuel_type: str,
    region: str = Query(default="IN"),
):
    try:
        ef = get_fuel_factor(fuel_type, region)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return FactorLookupResponse(
        activity_type=fuel_type,
        region=region,
        factor=ef,
        source_priority="IPCC AR6 → MoEFCC India",
    )


@app.get(
    "/api/v1/factors/transport/{mode}",
    response_model=FactorLookupResponse,
    summary="Get transport emission factor",
)
async def get_transport_factor_route(
    mode: str,
    region: str = Query(default="IN"),
):
    try:
        ef = get_transport_factor(mode, region)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return FactorLookupResponse(
        activity_type=mode,
        region=region,
        factor=ef,
        source_priority="GHG Protocol Freight Tool → IPCC AR6",
    )


@app.get(
    "/api/v1/factors/available",
    summary="List all available local emission factors",
)
async def list_available_factors():
    """Returns all activity types available in the local India database."""
    return {
        "electricity_regions": list(
            __import__("calculation_engine.data.emission_factors_india", fromlist=["INDIA_GRID_FACTORS"]).INDIA_GRID_FACTORS.keys()
        ),
        "fuels": list(FUEL_FACTORS.keys()),
        "transport_modes": list(TRANSPORT_FACTORS.keys()),
        "materials": list(MATERIAL_FACTORS.keys()),
        "scope3_categories": {cat.value: cat.name for cat in Scope3Category},
        "supported_units": {u.value: u.name for u in ActivityUnit},
        "calculation_methods": {m.value: m.name for m in CalculationMethod},
    }


@app.get(
    "/api/v1/factors/climatiq/search",
    summary="Search Climatiq emission factor database (requires API key)",
)
async def search_climatiq(
    query: str = Query(..., description="Search term e.g. 'electricity india'"),
    region: Optional[str] = Query(default=None),
    climatiq: Optional[ClimatiqClient] = Depends(get_climatiq),
):
    if not climatiq:
        raise HTTPException(
            status_code=503,
            detail="Climatiq API key not configured. Set CLIMATIQ_API_KEY in environment."
        )
    try:
        results = await climatiq.search_activities(query, region=region)
        return {"results": results, "count": len(results)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
