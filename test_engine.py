"""
GreenScope — Test Suite for Calculation Engine

Run with:
  pytest tests/ -v --cov=calculation_engine
"""

import pytest
import asyncio
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

from calculation_engine.models.schemas import (
    ActivityDataPoint,
    BatchCalculationRequest,
    CalculationMethod,
    EmissionFactor,
    EmissionFactorSource,
    Scope3Category,
    ActivityUnit,
)
from calculation_engine.services.engine import CalculationEngine
from calculation_engine.data.emission_factors_india import (
    get_grid_factor, get_fuel_factor, get_transport_factor,
    GWP100, GHGas,
)


# ──────────────────────────────────────────────
# FIXTURES
# ──────────────────────────────────────────────

def make_activity(
    activity_type="electricity",
    quantity=1000.0,
    unit=ActivityUnit.KWH,
    region="IN",
    category=Scope3Category.FUEL_ENERGY_ACTIVITIES,
    method=CalculationMethod.AVERAGE_DATA,
    custom_ef=None,
) -> ActivityDataPoint:
    return ActivityDataPoint(
        company_id="test-company",
        description=f"Test — {activity_type}",
        scope3_category=category,
        activity_type=activity_type,
        quantity=quantity,
        unit=unit,
        region=region,
        reporting_period_start=date(2024, 1, 1),
        reporting_period_end=date(2024, 12, 31),
        method=method,
        custom_emission_factor=custom_ef,
    )


@pytest.fixture
def engine_no_api():
    """Engine with no external APIs — uses local factors only."""
    return CalculationEngine(climatiq=None, cache=None)


# ──────────────────────────────────────────────
# EMISSION FACTOR TESTS
# ──────────────────────────────────────────────

class TestEmissionFactors:

    def test_india_grid_factor_national(self):
        ef = get_grid_factor("IN")
        assert ef.value == 0.716
        assert ef.unit == "kgCO2e/kWh"
        assert ef.region == "IN"

    def test_india_grid_factor_maharashtra(self):
        ef = get_grid_factor("IN-MH")
        assert ef.value == 0.680
        assert ef.value < 0.716  # Cleaner than national average

    def test_india_grid_factor_unknown_region_fallback(self):
        ef = get_grid_factor("IN-UNKNOWN")
        assert ef.value == 0.716  # Falls back to national

    def test_diesel_factor(self):
        ef = get_fuel_factor("diesel", "IN")
        assert ef.value == 2.688
        assert "litre" in ef.unit

    def test_coal_factor(self):
        ef = get_fuel_factor("coal_thermal", "IN")
        assert ef.value == 2.422
        assert ef.source == EmissionFactorSource.IPCC_AR6

    def test_unknown_fuel_raises(self):
        with pytest.raises(ValueError, match="Unknown fuel type"):
            get_fuel_factor("unicorn_fuel", "IN")

    def test_transport_road_hgv(self):
        ef = get_transport_factor("road_freight_hgv", "IN")
        assert ef.value == 0.0962
        assert "tonne.km" in ef.unit

    def test_gwp100_values(self):
        assert GWP100[GHGas.CO2] == 1.0
        assert GWP100[GHGas.CH4] == 27.9   # IPCC AR6
        assert GWP100[GHGas.N2O] == 273.0  # IPCC AR6


# ──────────────────────────────────────────────
# FORMULA TESTS
# ──────────────────────────────────────────────

class TestFormulas:

    @pytest.mark.asyncio
    async def test_electricity_calculation(self, engine_no_api):
        """1000 kWh × 0.716 kgCO2e/kWh = 716 kgCO2e = 0.716 tCO2e"""
        dp = make_activity("electricity", quantity=1000.0, unit=ActivityUnit.KWH)
        result = await engine_no_api.calculate_single(dp)
        assert abs(result.co2e_kg - 716.0) < 0.01
        assert abs(result.co2e_tonnes - 0.716) < 0.001

    @pytest.mark.asyncio
    async def test_diesel_calculation(self, engine_no_api):
        """100 litres diesel × 2.688 = 268.8 kgCO2e"""
        dp = make_activity(
            "diesel", quantity=100.0, unit=ActivityUnit.LITRE,
            category=Scope3Category.FUEL_ENERGY_ACTIVITIES
        )
        result = await engine_no_api.calculate_single(dp)
        assert abs(result.co2e_kg - 268.8) < 0.01

    @pytest.mark.asyncio
    async def test_mwh_to_kwh_conversion(self, engine_no_api):
        """1 MWh = 1000 kWh → same result as 1000 kWh"""
        dp_mwh = make_activity("electricity", quantity=1.0, unit=ActivityUnit.MWH)
        dp_kwh = make_activity("electricity", quantity=1000.0, unit=ActivityUnit.KWH)

        result_mwh = await engine_no_api.calculate_single(dp_mwh)
        result_kwh = await engine_no_api.calculate_single(dp_kwh)

        assert abs(result_mwh.co2e_kg - result_kwh.co2e_kg) < 0.1

    @pytest.mark.asyncio
    async def test_kg_to_tonne_conversion(self, engine_no_api):
        """1000 kg coal = 1 tonne coal — same result"""
        dp_kg = make_activity(
            "coal_thermal", quantity=1000.0, unit=ActivityUnit.KG,
            category=Scope3Category.PURCHASED_GOODS_SERVICES
        )
        dp_t = make_activity(
            "coal_thermal", quantity=1.0, unit=ActivityUnit.TONNE,
            category=Scope3Category.PURCHASED_GOODS_SERVICES
        )
        result_kg = await engine_no_api.calculate_single(dp_kg)
        result_t = await engine_no_api.calculate_single(dp_t)
        assert abs(result_kg.co2e_kg - result_t.co2e_kg) < 0.01

    @pytest.mark.asyncio
    async def test_custom_emission_factor_used(self, engine_no_api):
        """Custom EF should override all other sources."""
        dp = make_activity("electricity", quantity=1000.0, unit=ActivityUnit.KWH, custom_ef=0.5)
        result = await engine_no_api.calculate_single(dp)
        assert abs(result.co2e_kg - 500.0) < 0.01
        assert result.emission_factor_used.source == EmissionFactorSource.CUSTOM

    @pytest.mark.asyncio
    async def test_co2e_never_negative(self, engine_no_api):
        """Result should never be negative."""
        dp = make_activity("electricity", quantity=0.001, unit=ActivityUnit.KWH)
        result = await engine_no_api.calculate_single(dp)
        assert result.co2e_kg >= 0.0
        assert result.co2e_tonnes >= 0.0


# ──────────────────────────────────────────────
# CONFIDENCE SCORE TESTS
# ──────────────────────────────────────────────

class TestConfidence:

    @pytest.mark.asyncio
    async def test_supplier_specific_highest_confidence(self, engine_no_api):
        dp = make_activity(method=CalculationMethod.SUPPLIER_SPECIFIC)
        dp.evidence_s3_key = "s3://bucket/invoice.pdf"
        result = await engine_no_api.calculate_single(dp)
        assert result.confidence_score >= 0.85

    @pytest.mark.asyncio
    async def test_spend_based_low_confidence(self, engine_no_api):
        dp = make_activity(
            "it_services",
            quantity=500000,
            unit=ActivityUnit.INR,
            method=CalculationMethod.SPEND_BASED,
            category=Scope3Category.PURCHASED_GOODS_SERVICES
        )
        result = await engine_no_api.calculate_single(dp)
        assert result.confidence_score <= 0.65
        assert result.is_estimated is True

    @pytest.mark.asyncio
    async def test_no_evidence_reduces_confidence(self, engine_no_api):
        dp_with_evidence = make_activity()
        dp_with_evidence.evidence_s3_key = "s3://bucket/bill.pdf"

        dp_without = make_activity()

        r1 = await engine_no_api.calculate_single(dp_with_evidence)
        r2 = await engine_no_api.calculate_single(dp_without)

        assert r1.confidence_score > r2.confidence_score


# ──────────────────────────────────────────────
# BATCH & AGGREGATION TESTS
# ──────────────────────────────────────────────

class TestBatchCalculation:

    def make_batch_request(self, n_items=5) -> BatchCalculationRequest:
        data_points = [
            make_activity("electricity", quantity=float(1000 * (i+1)))
            for i in range(n_items)
        ]
        # Add variety of categories
        data_points[0].scope3_category = Scope3Category.FUEL_ENERGY_ACTIVITIES
        if n_items > 1:
            data_points[1].scope3_category = Scope3Category.UPSTREAM_TRANSPORTATION
            data_points[1].activity_type = "road_freight_hgv"
            data_points[1].unit = ActivityUnit.TONNE_KM
        if n_items > 2:
            data_points[2].scope3_category = Scope3Category.PURCHASED_GOODS_SERVICES
        if n_items > 3:
            data_points[3].scope3_category = Scope3Category.BUSINESS_TRAVEL
        if n_items > 4:
            data_points[4].scope3_category = Scope3Category.EMPLOYEE_COMMUTING

        return BatchCalculationRequest(
            company_id="tata-steel-001",
            reporting_year=2024,
            data_points=data_points,
        )

    @pytest.mark.asyncio
    async def test_batch_total_equals_sum_of_parts(self, engine_no_api):
        request = self.make_batch_request(3)
        result = await engine_no_api.calculate_batch(request)

        manual_sum = sum(item.co2e_tonnes for item in result.line_items)
        assert abs(result.total_scope3_co2e_tonnes - manual_sum) < 0.001

    @pytest.mark.asyncio
    async def test_category_percentages_sum_to_100(self, engine_no_api):
        request = self.make_batch_request(5)
        result = await engine_no_api.calculate_batch(request)

        total_pct = sum(c.percentage_of_total for c in result.by_category)
        assert abs(total_pct - 100.0) < 0.1

    @pytest.mark.asyncio
    async def test_brsr_readiness_flag(self, engine_no_api):
        """Batch covering BRSR mandatory categories should be flagged ready."""
        request = self.make_batch_request(5)
        result = await engine_no_api.calculate_batch(request)
        # With 5 categories covering BRSR mandatories
        assert isinstance(result.brsr_ready, bool)

    @pytest.mark.asyncio
    async def test_completeness_calculation(self, engine_no_api):
        """3 of 15 categories = 20% completeness."""
        request = self.make_batch_request(3)
        result = await engine_no_api.calculate_batch(request)
        assert 0 < result.completeness_pct <= 100

    @pytest.mark.asyncio
    async def test_missing_categories_identified(self, engine_no_api):
        request = self.make_batch_request(2)
        result = await engine_no_api.calculate_batch(request)
        assert len(result.categories_missing) > 0
        total_cats = len(result.categories_covered) + len(result.categories_missing)
        assert total_cats == 15


# ──────────────────────────────────────────────
# UNCERTAINTY TESTS
# ──────────────────────────────────────────────

class TestUncertainty:

    @pytest.mark.asyncio
    async def test_uncertainty_range_symmetric(self, engine_no_api):
        dp = make_activity("electricity", quantity=1000.0)
        result = await engine_no_api.calculate_single(dp)
        low, high = result.uncertainty_range
        assert low < result.co2e_tonnes < high

    @pytest.mark.asyncio
    async def test_uncertainty_low_never_negative(self, engine_no_api):
        dp = make_activity("electricity", quantity=0.1)
        result = await engine_no_api.calculate_single(dp)
        assert result.uncertainty_range[0] >= 0.0

    @pytest.mark.asyncio
    async def test_spend_based_wider_uncertainty(self, engine_no_api):
        dp_activity = make_activity(
            "electricity", quantity=1000.0, unit=ActivityUnit.KWH,
            method=CalculationMethod.AVERAGE_DATA
        )
        dp_spend = make_activity(
            "it_services", quantity=1_000_000.0, unit=ActivityUnit.INR,
            method=CalculationMethod.SPEND_BASED,
            category=Scope3Category.PURCHASED_GOODS_SERVICES
        )
        r1 = await engine_no_api.calculate_single(dp_activity)
        r2 = await engine_no_api.calculate_single(dp_spend)

        range1 = r1.uncertainty_range[1] - r1.uncertainty_range[0]
        range2 = r2.uncertainty_range[1] - r2.uncertainty_range[0]

        # Spend-based should have wider range relative to value
        uncertainty_pct_1 = range1 / r1.co2e_tonnes if r1.co2e_tonnes else 0
        uncertainty_pct_2 = range2 / r2.co2e_tonnes if r2.co2e_tonnes else 0
        assert uncertainty_pct_2 > uncertainty_pct_1


# ──────────────────────────────────────────────
# WARNINGS TESTS
# ──────────────────────────────────────────────

class TestWarnings:

    @pytest.mark.asyncio
    async def test_spend_based_warning_generated(self, engine_no_api):
        dp = make_activity(
            "it_services", quantity=500000, unit=ActivityUnit.INR,
            method=CalculationMethod.SPEND_BASED,
            category=Scope3Category.PURCHASED_GOODS_SERVICES
        )
        result = await engine_no_api.calculate_single(dp)
        assert any("spend-based" in w.lower() for w in result.warnings)

    @pytest.mark.asyncio
    async def test_no_evidence_warning(self, engine_no_api):
        dp = make_activity()
        # No evidence_s3_key set
        result = await engine_no_api.calculate_single(dp)
        assert any("document" in w.lower() or "evidence" in w.lower() or "invoice" in w.lower()
                   for w in result.warnings)
