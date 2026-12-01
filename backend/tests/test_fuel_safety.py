"""燃料作业风险及管控措施核查、未落实措施幂等转隐患与复核后整改追溯验证。"""
from concurrent.futures import ThreadPoolExecutor
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api.deps import create_access_token, get_db
from app.database import Base
from app.main import app
from app.models.hazard import Hazard
from app.models.user import User, UserRole


@pytest.fixture(params=["sqlite", "postgresql"])
def fuel_ctx(request, tmp_path):
    admin = None
    schema = None
    if request.param == "postgresql":
        url = os.environ.get("TEST_SAFETY_POSTGRESQL_URL")
        if not url:
            pytest.skip("Set TEST_SAFETY_POSTGRESQL_URL for PostgreSQL fuel safety verification")
        schema = "fuel_safety_" + uuid4().hex
        admin = create_engine(url)
        with admin.begin() as conn:
            conn.execute(CreateSchema(schema))
        engine = create_engine(
            url,
            connect_args={"options": f"-csearch_path={schema} -clock_timeout=5000"},
        )
    else:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'fuel_safety.db'}",
            connect_args={"check_same_thread": False},
        )

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory.begin() as db:
        for role in UserRole:
            db.add(User(username=role.value, role=role, hashed_password="unused", is_active=True))

    def override_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    headers = {
        role.value: {"Authorization": "Bearer " + create_access_token(role.value)}
        for role in UserRole
    }
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield SimpleNamespace(client=client, factory=factory, headers=headers, dialect=request.param)
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()
        if admin is not None and schema is not None:
            with admin.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            admin.dispose()


def _sample_payload(request_id: str | None = None) -> dict:
    return {
        "request_id": request_id or str(uuid4()),
        "operation_name": "模拟甲栈桥皮带清扫与采样联锁作业核查",
        "work_location": "模拟燃料甲栈桥",
        "owner_dept": "燃料运行一班",
        "measures": [
            {
                "risk_kind": "CONVEYOR_LOCKOUT",
                "applicable": True,
                "implemented": False,
                "evidence": "模拟现场核查北侧双向拉线急停开关复位卡涩",
                "reference_code": "SIM-LOTO-2026-03",
            },
            {
                "risk_kind": "SAMPLER_INTERLOCK",
                "applicable": True,
                "implemented": True,
                "evidence": "模拟采样头及破碎机护罩联锁动作正常",
                "reference_code": "SIM-EQ-CAL-09",
            },
            {
                "risk_kind": "BUNKER_CLEARING",
                "applicable": False,
                "not_applicable_reason": "模拟本次作业仅限栈桥皮带巡检，不涉及原煤仓清堵",
            },
        ],
    }


def test_fuel_measure_validation_and_role_boundaries(fuel_ctx):
    client = fuel_ctx.client
    headers = fuel_ctx.headers

    assert client.get("/api/fuel-safety/risk-catalog").status_code == 401
    catalog_resp = client.get("/api/fuel-safety/risk-catalog", headers=headers["VIEWER"])
    assert catalog_resp.status_code == 200
    assert len(catalog_resp.json()["data"]) == 4

    payload = _sample_payload()
    assert client.post("/api/fuel-safety/records", json=payload).status_code == 401
    assert client.post("/api/fuel-safety/records", headers=headers["VIEWER"], json=payload).status_code == 403

    missing_evidence = _sample_payload()
    missing_evidence["measures"][0]["evidence"] = ""
    assert client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=missing_evidence).status_code == 422

    missing_na_reason = _sample_payload()
    missing_na_reason["measures"][2]["not_applicable_reason"] = None
    assert client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=missing_na_reason).status_code == 422

    conflicting_na = _sample_payload()
    conflicting_na["measures"][2]["implemented"] = True
    assert client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=conflicting_na).status_code == 422

    forged = _sample_payload()
    forged["measures"][0]["hazard_id"] = 1
    assert client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=forged).status_code == 422


def test_idempotent_confirm_to_hazard_and_rectification_traceability(fuel_ctx):
    client = fuel_ctx.client
    headers = fuel_ctx.headers
    factory = fuel_ctx.factory

    payload = _sample_payload()
    created_resp = client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=payload)
    assert created_resp.status_code == 200, created_resp.text
    record = created_resp.json()["data"]
    record_id = record["id"]
    assert record["area"] == "FUEL"
    assert record["total_items"] == 3
    assert record["applicable_count"] == 2
    assert record["nonconformant_count"] == 1
    assert record["result_items"][0]["clause_ref"]["doc_code"] == "SIM-FUEL-REG-01"

    # 同一 request_id 幂等重放与篡改冲突拦截，且专用计划禁止手工覆盖
    replay_record = client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=payload)
    assert replay_record.status_code == 200
    assert replay_record.json()["data"]["id"] == record_id
    tampered = dict(payload, operation_name="模拟篡改作业名称")
    assert client.post("/api/fuel-safety/records", headers=headers["OPERATOR"], json=tampered).status_code == 409
    assert (
        client.put(
            f"/api/safety-checks/plans/{record['plan_id']}",
            headers=headers["SAFETY_OFFICER"],
            json={"name": "试图改名"},
        ).status_code
        == 409
    )

    # 已落实措施与不适用措施不可转隐患，越权角色不可确认转隐患
    confirm_body = {"level": "GENERAL", "assignee": "模拟检修员", "assignee_dept": "燃料检修班", "deadline_days": 7}
    assert (
        client.post(
            f"/api/fuel-safety/records/{record_id}/measures/1/confirm-hazard",
            headers=headers["VIEWER"],
            json=confirm_body,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/fuel-safety/records/{record_id}/measures/2/confirm-hazard",
            headers=headers["OPERATOR"],
            json=confirm_body,
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/fuel-safety/records/{record_id}/measures/3/confirm-hazard",
            headers=headers["OPERATOR"],
            json=confirm_body,
        ).status_code
        == 400
    )

    # 并发与顺序重复提交同一未落实措施：只生成 1 条隐患单
    def _confirm_worker():
        with TestClient(app, raise_server_exceptions=False) as local_client:
            return local_client.post(
                f"/api/fuel-safety/records/{record_id}/measures/1/confirm-hazard",
                headers=headers["OPERATOR"],
                json=confirm_body,
            )

    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: _confirm_worker(), range(3)))

    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    hazard_ids = {r.json()["data"]["hazard_id"] for r in responses}
    assert len(hazard_ids) == 1
    hazard_id = next(iter(hazard_ids))

    sequential_replay = client.post(
        f"/api/fuel-safety/records/{record_id}/measures/1/confirm-hazard",
        headers=headers["OPERATOR"],
        json=confirm_body,
    )
    assert sequential_replay.status_code == 200
    assert sequential_replay.json()["data"]["replayed"] is True
    assert sequential_replay.json()["data"]["hazard_id"] == hazard_id

    # 不同等级参数重复确认拒绝，数据库仍仅 1 条隐患
    conflicting_confirm = dict(confirm_body, level="MAJOR")
    assert (
        client.post(
            f"/api/fuel-safety/records/{record_id}/measures/1/confirm-hazard",
            headers=headers["OPERATOR"],
            json=conflicting_confirm,
        ).status_code
        == 409
    )
    with factory() as db:
        assert db.query(Hazard).count() == 1

    # 走既有隐患闭环：整改提交 -> 复核退回 -> 再整改 -> 复核通过关闭
    assert (
        client.post(
            f"/api/hazards/{hazard_id}/rectify",
            headers=headers["OPERATOR"],
            json={"rectification_measure": "模拟初次调整拉线张力"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/hazards/{hazard_id}/verify",
            headers=headers["SAFETY_OFFICER"],
            json={"verifier": "模拟安全员", "verification_notes": "模拟北侧微动开关仍偶发滞涩，退回重整", "passed": False},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/hazards/{hazard_id}/rectify",
            headers=headers["OPERATOR"],
            json={"rectification_measure": "模拟更换北侧双向拉线微动开关并完成双侧联锁急停试验"},
        ).status_code
        == 200
    )
    verify_ok = client.post(
        f"/api/hazards/{hazard_id}/verify",
        headers=headers["SAFETY_OFFICER"],
        json={"verifier": "模拟安全员", "verification_notes": "模拟现场复测急停可靠复位，准予销号", "passed": True},
    )
    assert verify_ok.status_code == 200

    # 从燃料措施直接追查到已复核关闭的整改记录
    traced = client.get(f"/api/fuel-safety/records/{record_id}", headers=headers["VIEWER"])
    assert traced.status_code == 200
    measure_one = traced.json()["data"]["result_items"][0]
    trace = measure_one["hazard_trace"]
    assert trace is not None
    assert trace["hazard_id"] == hazard_id
    assert trace["status"] == "VERIFIED"
    assert "更换北侧双向拉线微动开关" in trace["rectification_measure"]
    assert trace["verifier"] == "模拟安全员"
    assert "准予销号" in trace["verification_notes"]
    assert trace["verified_at"] is not None
    assert traced.json()["data"]["result_items"][1]["hazard_trace"] is None
    assert traced.json()["data"]["result_items"][2]["hazard_trace"] is None
