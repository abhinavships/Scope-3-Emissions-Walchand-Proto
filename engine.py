"""
GreenScope — Core Calculation Engine
The mathematical heart of GreenScope.

Flow for each data point:
  1. Resolve emission factor (Climatiq API → Redis cache → India local DB → fallback)
  2. Apply correct formula based on unit type
  3. Compute CO2e with gas breakdown
  4. Assign confidence score
  5. Calculate uncertainty range
  6. Return EmissionLineItem

Then aggregates all line items into a full CalculationResult with:
  - Per-category summaries
  - BRSR / CSRD readiness flags
  - Completeness check
"""

import asyncio
from datetime import datetime
from typing import Optional
import structlog

from calculation_engine.models.schemas import (
    ActivityDataPoint,
    BatchCalculationRequest,
    CalculationResult,
    CalculationMethod,
    CategorySummary,
    EmissionFactor,
    EmissionFactorSource,
    EmissionLineItem,
    GHGas,
    Scope3Category,
    ActivityUnit,
)
from calculation_engine.services.climatiq_client import (
    ClimatiqClient,
    ClimatiqFactorNotFound,
    ClimatiqError,
)
from calculation_engine.services.cache import EmissionFactorCache
from calculation_engine.data.emission_factors_india import (
    GWP100,
    get_grid_factor,
    get_fuel_factor,
    get_transport_factor,
    get_material_factor,
    INDIA_GRID_FACTORS,
    FUEL_FACTORS,
    TRANSPORT_FACTORS,
    MATERIAL_FACTORS,
    WASTE_FACTORS,
    SPEND_BASED_FACTORS_INR_LAKH,
    HOTEL_FACTORS,
)

log = structlog.get_logger()

# BRSR requires at minimum categories 1, 3, 4, 6, 7
BRSR_MANDATORY_CATEGORIES = {
    Scope3Category.PURCHASED_GOODS_SERVICES,
    Scope3Category.FUEL_ENERGY_ACTIVITIES,
    Scope3Category.UPSTREAM_TRANSPORTATION,
    Scope3Category.BUSINESS_TRAVEL,
    Scope3Category.EMPLOYEE_COMMUTING,
}

# CSRD requires comprehensive coverage
CSRD_MANDATORY_CATEGORIES = {
    Scope3Category.PURCHASED_GOODS_SERVICES,
    Scope3Category.CAPITAL_GOODS,
    Scope3Category.FUEL_ENERGY_ACTIVITIES,
    Scope3Category.UPSTREAM_TRANSPORTATION,
    Scope3Category.WASTE_GENERATED,
    Scope3Category.BUSINESS_TRAVEL,
    Scope3Category.EMPLOYEE_COMMUTING,
    Scope3Category.USE_OF_SOLD_PRODUCTS,
    Scope3Category.END_OF_LIFE_SOLD_PRODUCTS,
}


class CalculationEngine:
    """
    Main engine. Inject via FastAPI dependency injection.
    """

    def __init__(
        self,
        climatiq: Optional[ClimatiqClient] = None,
        cache: Optional[EmissionFactorCache] = None,
    ):
        self.climatiq = climatiq
        self.cache = cache

    # ──────────────────────────────────────────
    # PUBLIC: Calculate a full batch
    # ──────────────────────────────────────────

    async def calculate_batch(
        self, request: BatchCalculationRequest
    ) -> CalculationResult:
        """
        Process a full batch of activity data points.
        Runs individual calculations concurrently.
        """
        log.info(
            "batch_calculation_start",
            company_id=request.company_id,
            data_points=len(request.data_points),
            year=request.reporting_year,
        )

        # Run all calculations concurrently (max 50 at a time to avoid API rate limits)
        semaphore = asyncio.Semaphore(50)

        async def bounded_calc(dp: ActivityDataPoint) -> EmissionLineItem:
            async with semaphore:
                return await self.calculate_single(dp)

        tasks = [bounded_calc(dp) for dp in request.data_points]
        line_items = await asyncio.gather(*tasks, return_exceptions=True)

        # Separate successes from failures
        valid_items: list[EmissionLineItem] = []
        errors = []
        for i, result in enumerate(line_items):
            if isinstance(result, Exception):
                log.error(
                    "line_item_failed",
                    index=i,
                    activity_id=request.data_points[i].id,
                    error=str(result),
                )
                errors.append({"index": i, "error": str(result)})
            else:
                valid_items.append(result)

        if not valid_items:
            raise ValueError("All calculations failed. Check your input data.")

        result = self._aggregate(request, valid_items)

        log.info(
            "batch_calculation_complete",
            company_id=request.company_id,
            total_co2e=result.total_scope3_co2e_tonnes,
            items_processed=len(valid_items),
            items_failed=len(errors),
        )

        return result

    # ──────────────────────────────────────────
    # CORE: Single data point calculation
    # ──────────────────────────────────────────

    async def calculate_single(
        self, data_point: ActivityDataPoint
    ) -> EmissionLineItem:
        """
        Calculate CO2e for a single activity data point.

        Resolution order for emission factor:
          1. User-provided custom factor (highest trust)
          2. Climatiq API (most current, 50k+ factors)
          3. Redis cache (same as Climatiq but cached)
          4. India local database (offline fallback)
          5. Spend-based estimation (last resort)
        """

        ef = await self._resolve_emission_factor(data_point)
        co2e_kg = self._apply_formula(data_point, ef)
        co2e_tonnes = co2e_kg / 1000.0
        confidence = self._compute_confidence(data_point, ef)
        uncertainty = self._compute_uncertainty(co2e_tonnes, ef.uncertainty_pct)
        gas_breakdown = self._compute_gas_breakdown(data_point, co2e_kg)
        warnings = self._generate_warnings(data_point, ef, co2e_tonnes)

        return EmissionLineItem(
            activity_id=data_point.id,
            description=data_point.description,
            scope3_category=data_point.scope3_category,
            activity_type=data_point.activity_type,
            quantity=data_point.quantity,
            unit=data_point.unit,
            region=data_point.region,
            emission_factor_used=ef,
            co2e_kg=round(co2e_kg, 4),
            co2e_tonnes=round(co2e_tonnes, 6),
            method=data_point.method,
            confidence_score=confidence,
            uncertainty_range=uncertainty,
            gas_breakdown_kg=gas_breakdown,
            is_estimated=(data_point.method == CalculationMethod.SPEND_BASED),
            warnings=warnings,
        )

    # ──────────────────────────────────────────
    # FACTOR RESOLUTION
    # ──────────────────────────────────────────

    async def _resolve_emission_factor(
        self, dp: ActivityDataPoint
    ) -> EmissionFactor:
        """Multi-tier emission factor resolution with fallback chain."""

        # Tier 1: User-provided custom factor
        if dp.custom_emission_factor is not None:
            log.debug("ef_source_custom", activity_id=dp.id)
            return EmissionFactor(
                name=f"Custom — {dp.activity_type}",
                activity_id=f"custom_{dp.activity_type}",
                source=EmissionFactorSource.CUSTOM,
                region=dp.region,
                year=dp.reporting_period_end.year,
                value=dp.custom_emission_factor,
                unit=f"kgCO2e/{dp.unit.value}",
                uncertainty_pct=5.0,
                scope3_category=dp.scope3_category,
            )

        # Tier 2: Redis cache
        if self.cache:
            cached = await self.cache.get(
                dp.activity_type, dp.region, dp.reporting_period_end.year
            )
            if cached:
                log.debug("ef_source_cache", activity_id=dp.id)
                return cached

        # Tier 3: Climatiq API
        if self.climatiq:
            try:
                ef = await self._fetch_from_climatiq(dp)
                if ef:
                    log.debug("ef_source_climatiq", activity_id=dp.id)
                    if self.cache:
                        await self.cache.set(
                            dp.activity_type, dp.region,
                            dp.reporting_period_end.year, ef
                        )
                    return ef
            except (ClimatiqFactorNotFound, ClimatiqError) as e:
                log.warning("climatiq_fallback", activity_id=dp.id, reason=str(e))

        # Tier 4: India local database
        ef = self._fetch_from_local_db(dp)
        if ef:
            log.debug("ef_source_local", activity_id=dp.id)
            return ef

        # Tier 5: Spend-based fallback
        log.warning("ef_fallback_spend_based", activity_id=dp.id, activity_type=dp.activity_type)
        return self._spend_based_fallback(dp)

    async def _fetch_from_climatiq(
        self, dp: ActivityDataPoint
    ) -> Optional[EmissionFactor]:
        """Build Climatiq request and parse response."""
        payload = self.climatiq.build_estimate_payload(
            dp.activity_type, dp.quantity, dp.unit, dp.region
        )
        if not payload:
            return None

        response = await self.climatiq.estimate(
            activity_id=payload["emission_factor"]["activity_id"],
            parameters=payload["parameters"],
            region=dp.region,
            year=dp.reporting_period_end.year,
        )

        return EmissionFactor(
            name=response.get("emission_factor", {}).get("name", dp.activity_type),
            activity_id=response.get("emission_factor", {}).get("activity_id", ""),
            source=EmissionFactorSource.CLIMATIQ,
            region=dp.region,
            year=response.get("emission_factor", {}).get("year", 2023),
            value=response.get("co2e", 0),
            unit=f"kgCO2e/{dp.unit.value}",
            uncertainty_pct=8.0,
            scope3_category=dp.scope3_category,
        )

    def _fetch_from_local_db(
        self, dp: ActivityDataPoint
    ) -> Optional[EmissionFactor]:
        """Look up activity type in India hardcoded factor database."""
        activity = dp.activity_type.lower()

        try:
            # Electricity
            if activity == "electricity":
                return get_grid_factor(dp.region)

            # Fuels
            if activity in FUEL_FACTORS:
                return get_fuel_factor(activity, dp.region)

            # Transport
            if activity in TRANSPORT_FACTORS:
                return get_transport_factor(activity, dp.region)

            # Materials
            if activity in MATERIAL_FACTORS:
                return get_material_factor(activity, dp.region)

            # Waste
            if activity in WASTE_FACTORS:
                value = WASTE_FACTORS[activity]
                return EmissionFactor(
                    name=f"Waste — {activity}",
                    activity_id=f"waste_{activity}",
                    source=EmissionFactorSource.IPCC_AR6,
                    region=dp.region,
                    year=2023,
                    value=abs(value),
                    unit="kgCO2e/tonne",
                    uncertainty_pct=20.0,
                    scope3_category=Scope3Category.WASTE_GENERATED,
                )

            # Hotel
            if activity in HOTEL_FACTORS:
                return EmissionFactor(
                    name=f"Hotel — {dp.region}",
                    activity_id=f"hotel_{activity}",
                    source=EmissionFactorSource.IPCC_AR6,
                    region=dp.region,
                    year=2023,
                    value=HOTEL_FACTORS.get(activity, 20.0),
                    unit="kgCO2e/night",
                    uncertainty_pct=15.0,
                    scope3_category=Scope3Category.BUSINESS_TRAVEL,
                )

        except ValueError:
            pass

        return None

    def _spend_based_fallback(self, dp: ActivityDataPoint) -> EmissionFactor:
        """Last resort: spend-based estimation using sector averages."""
        sector_key = dp.activity_type.lower().replace(" ", "_")
        value_per_lakh = SPEND_BASED_FACTORS_INR_LAKH.get(sector_key, 50.0)

        return EmissionFactor(
            name=f"Spend-Based Estimate — {dp.activity_type}",
            activity_id=f"spend_based_{sector_key}",
            source=EmissionFactorSource.SEBI_BRSR,
            region=dp.region,
            year=2023,
            value=value_per_lakh,
            unit="kgCO2e/INR_lakh",
            uncertainty_pct=40.0,  # High uncertainty for spend-based
            scope3_category=dp.scope3_category,
        )

    # ──────────────────────────────────────────
    # FORMULA APPLICATION
    # ──────────────────────────────────────────

    def _apply_formula(
        self, dp: ActivityDataPoint, ef: EmissionFactor
    ) -> float:
        """
        CO2e (kg) = Activity Data × Emission Factor

        Special handling for:
        - Spend-based (INR → lakh conversion)
        - tonne.km (freight — includes weight)
        - Negative factors (recycling)
        """
        quantity = dp.quantity

        # Spend-based: convert INR to lakhs for factor application
        if dp.unit == ActivityUnit.INR:
            quantity = quantity / 100_000.0  # INR → lakhs

        # Freight: tonne.km is already combined
        # For mass-based: kg → tonne if factor is per tonne
        if dp.unit == ActivityUnit.KG and "tonne" in ef.unit:
            quantity = quantity / 1000.0

        # MWh → kWh if factor is per kWh
        if dp.unit == ActivityUnit.MWH and "kWh" in ef.unit:
            quantity = quantity * 1000.0

        # GJ → kWh (1 GJ = 277.78 kWh)
        if dp.unit == ActivityUnit.GJ and "kWh" in ef.unit:
            quantity = quantity * 277.78

        co2e_kg = quantity * ef.value
        return max(co2e_kg, 0.0)  # Never return negative (recycling handled separately)

    # ──────────────────────────────────────────
    # CONFIDENCE SCORING
    # ──────────────────────────────────────────

    def _compute_confidence(
        self, dp: ActivityDataPoint, ef: EmissionFactor
    ) -> float:
        """
        Confidence score 0.0–1.0 based on:
          - Data source quality
          - Calculation method
          - Evidence availability
          - Recency of emission factor
        """
        score = 1.0

        # Penalize by method
        method_penalties = {
            CalculationMethod.SUPPLIER_SPECIFIC: 0.0,
            CalculationMethod.AVERAGE_DATA: -0.1,
            CalculationMethod.HYBRID: -0.15,
            CalculationMethod.SPEND_BASED: -0.35,
        }
        score += method_penalties.get(dp.method, -0.1)

        # Penalize by EF source quality
        source_penalties = {
            EmissionFactorSource.CUSTOM: 0.0,
            EmissionFactorSource.CLIMATIQ: -0.05,
            EmissionFactorSource.SEBI_BRSR: -0.05,
            EmissionFactorSource.IPCC_AR6: -0.05,
            EmissionFactorSource.IEA: -0.05,
            EmissionFactorSource.EPA: -0.10,
        }
        score += source_penalties.get(ef.source, -0.10)

        # Penalize if no evidence attached
        if not dp.evidence_s3_key:
            score -= 0.10

        # Penalize stale factors
        current_year = datetime.now().year
        age = current_year - ef.year
        if age > 2:
            score -= 0.05 * (age - 2)

        return round(max(0.1, min(1.0, score)), 2)

    # ──────────────────────────────────────────
    # UNCERTAINTY
    # ──────────────────────────────────────────

    def _compute_uncertainty(
        self, co2e_tonnes: float, uncertainty_pct: float
    ) -> tuple[float, float]:
        """Return (low_estimate, high_estimate) in tCO2e."""
        margin = co2e_tonnes * (uncertainty_pct / 100.0)
        return (
            round(max(0.0, co2e_tonnes - margin), 6),
            round(co2e_tonnes + margin, 6),
        )

    # ──────────────────────────────────────────
    # GAS BREAKDOWN
    # ──────────────────────────────────────────

    def _compute_gas_breakdown(
        self, dp: ActivityDataPoint, co2e_kg: float
    ) -> dict[GHGas, float]:
        """
        Estimate per-gas breakdown using typical ratios for activity type.
        In supplier-specific mode, actual gas data would be used.
        """
        activity = dp.activity_type.lower()

        # Activity-specific typical gas compositions (fraction of total CO2e)
        compositions: dict[str, dict[GHGas, float]] = {
            "electricity":     {GHGas.CO2: 0.99, GHGas.CH4: 0.005, GHGas.N2O: 0.005},
            "diesel":          {GHGas.CO2: 0.985, GHGas.CH4: 0.007, GHGas.N2O: 0.008},
            "natural_gas":     {GHGas.CO2: 0.92, GHGas.CH4: 0.07, GHGas.N2O: 0.01},
            "coal_thermal":    {GHGas.CO2: 0.98, GHGas.CH4: 0.01, GHGas.N2O: 0.01},
            "road_freight_hgv":{GHGas.CO2: 0.985, GHGas.CH4: 0.007, GHGas.N2O: 0.008},
            "landfill_mixed":  {GHGas.CO2: 0.40, GHGas.CH4: 0.55, GHGas.N2O: 0.05},
            "default":         {GHGas.CO2: 0.97, GHGas.CH4: 0.02, GHGas.N2O: 0.01},
        }

        composition = compositions.get(activity, compositions["default"])
        return {
            gas: round(fraction * co2e_kg, 4)
            for gas, fraction in composition.items()
        }

    # ──────────────────────────────────────────
    # WARNINGS
    # ──────────────────────────────────────────

    def _generate_warnings(
        self, dp: ActivityDataPoint, ef: EmissionFactor, co2e_tonnes: float
    ) -> list[str]:
        warnings = []

        if dp.method == CalculationMethod.SPEND_BASED:
            warnings.append(
                "Spend-based method used — consider collecting activity data for higher accuracy"
            )

        if not dp.evidence_s3_key:
            warnings.append("No supporting document attached — upload invoice/bill for audit trail")

        if ef.uncertainty_pct > 20:
            warnings.append(
                f"High uncertainty ({ef.uncertainty_pct}%) — factor may not be region-specific"
            )

        if ef.source == EmissionFactorSource.EPA:
            warnings.append("US EPA factor used — India-specific factor preferred for BRSR compliance")

        age = datetime.now().year - ef.year
        if age > 3:
            warnings.append(f"Emission factor is {age} years old — consider using a more recent factor")

        if co2e_tonnes > 10000:
            warnings.append(
                "Unusually high emission value — please verify input quantity and unit"
            )

        return warnings

    # ──────────────────────────────────────────
    # AGGREGATION
    # ──────────────────────────────────────────

    def _aggregate(
        self,
        request: BatchCalculationRequest,
        line_items: list[EmissionLineItem],
    ) -> CalculationResult:
        """Aggregate line items into a full CalculationResult."""

        total_co2e = sum(item.co2e_tonnes for item in line_items)
        total_low = sum(item.uncertainty_range[0] for item in line_items)
        total_high = sum(item.uncertainty_range[1] for item in line_items)
        avg_confidence = sum(item.confidence_score for item in line_items) / len(line_items)

        # Group by category
        by_category_map: dict[Scope3Category, list[EmissionLineItem]] = {}
        for item in line_items:
            by_category_map.setdefault(item.scope3_category, []).append(item)

        category_summaries = []
        for cat, items in by_category_map.items():
            cat_total = sum(i.co2e_tonnes for i in items)
            dominant = max(items, key=lambda i: i.co2e_tonnes)
            category_summaries.append(
                CategorySummary(
                    category=cat,
                    category_name=cat.name.replace("_", " ").title(),
                    total_co2e_tonnes=round(cat_total, 4),
                    percentage_of_total=round((cat_total / total_co2e * 100) if total_co2e else 0, 2),
                    line_item_count=len(items),
                    avg_confidence=round(
                        sum(i.confidence_score for i in items) / len(items), 2
                    ),
                    dominant_activity=dominant.activity_type,
                )
            )

        # Sort by total emissions descending (hotspots first)
        category_summaries.sort(key=lambda c: c.total_co2e_tonnes, reverse=True)

        # Completeness
        covered = set(by_category_map.keys())
        all_categories = set(Scope3Category)
        missing = all_categories - covered
        completeness_pct = round(len(covered) / 15 * 100, 1)

        # Regulatory readiness
        brsr_ready = BRSR_MANDATORY_CATEGORIES.issubset(covered)
        csrd_ready = CSRD_MANDATORY_CATEGORIES.issubset(covered)

        notes = []
        if not brsr_ready:
            missing_brsr = BRSR_MANDATORY_CATEGORIES - covered
            notes.append(
                f"BRSR incomplete — missing categories: "
                f"{', '.join(c.name for c in missing_brsr)}"
            )
        if not csrd_ready:
            missing_csrd = CSRD_MANDATORY_CATEGORIES - covered
            notes.append(
                f"CSRD incomplete — missing categories: "
                f"{', '.join(c.name for c in missing_csrd)}"
            )

        return CalculationResult(
            company_id=request.company_id,
            reporting_year=request.reporting_year,
            calculated_at=datetime.utcnow().isoformat() + "Z",
            total_scope3_co2e_tonnes=round(total_co2e, 4),
            total_uncertainty_range=(round(total_low, 4), round(total_high, 4)),
            avg_confidence_score=round(avg_confidence, 2),
            by_category=category_summaries,
            line_items=line_items,
            categories_covered=list(covered),
            categories_missing=list(missing),
            completeness_pct=completeness_pct,
            brsr_ready=brsr_ready,
            csrd_ready=csrd_ready,
            notes=notes,
        )
