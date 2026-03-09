"""
GreenScope — India Emission Factors Database
Hardcoded from official SEBI BRSR, CEA, MoEFCC, and IPCC AR6 sources.
These are used as fallback when Climatiq API is unavailable or for India-specific activities.

Sources:
  - CEA CO2 baseline (India grid): https://cea.nic.in/
  - IPCC AR6 GWP values (100-year)
  - MoEFCC India GHG inventory
  - SEBI BRSR Core framework defaults
"""

from calculation_engine.models.schemas import (
    EmissionFactor, EmissionFactorSource, Scope3Category, GHGas
)
from datetime import datetime

CURRENT_YEAR = datetime.now().year


# ──────────────────────────────────────────────
# IPCC AR6 GWP100 VALUES
# (used to convert CH4, N2O etc. → CO2e)
# ──────────────────────────────────────────────
GWP100 = {
    GHGas.CO2:  1.0,
    GHGas.CH4:  27.9,   # AR6 (fossil)
    GHGas.N2O:  273.0,  # AR6
    GHGas.HFC:  1526.0, # HFC-134a representative
    GHGas.PFC:  7380.0, # CF4 representative
    GHGas.SF6:  25200.0,
    GHGas.NF3:  17400.0,
}


# ──────────────────────────────────────────────
# INDIA GRID ELECTRICITY (CEA 2023)
# ──────────────────────────────────────────────
INDIA_GRID_FACTORS = {
    "IN":       0.716,  # National average kgCO2e/kWh (CEA 2022-23)
    "IN-MH":    0.680,  # Maharashtra (Western region)
    "IN-DL":    0.709,  # Delhi (Northern region)
    "IN-KA":    0.740,  # Karnataka
    "IN-TN":    0.820,  # Tamil Nadu
    "IN-GJ":    0.650,  # Gujarat
    "IN-WB":    0.930,  # West Bengal (coal-heavy)
    "IN-UP":    0.850,  # Uttar Pradesh
    # EU fallback
    "EU":       0.233,  # EU average 2023
    "GB":       0.207,  # UK 2023
    "US":       0.386,  # US average 2023
}


# ──────────────────────────────────────────────
# FUEL COMBUSTION FACTORS
# Source: IPCC AR6 / India MoEFCC
# Unit: kgCO2e per litre (liquid) or per kg (solid)
# ──────────────────────────────────────────────
FUEL_FACTORS = {
    # Liquid fuels (kgCO2e/litre)
    "diesel":           2.688,
    "petrol":           2.315,
    "aviation_fuel":    2.520,
    "furnace_oil":      3.179,
    "lpg":              1.557,   # per litre
    "cng_litre":        0.002,   # per litre (very low — gas)

    # Gaseous fuels (kgCO2e/kg)
    "natural_gas":      2.204,
    "cng_kg":           2.350,
    "lpg_kg":           2.983,
    "hydrogen_grey":    11.888,  # Grey hydrogen (SMR)
    "hydrogen_green":   0.0,

    # Solid fuels (kgCO2e/kg)
    "coal_thermal":     2.422,
    "coal_coking":      3.050,
    "lignite":          1.550,
    "biomass_wood":     0.015,   # Near-zero (biogenic)
    "biomass_agri":     0.020,
}


# ──────────────────────────────────────────────
# TRANSPORT EMISSION FACTORS
# Source: IPCC / GHG Protocol Freight Tool
# Unit: kgCO2e per tonne.km
# ──────────────────────────────────────────────
TRANSPORT_FACTORS = {
    # Road freight
    "road_freight_hgv":         0.0962,  # Heavy Goods Vehicle
    "road_freight_lgv":         0.1676,  # Light Goods Vehicle
    "road_freight_avg":         0.1100,  # Average truck India

    # Rail freight
    "rail_freight_india":       0.0035,  # Indian Railways (diesel)
    "rail_freight_electric":    0.0015,  # Electric rail

    # Sea freight
    "sea_freight_container":    0.0116,  # Container ship
    "sea_freight_bulk":         0.0075,  # Bulk carrier
    "sea_freight_tanker":       0.0100,

    # Air freight
    "air_freight_domestic":     0.8670,
    "air_freight_international":0.6020,

    # Passenger (kgCO2e per passenger.km)
    "bus_india":                0.0390,
    "train_india":              0.0145,
    "car_petrol":               0.1710,
    "car_diesel":               0.1630,
    "two_wheeler":              0.0830,
    "flight_domestic":          0.2550,
    "flight_short_haul":        0.1550,
    "flight_long_haul":         0.1950,
}


# ──────────────────────────────────────────────
# WASTE FACTORS
# Source: IPCC / India CPCB
# Unit: kgCO2e per tonne of waste
# ──────────────────────────────────────────────
WASTE_FACTORS = {
    "landfill_mixed":           467.0,
    "landfill_organic":         550.0,
    "incineration_general":     1000.0,
    "composting":               10.0,
    "recycling_paper":          -950.0,   # Negative = avoided emissions
    "recycling_plastic":        -1000.0,
    "recycling_metal":          -3000.0,
    "wastewater_treatment":     0.708,    # per m³
}


# ──────────────────────────────────────────────
# MATERIALS / PURCHASED GOODS
# Source: GHG Protocol / Ecoinvent averages
# Unit: kgCO2e per kg of material
# ──────────────────────────────────────────────
MATERIAL_FACTORS = {
    # Metals
    "steel_virgin":             1.890,
    "steel_recycled":           0.430,
    "aluminium_virgin":         11.46,
    "aluminium_recycled":       0.660,
    "copper":                   3.010,
    "iron":                     1.250,

    # Construction
    "cement":                   0.830,
    "concrete":                 0.130,
    "glass":                    0.850,
    "brick":                    0.230,

    # Chemicals
    "ammonia":                  1.700,
    "chlorine":                 1.300,
    "sulfuric_acid":            0.175,
    "plastic_pet":              3.140,
    "plastic_hdpe":             1.930,
    "rubber_natural":           1.290,

    # Paper / packaging
    "paper_virgin":             1.290,
    "paper_recycled":           0.920,
    "cardboard":                0.670,
    "plastic_packaging":        3.500,
}


# ──────────────────────────────────────────────
# SPEND-BASED FACTORS (India)
# Source: SEBI BRSR defaults / Environmentally Extended IO
# Unit: kgCO2e per INR (lakh)
# ──────────────────────────────────────────────
SPEND_BASED_FACTORS_INR_LAKH = {
    # Manufacturing sectors
    "steel_manufacturing":          85.0,
    "cement_manufacturing":         120.0,
    "chemical_manufacturing":       95.0,
    "auto_components":              45.0,
    "electronics_manufacturing":    30.0,
    "textile_manufacturing":        55.0,
    "food_processing":              40.0,
    "pharma_manufacturing":         35.0,

    # Services
    "it_services":                  8.0,
    "logistics_services":           60.0,
    "construction_services":        75.0,
    "facility_management":          20.0,
    "professional_services":        5.0,
    "banking_finance":              3.0,

    # Energy
    "coal_purchase":                2200.0,
    "natural_gas_purchase":         1800.0,
    "electricity_purchase":         900.0,
    "renewable_energy":             50.0,
}


# ──────────────────────────────────────────────
# HOTEL STAYS (Business Travel)
# Source: DEFRA / HCMI
# Unit: kgCO2e per room-night
# ──────────────────────────────────────────────
HOTEL_FACTORS = {
    "india_budget":         10.0,
    "india_midscale":       18.0,
    "india_luxury":         30.0,
    "europe_average":       22.0,
    "us_average":           25.0,
    "global_average":       20.0,
}


# ──────────────────────────────────────────────
# HELPER: Build EmissionFactor objects
# ──────────────────────────────────────────────

def get_grid_factor(region: str = "IN") -> EmissionFactor:
    value = INDIA_GRID_FACTORS.get(region, INDIA_GRID_FACTORS["IN"])
    return EmissionFactor(
        name=f"Grid Electricity — {region}",
        activity_id=f"electricity_supply_{region.lower()}",
        source=EmissionFactorSource.SEBI_BRSR if region.startswith("IN") else EmissionFactorSource.IEA,
        region=region,
        year=2023,
        value=value,
        unit="kgCO2e/kWh",
        uncertainty_pct=5.0,
        scope3_category=Scope3Category.FUEL_ENERGY_ACTIVITIES,
    )


def get_fuel_factor(fuel_type: str, region: str = "IN") -> EmissionFactor:
    value = FUEL_FACTORS.get(fuel_type)
    if value is None:
        raise ValueError(f"Unknown fuel type: {fuel_type}. Available: {list(FUEL_FACTORS.keys())}")
    unit = "kgCO2e/litre" if fuel_type in ("diesel", "petrol", "aviation_fuel", "furnace_oil", "lpg", "cng_litre") else "kgCO2e/kg"
    return EmissionFactor(
        name=f"Fuel Combustion — {fuel_type}",
        activity_id=f"fuel_{fuel_type}",
        source=EmissionFactorSource.IPCC_AR6,
        region=region,
        year=2023,
        value=value,
        unit=unit,
        uncertainty_pct=3.0,
        scope3_category=Scope3Category.FUEL_ENERGY_ACTIVITIES,
    )


def get_transport_factor(mode: str, region: str = "IN") -> EmissionFactor:
    value = TRANSPORT_FACTORS.get(mode)
    if value is None:
        raise ValueError(f"Unknown transport mode: {mode}. Available: {list(TRANSPORT_FACTORS.keys())}")
    unit = "kgCO2e/tonne.km" if "freight" in mode else "kgCO2e/passenger.km"
    return EmissionFactor(
        name=f"Transport — {mode}",
        activity_id=f"transport_{mode}",
        source=EmissionFactorSource.IPCC_AR6,
        region=region,
        year=2023,
        value=value,
        unit=unit,
        uncertainty_pct=8.0,
        scope3_category=Scope3Category.UPSTREAM_TRANSPORTATION,
    )


def get_material_factor(material: str, region: str = "IN") -> EmissionFactor:
    value = MATERIAL_FACTORS.get(material)
    if value is None:
        raise ValueError(f"Unknown material: {material}. Available: {list(MATERIAL_FACTORS.keys())}")
    return EmissionFactor(
        name=f"Material — {material}",
        activity_id=f"material_{material}",
        source=EmissionFactorSource.IPCC_AR6,
        region=region,
        year=2023,
        value=value,
        unit="kgCO2e/kg",
        uncertainty_pct=15.0,
        scope3_category=Scope3Category.PURCHASED_GOODS_SERVICES,
    )
