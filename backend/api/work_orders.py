"""门店工单路由（v2.3.0）。

覆盖：临时客户/授权联系方式、未注册建单与预约、选车与按车查询、工位时段防冲突、
技师分派、到店/未到店/取消、检测→待确认→维修→待交车→完成（含简化完工）、
责任人与时间线、假设确认/排除/重开、检测事实、完工纠正、回访返修、
旧预约转工单。权限：staff/admin（车主不可访问）。
"""
from __future__ import annotations

import re
from datetime import datetime
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.api.deps import DbSession, require_roles
from backend.core.agent.runner import normalize_diag, public_diag
from backend.core.diagnosis import latest_usable_diag
from backend.core.work_orders import (
    STATUS_LABELS,
    TRANSITIONS,
    available_bays,
    build_case_content,
    conflicting_orders,
    diagnostic_sources,
    record_inspection,
    reviewed_repairs,
    slot_end,
    slot_start,
    tech_busy,
)
from backend.core.transfers import (
    close_pending_transfers, decide_transfer, reassign, request_transfer, transfer_rows,
)
from backend.db.models import (
    Appointment,
    AuditLog,
    Case,
    KbDocument,
    OwnerVehicle,
    Session as ChatSession,
    User,
    VehicleProfile,
)
from backend.db.work_orders import (
    ACTIVE_STATUSES,
    SHOP_BAYS,
    WORK_ORDER_STATUSES,
    WorkOrder,
    WorkOrderCase,
    WorkOrderHypothesis,
    WorkOrderTimeline,
    WorkOrderTransfer,
)
from backend.rag import vehicle_scope

router = APIRouter(prefix="/api/work-orders", tags=["work-orders"])

StaffUser = Depends(require_roles("staff", "admin"))
AdminUser = Depends(require_roles("admin"))
Operator = Depends(require_roles("staff"))

HYPOTHESIS_STATES = ("proposed", "confirmed", "excluded", "reopened")


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #
def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _iso(dt: datetime | None, timespec: str = "seconds") -> str | None:
    return dt.isoformat(timespec=timespec) if dt else None


def _user_name(user: User | None) -> str:
    if user is None:
        return ""
    return user.display_name or user.username or ""


def _names(db, ids: set[int]) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {
        u.id: _user_name(u)
        for u in db.execute(select(User).where(User.id.in_(ids))).scalars().all()
    }


def _vehicle_line(order: WorkOrder) -> str:
    return " ".join(
        part for part in (order.vehicle_brand, order.vehicle_model, order.vehicle_year) if part
    )


def _case_rows(db, order_ids: list[int]) -> dict[int, dict]:
    """每单最近一条案例（含被驳回的，用于状态回显）。"""
    if not order_ids:
        return {}
    rows = db.execute(
        select(
            WorkOrderCase.work_order_id,
            Case.id,
            Case.status,
            Case.review_note,
            Case.created_at,
            WorkOrderCase.active,
        )
        .join(Case, Case.id == WorkOrderCase.case_id)
        .where(WorkOrderCase.work_order_id.in_(order_ids))
        .order_by(WorkOrderCase.id.desc())
    ).all()
    result: dict[int, dict] = {}
    for order_id, case_id, case_status, review_note, created_at, active in rows:
        result.setdefault(
            order_id,
            {
                "id": case_id,
                "status": case_status,
                "review_note": review_note,
                "created_at": _iso(created_at),
                "active": bool(active),
            },
        )
    return result


def _order_summary(db, order: WorkOrder, names: dict[int, str], cases: dict[int, dict]) -> dict:
    case = cases.get(order.id)
    return {
        "id": order.id,
        "order_no": order.order_no,
        "status": order.status,
        "status_label": STATUS_LABELS.get(order.status, order.status),
        "customer_id": order.customer_id,
        "customer_name": order.customer_name,
        "customer_phone": order.customer_phone,
        "contact_authorized": order.contact_authorized,
        "vehicle_id": order.vehicle_id,
        "vehicle_plate": order.vehicle_plate,
        "vehicle_line": _vehicle_line(order),
        "appointment_time": _iso(order.appointment_time, "minutes"),
        "arrived_at": _iso(order.arrived_at),
        "duration_minutes": order.duration_minutes,
        "bay_no": order.bay_no,
        "assigned_tech_id": order.assigned_tech_id,
        "assigned_tech_name": names.get(order.assigned_tech_id, "") if order.assigned_tech_id else "",
        "created_at": _iso(order.created_at),
        "completed_at": _iso(order.completed_at),
        "rework_of_id": order.rework_of_id,
        "case_status": case["status"] if case else None,
    }


def _order_detail(db, order: WorkOrder) -> dict:
    names = _names(
        db,
        {
            id_
            for id_ in (
                order.assigned_tech_id,
                order.created_by,
                order.reviewed_by,
                order.follow_up_by,
            )
            if id_
        }
        | {
            h.updated_by
            for h in db.execute(
                select(WorkOrderHypothesis).where(WorkOrderHypothesis.work_order_id == order.id)
            ).scalars().all()
            if h.updated_by
        },
    )
    vehicle = db.get(VehicleProfile, order.vehicle_id) if order.vehicle_id else None
    appointment = db.get(Appointment, order.appointment_id) if order.appointment_id else None
    appointment_note = ""
    if appointment is not None and isinstance(appointment.summary_card, dict):
        note_value = appointment.summary_card.get("note")
        if isinstance(note_value, str):
            appointment_note = note_value
    timeline = db.execute(
        select(WorkOrderTimeline)
        .where(WorkOrderTimeline.work_order_id == order.id)
        .order_by(WorkOrderTimeline.id)
    ).scalars().all()
    hypotheses = db.execute(
        select(WorkOrderHypothesis)
        .where(WorkOrderHypothesis.work_order_id == order.id)
        .order_by(WorkOrderHypothesis.id)
    ).scalars().all()
    case = _case_rows(db, [order.id]).get(order.id)
    transfers = transfer_rows(db, order)
    tech = db.get(User, order.assigned_tech_id) if order.assigned_tech_id else None
    return {
        "transfers": transfers,
        "transfer_pending": any(t["status"] == "pending" for t in transfers),
        "needs_assignment": order.status in ACTIVE_STATUSES and (
            not tech or tech.disabled or tech.role != "staff" or tech.tenant_id != order.tenant_id
        ),
        "id": order.id,
        "tenant_id": order.tenant_id,
        "order_no": order.order_no,
        "status": order.status,
        "status_label": STATUS_LABELS.get(order.status, order.status),
        "customer_id": order.customer_id,
        "customer_name": order.customer_name,
        "customer_phone": order.customer_phone,
        "contact_authorized": order.contact_authorized,
        "contact_note": order.contact_note,
        "vehicle_id": order.vehicle_id,
        "vehicle_plate": order.vehicle_plate,
        "vehicle_brand": order.vehicle_brand,
        "vehicle_model": order.vehicle_model,
        "vehicle_year": order.vehicle_year,
        "vehicle_line": _vehicle_line(order),
        "vehicle": {
            "id": vehicle.id,
            "vin": vehicle.vin or "",
            "plate_no": vehicle.plate_no or "",
            "brand": vehicle.brand,
            "model_name": vehicle.model_name,
            "model_year": vehicle.model_year,
            "power_type": vehicle.power_type,
            "mileage": vehicle.mileage,
        } if vehicle else None,
        "appointment_id": order.appointment_id,
        "appointment_note": appointment_note,
        "diagnostic_sources": diagnostic_sources(db, order),
        "repairs": reviewed_repairs(db, vehicle, order.id) if vehicle else [],
        "session_id": order.session_id,
        "source": order.source,
        "note": order.note,
        "assigned_tech_id": order.assigned_tech_id,
        "assigned_tech_name": names.get(order.assigned_tech_id, "") if order.assigned_tech_id else "",
        "created_by": order.created_by,
        "created_by_name": names.get(order.created_by, "") if order.created_by else "",
        "appointment_time": _iso(order.appointment_time, "minutes"),
        "duration_minutes": order.duration_minutes,
        "bay_no": order.bay_no,
        "arrived_at": _iso(order.arrived_at),
        "confirmed_at": _iso(order.confirmed_at),
        "customer_confirmed": bool(order.customer_confirmed),
        "started_at": _iso(order.started_at),
        "completed_at": _iso(order.completed_at),
        "delivered_at": _iso(order.delivered_at),
        "cancel_reason": order.cancel_reason,
        "no_show_at": _iso(order.no_show_at),
        "inspection_facts": order.inspection_facts or [],
        "ai_diag": public_diag(order.ai_diag_snapshot) if isinstance(order.ai_diag_snapshot, dict) else None,
        "repair_result": order.repair_result,
        "corrected_result": order.corrected_result,
        "reviewed_by": order.reviewed_by,
        "reviewed_by_name": names.get(order.reviewed_by, "") if order.reviewed_by else "",
        "reviewed_at": _iso(order.reviewed_at),
        "review_approved": order.review_approved,
        "review_note": order.review_note,
        "rework_of_id": order.rework_of_id,
        "follow_up_result": order.follow_up_result,
        "follow_up_note": order.follow_up_note,
        "follow_up_at": _iso(order.follow_up_at),
        "follow_up_by": order.follow_up_by,
        "created_at": _iso(order.created_at),
        "updated_at": _iso(order.updated_at),
        "timeline": [
            {
                "id": row.id,
                "actor_id": row.actor_id,
                "actor_name": row.actor_name,
                "action": row.action,
                "from_status": row.from_status,
                "to_status": row.to_status,
                "note": row.note,
                "created_at": _iso(row.created_at),
            }
            for row in timeline
        ],
        "hypotheses": [
            {
                "id": h.id,
                "title": h.title,
                "state": h.state,
                "note": h.note,
                "updated_by": h.updated_by,
                "updated_by_name": names.get(h.updated_by, "") if h.updated_by else "",
                "updated_at": _iso(h.updated_at),
            }
            for h in hypotheses
        ],
        "case": case,
    }


def lock_dispatch(db: Session) -> None:
    """SQLite 在读排期和负责人前就要取得写锁，不能等首次 flush。"""
    connection = db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        db.expire_all()


def require_operator(order: WorkOrder, user: User) -> None:
    if user.role != "staff" or user.disabled or order.assigned_tech_id != user.id or order.tenant_id != user.tenant_id:
        raise HTTPException(403, "仅当前负责店员可处理此工单")


def _get_order(db: Session, order_id: int, user: User) -> WorkOrder:
    order = db.get(WorkOrder, order_id)
    if (order is None or order.tenant_id != user.tenant_id or user.disabled
            or (user.role != "admin" and (user.role != "staff" or order.assigned_tech_id != user.id))):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "工单不存在")
    return order


def _timeline(
    db,
    order: WorkOrder,
    user: User,
    action: str,
    *,
    from_status: str = "",
    to_status: str = "",
    note: str = "",
) -> None:
    db.add(
        WorkOrderTimeline(
            tenant_id=order.tenant_id,
            work_order_id=order.id,
            actor_id=user.id,
            actor_name=_user_name(user),
            action=action,
            from_status=from_status,
            to_status=to_status,
            note=note,
        )
    )


def _audit(db, user: User, action: str, detail: dict) -> None:
    db.add(AuditLog(tenant_id=user.tenant_id, user_id=user.id, action=action, detail=detail))


def _require_status(order: WorkOrder, allowed: tuple[str, ...], action: str) -> None:
    if order.status not in allowed:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"当前状态为 {STATUS_LABELS.get(order.status, order.status)}，不能{action}",
        )


def _sync_appointment_time(db, order: WorkOrder) -> None:
    """工单改约后同步预约时间；已终态的预约不再改动。"""
    if order.appointment_id is None or order.appointment_time is None:
        # 未排期临时单的 arrival 起点只存 arrived_at，不回写真实预约
        return
    appointment = db.get(Appointment, order.appointment_id)
    if appointment is None or appointment.tenant_id != order.tenant_id:
        return
    if appointment.status in ("completed", "cancelled"):
        return
    appointment.appointment_time = order.appointment_time


def _sync_appointment(
    db,
    order: WorkOrder,
    user: User,
    *,
    to_status: str,
    repair_result: str | None = None,
    reason: str = "",
) -> None:
    """工单由旧预约转入时，把业务状态同步回预约；已终态的预约不再改动。"""
    if order.appointment_id is None:
        return
    appointment = db.get(Appointment, order.appointment_id)
    if appointment is None or appointment.tenant_id != order.tenant_id:
        return
    if appointment.status in ("completed", "cancelled"):
        return
    appointment.status = to_status
    if to_status == "completed":
        appointment.repair_result = repair_result or order.repair_result
        appointment.accepted_by = (
            appointment.accepted_by or order.assigned_tech_id or user.id
        )
        _audit(
            db,
            user,
            "appointment_complete_sync",
            {"appointment_id": appointment.id, "work_order_id": order.id},
        )
    elif to_status == "accepted":
        appointment.accepted_by = (
            appointment.accepted_by or order.assigned_tech_id or user.id
        )
    elif to_status == "cancelled":
        card = (
            dict(appointment.summary_card)
            if isinstance(appointment.summary_card, dict)
            else {}
        )
        card["cancel"] = {
            "reason": reason,
            "by": "work_order",
            "at": datetime.now().isoformat(timespec="seconds"),
        }
        appointment.summary_card = card


def _confirm_response(db, order: WorkOrder) -> dict:
    return _order_detail(db, order)


# --------------------------------------------------------------------------- #
# 输入模型
# --------------------------------------------------------------------------- #
class CreateWorkOrderIn(BaseModel):
    customer_id: int | None = Field(default=None, gt=0, description="已注册车主 id；临时客户留空")
    customer_name: str = Field(default="", max_length=64)
    customer_phone: str = Field(default="", max_length=32)
    contact_authorized: bool = Field(default=False, description="客户是否授权记录联系方式")
    contact_note: str = Field(default="", max_length=200)
    vehicle_id: int | None = Field(default=None, gt=0, description="已有车辆档案 id")
    vehicle_plate: str = Field(default="", max_length=16)
    vehicle_brand: str = Field(default="", max_length=64)
    vehicle_model: str = Field(default="", max_length=64)
    vehicle_year: str = Field(default="", max_length=16)
    session_id: int | None = Field(default=None, gt=0, description="关联诊断会话（无会话可空）")
    appointment_time: datetime | None = Field(default=None, description="预约到店时间")
    duration_minutes: int = Field(default=60, ge=15, le=480)
    bay_no: str | None = Field(default=None, max_length=16, description="工位；空=自动分配")
    assigned_tech_id: int | None = Field(default=None, gt=0)
    rework_of_id: int | None = Field(default=None, gt=0, description="返修来源工单")
    note: str = Field(default="", max_length=2000)


class AssignIn(BaseModel, extra="forbid"):
    tech_id: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class TransferRequestIn(BaseModel, extra="forbid"):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    note: str = Field(default="", max_length=500)


class ApproveTransferIn(BaseModel, extra="forbid"):
    tech_id: int = Field(gt=0)
    note: str = Field(default="", max_length=500)


class RejectTransferIn(BaseModel, extra="forbid"):
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")


class ScheduleIn(BaseModel):
    appointment_time: datetime
    duration_minutes: int | None = Field(default=None, ge=15, le=480)
    bay_no: str | None = Field(default=None, max_length=16)


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=500)


class NoShowIn(BaseModel):
    reason: str = Field(default="", max_length=500)


class CancelIn(BaseModel):
    reason: str = Field(default="", max_length=500)


class InspectIn(BaseModel):
    facts: list[str] = Field(default_factory=list, max_length=100)
    note: str = Field(default="", max_length=500)


class ConfirmIn(BaseModel):
    confirmed: bool
    note: str = Field(default="", max_length=500)


class RepairCompleteIn(BaseModel):
    repair_result: str = Field(min_length=1, max_length=2000)
    note: str = Field(default="", max_length=500)


class CompleteIn(BaseModel):
    repair_result: str = Field(min_length=1, max_length=2000)
    note: str = Field(default="", max_length=500)
    simplified: bool = Field(default=False, description="简化完工：跳过中间状态直接完成")


class HypothesisIn(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    state: str = Field(description="proposed/confirmed/excluded/reopened")
    note: str = Field(default="", max_length=500)


class CorrectIn(BaseModel):
    corrected_result: str = Field(min_length=1, max_length=2000)
    note: str = Field(default="", max_length=500)


class ReviewIn(BaseModel):
    approved: bool = True
    note: str = Field(default="", max_length=500)


class FollowUpIn(BaseModel):
    result: str = Field(min_length=1, max_length=32)
    note: str = Field(default="", max_length=1000)


class ReworkIn(BaseModel):
    note: str = Field(default="", max_length=2000)
    appointment_time: datetime | None = None
    duration_minutes: int = Field(default=60, ge=15, le=480)
    bay_no: str | None = Field(default=None, max_length=16)
    assigned_tech_id: int | None = Field(default=None, gt=0)


class PatchIn(BaseModel):
    customer_name: str | None = Field(default=None, max_length=64)
    customer_phone: str | None = Field(default=None, max_length=32)
    contact_authorized: bool | None = None
    contact_note: str | None = Field(default=None, max_length=200)
    vehicle_id: int | None = Field(default=None, gt=0)
    vehicle_plate: str | None = Field(default=None, max_length=16)
    vehicle_brand: str | None = Field(default=None, max_length=64)
    vehicle_model: str | None = Field(default=None, max_length=64)
    vehicle_year: str | None = Field(default=None, max_length=16)
    note: str | None = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# 解析与校验
# --------------------------------------------------------------------------- #
def _resolve_customer(
    db, user: User, customer_id: int | None, name: str, phone: str, authorized: bool, contact_note: str
) -> tuple[str, str, bool, str]:
    name = name.strip()
    phone = phone.strip()
    contact_note = contact_note.strip()
    if phone and not authorized:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "记录联系方式需先获得客户授权")
    if customer_id is not None:
        customer = db.get(User, customer_id)
        if customer is None or customer.tenant_id != user.tenant_id or customer.role != "owner":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "客户不存在")
        name = name or _user_name(customer)
    elif not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "临时客户需填写姓名")
    return name, phone, authorized, contact_note


def _resolve_vehicle(
    db, user: User, vehicle_id: int | None, plate: str, brand: str, model: str, year: str
) -> tuple[VehicleProfile | None, str, str, str, str]:
    profile = None
    if vehicle_id is not None:
        profile = db.get(VehicleProfile, vehicle_id)
        if profile is None or profile.tenant_id != user.tenant_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "车辆不存在")
        plate = plate.strip() or (profile.plate_no or "")
        brand = brand.strip() or profile.brand
        model = model.strip() or profile.model_name
        year = year.strip() or profile.model_year
    return profile, plate.strip(), brand.strip(), model.strip(), year.strip()


def _resolve_session(db, user: User, session_id: int | None) -> ChatSession | None:
    if session_id is None:
        return None
    session = db.get(ChatSession, session_id)
    if session is None or session.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    return session


def _resolve_tech(db, user: User, tech_id: int) -> User:
    tech = db.get(User, tech_id)
    if (
        tech is None
        or tech.tenant_id != user.tenant_id
        or tech.role != "staff"
        or tech.disabled
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "技师不存在或不可派工")
    return tech


def _check_tech_time(
    db: Session, tenant_id: int, tech_id: int, start: datetime | None,
    duration: int, exclude_id: int | None = None, *, staff: bool = False,
) -> None:
    if tech_busy(db, tenant_id, tech_id, start, duration, exclude_id):
        if staff:
            raise HTTPException(409, "你在该时段已有其他工单，请联系管理员调度")
        raise HTTPException(409, "该店员在此时段已有其他工单，请选择空闲店员或另行协商时间")


def validate_assignee(db: Session, order: WorkOrder, user: User, tech_id: int) -> User:
    if order.assigned_tech_id == tech_id:
        raise HTTPException(409, "请选择其他店员接手")
    tech = _resolve_tech(db, user, tech_id)
    _check_tech_time(
        db, user.tenant_id, tech_id, slot_start(order), order.duration_minutes, order.id,
    )
    return tech


def _responsible_staff(db: Session, user: User, tech_id: int | None) -> int:
    if user.role == "staff":
        if tech_id is not None and tech_id != user.id:
            raise HTTPException(403, "店员只能为本人接单")
        tech_id = user.id
    elif user.role != "admin" or user.disabled:
        raise HTTPException(403, "无权接单")
    if tech_id is None:
        raise HTTPException(400, "请指定负责店员")
    return _resolve_tech(db, user, tech_id).id


def _conflict_brief(order: WorkOrder) -> dict:
    start = slot_start(order)
    return {
        "id": order.id,
        "order_no": order.order_no,
        "status": order.status,
        "bay_no": order.bay_no,
        "appointment_time": _iso(start, "minutes"),
        "end_time": _iso(slot_end(start, order.duration_minutes), "minutes") if start else None,
        "customer_name": order.customer_name,
        "vehicle_plate": order.vehicle_plate,
    }


def _resolve_schedule(
    db,
    tenant_id: int,
    appointment_time: datetime | None,
    duration_minutes: int,
    bay_no: str | None,
    exclude_id: int | None = None,
    *, staff: bool = False,
) -> tuple[datetime | None, str | None]:
    if bay_no is not None and bay_no not in SHOP_BAYS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"工位需为 {'/'.join(SHOP_BAYS)}")
    if appointment_time is None:
        if bay_no is not None:
            raise HTTPException(400, "指定工位前请选择预约到店时间")
        return None, None
    start = _naive(appointment_time)
    if bay_no is not None:
        conflicts = conflicting_orders(db, tenant_id, bay_no, start, duration_minutes, exclude_id)
        if conflicts:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "message": f"工位 {bay_no} 在该时段已被占用",
                    "conflicts": [_conflict_brief(o) for o in conflicts],
                },
            )
        return start, bay_no
    free = available_bays(db, tenant_id, start, duration_minutes, exclude_id)
    if not free:
        # 店员不能查看其他顾客的冲突工单。
        if staff:
            raise HTTPException(409, {"message": "该时段工位已满，请联系管理员调度", "conflicts": []})
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "message": "该时段工位已满",
                "conflicts": [
                    _conflict_brief(o)
                    for bay in SHOP_BAYS
                    for o in conflicting_orders(db, tenant_id, bay, start, duration_minutes, exclude_id)
                ],
            },
        )
    return start, free[0]


def _create_order(
    db,
    user: User,
    *,
    customer_id: int | None,
    customer_name: str,
    customer_phone: str,
    contact_authorized: bool,
    contact_note: str,
    vehicle_id: int | None,
    vehicle_plate: str,
    vehicle_brand: str,
    vehicle_model: str,
    vehicle_year: str,
    session_id: int | None,
    appointment_time: datetime | None,
    duration_minutes: int,
    bay_no: str | None,
    assigned_tech_id: int | None,
    rework_of_id: int | None,
    note: str,
    source: str,
    appointment_id: int | None = None,
) -> WorkOrder:
    bay_no = (bay_no or "").strip() or None
    if bay_no is not None and user.role != "admin":
        # 店员受理/新建/返修一律由系统自动分配，指定工位属于管理员调度权限
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "店员不能指定工位，系统将自动分配；如需指定工位请联系管理员",
        )
    name, phone, authorized, cnote = _resolve_customer(
        db, user, customer_id, customer_name, customer_phone, contact_authorized, contact_note
    )
    _, plate, brand, model, year = _resolve_vehicle(
        db, user, vehicle_id, vehicle_plate, vehicle_brand, vehicle_model, vehicle_year
    )
    session = _resolve_session(db, user, session_id)
    if customer_id is not None and vehicle_id is not None:
        bound = db.execute(
            select(OwnerVehicle.id)
            .where(
                OwnerVehicle.tenant_id == user.tenant_id,
                OwnerVehicle.owner_id == customer_id,
                OwnerVehicle.vehicle_id == vehicle_id,
            )
            .limit(1)
        ).scalar()
        session_matches = (
            session is not None
            and session.user_id == customer_id
            and session.vehicle_id == vehicle_id
        )
        if bound is None and not session_matches:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "车辆与客户不匹配")
    assigned_tech_id = _responsible_staff(db, user, assigned_tech_id)
    if rework_of_id is not None:
        source_order = _get_order(db, rework_of_id, user)
        if source_order.status != "completed":
            raise HTTPException(status.HTTP_409_CONFLICT, "返修需基于已完成工单")
    start, bay = _resolve_schedule(
        db, user.tenant_id, appointment_time, duration_minutes, bay_no, staff=user.role == "staff",
    )
    _check_tech_time(db, user.tenant_id, assigned_tech_id, start, duration_minutes, staff=user.role == "staff")
    snapshot = None
    if session is not None:
        diag = latest_usable_diag(db, session.id)
        if isinstance(diag, dict):
            snapshot = normalize_diag(diag)

    order = WorkOrder(
        tenant_id=user.tenant_id,
        customer_id=customer_id,
        customer_name=name,
        customer_phone=phone,
        contact_authorized=authorized,
        contact_note=cnote,
        vehicle_id=vehicle_id,
        vehicle_plate=plate,
        vehicle_brand=brand,
        vehicle_model=model,
        vehicle_year=year,
        appointment_id=appointment_id,
        session_id=session.id if session else None,
        source=source,
        status="pending",
        note=note,
        assigned_tech_id=assigned_tech_id,
        created_by=user.id,
        appointment_time=start,
        duration_minutes=duration_minutes,
        bay_no=bay,
        rework_of_id=rework_of_id,
        ai_diag_snapshot=snapshot,
    )
    db.add(order)
    db.flush()
    order.order_no = f"WO{datetime.now():%Y%m%d}{order.id:05d}"
    _timeline(db, order, user, "created", to_status="pending", note=note)
    if snapshot is not None:
        seen: set[str] = set()
        for item in snapshot.get("hypotheses", []):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title or title in seen:
                continue
            seen.add(title)
            db.add(
                WorkOrderHypothesis(
                    tenant_id=user.tenant_id,
                    work_order_id=order.id,
                    title=title,
                    state="proposed",
                    updated_by=user.id,
                )
            )
    _audit(
        db,
        user,
        "work_order_create",
        {"work_order_id": order.id, "source": source, "appointment_id": appointment_id},
    )
    return order


# --------------------------------------------------------------------------- #
# 元数据 / 技师 / 日历
# --------------------------------------------------------------------------- #
@router.get("/meta")
def work_order_meta(user: User = StaffUser) -> dict:
    return {
        "statuses": [{"value": s, "label": STATUS_LABELS[s]} for s in WORK_ORDER_STATUSES],
        "bays": list(SHOP_BAYS),
        "transitions": {key: list(value) for key, value in TRANSITIONS.items()},
    }


@router.get("/techs")
def list_technicians(db: DbSession, user: User = AdminUser, order_id: int | None = None) -> dict:
    order = _get_order(db, order_id, user) if order_id is not None else None
    rows = db.execute(
        select(User)
        .where(
            User.tenant_id == user.tenant_id,
            User.role == "staff",
            User.disabled.is_(False),
        )
        .order_by(User.id)
    ).scalars().all()
    return {
        "technicians": [
            {
                "id": u.id, "username": u.username or "", "display_name": _user_name(u), "role": u.role,
                "available": order is None or (u.id != order.assigned_tech_id and not tech_busy(
                    db, user.tenant_id, u.id, slot_start(order), order.duration_minutes, order.id,
                )),
            }
            for u in rows
        ]
    }


@router.get("/calendar")
def work_order_calendar(
    db: DbSession,
    user: User = StaffUser,
    date: str | None = Query(default=None, description="YYYY-MM-DD，默认今天"),
) -> dict:
    day = date or datetime.now().strftime("%Y-%m-%d")
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "日期格式需为 YYYY-MM-DD") from exc
    effective = func.coalesce(WorkOrder.appointment_time, WorkOrder.arrived_at)
    rows = db.execute(
        select(WorkOrder).where(
            WorkOrder.tenant_id == user.tenant_id,
            func.date(effective) == day,
            True if user.role == "admin" else WorkOrder.assigned_tech_id == user.id,
            WorkOrder.status.in_(ACTIVE_STATUSES + ("completed",)),
        )
    ).scalars().all()
    rows.sort(key=lambda o: (o.bay_no or "~", slot_start(o) or datetime.max))
    names = _names(db, {o.assigned_tech_id for o in rows if o.assigned_tech_id})
    return {
        "date": day,
        "bays": list(SHOP_BAYS),
        "slots": [
            {
                "id": o.id,
                "order_no": o.order_no,
                "status": o.status,
                "status_label": STATUS_LABELS.get(o.status, o.status),
                "bay_no": o.bay_no,
                "appointment_time": _iso(slot_start(o), "minutes"),
                "arrived_at": _iso(o.arrived_at),
                "end_time": _iso(slot_end(slot_start(o), o.duration_minutes), "minutes")
                if slot_start(o) else None,
                "customer_name": o.customer_name,
                "vehicle_plate": o.vehicle_plate,
                "assigned_tech_id": o.assigned_tech_id,
                "assigned_tech_name": names.get(o.assigned_tech_id, "") if o.assigned_tech_id else "",
            }
            for o in rows
        ],
    }


# --------------------------------------------------------------------------- #
# 旧预约转工单 / 建单 / 列表
# --------------------------------------------------------------------------- #
@router.post("/from-appointment/{appointment_id}", deprecated=True)
def convert_appointment(appointment_id: int, user: User = StaffUser) -> dict:
    raise HTTPException(409, "请在预约中确认接单或指派店员，系统将自动生成工单")


def accept_and_create(
    db: Session, user: User, appointment_id: int, *, duration_minutes: int,
    bay_no: str | None, shop_note: str | None, tech_id: int | None,
) -> dict:
    lock_dispatch(db)
    appointment = db.get(Appointment, appointment_id)
    if appointment is None or appointment.tenant_id != user.tenant_id:
        raise HTTPException(404, "预约不存在")
    legacy = appointment.status == "accepted" and user.role == "admin"
    if appointment.status != "pending" and not legacy:
        raise HTTPException(409, "该预约已受理或已结束，请刷新列表")
    if db.scalar(select(WorkOrder.id).where(WorkOrder.appointment_id == appointment.id)) is not None:
        raise HTTPException(409, "预约已有关联工单，请刷新列表")
    if user.role == "staff" and tech_id is not None:
        raise HTTPException(403, "接单时不能指定负责人")
    if shop_note and shop_note.strip():
        appointment.shop_note = shop_note.strip()
    profile = db.get(VehicleProfile, appointment.vehicle_id) if appointment.vehicle_id else None
    order = _create_order(
        db,
        user,
        customer_id=appointment.owner_id,
        customer_name="",
        customer_phone="",
        contact_authorized=False,
        contact_note="",
        vehicle_id=appointment.vehicle_id,
        vehicle_plate=(profile.plate_no or "") if profile else "",
        vehicle_brand=(profile.brand or "") if profile else "",
        vehicle_model=(profile.model_name or "") if profile else "",
        vehicle_year=(profile.model_year or "") if profile else "",
        session_id=appointment.session_id,
        appointment_time=appointment.appointment_time,
        duration_minutes=duration_minutes,
        bay_no=bay_no,
        assigned_tech_id=tech_id,
        rework_of_id=None,
        note=appointment.shop_note,
        source="appointment",
        appointment_id=appointment.id,
    )
    appointment.status = "accepted"
    appointment.accepted_by = appointment.accepted_by or user.id
    _audit(db, user, "appointment_accept", {"appointment_id": appointment_id, "work_order_id": order.id})
    _timeline(db, order, user, "assigned", to_status=order.status,
              note=f"负责店员：{_user_name(db.get(User, order.assigned_tech_id))}")
    db.commit()
    return {"id": appointment_id, "status": appointment.status, "work_order_id": order.id}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_work_order(body: CreateWorkOrderIn, db: DbSession, user: User = StaffUser) -> dict:
    lock_dispatch(db)
    order = _create_order(
        db,
        user,
        customer_id=body.customer_id,
        customer_name=body.customer_name,
        customer_phone=body.customer_phone,
        contact_authorized=body.contact_authorized,
        contact_note=body.contact_note,
        vehicle_id=body.vehicle_id,
        vehicle_plate=body.vehicle_plate,
        vehicle_brand=body.vehicle_brand,
        vehicle_model=body.vehicle_model,
        vehicle_year=body.vehicle_year,
        session_id=body.session_id,
        appointment_time=body.appointment_time,
        duration_minutes=body.duration_minutes,
        bay_no=body.bay_no,
        assigned_tech_id=body.assigned_tech_id,
        rework_of_id=body.rework_of_id,
        note=body.note,
        source="rework" if body.rework_of_id else ("owner" if body.customer_id else "walk_in"),
    )
    db.commit()
    return _confirm_response(db, order)


@router.get("")
def list_work_orders(
    db: DbSession,
    user: User = StaffUser,
    status_filter: str | None = Query(default=None, alias="status"),
    scope: Literal["active", "history", "transfers", "unassigned"] | None = None,
    vehicle_id: int | None = None,
    customer_id: int | None = None,
    tech_id: int | None = None,
    bay_no: str | None = None,
    date: str | None = None,
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict:
    if status_filter is not None and status_filter not in WORK_ORDER_STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "工单状态不合法")
    stmt = select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id)
    pending = select(WorkOrderTransfer.order_id).where(
        WorkOrderTransfer.tenant_id == user.tenant_id, WorkOrderTransfer.status == "pending",
    )
    enabled = select(User.id).where(User.tenant_id == user.tenant_id, User.role == "staff", User.disabled.is_(False))
    if user.role == "staff":
        stmt = stmt.where(WorkOrder.assigned_tech_id == user.id)
        if scope in ("transfers", "unassigned"):
            raise HTTPException(403, "仅管理员可查看调度队列")
    if scope == "history":
        stmt = stmt.where(WorkOrder.status.not_in(ACTIVE_STATUSES))
    elif scope:
        stmt = stmt.where(WorkOrder.status.in_(ACTIVE_STATUSES))
        if scope == "transfers":
            stmt = stmt.where(WorkOrder.id.in_(pending))
        elif scope == "unassigned":
            stmt = stmt.where(or_(WorkOrder.assigned_tech_id.is_(None), WorkOrder.assigned_tech_id.not_in(enabled)))
    if status_filter:
        stmt = stmt.where(WorkOrder.status == status_filter)
    if vehicle_id is not None:
        stmt = stmt.where(WorkOrder.vehicle_id == vehicle_id)
    if customer_id is not None:
        stmt = stmt.where(WorkOrder.customer_id == customer_id)
    if tech_id is not None:
        stmt = stmt.where(WorkOrder.assigned_tech_id == tech_id)
    if bay_no:
        stmt = stmt.where(WorkOrder.bay_no == bay_no)
    if date:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "日期格式需为 YYYY-MM-DD") from exc
        stmt = stmt.where(
            func.date(func.coalesce(WorkOrder.appointment_time, WorkOrder.arrived_at)) == date
        )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                WorkOrder.order_no.like(like),
                WorkOrder.customer_name.like(like),
                WorkOrder.customer_phone.like(like),
                WorkOrder.vehicle_plate.like(like),
                WorkOrder.vehicle_brand.like(like),
                WorkOrder.vehicle_model.like(like),
            )
        )
    total = int(
        db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    )
    rows = db.execute(
        stmt.order_by(WorkOrder.id.desc()).limit(limit).offset(offset)
    ).scalars().all()
    names = _names(db, {o.assigned_tech_id for o in rows if o.assigned_tech_id})
    cases = _case_rows(db, [o.id for o in rows])
    pending_ids = set(db.scalars(pending.where(WorkOrderTransfer.order_id.in_([o.id for o in rows]))))
    active_staff = set(db.scalars(enabled.where(User.id.in_(names.keys()))))
    return {"orders": [
        {**_order_summary(db, o, names, cases), "transfer_pending": o.id in pending_ids,
         "needs_assignment": o.status in ACTIVE_STATUSES and o.assigned_tech_id not in active_staff}
        for o in rows
    ], "total": total}


# --------------------------------------------------------------------------- #
# 详情 / 编辑
# --------------------------------------------------------------------------- #
@router.get("/{order_id}")
def work_order_detail(order_id: int, db: DbSession, user: User = StaffUser) -> dict:
    return _order_detail(db, _get_order(db, order_id, user))


@router.patch("/{order_id}")
def patch_work_order(
    order_id: int, body: PatchIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    fields = body.model_fields_set

    if "customer_phone" in fields:
        authorized = (
            body.contact_authorized
            if "contact_authorized" in fields and body.contact_authorized is not None
            else order.contact_authorized
        )
        phone = (body.customer_phone or "").strip()
        if phone and not authorized:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "记录联系方式需先获得客户授权")
        order.customer_phone = phone

    if "contact_authorized" in fields and body.contact_authorized is not None:
        order.contact_authorized = body.contact_authorized
        if not order.contact_authorized:
            order.customer_phone = ""

    if "customer_name" in fields and body.customer_name is not None:
        order.customer_name = body.customer_name.strip()
    if "contact_note" in fields and body.contact_note is not None:
        order.contact_note = body.contact_note.strip()
    if "vehicle_id" in fields:
        if body.vehicle_id is None:
            order.vehicle_id = None
        else:
            profile = db.get(VehicleProfile, body.vehicle_id)
            if profile is None or profile.tenant_id != user.tenant_id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "车辆不存在")
            order.vehicle_id = profile.id
            order.vehicle_plate = profile.plate_no or ""
            order.vehicle_brand = profile.brand
            order.vehicle_model = profile.model_name
            order.vehicle_year = profile.model_year
    for field in ("vehicle_plate", "vehicle_brand", "vehicle_model", "vehicle_year"):
        if field in fields:
            value = getattr(body, field)
            if value is not None:
                setattr(order, field, value.strip())
    if "note" in fields and body.note is not None:
        order.note = body.note

    _timeline(db, order, user, "updated", from_status=order.status, to_status=order.status)
    db.commit()
    return _confirm_response(db, order)


# --------------------------------------------------------------------------- #
# 派工 / 排期 / 到店 / 取消 / 未到店
# --------------------------------------------------------------------------- #
def _dispatch_order(db: Session, order_id: int, user: User) -> WorkOrder:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    _require_status(order, ACTIVE_STATUSES, "调度")
    return order


@router.post("/{order_id}/assign")
def assign_technician(order_id: int, body: AssignIn, db: DbSession, user: User = AdminUser) -> dict:
    order = _dispatch_order(db, order_id, user)
    reassign(db, order, user, body.tech_id, body.reason.strip())
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/transfers")
def apply_transfer(order_id: int, body: TransferRequestIn, db: DbSession, user: User = Operator) -> dict:
    order = _dispatch_order(db, order_id, user)
    request_transfer(db, order, user, body.reason.strip(), body.note.strip())
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/transfers/{transfer_id}/withdraw")
def withdraw_transfer(order_id: int, transfer_id: int, db: DbSession, user: User = Operator) -> dict:
    order = _dispatch_order(db, order_id, user)
    decide_transfer(db, order, user, transfer_id, "withdraw", None, "")
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/transfers/{transfer_id}/approve")
def approve_transfer(
    order_id: int, transfer_id: int, body: ApproveTransferIn, db: DbSession, user: User = AdminUser,
) -> dict:
    order = _dispatch_order(db, order_id, user)
    decide_transfer(db, order, user, transfer_id, "approve", body.tech_id, body.note.strip())
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/transfers/{transfer_id}/reject")
def reject_transfer(
    order_id: int, transfer_id: int, body: RejectTransferIn, db: DbSession, user: User = AdminUser,
) -> dict:
    order = _dispatch_order(db, order_id, user)
    decide_transfer(db, order, user, transfer_id, "reject", None, body.note.strip())
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/schedule")
def schedule_work_order(
    order_id: int, body: ScheduleIn, db: DbSession, user: User = AdminUser
) -> dict:
    order = _dispatch_order(db, order_id, user)
    requested = _naive(body.appointment_time)
    current = order.appointment_time
    arrived = order.arrived_at
    if current is not None and _iso(requested, "minutes") == _iso(current, "minutes"):
        # 仅调整工位/用时：同一预约时间沿用原值，不产生时间漂移
        schedule_start = current
        new_time: datetime | None = current
    elif current is None and arrived is not None and _iso(requested, "minutes") == _iso(
        arrived, "minutes"
    ):
        # 临时单已到店：同一到店时间只调工位/用时，appointment_time 保持为空
        schedule_start = arrived
        new_time = None
    elif arrived is not None:
        raise HTTPException(409, "已登记到店，不能更改排期开始时间")
    elif order.appointment_id and current:
        raise HTTPException(409, "不得直接更改车主预约时间，请与车主协商后重新预约")
    else:
        schedule_start = requested
        new_time = requested
    duration = body.duration_minutes or order.duration_minutes
    start, bay = _resolve_schedule(
        db, user.tenant_id, schedule_start, duration, body.bay_no, exclude_id=order.id
    )
    if order.assigned_tech_id:
        _check_tech_time(db, order.tenant_id, order.assigned_tech_id, start, duration, order.id)
    if new_time is not None and start != order.appointment_time:
        order.appointment_time = start
    order.duration_minutes = duration
    order.bay_no = bay
    _sync_appointment_time(db, order)
    _timeline(
        db, order, user, "scheduled", from_status=order.status, to_status=order.status,
        note=f"{_iso(start, 'minutes')} · 工位 {bay}" if start else "",
    )
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/arrive")
def arrive(order_id: int, body: NoteIn, db: DbSession, user: User = Operator) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("pending",), "接车")
    before = order.status
    now = datetime.now()
    if order.appointment_time is None:
        _, bay = _resolve_schedule(db, user.tenant_id, now, order.duration_minutes, None, order.id, staff=True)
        _check_tech_time(db, user.tenant_id, user.id, now, order.duration_minutes, order.id, staff=True)
        order.bay_no = bay
    order.status = "arrived"
    order.arrived_at = now
    _sync_appointment(db, order, user, to_status="accepted")
    _timeline(db, order, user, "arrived", from_status=before, to_status="arrived", note=body.note)
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/no-show")
def no_show(order_id: int, body: NoShowIn, db: DbSession, user: User = Operator) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("pending",), "标记未到店")
    before = order.status
    if order.appointment_time and order.appointment_time > datetime.now():
        raise HTTPException(409, "尚未到预约时间，不能标记未到店")
    order.status = "no_show"
    order.no_show_at = datetime.now()
    _sync_appointment(db, order, user, to_status="cancelled", reason=body.reason or "客户未到店")
    _timeline(db, order, user, "no_show", from_status=before, to_status="no_show", note=body.reason)
    close_pending_transfers(db, order, user)
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/cancel")
def cancel_work_order(
    order_id: int, body: CancelIn, db: DbSession, user: User = StaffUser
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    _require_status(order, ACTIVE_STATUSES, "取消")
    before = order.status
    order.status = "cancelled"
    order.cancel_reason = body.reason
    _sync_appointment(db, order, user, to_status="cancelled", reason=body.reason)
    _timeline(db, order, user, "cancelled", from_status=before, to_status="cancelled", note=body.reason)
    _audit(db, user, "work_order_cancel", {"work_order_id": order.id, "by": user.role})
    close_pending_transfers(db, order, user)
    db.commit()
    return _confirm_response(db, order)


# --------------------------------------------------------------------------- #
# 检测 → 待确认 → 维修 → 待交车 → 完成
# --------------------------------------------------------------------------- #
@router.post("/{order_id}/inspect")
def inspect(order_id: int, body: InspectIn, db: DbSession, user: User = Operator) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("arrived", "awaiting_confirm"), "提交检测结果")
    facts = [fact.strip() for fact in body.facts if fact and fact.strip()]
    record_inspection(db, order, user, facts, body.note)
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/confirm")
def confirm(order_id: int, body: ConfirmIn, db: DbSession, user: User = Operator) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("awaiting_confirm",), "记录客户确认")
    before = order.status
    order.confirmed_at = datetime.now()
    order.customer_confirmed = body.confirmed
    if body.confirmed:
        order.status = "repairing"
        if order.started_at is None:
            order.started_at = datetime.now()
    else:
        order.status = "arrived"
    _timeline(
        db, order, user, "customer_confirmed" if body.confirmed else "customer_declined",
        from_status=before, to_status=order.status, note=body.note,
    )
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/repair-complete")
def repair_complete(
    order_id: int, body: RepairCompleteIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("repairing",), "提交维修完成")
    before = order.status
    order.repair_result = body.repair_result
    order.status = "awaiting_delivery"
    _timeline(
        db, order, user, "repair_completed", from_status=before, to_status="awaiting_delivery",
        note=body.note,
    )
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/complete")
def complete_work_order(
    order_id: int, body: CompleteIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("arrived", "awaiting_confirm", "repairing", "awaiting_delivery"), "完工")
    before = order.status
    now = datetime.now()
    order.repair_result = body.repair_result
    order.status = "completed"
    order.completed_at = now
    order.delivered_at = now
    if order.started_at is None:
        order.started_at = now
    _sync_appointment(db, order, user, to_status="completed", repair_result=body.repair_result)
    _timeline(
        db, order, user, "completed",
        from_status=before, to_status="completed",
        note=("简化完工" + (f"：{body.note}" if body.note else "")) if body.simplified else body.note,
    )
    _audit(db, user, "work_order_complete", {"work_order_id": order.id, "simplified": body.simplified})
    close_pending_transfers(db, order, user)
    db.commit()
    return _confirm_response(db, order)


# --------------------------------------------------------------------------- #
# 假设 / 纠正 / 复核 / 回访 / 返修
# --------------------------------------------------------------------------- #
@router.post("/{order_id}/hypotheses")
def update_hypothesis(
    order_id: int, body: HypothesisIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ACTIVE_STATUSES + ("completed",), "更新假设")
    if body.state not in HYPOTHESIS_STATES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "假设状态不合法")
    title = body.title.strip()
    row = db.execute(
        select(WorkOrderHypothesis).where(
            WorkOrderHypothesis.work_order_id == order.id,
            WorkOrderHypothesis.title == title,
        )
    ).scalar()
    if row is None:
        row = WorkOrderHypothesis(
            tenant_id=order.tenant_id,
            work_order_id=order.id,
            title=title,
            state=body.state,
            note=body.note,
            updated_by=user.id,
        )
        db.add(row)
    else:
        row.state = body.state
        row.note = body.note
        row.updated_by = user.id
    _timeline(
        db, order, user, "hypothesis_updated", from_status=order.status, to_status=order.status,
        note=f"{title} → {body.state}",
    )
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/correct")
def correct_result(
    order_id: int, body: CorrectIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("repairing", "awaiting_delivery", "completed"), "纠正结论")
    order.corrected_result = body.corrected_result
    note = body.note
    if order.reviewed_at is not None:
        # 已复核结论被纠正后重新进入待复核，避免旧复核标记继续放行案例
        order.reviewed_by = None
        order.reviewed_at = None
        order.review_approved = False
        order.review_note = ""
        note = (note + "；" if note else "") + "结论已纠正，需重新复核"
    active_case = db.execute(
        select(WorkOrderCase.id)
        .where(WorkOrderCase.work_order_id == order.id, WorkOrderCase.active.is_(True))
        .limit(1)
    ).scalar()
    if active_case is not None:
        note = (note + "；" if note else "") + "已提交案例保持原快照"
    _timeline(
        db, order, user, "corrected", from_status=order.status, to_status=order.status,
        note=note,
    )
    _audit(db, user, "work_order_correct", {"work_order_id": order.id})
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/review")
def review_work_order(
    order_id: int, body: ReviewIn, db: DbSession, user: User = AdminUser
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    _require_status(order, ("completed",), "复核")
    order.reviewed_by = user.id
    order.reviewed_at = datetime.now()
    order.review_approved = body.approved
    order.review_note = body.note
    _timeline(
        db, order, user, "reviewed", from_status=order.status, to_status=order.status,
        note=("复核通过" if body.approved else "复核未通过") + (f"：{body.note}" if body.note else ""),
    )
    _audit(db, user, "work_order_review", {"work_order_id": order.id, "approved": body.approved})
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/follow-up")
def follow_up(
    order_id: int, body: FollowUpIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    order = _get_order(db, order_id, user)
    require_operator(order, user)
    _require_status(order, ("completed",), "登记回访")
    order.follow_up_result = body.result
    order.follow_up_note = body.note
    order.follow_up_at = datetime.now()
    order.follow_up_by = user.id
    _timeline(
        db, order, user, "follow_up", from_status=order.status, to_status=order.status,
        note=f"{body.result}" + (f"：{body.note}" if body.note else ""),
    )
    db.commit()
    return _confirm_response(db, order)


@router.post("/{order_id}/rework", status_code=status.HTTP_201_CREATED)
def create_rework(
    order_id: int, body: ReworkIn, db: DbSession, user: User = Operator
) -> dict:
    lock_dispatch(db)
    source = _get_order(db, order_id, user)
    require_operator(source, user)
    if source.status != "completed":
        raise HTTPException(status.HTTP_409_CONFLICT, "返修需基于已完成工单")
    order = _create_order(
        db,
        user,
        customer_id=source.customer_id,
        customer_name=source.customer_name,
        customer_phone=source.customer_phone,
        contact_authorized=source.contact_authorized,
        contact_note=source.contact_note,
        vehicle_id=source.vehicle_id,
        vehicle_plate=source.vehicle_plate,
        vehicle_brand=source.vehicle_brand,
        vehicle_model=source.vehicle_model,
        vehicle_year=source.vehicle_year,
        session_id=None,
        appointment_time=body.appointment_time,
        duration_minutes=body.duration_minutes,
        bay_no=body.bay_no,
        assigned_tech_id=body.assigned_tech_id,
        rework_of_id=source.id,
        note=body.note or f"返修：源工单 {source.order_no}",
        source="rework",
    )
    db.commit()
    return _confirm_response(db, order)


_SEVERITY_ZH_TO_CODE = {"需尽快检修": "red", "建议到店检查": "yellow", "正常": "green"}


def _scope_vehicle(db, order: WorkOrder):
    if order.vehicle_id is not None:
        return db.get(VehicleProfile, order.vehicle_id)
    if order.vehicle_brand or order.vehicle_model or order.vehicle_year:
        return SimpleNamespace(
            brand=order.vehicle_brand,
            model_name=order.vehicle_model,
            model_year=order.vehicle_year,
            trim_name="",
            power_type="",
        )
    return None


def _text_tokens(text: str) -> set[str]:
    lowered = (text or "").lower()
    chars = re.findall(r"[\u4e00-\u9fff]", lowered)
    tokens = set(re.findall(r"[a-z0-9]+", lowered)) | set(chars)
    tokens |= {chars[index] + chars[index + 1] for index in range(len(chars) - 1)}
    return tokens


def _text_similarity(left: str, right: str) -> float:
    a, b = _text_tokens(left), _text_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _case_severity(case: Case, fallback: str) -> str:
    match = re.match(r"^【(.+?)】", case.diagnosis or "")
    if match:
        code = _SEVERITY_ZH_TO_CODE.get(match.group(1).strip())
        if code:
            return code
    return fallback or ""


@router.get("/{order_id}/similar-cases")
def similar_cases(order_id: int, db: DbSession, user: User = StaffUser) -> dict:
    """同车型适用（含通用）的已审核案例，按文本相似度排序，最多 6 条。"""
    order = _get_order(db, order_id, user)
    vehicle = _scope_vehicle(db, order)
    rows = db.execute(
        select(Case, KbDocument)
        .join(KbDocument, Case.kb_document_id == KbDocument.id)
        .where(Case.tenant_id == user.tenant_id, Case.status == "approved")
        .order_by(Case.reviewed_at.desc())
        .limit(200)
    ).all()
    case_ids = [case.id for case, _ in rows]
    own_case_ids = set(
        db.execute(
            select(WorkOrderCase.case_id).where(WorkOrderCase.work_order_id == order.id)
        ).scalars().all()
    )
    severity_by_case: dict[int, str] = {}
    if case_ids:
        for case_id, snapshot in db.execute(
            select(WorkOrderCase.case_id, WorkOrder.ai_diag_snapshot)
            .join(WorkOrder, WorkOrder.id == WorkOrderCase.work_order_id)
            .where(WorkOrderCase.case_id.in_(case_ids))
        ).all():
            if isinstance(snapshot, dict) and snapshot.get("severity") in ("red", "yellow", "green"):
                severity_by_case[case_id] = snapshot["severity"]

    vehicle_ids = {case.vehicle_id for case, _ in rows if case.vehicle_id}
    vehicles = (
        {
            profile.id: profile
            for profile in db.execute(
                select(VehicleProfile).where(VehicleProfile.id.in_(vehicle_ids))
            ).scalars().all()
        }
        if vehicle_ids
        else {}
    )
    hypothesis_titles = db.execute(
        select(WorkOrderHypothesis.title).where(WorkOrderHypothesis.work_order_id == order.id)
    ).scalars().all()
    query_text = " ".join(
        part
        for part in (
            order.note,
            " ".join(hypothesis_titles),
            order.repair_result,
            order.corrected_result,
            order.vehicle_brand,
            order.vehicle_model,
        )
        if part
    )
    plate = (order.vehicle_plate or "").strip()

    scored = []
    for case, document in rows:
        if case.id in own_case_ids:
            continue
        if not vehicle_scope.is_eligible(document.applicability):
            continue
        if not vehicle_scope.matches(document.applicability, vehicle):
            continue
        case_vehicle = vehicles.get(case.vehicle_id)
        case_plate = (case_vehicle.plate_no or "") if case_vehicle else ""
        base = _text_similarity(
            query_text, f"{case.title} {case.symptoms} {case.diagnosis}"
        )
        bonus = 0.2 if plate and case_plate and plate == case_plate else 0.0
        scored.append(
            {
                "id": case.id,
                "title": case.title,
                "symptoms": case.symptoms,
                "diagnosis": case.diagnosis,
                "repair_result": case.repair_result,
                "severity": _case_severity(case, severity_by_case.get(case.id, "")),
                "plate_no": case_plate,
                "score": round(min(1.0, base * 0.8 + bonus), 3),
                "reviewed_at": _iso(case.reviewed_at),
            }
        )
    scored.sort(key=lambda item: item["score"], reverse=True)
    return {"cases": scored[:6]}


# --------------------------------------------------------------------------- #
# 案例内容预览（供 cases 提交前校验；不落库）
# --------------------------------------------------------------------------- #
@router.get("/{order_id}/case-preview")
def case_preview(order_id: int, db: DbSession, user: User = StaffUser) -> dict:
    order = _get_order(db, order_id, user)
    try:
        content = build_case_content(db, order)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return {
        "eligible": order.status == "completed" and order.reviewed_at is not None and order.review_approved,
        **content,
    }
