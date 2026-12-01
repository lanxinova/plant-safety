"""燃料作业风险与管控措施核查请求模型。"""
from typing import Annotated, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from app.models.hazard import HazardCategory, HazardLevel

FuelRiskKind = Literal[
    "UNLOADING_DUST_FIRE",
    "BUNKER_CLEARING",
    "CONVEYOR_LOCKOUT",
    "SAMPLER_INTERLOCK",
]


class FuelInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class FuelMeasureCheckInput(FuelInput):
    risk_kind: FuelRiskKind
    applicable: StrictBool
    implemented: Optional[StrictBool] = None
    evidence: Optional[str] = Field(default=None, max_length=300)
    not_applicable_reason: Optional[str] = Field(default=None, max_length=200)
    reference_code: Optional[str] = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def validate_applicability_and_evidence(self) -> "FuelMeasureCheckInput":
        evidence = self.evidence or None
        na_reason = self.not_applicable_reason or None
        ref_code = self.reference_code or None
        self.evidence = evidence
        self.not_applicable_reason = na_reason
        self.reference_code = ref_code

        if self.applicable:
            if self.implemented is None:
                raise ValueError("适用措施必须明确是否已落实(implemented)")
            if not evidence:
                raise ValueError("适用措施必须记录现场核查证据(evidence)")
            if na_reason is not None:
                raise ValueError("适用措施不能填写不适用原因")
        else:
            if not na_reason:
                raise ValueError("不适用措施必须填写不适用原因(not_applicable_reason)")
            if self.implemented is not None:
                raise ValueError("不适用措施不能标记落实状态(implemented)")
            if evidence is not None:
                raise ValueError("不适用措施无需填写落实核查证据")
        return self


class FuelCheckCreate(FuelInput):
    request_id: UUID
    operation_name: str = Field(min_length=1, max_length=200)
    work_location: str = Field(min_length=1, max_length=100)
    owner_dept: str = Field(default="燃料运行班", min_length=1, max_length=50)
    measures: list[FuelMeasureCheckInput] = Field(min_length=1, max_length=4)

    @field_validator("measures")
    @classmethod
    def distinct_measures(cls, measures: list[FuelMeasureCheckInput]) -> list[FuelMeasureCheckInput]:
        if len({m.risk_kind for m in measures}) != len(measures):
            raise ValueError("同一燃料作业风险措施不能重复登记")
        return measures


class ConfirmFuelHazardRequest(FuelInput):
    category: Optional[HazardCategory] = None
    level: HazardLevel = HazardLevel.GENERAL
    assignee: Optional[str] = Field(default=None, max_length=50)
    assignee_dept: Optional[str] = Field(default=None, max_length=50)
    deadline_days: Optional[Annotated[int, Field(strict=True, ge=1, le=30)]] = None
