"""
GreenScope — Climatiq API Client
Fetches live, up-to-date emission factors from Climatiq's database (50,000+ factors).
Used as primary source. Falls back to local India factors if API unavailable.

Docs: https://www.climatiq.io/docs
"""

import httpx
import structlog
from typing import Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from calculation_engine.models.schemas import (
    EmissionFactor, EmissionFactorSource, ActivityUnit
)

log = structlog.get_logger()

CLIMATIQ_BASE_URL = "https://api.climatiq.io"


class ClimatiqClient:
    """
    Async HTTP client for Climatiq emission factor API.
    Handles retries, error mapping, and response normalization.
    """

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    # ──────────────────────────────────────────
    # CORE: Estimate emissions for an activity
    # ──────────────────────────────────────────

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(httpx.TransportError),
    )
    async def estimate(
        self,
        activity_id: str,
        parameters: dict,
        region: str = "IN",
        year: Optional[int] = None,
    ) -> dict:
        """
        Call Climatiq /estimate endpoint.

        Args:
            activity_id: Climatiq activity ID e.g. "electricity-supply_grid-source_residual_mix"
            parameters: Dict with quantity and unit e.g. {"energy": 100, "energy_unit": "kWh"}
            region: ISO region code
            year: Emission factor year (uses latest if None)

        Returns:
            Raw Climatiq response dict with co2e, co2e_unit, emission_factor etc.
        """
        payload = {
            "emission_factor": {
                "activity_id": activity_id,
                "data_version": "^21",
                "region": region,
            },
            "parameters": parameters,
        }
        if year:
            payload["emission_factor"]["year"] = year

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{CLIMATIQ_BASE_URL}/data/v1/estimate",
                headers=self.headers,
                json=payload,
            )

        if response.status_code == 401:
            raise ClimatiqAuthError("Invalid Climatiq API key")
        if response.status_code == 404:
            raise ClimatiqFactorNotFound(f"No factor found for activity_id={activity_id} region={region}")
        if response.status_code == 422:
            raise ClimatiqValidationError(f"Invalid parameters: {response.text}")
        if response.status_code != 200:
            raise ClimatiqAPIError(f"Climatiq error {response.status_code}: {response.text}")

        return response.json()

    # ──────────────────────────────────────────
    # SEARCH: Find activity IDs
    # ──────────────────────────────────────────

    async def search_activities(
        self,
        query: str,
        region: Optional[str] = None,
        category: Optional[str] = None,
        page: int = 1,
    ) -> list[dict]:
        """Search Climatiq activity database for matching emission factors."""
        params = {"query": query, "page": page, "results_per_page": 20}
        if region:
            params["region"] = region
        if category:
            params["category"] = category

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"{CLIMATIQ_BASE_URL}/data/v1/search",
                headers=self.headers,
                params=params,
            )

        if response.status_code != 200:
            raise ClimatiqAPIError(f"Search failed: {response.status_code}")

        data = response.json()
        return data.get("results", [])

    # ──────────────────────────────────────────
    # BATCH: Multiple estimates in one call
    # ──────────────────────────────────────────

    async def batch_estimate(self, estimates: list[dict]) -> list[dict]:
        """
        Submit up to 100 estimates in a single API call.
        Much more efficient than individual calls for large datasets.

        Args:
            estimates: List of {emission_factor: {...}, parameters: {...}} dicts

        Returns:
            List of results in same order as input
        """
        if len(estimates) > 100:
            # Split into chunks of 100
            results = []
            for i in range(0, len(estimates), 100):
                chunk = estimates[i:i+100]
                chunk_results = await self._batch_request(chunk)
                results.extend(chunk_results)
            return results

        return await self._batch_request(estimates)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(httpx.TransportError),
    )
    async def _batch_request(self, estimates: list[dict]) -> list[dict]:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{CLIMATIQ_BASE_URL}/data/v1/estimate/batch",
                headers=self.headers,
                json={"estimates": estimates},
            )

        if response.status_code != 200:
            raise ClimatiqAPIError(f"Batch estimate failed: {response.status_code}: {response.text}")

        data = response.json()
        return data.get("results", [])

    # ──────────────────────────────────────────
    # HELPERS: Map our activity types → Climatiq IDs
    # ──────────────────────────────────────────

    def build_estimate_payload(
        self,
        activity_type: str,
        quantity: float,
        unit: ActivityUnit,
        region: str,
    ) -> Optional[dict]:
        """
        Maps GreenScope activity_type + unit → Climatiq API payload.
        Returns None if no mapping found (will fall back to local factors).
        """
        mapping = ACTIVITY_TO_CLIMATIQ.get(activity_type)
        if not mapping:
            log.warning("no_climatiq_mapping", activity_type=activity_type)
            return None

        activity_id = mapping["activity_id"]
        param_key = mapping["param_key"]
        param_unit = mapping.get("param_unit", unit.value)

        return {
            "emission_factor": {
                "activity_id": activity_id,
                "data_version": "^21",
                "region": region,
            },
            "parameters": {
                param_key: quantity,
                f"{param_key}_unit": param_unit,
            }
        }

    def parse_response_to_ef(self, response: dict, region: str) -> EmissionFactor:
        """Convert a Climatiq API response into our EmissionFactor model."""
        ef_data = response.get("emission_factor", {})
        return EmissionFactor(
            name=ef_data.get("name", "Unknown"),
            activity_id=ef_data.get("activity_id", ""),
            source=EmissionFactorSource.CLIMATIQ,
            region=region,
            year=ef_data.get("year", 2023),
            value=response.get("co2e", 0) / response.get("activity_data", {}).get("activity_value", 1),
            unit=f"kgCO2e/{response.get('activity_data', {}).get('activity_unit', 'unit')}",
            uncertainty_pct=8.0,
        )


# ──────────────────────────────────────────────
# ACTIVITY TYPE → CLIMATIQ MAPPING TABLE
# Maps our internal activity_type strings to Climatiq activity IDs
# ──────────────────────────────────────────────

ACTIVITY_TO_CLIMATIQ: dict[str, dict] = {
    # Electricity
    "electricity": {
        "activity_id": "electricity-supply_grid-source_residual_mix",
        "param_key": "energy",
        "param_unit": "kWh",
    },
    "electricity_renewable": {
        "activity_id": "electricity-supply_grid-source_renewable",
        "param_key": "energy",
        "param_unit": "kWh",
    },

    # Fuels
    "diesel": {
        "activity_id": "fuel_type-diesel-fuel_use-stationary",
        "param_key": "volume",
        "param_unit": "l",
    },
    "petrol": {
        "activity_id": "fuel_type-petrol-fuel_use-stationary",
        "param_key": "volume",
        "param_unit": "l",
    },
    "natural_gas": {
        "activity_id": "fuel_type-natural_gas-fuel_use-stationary",
        "param_key": "mass",
        "param_unit": "kg",
    },
    "coal_thermal": {
        "activity_id": "fuel_type-coal-fuel_use-stationary",
        "param_key": "mass",
        "param_unit": "t",
    },

    # Road transport
    "road_freight_hgv": {
        "activity_id": "freight_vehicle-vehicle_type_hgv-fuel_source_diesel-vehicle_weight_na-percentage_load_na",
        "param_key": "distance",
        "param_unit": "km",
    },
    "road_freight_avg": {
        "activity_id": "freight_vehicle-vehicle_type_hgv-fuel_source_diesel-vehicle_weight_na-percentage_load_na",
        "param_key": "distance",
        "param_unit": "km",
    },

    # Air travel
    "flight_domestic": {
        "activity_id": "passenger_flight-route_type_domestic-aircraft_type_na-distance_na-class_na-rf_included",
        "param_key": "distance",
        "param_unit": "km",
    },
    "flight_long_haul": {
        "activity_id": "passenger_flight-route_type_long_haul-aircraft_type_na-distance_na-class_economy-rf_included",
        "param_key": "distance",
        "param_unit": "km",
    },

    # Waste
    "landfill_mixed": {
        "activity_id": "waste_type_mixed-disposal_landfill",
        "param_key": "mass",
        "param_unit": "t",
    },
    "waste_recycling": {
        "activity_id": "waste_type_mixed-disposal_recycling",
        "param_key": "mass",
        "param_unit": "t",
    },

    # Hotel stays
    "hotel_stay": {
        "activity_id": "accommodation_type_hotel-star_rating_na",
        "param_key": "nights",
        "param_unit": "night",
    },
}


# ──────────────────────────────────────────────
# EXCEPTIONS
# ──────────────────────────────────────────────

class ClimatiqError(Exception):
    pass

class ClimatiqAuthError(ClimatiqError):
    pass

class ClimatiqFactorNotFound(ClimatiqError):
    pass

class ClimatiqValidationError(ClimatiqError):
    pass

class ClimatiqAPIError(ClimatiqError):
    pass
