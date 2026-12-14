"""门店工单 v2.3.0 回归：接单即负责、管理员仅调度。

覆盖：临时客户/授权、选车与按车查询、工位与技师双重冲突、接单自动生成工单并
本人负责、管理员指派、改期仅管理员且不得改动车主预约时间、到店/未到店/取消、
检测→待确认→维修→待交车→完成（含简化完工）、假设确认/排除/重开、返修、回访、
旧预约转单入口停用、预约取消/未到店同步、案例去重/脱敏/状态回显、复核仅管理员、
维修仅当前负责店员（管理员不可维修）、权限。

接单即负责要点：
- staff 建单自动派给本人；admin 建单必须显式指定 staff 负责人。
- POST /api/appointments/{id}/accept 由本人生成并负责新工单，且不改预约时间；
  admin 接单必须指定 tech_id（只能 staff）。返回 {id, status, work_order_id}。
- 旧 /api/work-orders/from-appointment 与预约直接 complete 均 409。
- /assign 与改期（/schedule）、/review 仅限管理员；/assign 必须填写 reason。
- 维修类动作仅当前负责店员可执行；管理员不得接车/检测/维修/完工。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from backend.db.models import (
    Appointment,
    Case,
    KbDocument,
    Message,
    OwnerVehicle,
    Session as ChatSession,
    User,
    VehicleProfile,
)
from backend.db.work_orders import SHOP_BAYS, WorkOrder, WorkOrderCase


def _create(client, headers, **overrides) -> dict:
    payload = {
        "customer_name": "到店客户",
        "contact_authorized": False,
        "duration_minutes": 60,
        **overrides,
    }
    response = client.post("/api/work-orders", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _completed_order(client, headers, **overrides) -> dict:
    order = _create(client, headers, **overrides)
    path = f"/api/work-orders/{order['id']}"
    assert client.post(f"{path}/arrive", headers=headers, json={}).status_code == 200
    assert client.post(
        f"{path}/inspect", headers=headers,
        json={"facts": ["绝缘检测正常", "读取故障码 P0AA6"], "note": "检测完成"},
    ).status_code == 200
    assert client.post(
        f"{path}/confirm", headers=headers, json={"confirmed": True, "note": "客户同意维修"},
    ).status_code == 200
    assert client.post(
        f"{path}/repair-complete", headers=headers, json={"repair_result": "更换采样线束后恢复"},
    ).status_code == 200
    assert client.post(
        f"{path}/complete", headers=headers, json={"repair_result": "更换采样线束后恢复"},
    ).status_code == 200
    return client.get(path, headers=headers).json()


def _owner_vehicle(db_session) -> tuple[User, OwnerVehicle]:
    owner = db_session.execute(select(User).where(User.username == "user001")).scalar_one()
    bind = db_session.execute(
        select(OwnerVehicle).where(OwnerVehicle.owner_id == owner.id)
    ).scalars().first()
    assert bind is not None
    return owner, bind


def _staff(db_session, username: str = "staff001") -> User:
    return db_session.execute(select(User).where(User.username == username)).scalar_one()


def _ensure_staff(db_session, username: str, display_name: str) -> User:
    """幂等创建同店启用店员（测试库仅内置 staff001，多店员场景按需补）。"""
    user = db_session.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None:
        from backend.security import hash_password

        base = _staff(db_session)
        user = User(
            tenant_id=base.tenant_id,
            role="staff",
            username=username,
            display_name=display_name,
            password_hash=hash_password(username),
            disabled=False,
        )
        db_session.add(user)
        db_session.commit()
    return user


def _login(client, username: str) -> dict[str, str]:
    """账号密码 = 账号名（seed/自建账号裁定）。"""
    response = client.post("/api/auth/login", json={"username": username, "password": username})
    assert response.status_code == 200, f"登录失败 {username}: HTTP {response.status_code}"
    return {"Authorization": f"Bearer {response.json()['token']}"}


# --------------------------------------------------------------------------- #
# 建单：临时客户 / 授权 / 临时客户不注册 / staff 自动本人负责
# --------------------------------------------------------------------------- #
def test_temp_customer_order_and_contact_authorization(client, staff_headers, db_session) -> None:
    order = _create(
        client,
        staff_headers,
        customer_name="临时客户甲",
        customer_phone="13800001111",
        contact_authorized=True,
        vehicle_plate="桂A12345",
        vehicle_brand="测试牌",
        vehicle_model="T1",
        vehicle_year="2030",
        appointment_time="2035-01-10T09:00",
        note="临时到店检查",
    )
    assert order["customer_id"] is None
    assert order["status"] == "pending"
    assert order["order_no"].startswith("WO")
    assert order["bay_no"] in ("1", "2", "3")
    assert order["customer_phone"] == "13800001111"
    # 接单即负责：店员现场建单自动由本人负责
    assert order["assigned_tech_id"] == _staff(db_session).id

    bad = client.post("/api/work-orders", headers=staff_headers, json={
        "customer_name": "临时客户乙",
        "customer_phone": "13800002222",
        "contact_authorized": False,
    })
    assert bad.status_code == 400, bad.text

    no_name = client.post("/api/work-orders", headers=staff_headers, json={
        "contact_authorized": False,
    })
    assert no_name.status_code == 400, no_name.text


def test_registered_customer_vehicle_match_and_filter(client, staff_headers, db_session) -> None:
    owner, bind = _owner_vehicle(db_session)
    order = _create(
        client,
        staff_headers,
        customer_id=owner.id,
        vehicle_id=bind.vehicle_id,
        appointment_time="2035-02-10T09:00",
    )
    assert order["customer_id"] == owner.id
    assert order["vehicle_id"] == bind.vehicle_id
    assert order["customer_name"]

    listed = client.get(
        "/api/work-orders", headers=staff_headers, params={"vehicle_id": bind.vehicle_id}
    ).json()
    assert any(row["id"] == order["id"] for row in listed["orders"])

    # 非本人名下车辆不能挂到该客户
    stranger_vehicle = VehicleProfile(
        tenant_id=owner.tenant_id, brand="他牌", model_name="X", model_year="2029",
    )
    db_session.add(stranger_vehicle)
    db_session.commit()
    mismatch = client.post("/api/work-orders", headers=staff_headers, json={
        "customer_id": owner.id,
        "vehicle_id": stranger_vehicle.id,
    })
    assert mismatch.status_code == 400, mismatch.text


# --------------------------------------------------------------------------- #
# 工位容量 / 日历（多店员占用不同工位，避免触发同人技师冲突）
# --------------------------------------------------------------------------- #
def test_bay_conflict_and_calendar(client, staff_headers, admin_headers, db_session) -> None:
    staff_a = _staff(db_session)
    staff_b = _ensure_staff(db_session, "staff_bay_b", "工位店员B")
    staff_c = _ensure_staff(db_session, "staff_bay_c", "工位店员C")
    staff_d = _ensure_staff(db_session, "staff_bay_d", "工位店员D")

    first = _create(
        client, admin_headers, assigned_tech_id=staff_a.id,
        customer_name="工位A", bay_no="1", appointment_time="2035-03-01T10:00",
    )
    assert first["bay_no"] == "1"

    conflict = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "工位B", "contact_authorized": False,
        "assigned_tech_id": staff_b.id,
        "bay_no": "1", "appointment_time": "2035-03-01T10:30",
    })
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["conflicts"]

    # 首尾相接不冲突
    adjacent = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "工位C", "contact_authorized": False,
        "assigned_tech_id": staff_b.id,
        "bay_no": "1", "appointment_time": "2035-03-01T11:00",
    })
    assert adjacent.status_code == 201, adjacent.text

    auto_a = _create(
        client, admin_headers, assigned_tech_id=staff_a.id,
        customer_name="自动1", appointment_time="2035-03-01T14:00",
    )
    auto_b = _create(
        client, admin_headers, assigned_tech_id=staff_b.id,
        customer_name="自动2", appointment_time="2035-03-01T14:00",
    )
    assert auto_a["bay_no"] != auto_b["bay_no"]

    for tech, name in ((staff_a, "满1"), (staff_b, "满2"), (staff_c, "满3")):
        _create(
            client, admin_headers, assigned_tech_id=tech.id,
            customer_name=name, appointment_time="2035-03-01T16:00",
        )
    full = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "满4", "contact_authorized": False,
        "assigned_tech_id": staff_d.id,
        "appointment_time": "2035-03-01T16:00",
    })
    assert full.status_code == 409, full.text

    calendar = client.get(
        "/api/work-orders/calendar", headers=staff_headers,
        params={"date": "2035-03-01"},
    )
    assert calendar.status_code == 200, calendar.text
    assert calendar.json()["bays"] == ["1", "2", "3"]
    assert any(slot["order_no"] == first["order_no"] for slot in calendar.json()["slots"])


def test_tech_and_bay_conflicts(client, staff_headers, admin_headers, db_session) -> None:
    """技师冲突与工位冲突均返回 409（指定工位属管理员调度权限）。"""
    staff_a = _staff(db_session)
    staff_b = _ensure_staff(db_session, "staff_conflict", "冲突店员B")
    _create(
        client, admin_headers, customer_name="占位", bay_no="1",
        assigned_tech_id=staff_a.id, appointment_time="2035-03-05T10:00",
    )
    # 同一店员、不同工位的同段时段 → 技师冲突
    tech_clash = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "技师冲突", "contact_authorized": False,
        "assigned_tech_id": staff_a.id,
        "bay_no": "2", "appointment_time": "2035-03-05T10:00",
    })
    assert tech_clash.status_code == 409, tech_clash.text

    # 不同店员、同一工位的同段时段 → 工位冲突
    bay_clash = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "工位冲突", "contact_authorized": False,
        "assigned_tech_id": staff_b.id,
        "bay_no": "1", "appointment_time": "2035-03-05T10:00",
    })
    assert bay_clash.status_code == 409, bay_clash.text
    assert bay_clash.json()["detail"]["conflicts"]


# --------------------------------------------------------------------------- #
# 新工位规则：店员只能自动分配；管理员可指定；未排期单到店分配并占用可见
# --------------------------------------------------------------------------- #
def test_staff_cannot_pin_bay_admin_can(client, staff_headers, admin_headers, db_session) -> None:
    # 店员新建：携带工位 → 403，不落任何单
    refused = client.post("/api/work-orders", headers=staff_headers, json={
        "customer_name": "店员选位", "contact_authorized": False,
        "appointment_time": "2035-03-08T09:00", "bay_no": "2",
    })
    assert refused.status_code == 403, refused.text

    auto = _create(
        client, staff_headers, customer_name="店员自动", appointment_time="2035-03-08T09:00",
    )
    assert auto["bay_no"] in SHOP_BAYS

    # 管理员保留指定与调度
    staff_b = _ensure_staff(db_session, "staff_bay_pin", "指定工位店员")
    pinned = _create(
        client, admin_headers, assigned_tech_id=staff_b.id,
        customer_name="管理员指定", appointment_time="2035-03-08T10:00", bay_no="2",
    )
    assert pinned["bay_no"] == "2"
    no_time = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "指定工位缺时间", "assigned_tech_id": staff_b.id, "bay_no": "2",
    })
    assert no_time.status_code == 400 and "时间" in no_time.json()["detail"]

    # 店员返修同样不能指定工位
    source = _completed_order(client, staff_headers, customer_name="返修选位源单")
    refused_rework = client.post(
        f"/api/work-orders/{source['id']}/rework", headers=staff_headers,
        json={"appointment_time": "2035-03-09T09:00", "bay_no": "1"},
    )
    assert refused_rework.status_code == 403, refused_rework.text


def test_unscheduled_order_allocates_on_arrival_and_releases(
    client, staff_headers, admin_headers, db_session
) -> None:
    staff = _staff(db_session)
    staff_b = _ensure_staff(db_session, "staff_slot", "到店工位店员")
    today = datetime.now().strftime("%Y-%m-%d")
    order = _create(client, staff_headers, customer_name="未排期临时单")
    path = f"/api/work-orders/{order['id']}"
    assert order["appointment_time"] is None and order["bay_no"] is None

    # 未填时间不虚构预约，也不出现在日历
    before = client.get(
        "/api/work-orders/calendar", headers=staff_headers, params={"date": today},
    ).json()
    assert not any(slot["id"] == order["id"] for slot in before["slots"])

    # 旧单遗留：曾有工位但无时间，到店时按实际时间重算，旧工位被占用则不沿用
    now = datetime.now().replace(second=0, microsecond=0)
    row = db_session.get(WorkOrder, order["id"])
    row.bay_no = "1"
    legacy_block = WorkOrder(
        tenant_id=staff.tenant_id, order_no="LEGACY-BLOCK", status="arrived",
        customer_name="旧占位", appointment_time=now, duration_minutes=120, bay_no="1",
    )
    db_session.add(legacy_block)
    db_session.commit()

    arrived = client.post(f"{path}/arrive", headers=staff_headers, json={})
    assert arrived.status_code == 200, arrived.text
    detail = arrived.json()
    assert detail["status"] == "arrived"
    # 不写虚构预约：只落 arrived_at，占用起点按 coalesce 取到店时间
    assert detail["appointment_time"] is None
    assert detail["arrived_at"] is not None
    assert detail["bay_no"] in SHOP_BAYS
    arrive_time = detail["arrived_at"]
    slot_bay = detail["bay_no"]
    assert slot_bay != "1"  # 自动分配按到店时间重算，不沿用旧工位占位
    db_session.delete(legacy_block)
    db_session.commit()

    # 到店后占用对日历与后续冲突检查可见（日历按 coalesce 展示到店时间）
    calendar = client.get(
        "/api/work-orders/calendar", headers=staff_headers, params={"date": today},
    ).json()
    slot = next(item for item in calendar["slots"] if item["id"] == order["id"])
    assert slot["bay_no"] == slot_bay
    assert slot["appointment_time"] == arrive_time[:16]
    clash = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "同工位冲突", "contact_authorized": False,
        "assigned_tech_id": staff_b.id, "bay_no": slot_bay,
        "appointment_time": arrive_time,
    })
    assert clash.status_code == 409, clash.text

    # 管理员传同一到店时间只能调工位/用时，appointment_time 保持为空
    other_bay = next(bay for bay in SHOP_BAYS if bay != slot_bay)
    rescheduled = client.post(f"{path}/schedule", headers=admin_headers, json={
        "appointment_time": arrive_time, "duration_minutes": 45, "bay_no": other_bay,
    })
    assert rescheduled.status_code == 200, rescheduled.text
    scheduled = rescheduled.json()
    assert scheduled["appointment_time"] is None
    assert scheduled["arrived_at"] is not None
    assert scheduled["duration_minutes"] == 45 and scheduled["bay_no"] == other_bay
    slot_bay = other_bay

    # 结束释放：完成后同一工位同一时段可再次安排
    done = client.post(
        f"{path}/complete", headers=staff_headers,
        json={"repair_result": "现场处理完毕", "simplified": True},
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    reused = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "释放后复用", "contact_authorized": False,
        "assigned_tech_id": staff_b.id, "bay_no": slot_bay,
        "appointment_time": arrive_time,
    })
    assert reused.status_code == 201, reused.text
    assert reused.json()["bay_no"] == slot_bay
    client.post(
        f"/api/work-orders/{reused.json()['id']}/cancel", headers=admin_headers, json={},
    ).raise_for_status()


def test_unscheduled_arrival_full_keeps_pending(
    client, staff_headers, db_session
) -> None:
    staff = _staff(db_session)
    now = datetime.now().replace(second=0, microsecond=0)
    blockers: list[WorkOrder] = []
    for index, bay in enumerate(SHOP_BAYS):
        blocker = WorkOrder(
            tenant_id=staff.tenant_id, order_no=f"BLOCK-{index}", status="arrived",
            customer_name="占位", appointment_time=now, duration_minutes=120, bay_no=bay,
        )
        db_session.add(blocker)
        blockers.append(blocker)
    db_session.commit()

    order = _create(client, staff_headers, customer_name="满位到店")
    response = client.post(
        f"/api/work-orders/{order['id']}/arrive", headers=staff_headers, json={},
    )
    assert response.status_code == 409, response.text
    assert "管理员" in response.json()["detail"]["message"]
    detail = client.get(f"/api/work-orders/{order['id']}", headers=staff_headers).json()
    # 失败保留原状态：不虚构时间、不占工位
    assert detail["status"] == "pending"
    assert detail["appointment_time"] is None and detail["bay_no"] is None

    for blocker in blockers:
        db_session.delete(blocker)
    db_session.commit()
    client.post(f"/api/work-orders/{order['id']}/cancel", headers=staff_headers, json={}).raise_for_status()


# --------------------------------------------------------------------------- #
# 派工：仅管理员、必须填写原因、目标必须是本店 staff
# --------------------------------------------------------------------------- #
def test_assign_technician(client, staff_headers, admin_headers, db_session) -> None:
    order = _create(client, staff_headers, customer_name="派工单")
    staff_a = _staff(db_session)
    staff_b = _ensure_staff(db_session, "staff_assign", "指派店员")
    owner = db_session.execute(select(User).where(User.username == "user001")).scalar_one()
    path = f"/api/work-orders/{order['id']}/assign"

    # 店员不能派工（仅管理员）
    assert client.post(path, headers=staff_headers, json={
        "tech_id": staff_b.id, "reason": "想换人",
    }).status_code == 403

    # 必须填写原因
    assert client.post(path, headers=admin_headers, json={
        "tech_id": staff_b.id,
    }).status_code == 422

    # 目标必须是店员（车主不可派工）
    assert client.post(path, headers=admin_headers, json={
        "tech_id": owner.id, "reason": "错误目标",
    }).status_code == 400

    ok = client.post(path, headers=admin_headers, json={
        "tech_id": staff_b.id, "reason": "人手调度",
    })
    assert ok.status_code == 200, ok.text
    assert ok.json()["assigned_tech_id"] == staff_b.id

    # 重复派给同一人 → 409
    assert client.post(path, headers=admin_headers, json={
        "tech_id": staff_b.id, "reason": "重复",
    }).status_code == 409

    # 记录已变更后的当前负责人
    assert staff_a.id != staff_b.id


def test_admin_create_requires_staff_assignee(client, admin_headers, db_session) -> None:
    staff_b = _ensure_staff(db_session, "staff_admin_create", "建单店员")
    owner = db_session.execute(select(User).where(User.username == "user001")).scalar_one()

    missing = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "管理员建单", "contact_authorized": False,
    })
    assert missing.status_code == 400, missing.text

    wrong = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "管理员建单", "contact_authorized": False,
        "assigned_tech_id": owner.id,
    })
    assert wrong.status_code == 400, wrong.text

    ok = _create(
        client, admin_headers, assigned_tech_id=staff_b.id, customer_name="管理员建单",
    )
    assert ok["assigned_tech_id"] == staff_b.id


def test_technicians_admin_only(client, staff_headers, owner_headers, admin_headers) -> None:
    assert client.get("/api/work-orders/techs", headers=staff_headers).status_code == 403
    assert client.get("/api/work-orders/techs", headers=owner_headers).status_code == 403
    ok = client.get("/api/work-orders/techs", headers=admin_headers)
    assert ok.status_code == 200, ok.text
    usernames = {row["username"] for row in ok.json()["technicians"]}
    assert "staff001" in usernames


# --------------------------------------------------------------------------- #
# 全流程 / 简化完工 / 取消 / 爽约
# --------------------------------------------------------------------------- #
def test_full_status_flow_and_follow_up(client, staff_headers, admin_headers) -> None:
    order = _create(client, staff_headers, customer_name="全流程客户")
    path = f"/api/work-orders/{order['id']}"
    assert order["status"] == "pending"

    assert client.post(f"{path}/arrive", headers=staff_headers, json={}).json()["status"] == "arrived"
    inspected = client.post(
        f"{path}/inspect", headers=staff_headers,
        json={"facts": ["绝缘电阻 500Ω", "故障码 P0AA6"], "note": "检测完成"},
    ).json()
    assert inspected["status"] == "awaiting_confirm"
    assert len(inspected["inspection_facts"]) == 2

    confirmed = client.post(
        f"{path}/confirm", headers=staff_headers, json={"confirmed": True},
    ).json()
    assert confirmed["status"] == "repairing"
    assert confirmed["customer_confirmed"] is True

    repairing = client.post(
        f"{path}/repair-complete", headers=staff_headers,
        json={"repair_result": "更换模块后恢复正常"},
    ).json()
    assert repairing["status"] == "awaiting_delivery"

    completed = client.post(
        f"{path}/complete", headers=staff_headers,
        json={"repair_result": "更换模块后恢复正常"},
    ).json()
    assert completed["status"] == "completed"
    assert completed["completed_at"]
    assert completed["repair_result"] == "更换模块后恢复正常"

    corrected = client.post(
        f"{path}/correct", headers=staff_headers,
        json={"corrected_result": "实际为 BMS 采样线束松动"},
    ).json()
    assert corrected["corrected_result"] == "实际为 BMS 采样线束松动"

    # 复核仅管理员
    reviewed = client.post(
        f"{path}/review", headers=admin_headers, json={"approved": True, "note": "复核通过"},
    ).json()
    assert reviewed["reviewed_at"] and reviewed["review_approved"] is True

    followed = client.post(
        f"{path}/follow-up", headers=staff_headers,
        json={"result": "满意", "note": "三天后回访"},
    ).json()
    assert followed["follow_up_at"] and followed["follow_up_result"] == "满意"

    actions = {row["action"] for row in followed["timeline"]}
    assert {"created", "arrived", "inspected", "customer_confirmed", "repair_completed",
            "completed", "corrected", "reviewed", "follow_up"} <= actions


def test_simplified_completion_and_cancel_no_show(client, staff_headers) -> None:
    simplified = _create(client, staff_headers, customer_name="简化完工")
    path = f"/api/work-orders/{simplified['id']}"
    assert client.post(f"{path}/arrive", headers=staff_headers, json={}).status_code == 200
    done = client.post(
        f"{path}/complete", headers=staff_headers,
        json={"repair_result": "现场处理完毕", "simplified": True},
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"

    cancelled = _create(
        client, staff_headers, customer_name="取消单", note="客户描述异响",
    )
    cpath = f"/api/work-orders/{cancelled['id']}"
    cancel = client.post(f"{cpath}/cancel", headers=staff_headers, json={"reason": "备件缺货"})
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["cancel_reason"] == "备件缺货"
    assert cancel.json()["note"] == "客户描述异响"

    late = client.post(f"{cpath}/cancel", headers=staff_headers, json={"reason": "再次取消"})
    assert late.status_code == 409, late.text

    # 未到店要求预约时间不晚于当前：用过去时段建单
    no_show = _create(
        client, staff_headers, customer_name="爽约单",
        appointment_time="2020-01-01T09:00",
    )
    response = client.post(
        f"/api/work-orders/{no_show['id']}/no-show", headers=staff_headers,
        json={"reason": "未到店"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "no_show"

    invalid = client.post(
        f"/api/work-orders/{cancelled['id']}/complete", headers=staff_headers,
        json={"repair_result": "x"},
    )
    assert invalid.status_code == 409, invalid.text


def test_no_show_future_blocked(client, staff_headers, db_session) -> None:
    order = _create(
        client, staff_headers, customer_name="未来单",
        appointment_time="2035-10-01T09:00",
    )
    blocked = client.post(
        f"/api/work-orders/{order['id']}/no-show", headers=staff_headers, json={"reason": "未到店"},
    )
    assert blocked.status_code == 409, blocked.text

    row = db_session.get(WorkOrder, order["id"])
    row.appointment_time = datetime(2020, 1, 1, 9, 0)
    db_session.commit()
    ok = client.post(
        f"/api/work-orders/{order['id']}/no-show", headers=staff_headers, json={"reason": "未到店"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "no_show"


# --------------------------------------------------------------------------- #
# 假设确认 / 排除 / 重开
# --------------------------------------------------------------------------- #
def test_hypotheses_from_session_and_states(client, staff_headers, db_session) -> None:
    owner, bind = _owner_vehicle(db_session)
    session = ChatSession(
        tenant_id=owner.tenant_id, user_id=owner.id, vehicle_id=bind.vehicle_id,
        title="工单假设", channel="owner",
    )
    db_session.add(session)
    db_session.flush()
    db_session.add(Message(
        tenant_id=owner.tenant_id, session_id=session.id, role="assistant", content="结论",
        diag_json={
            "severity": "yellow",
            "summary": "疑似电池包故障",
            "hypotheses": [{"title": "电池包内部短路"}, {"title": "BMS 采样异常"}],
            "steps": [], "pending_checks": [],
        },
    ))
    db_session.commit()

    order = _create(
        client, staff_headers, customer_name="假设客户", session_id=session.id,
    )
    assert len(order["hypotheses"]) == 2
    assert {h["state"] for h in order["hypotheses"]} == {"proposed"}
    assert order["ai_diag"]["summary"] == "疑似电池包故障"

    path = f"/api/work-orders/{order['id']}/hypotheses"
    confirmed = client.post(
        path, headers=staff_headers,
        json={"title": "电池包内部短路", "state": "confirmed", "note": "拆检确认"},
    )
    assert confirmed.status_code == 200, confirmed.text
    excluded = client.post(
        path, headers=staff_headers,
        json={"title": "BMS 采样异常", "state": "excluded"},
    ).json()
    states = {h["title"]: h["state"] for h in excluded["hypotheses"]}
    assert states["电池包内部短路"] == "confirmed"
    assert states["BMS 采样异常"] == "excluded"

    reopened = client.post(
        path, headers=staff_headers,
        json={"title": "BMS 采样异常", "state": "reopened"},
    ).json()
    states = {h["title"]: h["state"] for h in reopened["hypotheses"]}
    assert states["BMS 采样异常"] == "reopened"

    bad = client.post(path, headers=staff_headers, json={"title": "x", "state": "bogus"})
    assert bad.status_code == 400, bad.text


# --------------------------------------------------------------------------- #
# 返修
# --------------------------------------------------------------------------- #
def test_rework_link(client, staff_headers, db_session) -> None:
    source = _completed_order(client, staff_headers, customer_name="返修源单")
    assert source["status"] == "completed"

    rework = client.post(
        f"/api/work-orders/{source['id']}/rework", headers=staff_headers,
        json={"note": "同一故障复发"},
    )
    assert rework.status_code == 201, rework.text
    assert rework.json()["rework_of_id"] == source["id"]
    assert rework.json()["status"] == "pending"

    db_session.expire_all()
    row = db_session.get(WorkOrder, rework.json()["id"])
    assert row is not None and row.rework_of_id == source["id"]

    active = _create(client, staff_headers, customer_name="未完成源单")
    invalid = client.post(
        f"/api/work-orders/{active['id']}/rework", headers=staff_headers, json={},
    )
    assert invalid.status_code == 409, invalid.text


# --------------------------------------------------------------------------- #
# 维修仅当前负责店员；管理员不可维修；改期/复核仅管理员
# --------------------------------------------------------------------------- #
def test_admin_cannot_repair_and_tech_scoped(client, staff_headers, admin_headers, db_session) -> None:
    order = _create(client, staff_headers, customer_name="转派单")
    path = f"/api/work-orders/{order['id']}"
    # 管理员不得接车/维修/完工
    assert client.post(f"{path}/arrive", headers=admin_headers, json={}).status_code == 403
    assert client.post(
        f"{path}/complete", headers=admin_headers, json={"repair_result": "x"},
    ).status_code == 403

    staff_b = _ensure_staff(db_session, "staff_reassign", "转派店员")
    assigned = client.post(
        f"{path}/assign", headers=admin_headers,
        json={"tech_id": staff_b.id, "reason": "人手调整"},
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assigned_tech_id"] == staff_b.id

    # 原店员已非负责人，不能再处理（404 隐藏）
    assert client.post(f"{path}/arrive", headers=staff_headers, json={}).status_code == 404
    # 新负责人可接车
    staff_b_headers = _login(client, "staff_reassign")
    assert client.post(f"{path}/arrive", headers=staff_b_headers, json={}).status_code == 200


def test_schedule_admin_only_and_linked_guard(client, staff_headers, admin_headers, owner_headers) -> None:
    order = _create(
        client, staff_headers, customer_name="排期单", appointment_time="2035-09-01T09:00",
    )
    path = f"/api/work-orders/{order['id']}"
    # 改期仅管理员
    assert client.post(
        f"{path}/schedule", headers=staff_headers,
        json={"appointment_time": "2035-09-01T10:00"},
    ).status_code == 403
    moved = client.post(
        f"{path}/schedule", headers=admin_headers,
        json={"appointment_time": "2035-09-01T11:00"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["appointment_time"].startswith("2035-09-01T11:00")

    # 关联车主预约的工单不得改时间
    appt = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-09-05T09:00",
    }).raise_for_status().json()
    accepted = client.post(
        f"/api/appointments/{appt['id']}/accept", headers=staff_headers, json={},
    ).raise_for_status().json()
    wpath = f"/api/work-orders/{accepted['work_order_id']}"
    blocked = client.post(
        f"{wpath}/schedule", headers=admin_headers,
        json={"appointment_time": "2035-09-05T10:00"},
    )
    assert blocked.status_code == 409, blocked.text


def test_arrived_scheduled_order_keeps_start(client, staff_headers, admin_headers, db_session) -> None:
    staff_b = _ensure_staff(db_session, "staff_keep_start", "排期店员")
    start = "2035-09-01T10:00"
    order = _create(client, staff_headers, customer_name="到店排期", appointment_time=start)
    path = f"/api/work-orders/{order['id']}"
    arrived = client.post(f"{path}/arrive", headers=staff_headers, json={}).raise_for_status().json()
    blocked = client.post(f"{path}/schedule", headers=admin_headers, json={
        "appointment_time": "2035-09-01T16:00",
    })
    assert blocked.status_code == 409
    clash = client.post("/api/work-orders", headers=admin_headers, json={
        "customer_name": "原时段冲突", "assigned_tech_id": staff_b.id,
        "appointment_time": start, "bay_no": arrived["bay_no"], "contact_authorized": False,
    })
    assert clash.status_code == 409
    adjusted = client.post(f"{path}/schedule", headers=admin_headers, json={
        "appointment_time": start, "duration_minutes": 45,
    }).raise_for_status().json()
    assert adjusted["appointment_time"].startswith(start) and adjusted["duration_minutes"] == 45


def test_review_admin_only(client, staff_headers, admin_headers) -> None:
    order = _completed_order(client, staff_headers, customer_name="复核权限单")
    path = f"/api/work-orders/{order['id']}/review"
    assert client.post(path, headers=staff_headers, json={"approved": True}).status_code == 403
    ok = client.post(path, headers=admin_headers, json={"approved": True})
    assert ok.status_code == 200, ok.text
    assert ok.json()["review_approved"] is True


# --------------------------------------------------------------------------- #
# 旧预约：备注丢失、取消覆盖、接单转单与同步、不重复完工
# --------------------------------------------------------------------------- #
def test_appointment_note_without_session_and_cancel_preserve(client, owner_headers, staff_headers) -> None:
    created = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-05-01T09:00",
        "note": "冷启动异响明显",
    })
    assert created.status_code == 201, created.text
    appt_id = created.json()["id"]
    detail = client.get(f"/api/appointments/{appt_id}", headers=owner_headers).json()
    assert detail["summary_card"]["note"] == "冷启动异响明显"
    assert detail["work_order_id"] is None

    accepted = client.post(
        f"/api/appointments/{appt_id}/accept", headers=staff_headers,
        json={"shop_note": "备件已备"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["work_order_id"]
    cancelled = client.post(
        f"/api/appointments/{appt_id}/cancel", headers=owner_headers,
        json={"reason": "临时有事"},
    )
    assert cancelled.status_code == 200, cancelled.text
    after = client.get(f"/api/appointments/{appt_id}", headers=staff_headers).json()
    assert after["shop_note"] == "备件已备"
    assert after["summary_card"]["cancel"]["reason"] == "临时有事"


def test_appointment_rejects_unresolved_safety(client, owner_headers, db_session) -> None:
    owner, bind = _owner_vehicle(db_session)
    session = ChatSession(
        tenant_id=owner.tenant_id, user_id=owner.id, vehicle_id=bind.vehicle_id,
        title="安全事件会话", channel="owner",
    )
    db_session.add(session)
    db_session.flush()
    event = Message(
        tenant_id=owner.tenant_id, session_id=session.id, role="safety",
        content="动力电池冒烟", tool_calls=[{"status": "active", "category": "battery"}],
    )
    db_session.add(event)
    db_session.commit()

    blocked = client.post("/api/appointments", headers=owner_headers, json={
        "session_id": session.id, "appointment_time": "2035-06-03T09:00",
    })
    assert blocked.status_code == 409, blocked.text

    event.tool_calls = [{"status": "corrected", "category": "battery"}]
    db_session.add(event)
    db_session.commit()
    allowed = client.post("/api/appointments", headers=owner_headers, json={
        "session_id": session.id, "appointment_time": "2035-06-03T09:00",
    })
    assert allowed.status_code == 201, allowed.text


def test_accept_creates_order_assigns_self_and_admin_requires_tech(
    client, owner_headers, staff_headers, admin_headers, db_session
) -> None:
    staff_a = _staff(db_session)
    staff_b = _ensure_staff(db_session, "staff_accept", "接单店员")

    appt = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-08-01T09:00",
    }).raise_for_status().json()
    # 店员受理不能指定工位（自动分配）
    refused_bay = client.post(
        f"/api/appointments/{appt['id']}/accept", headers=staff_headers,
        json={"bay_no": "2"},
    )
    assert refused_bay.status_code == 403, refused_bay.text
    accepted = client.post(
        f"/api/appointments/{appt['id']}/accept", headers=staff_headers,
        json={"duration_minutes": 90, "shop_note": "整备工位"},
    )
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["id"] == appt["id"]
    assert body["status"] == "accepted"
    assert body["work_order_id"]

    order = client.get(f"/api/work-orders/{body['work_order_id']}", headers=staff_headers).json()
    assert order["assigned_tech_id"] == staff_a.id  # 接单即本人负责
    assert order["duration_minutes"] == 90
    assert order["bay_no"] in ("1", "2", "3")  # 系统自动分配
    assert order["appointment_id"] == appt["id"]
    # 接单不改时间
    assert order["appointment_time"].startswith("2035-08-01T09:00")

    # 管理员接单必须指定技师
    appt2 = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-08-02T09:00",
    }).raise_for_status().json()
    no_tech = client.post(
        f"/api/appointments/{appt2['id']}/accept", headers=admin_headers, json={},
    )
    assert no_tech.status_code == 400, no_tech.text
    admin_ok = client.post(
        f"/api/appointments/{appt2['id']}/accept", headers=admin_headers,
        json={"tech_id": staff_b.id},
    )
    assert admin_ok.status_code == 200, admin_ok.text
    admin_order = client.get(
        f"/api/work-orders/{admin_ok.json()['work_order_id']}", headers=admin_headers
    ).json()
    assert admin_order["assigned_tech_id"] == staff_b.id

    # 店员接单不能指定他人技师
    appt3 = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-08-03T09:00",
    }).raise_for_status().json()
    staff_with_tech = client.post(
        f"/api/appointments/{appt3['id']}/accept", headers=staff_headers,
        json={"tech_id": staff_b.id},
    )
    assert staff_with_tech.status_code == 400, staff_with_tech.text


def test_convert_appointment_and_sync_status(
    client, owner_headers, staff_headers, admin_headers
) -> None:
    created = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-04-01T09:00",
        "note": "车主说明：冷车异响",
    })
    assert created.status_code == 201, created.text
    appointment_id = created.json()["id"]

    # 接单即生成并负责工单
    accepted = client.post(
        f"/api/appointments/{appointment_id}/accept", headers=staff_headers,
        json={"shop_note": "到店先检测电池"},
    )
    assert accepted.status_code == 200, accepted.text
    order_id = accepted.json()["work_order_id"]
    assert order_id

    linked = client.get(f"/api/appointments/{appointment_id}", headers=staff_headers).json()
    assert linked["work_order_id"] == order_id
    assert linked["status"] == "accepted"
    # 接单不改时间
    assert linked["appointment_time"].startswith("2035-04-01T09:00")

    order = client.get(f"/api/work-orders/{order_id}", headers=staff_headers).json()
    assert order["appointment_id"] == appointment_id
    assert order["customer_id"]
    assert order["note"] == "到店先检测电池"
    assert order["appointment_note"] == "车主说明：冷车异响"

    # 旧转单入口已停用
    duplicate = client.post(
        f"/api/work-orders/from-appointment/{appointment_id}", headers=staff_headers,
    )
    assert duplicate.status_code == 409, duplicate.text
    # 重复接单被拒
    again = client.post(
        f"/api/appointments/{appointment_id}/accept", headers=staff_headers, json={},
    )
    assert again.status_code == 409, again.text

    path = f"/api/work-orders/{order_id}"
    # 关联预约的工单不得改时间
    rescheduled = client.post(
        f"{path}/schedule", headers=admin_headers,
        json={"appointment_time": "2035-04-01T13:00"},
    )
    assert rescheduled.status_code == 409, rescheduled.text

    assert client.post(f"{path}/arrive", headers=staff_headers, json={}).status_code == 200
    assert client.post(f"{path}/inspect", headers=staff_headers, json={"facts": ["检测"]}).status_code == 200
    assert client.post(f"{path}/confirm", headers=staff_headers, json={"confirmed": True}).status_code == 200
    assert client.post(
        f"{path}/repair-complete", headers=staff_headers, json={"repair_result": "修复完成"},
    ).status_code == 200
    assert client.post(
        f"{path}/complete", headers=staff_headers,
        json={"repair_result": "修复完成", "simplified": True},
    ).status_code == 200

    synced = client.get(f"/api/appointments/{appointment_id}", headers=staff_headers).json()
    assert synced["status"] == "completed"
    assert synced["repair_result"] == "修复完成"

    # 预约直接完工入口已停用
    direct = client.post(
        f"/api/appointments/{appointment_id}/complete", headers=staff_headers,
        json={"repair_result": "重复回填"},
    )
    assert direct.status_code == 409, direct.text


def test_no_show_syncs_neutral_reason(client, owner_headers, staff_headers, db_session) -> None:
    appointment = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-04-02T09:00",
    }).raise_for_status().json()
    appt_id = appointment["id"]
    order = client.post(
        f"/api/appointments/{appt_id}/accept", headers=staff_headers, json={},
    ).raise_for_status().json()
    order_id = order["work_order_id"]

    # 未到店要求预约时间不晚于当前：把隔离库的时间改到过去
    past = datetime(2020, 1, 1, 9, 0)
    appt_row = db_session.get(Appointment, appt_id)
    wo_row = db_session.get(WorkOrder, order_id)
    appt_row.appointment_time = past
    wo_row.appointment_time = past
    db_session.commit()

    result = client.post(
        f"/api/work-orders/{order_id}/no-show", headers=staff_headers, json={},
    ).raise_for_status().json()
    assert result["status_label"] == "未到店"
    synced = client.get(f"/api/appointments/{appt_id}", headers=owner_headers).raise_for_status().json()
    assert synced["status"] == "cancelled"
    assert synced["summary_card"]["cancel"]["reason"] == "客户未到店"


def test_cancel_appointment_syncs_linked_work_order(client, owner_headers, staff_headers) -> None:
    created = client.post("/api/appointments", headers=owner_headers, json={
        "appointment_time": "2035-04-03T09:00",
    })
    assert created.status_code == 201, created.text
    appointment_id = created.json()["id"]
    accepted = client.post(
        f"/api/appointments/{appointment_id}/accept", headers=staff_headers, json={},
    )
    assert accepted.status_code == 200, accepted.text
    order_id = accepted.json()["work_order_id"]

    cancelled = client.post(
        f"/api/appointments/{appointment_id}/cancel", headers=owner_headers,
        json={"reason": "改天再来"},
    )
    assert cancelled.status_code == 200, cancelled.text
    order = client.get(f"/api/work-orders/{order_id}", headers=staff_headers).json()
    assert order["status"] == "cancelled"
    assert order["cancel_reason"] == "改天再来"


# --------------------------------------------------------------------------- #
# 工单案例：复核门槛、去重、脱敏、状态回显、驳回重提
# --------------------------------------------------------------------------- #
def test_work_order_case_flow(client, staff_headers, admin_headers, db_session, case_settle_on) -> None:
    order = _completed_order(
        client, staff_headers,
        customer_name="案例客户",
        vehicle_brand="测试牌",
        vehicle_model="CASE-1",
        vehicle_year="2031",
        note="客户电话 13800009999，车牌 桂A12345，异响",
    )
    assert order["status"] == "completed"
    path = f"/api/work-orders/{order['id']}"
    assert client.post(
        f"{path}/review", headers=admin_headers, json={"approved": True},
    ).status_code == 200

    submitted = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": order["id"],
    })
    assert submitted.status_code == 200, submitted.text
    case_id = submitted.json()["id"]

    duplicate = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": order["id"],
    })
    assert duplicate.status_code == 409, duplicate.text

    listing = client.get("/api/cases", headers=staff_headers).json()["cases"]
    row = next(item for item in listing if item["id"] == case_id)
    assert row["source"] == "work_order"
    assert row["work_order_id"] == order["id"]
    assert row["status"] == "pending"
    assert "13800009999" not in row["symptoms"]
    assert "桂A12345" not in row["symptoms"]
    assert "测试牌" in row["symptoms"]

    detail = client.get(path, headers=staff_headers).json()
    assert detail["case"]["status"] == "pending"

    rejected = client.post(
        f"/api/cases/{case_id}/reject", headers=admin_headers, json={"note": "信息不足"},
    )
    assert rejected.status_code == 200, rejected.text
    rejected_detail = client.get(path, headers=staff_headers).json()
    assert rejected_detail["case"]["status"] == "rejected"

    resubmitted = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": order["id"],
    })
    assert resubmitted.status_code == 200, resubmitted.text
    assert resubmitted.json()["id"] != case_id


def test_work_order_case_rejects_unreviewed_and_excluded_ai(client, staff_headers, admin_headers, db_session, case_settle_on) -> None:
    unreviewed = _completed_order(client, staff_headers, customer_name="未复核客户")
    blocked = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": unreviewed["id"],
    })
    assert blocked.status_code == 409, blocked.text

    owner, bind = _owner_vehicle(db_session)
    session = ChatSession(
        tenant_id=owner.tenant_id, user_id=owner.id, vehicle_id=bind.vehicle_id,
        title="排除结论", channel="owner",
    )
    db_session.add(session)
    db_session.flush()
    db_session.add(Message(
        tenant_id=owner.tenant_id, session_id=session.id, role="assistant", content="结论",
        diag_json={
            "severity": "yellow", "summary": "AI 猜测：电机控制器故障",
            "hypotheses": [{"title": "电机控制器故障"}], "steps": [], "pending_checks": [],
        },
    ))
    db_session.commit()

    order = _completed_order(
        client, staff_headers, customer_name="排除客户", session_id=session.id,
        vehicle_brand="测试牌", vehicle_model="CASE-2", vehicle_year="2032",
    )
    assert client.post(
        f"/api/work-orders/{order['id']}/hypotheses", headers=staff_headers,
        json={"title": "电机控制器故障", "state": "excluded", "note": "实测正常"},
    ).status_code == 200
    assert client.post(
        f"/api/work-orders/{order['id']}/review", headers=admin_headers,
        json={"approved": True},
    ).status_code == 200

    submitted = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": order["id"],
    })
    assert submitted.status_code == 200, submitted.text
    detail = client.get(f"/api/cases", headers=staff_headers).json()["cases"]
    row = next(item for item in detail if item["id"] == submitted.json()["id"])
    assert "电机控制器故障" not in row["diagnosis"]
    assert "采样线束" in row["diagnosis"]


# --------------------------------------------------------------------------- #
# 相似审核案例：同车型适用 + 字段契约
# --------------------------------------------------------------------------- #
def test_similar_cases_same_vehicle_scope(client, staff_headers, db_session) -> None:
    owner, bind = _owner_vehicle(db_session)
    profile = db_session.get(VehicleProfile, bind.vehicle_id)
    order = _create(
        client, staff_headers, customer_id=owner.id, vehicle_id=bind.vehicle_id,
        customer_name="相似案例工单", note="电池包异响",
    )

    def approved_case(brand: str, applicability: dict | None) -> int:
        doc = KbDocument(
            tenant_id=owner.tenant_id, title=f"案例-{brand}", filename="", category="case",
            source_url="", source_note="", status="ready", chunk_count=1,
            applicability=applicability,
        )
        db_session.add(doc)
        db_session.flush()
        case = Case(
            tenant_id=owner.tenant_id, vehicle_id=bind.vehicle_id,
            title=f"{brand} 电池包异响", symptoms="电池包异响", diagnosis="【建议到店检查】电池包内部松动",
            repair_result="紧固后恢复", status="approved", kb_document_id=doc.id,
            reviewed_at=datetime.now(),
        )
        db_session.add(case)
        db_session.commit()
        return case.id

    applicable_scope = {
        "brand": profile.brand,
        "series": profile.model_name,
        "model_year": profile.model_year,
        "trim": getattr(profile, "trim_name", "") or "",
        "power_type": profile.power_type,
        "review_status": "approved",
    }
    same_id = approved_case(profile.brand, applicable_scope)
    general_id = approved_case("通用", None)
    other_id = approved_case("其他牌", {"brand": "其他牌X", "review_status": "approved"})

    response = client.get(
        f"/api/work-orders/{order['id']}/similar-cases", headers=staff_headers,
    )
    assert response.status_code == 200, response.text
    cases = response.json()["cases"]
    ids = {item["id"] for item in cases}
    assert same_id in ids
    assert general_id in ids
    assert other_id not in ids
    row = next(item for item in cases if item["id"] == same_id)
    assert set(row) == {
        "id", "title", "symptoms", "diagnosis", "repair_result",
        "severity", "plate_no", "score", "reviewed_at",
    }
    assert row["severity"] == "yellow"
    assert isinstance(row["score"], (int, float))


# --------------------------------------------------------------------------- #
# 复核后纠正：重新待复核，已提交案例保持原快照
# --------------------------------------------------------------------------- #
def test_correct_after_review_resets_review_and_keeps_case(client, staff_headers, admin_headers, case_settle_on) -> None:
    order = _completed_order(
        client, staff_headers, customer_name="纠正客户",
        vehicle_brand="测试牌", vehicle_model="CORR", vehicle_year="2033",
    )
    path = f"/api/work-orders/{order['id']}"
    reviewed = client.post(f"{path}/review", headers=admin_headers, json={"approved": True}).json()
    assert reviewed["reviewed_at"] and reviewed["review_approved"] is True

    case_id = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": order["id"],
    }).json()["id"]
    before = next(
        item for item in client.get("/api/cases", headers=staff_headers).json()["cases"]
        if item["id"] == case_id
    )

    corrected = client.post(
        f"{path}/correct", headers=staff_headers,
        json={"corrected_result": "实际为接插件虚接"},
    )
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["reviewed_at"] is None
    assert corrected.json()["review_approved"] is False

    after_case = next(
        item for item in client.get("/api/cases", headers=staff_headers).json()["cases"]
        if item["id"] == case_id
    )
    assert after_case["status"] == "pending"
    assert after_case["symptoms"] == before["symptoms"]
    assert after_case["diagnosis"] == before["diagnosis"]

    again = client.post(f"{path}/review", headers=admin_headers, json={"approved": True})
    assert again.status_code == 200, again.text
    assert again.json()["review_approved"] is True


# --------------------------------------------------------------------------- #
# latest_usable_diag 统一：incomplete 不得沿用旧诊断，outcome 透传
# --------------------------------------------------------------------------- #
def test_incomplete_diag_not_reused(client, owner_headers, staff_headers, db_session, case_settle_on) -> None:
    owner, bind = _owner_vehicle(db_session)
    incomplete = ChatSession(
        tenant_id=owner.tenant_id, user_id=owner.id, vehicle_id=bind.vehicle_id,
        title="未完成诊断", channel="owner",
        case_notes={"_diag": {"outcome": "incomplete", "message_id": None}},
    )
    db_session.add(incomplete)
    db_session.flush()
    db_session.add(Message(
        tenant_id=owner.tenant_id, session_id=incomplete.id, role="assistant", content="旧结论",
        diag_json={"severity": "yellow", "summary": "旧结论不应沿用", "hypotheses": [],
                   "steps": [], "pending_checks": [], "outcome": "needs_visit"},
    ))
    db_session.commit()

    appointment = client.post("/api/appointments", headers=owner_headers, json={
        "session_id": incomplete.id, "appointment_time": "2035-06-01T09:00",
    })
    assert appointment.status_code == 201, appointment.text
    detail = client.get(
        f"/api/appointments/{appointment.json()['id']}", headers=owner_headers
    ).json()
    assert detail["summary_card"] is None

    staff = _staff(db_session)
    staff_incomplete = ChatSession(
        tenant_id=owner.tenant_id, user_id=staff.id, title="店内未完成", channel="staff",
        case_notes={"_diag": {"outcome": "incomplete", "message_id": None}},
    )
    db_session.add(staff_incomplete)
    db_session.flush()
    db_session.add(Message(
        tenant_id=owner.tenant_id, session_id=staff_incomplete.id, role="assistant", content="旧结论",
        diag_json={"severity": "yellow", "summary": "旧结论", "hypotheses": [],
                   "steps": [], "pending_checks": []},
    ))
    db_session.commit()
    blocked = client.post("/api/cases", headers=staff_headers, json={
        "session_id": staff_incomplete.id,
    })
    assert blocked.status_code == 400, blocked.text

    preliminary = ChatSession(
        tenant_id=owner.tenant_id, user_id=owner.id, vehicle_id=bind.vehicle_id,
        title="初步结论", channel="owner",
    )
    db_session.add(preliminary)
    db_session.flush()
    message = Message(
        tenant_id=owner.tenant_id, session_id=preliminary.id, role="assistant", content="结论",
        diag_json={"severity": "green", "summary": "初步判断正常", "hypotheses": [],
                   "steps": [], "pending_checks": [], "outcome": "preliminary"},
    )
    db_session.add(message)
    db_session.flush()
    preliminary.case_notes = {"_diag": {"outcome": "preliminary", "message_id": message.id}}
    db_session.commit()

    appointment2 = client.post("/api/appointments", headers=owner_headers, json={
        "session_id": preliminary.id, "appointment_time": "2035-06-02T09:00",
    })
    assert appointment2.status_code == 201, appointment2.text
    detail2 = client.get(
        f"/api/appointments/{appointment2.json()['id']}", headers=owner_headers
    ).json()
    assert detail2["summary_card"]["outcome"] == "preliminary"


# --------------------------------------------------------------------------- #
# 案例批准写入车型适用范围
# --------------------------------------------------------------------------- #
def test_case_approve_sets_applicability(
    monkeypatch, client, staff_headers, admin_headers, db_session, case_settle_on
) -> None:
    owner, bind = _owner_vehicle(db_session)
    profile = db_session.get(VehicleProfile, bind.vehicle_id)
    order = _completed_order(
        client, staff_headers, customer_id=owner.id, vehicle_id=bind.vehicle_id,
        customer_name="适用性客户",
    )
    path = f"/api/work-orders/{order['id']}"
    assert client.post(f"{path}/review", headers=admin_headers, json={"approved": True}).status_code == 200
    case_id = client.post("/api/cases", headers=staff_headers, json={
        "work_order_id": order["id"],
    }).json()["id"]

    captured: dict = {}

    def fake_ingest(db, *, title, category, source_note="", markdown_text=None, applicability=None, **kwargs):
        captured["applicability"] = applicability
        doc = KbDocument(
            tenant_id=owner.tenant_id, title=title, filename="", category=category,
            source_url="", source_note=source_note, status="ready", chunk_count=1,
            applicability=applicability,
        )
        db.add(doc)
        db.flush()
        return doc, [object()]

    monkeypatch.setattr("backend.api.cases.ingest.ingest_document", fake_ingest)
    approved = client.post(
        f"/api/cases/{case_id}/approve", headers=admin_headers, json={"note": "通过"},
    )
    assert approved.status_code == 200, approved.text
    assert captured["applicability"]["brand"] == profile.brand
    assert captured["applicability"]["series"] == profile.model_name
    assert captured["applicability"]["model_year"] == profile.model_year
    assert captured["applicability"]["power_type"] == profile.power_type
    assert captured["applicability"]["review_status"] == "approved"


# --------------------------------------------------------------------------- #
# 权限
# --------------------------------------------------------------------------- #
def test_work_order_permissions(client, owner_headers) -> None:
    assert client.get("/api/work-orders", headers=owner_headers).status_code == 403
    assert client.post("/api/work-orders", headers=owner_headers, json={
        "customer_name": "x", "contact_authorized": False,
    }).status_code == 403
    assert client.get("/api/work-orders").status_code == 401
