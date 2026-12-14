"""再接诊只看当前车，人工复核优先于已被纠正的旧猜测。"""
from datetime import datetime

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.core.tools.registry import vehicle_summary_line
from backend.db.migrations import ensure_columns
from backend.db.models import Message, OwnerVehicle, Session as ChatSession, User, VehicleProfile
from backend.db.work_orders import WorkOrder


def test_revisit_after_review(db_session: Session) -> None:
    db = db_session
    owner = db.query(User).filter_by(username="user001").one()
    car = VehicleProfile(brand="模拟甲", model_name="A", trim_name="长程版", vin="DEMO1234", plate_no="模拟车123")
    other = VehicleProfile(brand="模拟乙")
    db.add_all([car, other])
    db.flush()
    for v in (car, other):
        db.add(OwnerVehicle(owner_id=owner.id, vehicle_id=v.id))
    first, current = [ChatSession(user_id=owner.id, vehicle_id=car.id) for _ in range(2)]
    db.add_all([first, current])
    db.flush()
    db.add(Message(session_id=first.id, role="assistant", diag_json={"summary": "旧假设"}))
    order = WorkOrder(vehicle_id=car.id, customer_name="模拟客户", customer_phone="13800000000",
                      status="completed", completed_at=datetime.now(), repair_result="测试记录",
                      corrected_result="已核对车辆配置 模拟客户 13800000000 模拟车123 DEMO1234")
    db.add(order)
    db.flush()
    before = vehicle_summary_line(db, current)
    assert "旧假设" in before and "模拟乙" not in before and "已核对" not in before
    order.reviewed_at = datetime.now()
    order.review_approved = True
    db.flush()
    after = vehicle_summary_line(db, current)
    assert "长程版" in after and "已核对车辆配置" in after
    assert all(t not in after for t in ("模拟乙", "旧假设", car.plate_no, car.vin, order.customer_name, order.customer_phone))
    assert not vehicle_summary_line(db, ChatSession(user_id=owner.id))


def test_scope_columns_upgrade_twice() -> None:
    with Session(create_engine('sqlite://')) as db:
        db.execute(text('CREATE TABLE vehicle_profiles(id INTEGER PRIMARY KEY, model_name TEXT)'))
        db.execute(text("INSERT INTO vehicle_profiles VALUES (8, '保留原车')"))
        db.execute(text('CREATE TABLE kb_documents(id INTEGER PRIMARY KEY, title TEXT)'))
        db.execute(text("INSERT INTO kb_documents VALUES (9, '原通用文档')"))
        ensure_columns(db)
        ensure_columns(db)
        assert db.execute(text('SELECT model_name,trim_name FROM vehicle_profiles WHERE id=8')).one() == ('保留原车', '')
        assert db.execute(text('SELECT title,applicability FROM kb_documents WHERE id=9')).one() == ('原通用文档', None)
