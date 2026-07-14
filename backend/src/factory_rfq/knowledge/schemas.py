from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class MaterialPricePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    material_grade: str = Field(min_length=1, max_length=255)
    form: str | None = Field(default=None, max_length=255)
    specification: str | None = Field(default=None, max_length=512)
    supplier: str | None = Field(default=None, max_length=512)
    price_minor: int = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)
    price_unit: str = Field(min_length=1, max_length=64)
    effective_from: date | None = None
    effective_to: date | None = None


class MaterialPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    material_grade: str = Field(min_length=1, max_length=255)
    standard: str | None = Field(default=None, max_length=255)
    temper: str | None = Field(default=None, max_length=255)
    form: str | None = Field(default=None, max_length=255)
    specification: str | None = Field(default=None, max_length=512)


class MachinePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    machine_code: str = Field(min_length=1, max_length=255)
    model: str = Field(min_length=1, max_length=255)
    process: str = Field(min_length=1, max_length=255)
    axis_count: int | None = Field(default=None, ge=1)
    x_travel_mm: float | None = Field(default=None, ge=0)
    y_travel_mm: float | None = Field(default=None, ge=0)
    z_travel_mm: float | None = Field(default=None, ge=0)
    accuracy_mm: float | None = Field(default=None, ge=0)


class ProcessCapabilityPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    capability_code: str = Field(min_length=1, max_length=255)
    process: str = Field(min_length=1, max_length=255)
    material_grade: str | None = Field(default=None, max_length=255)
    min_dimension_mm: float | None = Field(default=None, ge=0)
    max_dimension_mm: float | None = Field(default=None, ge=0)
    tolerance_mm: float | None = Field(default=None, ge=0)
    roughness_ra_um: float | None = Field(default=None, ge=0)


class QualityBoundaryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    boundary_code: str = Field(min_length=1, max_length=255)
    characteristic: str = Field(min_length=1, max_length=255)
    operator: str = Field(
        pattern="^(less_than|less_or_equal|greater_than|greater_or_equal|between)$"
    )
    limit_value: float
    upper_value: float | None = None
    unit: str = Field(min_length=1, max_length=64)
    process: str | None = Field(default=None, max_length=255)
    material_grade: str | None = Field(default=None, max_length=255)
    decision: str = Field(min_length=1, max_length=64)
