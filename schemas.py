"""
GreenScope — Calculation Engine Schemas
Input/Output Pydantic models for all calculation flows
"""
from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from .enums import (
    ActivityUnit, CalculationMethod, DataQuality,
    EmissionGas, RecordStatus, Region, Scope3Category, SupplierRiskLevel
)


# ---------------------------------------------------------------------------
# Emission Factor
# ---------------------------------------------------------------------------

class EmissionFactor(BaseModel):
    """A single emission factor from any source"""
    id: str
    name: str
    category: Scope3Category
    activity_type: str
    region: Region = Region.GLOBAL
    value: float                            # kgCO2e per unit
    unit: ActivityUnit
    gas_breakdown: dict[str, float] = Field(default_factory=dict)
    source: str                             # "IPCC", "EPA", "Ecoinvent", "Climatiq", "SEBI_BRSR"
    source_year: int
    valid_from: date
    valid_to: Optional[date] = None
    uncertainty_pct: float = 10.0


class EmissionFactorResult(BaseModel):
    primary: EmissionFactor
    alternatives: list[EmissionFactor] = Field(default_factory=list)
    lookup_method: str
    cache_hit: bool = False


# ---------------------------------------------------------------------------
# Activity Data Input
# ---------------------------------------------------------------------------

class ActivityDataInput(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    company_id: UUID
    supplier_id: Optional[UUID] = None
    supplier_name: Optional[str] = None

    scope3_category: Scope3Category
    activity_description: str
    activity_type: Optional[str] = None

    quantity: float = Field(gt=0)
    unit: ActivityUnit

    region: Region = Region.INDIA
    reporting_period_start: date
    reporting_period_end: date

    calculation_method: CalculationMethod = CalculationMethod.AVERAGE_DATA
    custom_emission_factor: Optional[float] = None

    evidence_s3_key: Optional[str] = None
    evidence_description: Optional[str] = None

    submitted_at: datetime = Field(default_factory=datetime.utcnow)
    submitted_by: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("quantity")
    @classmethod
    def quantity_must_be_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Quantity must be positive")
        return round(v, 6)

    @model_validator(mode="after")
    def period_must_be_valid(self) -> "ActivityDataInput":
        if self.reporting_period_end < self.reporting_period_start:
            raise ValueError("reporting_period_end must be after reporting_period_start")
        return self


# ---------------------------------------------------------------------------
# Calculation Result
# ---------------------------------------------------------------------------

class GasBreakdown(BaseModel):
    co2_kg: float = 0.0
    ch4_kg: float = 0.0
    n2o_kg: float = 0.0
    other_kg: float = 0.0

    @property
    def total_co2e_kg(self) -> float:
        # GWP100 values per IPCC AR6
        return (
            self.co2_kg * 1 +
            self.ch4_kg * 27.9 +
            self.n2o_kg * 273.0 +
            self.other_kg
        )


class UncertaintyRange(BaseModel):
    lower_bound_tco2e: float
    upper_bound_tco2e: float
    confidence_level_pct: float = 90.0
    uncertainty_pct: float


class CalculationResult(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    input_id: UUID

    co2e_tonnes: float
    co2e_kg: float
    gas_breakdown: GasBreakdown

    emission_factor: EmissionFactor
    emission_factor_source: str
    factor_applied: float

    calculation_method: CalculationMethod
    data_quality: DataQuality
    confidence_score: float = Field(ge=0, le=1)
    uncertainty: UncertaintyRange

    calculation_steps: list[str]
    warnings: list[str] = Field(default_factory=list)
    status: RecordStatus = RecordStatus.CALCULATED
    calculated_at: datetime = Field(default_factory=datetime.utcnow)


class BatchCalculationRequest(BaseModel):
    company_id: UUID
    records: list[ActivityDataInput] = Field(min_length=1, max_length=500)
    reporting_period_start: date
    reporting_period_end: date
    submitted_by: str


class BatchCalculationResult(BaseModel):
    batch_id: UUID = Field(default_factory=uuid4)
    company_id: UUID

    total_records: int
    successful: int
    failed: int
    warnings_count: int

    results: list[CalculationResult]
    errors: list[dict]

    total_co2e_tonnes: float
    by_scope3_category: dict[str, float]
    by_supplier: dict[str, float]
    top_emission_sources: list[dict]

    calculated_at: datetime = Field(default_factory=datetime.utcnow)


class SupplierEmissionProfile(BaseModel):
    supplier_id: UUID
    supplier_name: str
    company_id: UUID
    reporting_period: str

    total_co2e_tonnes: float
    total_spend_inr: Optional[float] = None
    carbon_intensity: Optional[float] = None

    scope3_categories: list[Scope3Category]
    data_quality: DataQuality
    record_count: int

    industry_median_intensity: Optional[float] = None
    percentile_rank: Optional[float] = None
    risk_level: SupplierRiskLevel = SupplierRiskLevel.MEDIUM
    risk_flags: list[str] = Field(default_factory=list)

    prev_period_co2e: Optional[float] = None
    yoy_change_pct: Optional[float] = None


class BRSRReportRequest(BaseModel):
    company_id: UUID
    financial_year: str
    include_categories: list[Scope3Category] = Field(default_factory=list)
    include_supplier_details: bool = True
    include_uncertainty: bool = True
