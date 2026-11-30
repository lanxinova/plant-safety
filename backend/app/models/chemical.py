"""化学品登记及按包装件数计量的流水。"""
from datetime import datetime
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint
from app.database import Base


class ChemicalMaterial(Base):
    __tablename__ = "chemical_materials"
    __table_args__ = (CheckConstraint("balance >= 0 AND balance <= 1000000000"),)

    id = Column(Integer, primary_key=True)
    code = Column(String(50), nullable=False, unique=True)
    name = Column(String(100), nullable=False)
    location = Column(String(100), nullable=False)
    custodian = Column(String(50), nullable=False)
    sds_reference = Column(String(100), nullable=False)
    plan_id = Column(Integer, ForeignKey("safety_check_plans.id"), nullable=False, unique=True)
    balance = Column(Integer, nullable=False, default=0)
    revision = Column(Integer, nullable=False, default=0)
    created_by = Column(String(50), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ChemicalMovement(Base):
    __tablename__ = "chemical_movements"
    __table_args__ = (UniqueConstraint("material_id", "revision"),)

    id = Column(Integer, primary_key=True)
    material_id = Column(Integer, ForeignKey("chemical_materials.id"), nullable=False)
    revision = Column(Integer, nullable=False)
    delta = Column(Integer, nullable=False)
    balance = Column(Integer, nullable=False)
    reason = Column(String(200), nullable=False)
    actor = Column(String(50), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
