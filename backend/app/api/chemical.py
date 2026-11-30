"""化学品台账、收发与作业前风险核查。"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, require_min_role
from app.api.safety_checks import _record_to_response
from app.models.chemical import ChemicalMaterial, ChemicalMovement
from app.models.safety_check import CheckFrequency, CheckRecordStatus, SafetyCheckPlan, SafetyCheckRecord
from app.models.user import User, UserRole
from app.schemas.chemical import AssessmentCreate, MaterialCreate, MovementCreate
from app.utils.helpers import api_response, paginate_response

router = APIRouter(prefix="/api/chemical-materials", tags=["化学品安全"])
CHECKS = (
    ("sds_checked", "已核对安全技术说明书版本"),
    ("label_checked", "已核对包装标签与台账"),
    ("authorization_checked", "已核对作业授权记录"),
)


RISKS = {
    "CONTACT": ("人员接触风险", "核对该作业防护措施的书面确认记录"),
    "RELEASE": ("包装破损或泄漏风险", "核对包装完好性检查记录"),
    "MISIDENTIFICATION": ("物料误认风险", "核对物料标识的复核人记录"),
}


@router.get("/risk-catalog")
def risk_catalog(_: User = Depends(get_current_user)):
    return api_response(data=[{"kind": key, "label": label, "measure": measure}
                              for key, (label, measure) in RISKS.items()])


def _material(material_id, db):
    material = db.get(ChemicalMaterial, material_id)
    if not material:
        raise HTTPException(404, "物料不存在")
    return material


def _page(query, page, page_size, serialize=None):
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    items = [serialize(row) for row in rows] if serialize else rows
    return api_response(data=paginate_response(items, query.count(), page, page_size))


@router.get("")
def list_materials(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                   db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return _page(db.query(ChemicalMaterial).order_by(ChemicalMaterial.id.desc()), page, page_size)


@router.post("")
def create_material(payload: MaterialCreate, db: Session = Depends(get_db),
                    user: User = Depends(require_min_role(UserRole.SAFETY_OFFICER))):
    plan = SafetyCheckPlan(name=f"化学作业核查 · {payload.code}", area="CHEMICAL",
                           frequency=CheckFrequency.ADHOC, owner_dept=payload.custodian,
                           item_template=json.dumps([{"seq": i, "content": label} for i, (_, label)
                                                     in enumerate(CHECKS, 1)], ensure_ascii=False))
    try:
        db.add(plan)
        db.flush()
        material = ChemicalMaterial(**payload.model_dump(), created_by=user.username, plan_id=plan.id)
        db.add(material)
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.query(ChemicalMaterial).filter_by(code=payload.code).first():
            raise HTTPException(409, "台账编号已存在")
        raise
    db.refresh(material)
    return api_response(data=material)


@router.get("/{material_id}/movements")
def movements(material_id: int, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
              db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    _material(material_id, db)
    query = db.query(ChemicalMovement).filter_by(material_id=material_id)
    return _page(query.order_by(ChemicalMovement.revision.desc()), page, page_size)


@router.post("/{material_id}/movements")
def post_movement(material_id: int, payload: MovementCreate, db: Session = Depends(get_db),
                  user: User = Depends(require_min_role(UserRole.OPERATOR))):
    material = _material(material_id, db)
    new_balance = material.balance + payload.delta
    if not 0 <= new_balance <= 1000000000:
        raise HTTPException(409, "库存件数超出允许范围")
    changed = db.execute(update(ChemicalMaterial).where(
        ChemicalMaterial.id == material_id, ChemicalMaterial.revision == payload.revision,
        ChemicalMaterial.balance == material.balance,
    ).values(balance=new_balance, revision=payload.revision + 1))
    if changed.rowcount != 1:
        raise HTTPException(409, "库存版本已变化，请刷新台账")
    entry = ChemicalMovement(material_id=material_id, delta=payload.delta, balance=new_balance,
                             reason=payload.reason, revision=payload.revision + 1, actor=user.username)
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return api_response(data=entry)


@router.get("/{material_id}/assessments")
def assessments(material_id: int, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    material = _material(material_id, db)
    query = db.query(SafetyCheckRecord).filter_by(plan_id=material.plan_id).filter(
        SafetyCheckRecord.record_code.startswith("CH-"))
    return _page(query.order_by(SafetyCheckRecord.id.desc()), page, page_size, _record_to_response)


@router.post("/{material_id}/assessments")
def post_assessment(material_id: int, payload: AssessmentCreate, db: Session = Depends(get_db),
                    user: User = Depends(require_min_role(UserRole.OPERATOR))):
    material = _material(material_id, db)
    items = [{"seq": i, "content": label, "conformant": getattr(payload, key)}
             for i, (key, label) in enumerate(CHECKS, 1)]
    for risk in payload.risks:
        label, measure = RISKS[risk.kind]
        items.append({"seq": len(items) + 1, "content": label, "standard": measure,
                      "risk_kind": risk.kind, "conformant": risk.control_checked})
    now = datetime.utcnow()
    code = f"CH-{payload.request_id}"
    record = SafetyCheckRecord(record_code=code, plan_id=material.plan_id, scheduled_date=now.date(),
                               started_at=now, completed_at=now, inspector=user.username, summary=payload.work,
                               result_items=json.dumps(items, ensure_ascii=False), total_items=len(items),
                               nonconformant_count=sum(not item["conformant"] for item in items),
                               status=CheckRecordStatus.COMPLETED)
    db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        record = db.query(SafetyCheckRecord).filter_by(record_code=code).first()
        if record is None:
            raise
        recorded = [{key: value for key, value in item.items() if key != "hazard_id"}
                    for item in json.loads(record.result_items)]
        if (record.plan_id != material.plan_id or record.inspector != user.username or
                record.summary != payload.work or
                recorded != items):
            raise HTTPException(409, "请求编号已用于另一项核查")
    return api_response(data=_record_to_response(record))
