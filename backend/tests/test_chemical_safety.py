"""化学品模拟台账与作业风险检查，通过实际应用路由验证。"""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import create_access_token, get_db
from app.database import Base
from app.main import app
from app.models.user import User, UserRole


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    factory = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        for role in UserRole:
            db.add(User(username=role.value, role=role, hashed_password="unused"))

    def session():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = session
    try:
        yield TestClient(app)
    finally:
        del app.dependency_overrides[get_db]
        engine.dispose()


def auth(role):
    return {"Authorization": "Bearer " + create_access_token(role)}


ROOT = "/api/chemical-materials"
MATERIAL = {"code": "DEMO-A", "name": "模拟物料甲", "location": "示例柜", "custodian": "演示班",
            "sds_reference": "DEMO-SDS-1"}


def test_inventory_audit_and_permissions(client):
    assert client.get(ROOT).status_code == 401
    assert client.post(ROOT, headers=auth("OPERATOR"), json=MATERIAL).status_code == 403
    assert client.post(ROOT, headers=auth("ADMIN"), json=dict(MATERIAL, code=" ")).status_code == 422
    material = client.post(ROOT, headers=auth("ADMIN"), json=MATERIAL).json()["data"]
    assert client.post(ROOT, headers=auth("ADMIN"), json=MATERIAL).status_code == 409
    endpoint = f"{ROOT}/{material['id']}/movements"
    movement = {"delta": 4, "revision": 0, "reason": "模拟入库"}
    assert client.post(endpoint, headers=auth("VIEWER"), json=movement).status_code == 403
    assert client.post(endpoint, headers=auth("OPERATOR"), json=movement).status_code == 200
    assert client.post(endpoint, headers=auth("OPERATOR"), json=movement).status_code == 409
    assert client.post(endpoint, headers=auth("OPERATOR"), json=dict(movement, revision=1, delta=-5)).status_code == 409
    assert client.post(endpoint, headers=auth("OPERATOR"), json=dict(movement, revision=1, delta=-2)).status_code == 200
    history = client.get(endpoint, headers=auth("VIEWER")).json()["data"]["items"]
    assert [(m["balance"], m["actor"]) for m in history] == [(2, "OPERATOR"), (4, "OPERATOR")]


def test_assessment_reuses_check_and_hazard(client):
    material = client.post(ROOT, headers=auth("ADMIN"), json=MATERIAL).json()["data"]
    endpoint = f"{ROOT}/{material['id']}/assessments"
    data = {"request_id": str(uuid4()), "work": "模拟资料核对", "sds_checked": False,
            "label_checked": True, "authorization_checked": True,
            "risks": [{"kind": "CONTACT", "control_checked": True}]}
    assert client.post(endpoint, headers=auth("VIEWER"), json=data).status_code == 403
    assert client.post(endpoint, headers=auth("OPERATOR"), json=dict(data, sds_checked="no")).status_code == 422
    assert client.post(endpoint, headers=auth("OPERATOR"), json=dict(data, risks=[])).status_code == 422
    assert client.post(endpoint, headers=auth("OPERATOR"), json=dict(data, risks=data["risks"] * 2)).status_code == 422
    result = client.post(endpoint, headers=auth("OPERATOR"), json=data).json()["data"]
    assert result["nonconformant_count"] == 1 and result["area"] == "CHEMICAL"
    assert result["inspector"] == "OPERATOR"
    assert client.post(endpoint, headers=auth("OPERATOR"), json=data).json()["data"]["id"] == result["id"]
    assert client.post(endpoint, headers=auth("OPERATOR"), json=dict(data, sds_checked=True)).status_code == 409
    converted = client.post(f"/api/safety-checks/records/{result['id']}/convert-hazard",
                            headers=auth("OPERATOR"), json={"seq": 1, "category": "CHEMICAL_HAZARD", "level": "GENERAL"})
    assert converted.status_code == 200, converted.text
    record, = client.get(endpoint, headers=auth("VIEWER")).json()["data"]["items"]
    assert record["result_items"][0]["hazard_id"] == converted.json()["data"]["hazard_id"]
    assert record["result_items"][3]["content"] == "人员接触风险"
    assert record["result_items"][3]["standard"] == "核对该作业防护措施的书面确认记录"
    hazard_id = converted.json()["data"]["hazard_id"]
    assert client.post(f"/api/hazards/{hazard_id}/rectify", headers=auth("OPERATOR"),
                       json={"rectification_measure": "演示记录已补齐"}).status_code == 200
    review = {"verifier": "演示安全员", "verification_notes": "已复核演示记录", "passed": True}
    assert client.post(f"/api/hazards/{hazard_id}/verify", headers=auth("OPERATOR"), json=review).status_code == 403
    verified = client.post(f"/api/hazards/{hazard_id}/verify", headers=auth("SAFETY_OFFICER"), json=review)
    assert verified.json()["data"]["status"] == "VERIFIED"


def test_upgrade_adds_only_material_tables_and_preserves_old_work(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/previous.db")
    old_tables = [table for table in Base.metadata.sorted_tables
                  if table.name not in ("chemical_materials", "chemical_movements")]
    Base.metadata.create_all(engine, tables=old_tables)
    factory = sessionmaker(bind=engine)
    with factory.begin() as db:
        db.add(User(username="原有查看者", role=UserRole.VIEWER, hashed_password="unused"))
    Base.metadata.create_all(engine)
    Base.metadata.create_all(engine)
    with factory() as db:
        from app.models.chemical import ChemicalMaterial
        assert db.query(User).one().username == "原有查看者"
        assert db.query(ChemicalMaterial).count() == 0
    engine.dispose()
