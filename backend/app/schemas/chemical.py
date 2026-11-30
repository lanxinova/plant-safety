"""化学台账与核查请求。"""
from typing import Annotated, Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator


class ChemicalInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class MaterialCreate(ChemicalInput):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=100)
    location: str = Field(min_length=1, max_length=100)
    custodian: str = Field(min_length=1, max_length=50)
    sds_reference: str = Field(min_length=1, max_length=100)


class MovementCreate(ChemicalInput):
    delta: Annotated[int, Field(strict=True, ge=-1000000000, le=1000000000)]
    revision: Annotated[int, Field(strict=True, ge=0, lt=2147483647)]
    reason: str = Field(min_length=1, max_length=200)

    @field_validator("delta")
    @classmethod
    def nonzero(cls, delta: int) -> int:
        if delta == 0:
            raise ValueError("出入库件数须非零")
        return delta


class WorkRisk(ChemicalInput):
    kind: Literal["CONTACT", "RELEASE", "MISIDENTIFICATION"]
    control_checked: StrictBool


class AssessmentCreate(ChemicalInput):
    request_id: UUID
    work: str = Field(min_length=1, max_length=200)
    sds_checked: StrictBool
    label_checked: StrictBool
    authorization_checked: StrictBool
    risks: list[WorkRisk] = Field(min_length=1, max_length=3)

    @field_validator("risks")
    @classmethod
    def distinct_risks(cls, risks: list[WorkRisk]) -> list[WorkRisk]:
        if len({risk.kind for risk in risks}) != len(risks):
            raise ValueError("同一风险不能重复登记")
        return sorted(risks, key=lambda risk: risk.kind)
