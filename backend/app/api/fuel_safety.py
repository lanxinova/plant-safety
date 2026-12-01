"""燃料作业风险及管控措施核查、未落实措施幂等转隐患与整改复核追溯。"""
from datetime import datetime, timedelta
from hashlib import sha256
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, require_min_role
from app.models.hazard import (
    Hazard,
    HazardArea,
    HazardCategory,
    HazardStatus,
)
from app.models.integration_receipt import IntegrationReceipt
from app.models.safety_check import (
    CheckFrequency,
    CheckPlanStatus,
    CheckRecordStatus,
    SafetyCheckPlan,
    SafetyCheckRecord,
)
from app.models.user import User, UserRole
from app.schemas.fuel_check import ConfirmFuelHazardRequest, FuelCheckCreate
from app.schemas.hazard import HazardResponse
from app.utils.hazard_deadlines import deadline_for, max_deadline_days
from app.utils.hazard_numbers import allocate_hazard_number
from app.utils.helpers import api_response, paginate_response

router = APIRouter(prefix="/api/fuel-safety", tags=["燃料作业安全"])

FUEL_SYSTEM_PLAN_MARKER = "[SYSTEM:FUEL-RISK]"
FUEL_HAZARD_SOURCE = "fuel-safety-check"

FUEL_RISK_CATALOG: dict[str, dict] = {
    "UNLOADING_DUST_FIRE": {
        "risk_label": "卸煤栈桥煤尘积聚与自燃风险",
        "control_measure": "作业前投运喷雾抑尘并记录栈桥积粉清扫与测温值",
        "default_category": HazardCategory.FIRE_PROTECTION,
        "clause_ref": {
            "source_repo": "lanxinova/askdoc",
            "doc_code": "SIM-FUEL-REG-01",
            "version": "v2.0",
            "clause": "4.2",
        },
    },
    "BUNKER_CLEARING": {
        "risk_label": "原煤仓清堵坍塌与有限空间窒息风险",
        "control_measure": "核对有限空间先通风再检测后作业记录及仓外专责监护签名",
        "default_category": HazardCategory.CONFINED_SPACE,
        "clause_ref": {
            "source_repo": "lanxinova/askdoc",
            "doc_code": "SIM-FUEL-REG-01",
            "version": "v2.0",
            "clause": "5.1",
        },
    },
    "CONVEYOR_LOCKOUT": {
        "risk_label": "输煤皮带检修机械卷入风险",
        "control_measure": "核对皮带驱动断电挂牌上锁编号与双向拉线急停试验记录",
        "default_category": HazardCategory.MECHANICAL,
        "clause_ref": {
            "source_repo": "lanxinova/askdoc",
            "doc_code": "SIM-FUEL-REG-01",
            "version": "v2.0",
            "clause": "6.3",
        },
    },
    "SAMPLER_INTERLOCK": {
        "risk_label": "采制样机械运动部件防护联锁失效风险",
        "control_measure": "核对采样头及破碎机防护罩联锁完好记录与设备检定快照编号",
        "default_category": HazardCategory.MECHANICAL,
        "clause_ref": {
            "source_repo": "lanxinova/askdoc",
            "doc_code": "SIM-FUEL-REG-01",
            "version": "v2.0",
            "clause": "7.1",
        },
    },
}


def _ensure_fuel_plan(db: Session) -> SafetyCheckPlan:
    plan = (
        db.query(SafetyCheckPlan)
        .filter_by(description=FUEL_SYSTEM_PLAN_MARKER)
        .order_by(SafetyCheckPlan.id.asc())
        .first()
    )
    if plan is not None:
        return plan
    template = [
        {
            "seq": idx,
            "risk_kind": kind,
            "content": meta["risk_label"],
            "standard": meta["control_measure"],
            "clause_ref": meta["clause_ref"],
        }
        for idx, (kind, meta) in enumerate(FUEL_RISK_CATALOG.items(), start=1)
    ]
    plan = SafetyCheckPlan(
        name="燃料作业风险与措施核查计划",
        area=HazardArea.FUEL.value,
        frequency=CheckFrequency.ADHOC,
        owner_dept="燃料部",
        description=FUEL_SYSTEM_PLAN_MARKER,
        item_template=json.dumps(template, ensure_ascii=False),
        status=CheckPlanStatus.ACTIVE,
    )
    db.add(plan)
    db.flush()
    return plan


def _hazard_trace_dict(hazard: Optional[Hazard]) -> Optional[dict]:
    if hazard is None:
        return None
    return {
        "hazard_id": hazard.id,
        "hazard_code": hazard.hazard_code,
        "status": hazard.status.value,
        "level": hazard.level.value,
        "category": hazard.category.value,
        "assignee": hazard.assignee,
        "assignee_dept": hazard.assignee_dept,
        "deadline": hazard.deadline.isoformat() if hazard.deadline else None,
        "rectification_measure": hazard.rectification_measure,
        "rectified_at": hazard.rectified_at.isoformat() if hazard.rectified_at else None,
        "verifier": hazard.verifier,
        "verification_notes": hazard.verification_notes,
        "verified_at": hazard.verified_at.isoformat() if hazard.verified_at else None,
    }


def _enrich_fuel_record(db: Session, record: SafetyCheckRecord) -> dict:
    raw_items = json.loads(record.result_items) if record.result_items else []
    hazard_ids = sorted({it["hazard_id"] for it in raw_items if it.get("hazard_id")})
    hazards_by_id = {}
    if hazard_ids:
        rows = db.query(Hazard).filter(Hazard.id.in_(hazard_ids)).all()
        hazards_by_id = {row.id: row for row in rows}

    enriched_items = []
    work_location = None
    owner_dept = record.plan.owner_dept if record.plan else "燃料部"
    for item in raw_items:
        copied = dict(item)
        if work_location is None and copied.get("work_location"):
            work_location = copied["work_location"]
        if copied.get("owner_dept"):
            owner_dept = copied["owner_dept"]
        hid = copied.get("hazard_id")
        copied["hazard_trace"] = _hazard_trace_dict(hazards_by_id.get(hid)) if hid else None
        enriched_items.append(copied)

    return {
        "id": record.id,
        "record_code": record.record_code,
        "plan_id": record.plan_id,
        "plan_name": record.plan.name if record.plan else None,
        "area": record.plan.area if record.plan else HazardArea.FUEL.value,
        "operation_name": record.summary,
        "work_location": work_location,
        "owner_dept": owner_dept,
        "scheduled_date": record.scheduled_date,
        "inspector": record.inspector,
        "started_at": record.started_at,
        "completed_at": record.completed_at,
        "result_items": enriched_items,
        "total_items": record.total_items,
        "applicable_count": sum(1 for it in enriched_items if it.get("applicable") is True),
        "nonconformant_count": record.nonconformant_count,
        "status": record.status,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def _build_result_items(payload: FuelCheckCreate) -> list[dict]:
    items = []
    for idx, measure in enumerate(payload.measures, start=1):
        meta = FUEL_RISK_CATALOG[measure.risk_kind]
        conformant = (not measure.applicable) or bool(measure.implemented)
        notes = (
            measure.evidence
            if measure.applicable
            else f"不适用：{measure.not_applicable_reason}"
        )
        items.append(
            {
                "seq": idx,
                "risk_kind": measure.risk_kind,
                "content": meta["risk_label"],
                "standard": meta["control_measure"],
                "clause_ref": meta["clause_ref"],
                "applicable": measure.applicable,
                "implemented": measure.implemented,
                "evidence": measure.evidence,
                "not_applicable_reason": measure.not_applicable_reason,
                "reference_code": measure.reference_code,
                "work_location": payload.work_location,
                "owner_dept": payload.owner_dept,
                "conformant": conformant,
                "notes": notes,
                "hazard_id": None,
            }
        )
    return items


def _strip_mutable_fields(items: list[dict]) -> list[dict]:
    return [
        {k: v for k, v in item.items() if k not in ("hazard_id", "hazard_trace")}
        for item in items
    ]


@router.get("/risk-catalog")
def get_fuel_risk_catalog(_: User = Depends(get_current_user)):
    data = [
        {
            "risk_kind": kind,
            "risk_label": meta["risk_label"],
            "control_measure": meta["control_measure"],
            "default_category": meta["default_category"].value,
            "clause_ref": meta["clause_ref"],
        }
        for kind, meta in FUEL_RISK_CATALOG.items()
    ]
    return api_response(data=data)


@router.get("/records")
def list_fuel_records(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    q = db.query(SafetyCheckRecord).filter(SafetyCheckRecord.record_code.startswith("FL-"))
    total = q.count()
    rows = (
        q.order_by(SafetyCheckRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    items = [_enrich_fuel_record(db, row) for row in rows]
    return api_response(data=paginate_response(items, total, page, page_size))


@router.get("/records/{record_id}")
def get_fuel_record(
    record_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    record = db.get(SafetyCheckRecord, record_id)
    if not record or not record.record_code.startswith("FL-"):
        raise HTTPException(404, "燃料作业核查记录不存在")
    return api_response(data=_enrich_fuel_record(db, record))


@router.post("/records")
def create_fuel_record(
    payload: FuelCheckCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_min_role(UserRole.OPERATOR)),
):
    code = f"FL-{payload.request_id}"
    expected_items = _build_result_items(payload)
    expected_stripped = _strip_mutable_fields(expected_items)

    existing = db.query(SafetyCheckRecord).filter_by(record_code=code).first()
    if existing is not None:
        recorded = _strip_mutable_fields(json.loads(existing.result_items or "[]"))
        if (
            existing.inspector != user.username
            or existing.summary != payload.operation_name
            or recorded != expected_stripped
        ):
            raise HTTPException(409, "请求编号已用于另一项燃料作业核查")
        return api_response(message="核查记录已存在（幂等返回）", data=_enrich_fuel_record(db, existing))

    now = datetime.utcnow()
    plan = _ensure_fuel_plan(db)
    nonconformant = sum(1 for item in expected_items if not item["conformant"])
    record = SafetyCheckRecord(
        record_code=code,
        plan_id=plan.id,
        scheduled_date=now.date(),
        started_at=now,
        completed_at=now,
        inspector=user.username,
        summary=payload.operation_name,
        result_items=json.dumps(expected_items, ensure_ascii=False),
        total_items=len(expected_items),
        nonconformant_count=nonconformant,
        status=CheckRecordStatus.COMPLETED,
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(SafetyCheckRecord).filter_by(record_code=code).first()
        if existing is None:
            raise
        recorded = _strip_mutable_fields(json.loads(existing.result_items or "[]"))
        if (
            existing.inspector != user.username
            or existing.summary != payload.operation_name
            or recorded != expected_stripped
        ):
            raise HTTPException(409, "请求编号已用于另一项燃料作业核查")
        return api_response(message="核查记录已存在（幂等返回）", data=_enrich_fuel_record(db, existing))

    db.refresh(record)
    return api_response(
        message=f"燃料作业核查已提交，{nonconformant} 项未落实措施待确认",
        data=_enrich_fuel_record(db, record),
    )


def _build_hazard_description(record: SafetyCheckRecord, item: dict) -> str:
    parts = [
        f"来源：燃料作业风险核查 {record.record_code} 第 {item['seq']} 项",
        f"作业名称：{record.summary or ''}",
        f"作业位置：{item.get('work_location') or ''}",
        f"风险辨识：{item.get('content') or ''}",
        f"管控措施：{item.get('standard') or ''}",
        f"现场核查证据：{item.get('evidence') or ''}",
    ]
    clause = item.get("clause_ref")
    if isinstance(clause, dict):
        parts.append(
            f"规程依据：{clause.get('doc_code')} {clause.get('version')} 条款 {clause.get('clause')}"
        )
    if item.get("reference_code"):
        parts.append(f"关联单据/快照：{item['reference_code']}")
    return "\n".join(parts)


@router.post("/records/{record_id}/measures/{seq}/confirm-hazard")
def confirm_unimplemented_measure_to_hazard(
    record_id: int,
    seq: int,
    payload: ConfirmFuelHazardRequest,
    db: Session = Depends(get_db),
    current: User = Depends(require_min_role(UserRole.OPERATOR)),
):
    """将未落实的适用管控措施幂等确认为既有隐患模型；重复提交只生成一项。"""
    record = db.get(SafetyCheckRecord, record_id)
    if not record or not record.record_code.startswith("FL-"):
        raise HTTPException(404, "燃料作业核查记录不存在")
    if record.status != CheckRecordStatus.COMPLETED:
        raise HTTPException(400, "仅已完成的核查记录可确认转隐患")

    initial_items = json.loads(record.result_items) if record.result_items else []
    initial_target = next((it for it in initial_items if it.get("seq") == seq), None)
    if initial_target is None:
        raise HTTPException(404, f"措施项 {seq} 不存在")
    if initial_target.get("applicable") is False:
        raise HTTPException(400, "不适用措施无需转隐患")
    if initial_target.get("implemented") is not False or initial_target.get("conformant") is True:
        raise HTTPException(400, "已落实措施无需转隐患")

    meta = FUEL_RISK_CATALOG.get(initial_target.get("risk_kind", ""))
    default_cat = meta["default_category"] if meta else HazardCategory.OTHER
    category = payload.category or default_cat
    maximum_days = max_deadline_days(payload.level)
    deadline_days = maximum_days if payload.deadline_days is None else payload.deadline_days
    if not 1 <= deadline_days <= maximum_days:
        raise HTTPException(422, f"整改天数须为 1 至 {maximum_days} 天")

    confirm_spec = {
        "record_id": record_id,
        "seq": seq,
        "category": category.value,
        "level": payload.level.value,
        "assignee": payload.assignee or None,
        "assignee_dept": payload.assignee_dept or None,
        "deadline_days": deadline_days,
    }
    fingerprint = sha256(
        json.dumps(confirm_spec, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    external_no = f"{record.record_code}-{seq}"

    for _ in range(8):
        db.expire_all()
        rec = db.get(SafetyCheckRecord, record_id)
        if rec is None:
            raise HTTPException(404, "燃料作业核查记录不存在")

        receipt = (
            db.query(IntegrationReceipt)
            .filter_by(external_source=FUEL_HAZARD_SOURCE, external_no=external_no)
            .first()
        )
        raw_json = rec.result_items or "[]"
        items = json.loads(raw_json)
        target = next((it for it in items if it.get("seq") == seq), None)
        if target is None:
            raise HTTPException(404, f"措施项 {seq} 不存在")

        if receipt is not None:
            if receipt.payload_hash != fingerprint:
                raise HTTPException(409, "该未落实措施已按不同参数转为隐患，请直接核对既有隐患单")
            hazard = db.get(Hazard, receipt.hazard_id)
            if hazard is None:
                raise HTTPException(409, "既有隐患引用缺失，请核对数据库")
            if target.get("hazard_id") != hazard.id:
                target["hazard_id"] = hazard.id
                db.execute(
                    update(SafetyCheckRecord)
                    .where(SafetyCheckRecord.id == rec.id, SafetyCheckRecord.result_items == raw_json)
                    .values(result_items=json.dumps(items, ensure_ascii=False))
                )
                db.commit()
                db.refresh(rec)
            return api_response(
                message="该未落实措施已关联既有隐患单（幂等返回）",
                data={
                    "replayed": True,
                    "hazard_id": hazard.id,
                    "hazard_code": hazard.hazard_code,
                    "hazard": HazardResponse.model_validate(hazard).model_dump(),
                    "record": _enrich_fuel_record(db, rec),
                },
            )

        if target.get("hazard_id"):
            hazard = db.get(Hazard, target["hazard_id"])
            if hazard is None:
                raise HTTPException(409, "措施关联的隐患不存在")
            if (
                hazard.category != category
                or hazard.level != payload.level
                or (hazard.assignee or None) != (payload.assignee or None)
                or (hazard.assignee_dept or None) != (payload.assignee_dept or None)
            ):
                raise HTTPException(409, "该未落实措施已在安全检查入口转为不同参数的隐患")
            return api_response(
                message="该未落实措施已关联既有隐患单（幂等返回）",
                data={
                    "replayed": True,
                    "hazard_id": hazard.id,
                    "hazard_code": hazard.hazard_code,
                    "hazard": HazardResponse.model_validate(hazard).model_dump(),
                    "record": _enrich_fuel_record(db, rec),
                },
            )

        try:
            reported_at = datetime.utcnow()
            deadline = deadline_for(
                payload.level,
                reported_at,
                reported_at + timedelta(days=deadline_days),
            )
            hazard = Hazard(
                hazard_code=allocate_hazard_number(db, reported_at),
                title=f"[燃料核查] {target.get('content', '')}"[:200],
                description=_build_hazard_description(rec, target),
                area=HazardArea.FUEL,
                category=category,
                level=payload.level,
                reporter=rec.inspector or current.username,
                department=target.get("owner_dept") or (rec.plan.owner_dept if rec.plan else "燃料部"),
                reported_at=reported_at,
                assignee=payload.assignee,
                assignee_dept=payload.assignee_dept,
                deadline=deadline,
                external_source=FUEL_HAZARD_SOURCE,
                external_no=external_no,
                status=HazardStatus.IN_PROGRESS if payload.assignee else HazardStatus.PENDING,
            )
            db.add(hazard)
            db.flush()

            db.add(
                IntegrationReceipt(
                    external_source=FUEL_HAZARD_SOURCE,
                    external_no=external_no,
                    payload_hash=fingerprint,
                    payload=confirm_spec,
                    hazard_id=hazard.id,
                )
            )
            target["hazard_id"] = hazard.id
            linked = db.execute(
                update(SafetyCheckRecord)
                .where(SafetyCheckRecord.id == rec.id, SafetyCheckRecord.result_items == raw_json)
                .values(result_items=json.dumps(items, ensure_ascii=False))
            )
            if linked.rowcount != 1:
                db.rollback()
                continue
            db.commit()
            db.refresh(hazard)
            db.refresh(rec)
            return api_response(
                message="未落实措施已转为隐患单",
                data={
                    "replayed": False,
                    "hazard_id": hazard.id,
                    "hazard_code": hazard.hazard_code,
                    "hazard": HazardResponse.model_validate(hazard).model_dump(),
                    "record": _enrich_fuel_record(db, rec),
                },
            )
        except IntegrityError:
            db.rollback()
        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(503, "隐患确认未持久化，请稍后用相同参数重试") from None

    raise HTTPException(503, "并发确认冲突，请稍后重试")
