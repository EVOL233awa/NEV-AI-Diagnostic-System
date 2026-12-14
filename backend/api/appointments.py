"""预约闭环（商用核心）：车主一键预约 → 店员接单/改约 → 回填结果 → 取消。

- 预约时间精确到时间点；店员接单时可改约。
- summary_card 诊断摘要卡不受隐私开关影响、始终对店员可见；
  对话原文仅在车主 privacy_share_dialog 开启时可经 /{id}/dialog 查看。
- 全查询按 tenant_id 过滤（多店隔离开启）。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from backend.api.chat import _active_safety
from backend.api.deps import DbSession, require_roles
from backend.core.agent.runner import normalize_diag
from backend.core.diagnosis import latest_usable_diag
from backend.db.models import Appointment, AuditLog, Message, OwnerVehicle, Session as ChatSession, User, VehicleProfile
from backend.db.work_orders import (
    ACTIVE_STATUSES as WORK_ORDER_ACTIVE_STATUSES,
    WorkOrder,
    WorkOrderTimeline,
)

router = APIRouter(prefix="/api/appointments", tags=["appointments"])

# 预约自身的活跃状态；工单活跃状态用 WORK_ORDER_ACTIVE_STATUSES，两者取值不同，不可混用
APPT_ACTIVE_STATUSES = ("pending", "accepted")


def _naive(dt: datetime) -> datetime:
    """前端可能发带时区的 ISO 串（aware），库内一律 naive 本地时间——比较/入库前归一。"""
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _summary_card(diag: object) -> dict | None:
    """结构化诊断 → 预约摘要卡（快照，店员接单依据；不含检索引用）。"""
    if not isinstance(diag, dict):
        return None
    # 历史行可能存着模型未守契约的原始形状（如 hypotheses 为字符串数组），先归一
    diag = normalize_diag(diag)
    return {
        "severity": diag.get("severity", "?"),
        "summary": diag.get("summary", ""),
        "hypotheses": [h.get("title", "") for h in diag.get("hypotheses", []) if isinstance(h, dict)],
        "steps": [s for s in diag.get("steps", []) if isinstance(s, str)],
        "pending_checks": [c for c in diag.get("pending_checks", []) if isinstance(c, str)],
        "outcome": diag.get("outcome"),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


def _vehicle_line(vehicle: VehicleProfile | None) -> str:
    if vehicle is None:
        return ""
    bits = [vehicle.brand, vehicle.model_name, vehicle.model_year, vehicle.plate_no or ""]
    return " ".join(b for b in bits if b)


def _appointment_row(db, a: Appointment) -> dict:
    owner = db.get(User, a.owner_id)
    vehicle = db.get(VehicleProfile, a.vehicle_id) if a.vehicle_id else None
    linked = db.execute(
        select(WorkOrder.id, WorkOrder.order_no, WorkOrder.status)
        .where(WorkOrder.appointment_id == a.id)
        .order_by(WorkOrder.id.desc())
        .limit(1)
    ).first()
    return {
        "id": a.id,
        "status": a.status,
        "appointment_time": a.appointment_time.isoformat(timespec="minutes") if a.appointment_time else None,
        "summary_card": a.summary_card,
        "shop_note": a.shop_note,
        "repair_result": a.repair_result,
        "accepted_by": a.accepted_by,
        "session_id": a.session_id,
        "created_at": a.created_at.isoformat(timespec="seconds") if a.created_at else None,
        "owner_name": (owner.display_name or owner.username) if owner else "",
        "owner_privacy_share": owner.privacy_share_dialog if owner else False,
        "vehicle": _vehicle_line(vehicle),
        # 已转工单回显：前端据此禁用重复转单，转单接口本身也会 409 兜底
        "work_order_id": linked[0] if linked else None,
        "work_order_no": linked[1] if linked else None,
        "work_order_status": linked[2] if linked else None,
    }


def _is_responsible(db, a: Appointment, user: User) -> bool:
    """店员是否为该预约的当前负责人：以关联工单当前指派为准（转交后原接单人不再负责）。"""
    linked = _linked_work_order(db, a.id)
    return linked is not None and linked.assigned_tech_id == user.id


def _staff_can_access(db, a: Appointment, user: User) -> bool:
    """店员可读待接（pending）及本人负责的预约；其余一律不可见。"""
    return a.status == "pending" or _is_responsible(db, a, user)


def _get_appointment(db, appointment_id: int, user: User) -> Appointment:
    a = db.get(Appointment, appointment_id)
    if a is None or a.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "预约不存在")
    if user.role == "owner":
        if a.owner_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "预约不存在")
    elif user.role == "staff":
        # 越权对其他店员的详情/取消同样以 404 隐藏存在性，避免泄露他单信息
        if not _staff_can_access(db, a, user):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "预约不存在")
    return a


def _linked_work_order(db, appointment_id: int) -> WorkOrder | None:
    return db.execute(
        select(WorkOrder)
        .where(WorkOrder.appointment_id == appointment_id)
        .order_by(WorkOrder.id.desc())
        .limit(1)
    ).scalar()


class CreateAppointmentIn(BaseModel):
    session_id: int | None = Field(default=None, gt=0, description="来源诊断会话（一键预约时带上）")
    appointment_time: datetime = Field(description="期望到店时间（精确到分钟）")
    note: str = Field(default="", max_length=300, description="车主补充说明（并入摘要卡）")


@router.post("", status_code=status.HTTP_201_CREATED)
def create_appointment(body: CreateAppointmentIn, db: DbSession, user: User = Depends(require_roles("owner"))) -> dict:
    wanted = _naive(body.appointment_time)
    if wanted < datetime.now():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "预约时间不能早于当前时间")

    session = None
    summary_card: dict | None = None
    vehicle_id: int | None = None
    if body.session_id:
        session = db.get(ChatSession, body.session_id)
        if session is None or session.tenant_id != user.tenant_id or session.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
        if _active_safety(db, session) is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "该会话存在未处理的紧急安全事项，请先处理后再预约",
            )
        summary_card = _summary_card(latest_usable_diag(db, session.id))
        vehicle_id = session.vehicle_id
    # 备注与是否携带会话无关：独立预约（无 session）也必须保留车主补充说明
    if body.note:
        if summary_card is None:
            summary_card = {"generated_at": datetime.now().isoformat(timespec="seconds")}
        summary_card["note"] = body.note
    if vehicle_id is None:
        vehicle_id = db.execute(
            select(OwnerVehicle.vehicle_id)
            .where(OwnerVehicle.owner_id == user.id, OwnerVehicle.is_default.is_(True))
            .limit(1)
        ).scalar()

    appt = Appointment(
        tenant_id=user.tenant_id,
        owner_id=user.id,
        vehicle_id=vehicle_id,
        session_id=session.id if session else None,
        summary_card=summary_card,
        appointment_time=wanted,
        status="pending",
    )
    db.add(appt)
    db.flush()
    db.add(AuditLog(
        tenant_id=user.tenant_id, user_id=user.id, action="appointment_create",
        detail={"appointment_id": appt.id, "session_id": body.session_id},
    ))
    db.commit()
    return {"id": appt.id, "status": appt.status}


@router.get("")
def list_appointments(
    db: DbSession,
    user: User = Depends(require_roles("owner", "staff", "admin")),
    status_filter: str | None = None,
) -> dict:
    q = select(Appointment).where(Appointment.tenant_id == user.tenant_id)
    if user.role == "owner":
        q = q.where(Appointment.owner_id == user.id)
    elif user.role == "staff":
        # 待接（pending）全店可见；已接单只保留本人负责的（本人接单或关联工单归本人）
        responsible_order_ids = select(WorkOrder.appointment_id).where(
            WorkOrder.tenant_id == user.tenant_id,
            WorkOrder.appointment_id.is_not(None),
            WorkOrder.assigned_tech_id == user.id,
        )
        q = q.where(
            or_(
                Appointment.status == "pending",
                Appointment.id.in_(responsible_order_ids),
            )
        )
    if status_filter in ("pending", "accepted", "completed", "cancelled"):
        q = q.where(Appointment.status == status_filter)
    rows = db.execute(q.order_by(Appointment.id.desc()).limit(100)).scalars().all()
    return {"appointments": [_appointment_row(db, a) for a in rows]}


@router.get("/{appointment_id}")
def appointment_detail(appointment_id: int, db: DbSession, user: User = Depends(require_roles("owner", "staff", "admin"))) -> dict:
    return _appointment_row(db, _get_appointment(db, appointment_id, user))


class AcceptIn(BaseModel):
    duration_minutes: int = Field(default=60, ge=15, le=480)
    bay_no: str | None = Field(default=None, max_length=16, description="工位；空=自动分配")
    shop_note: str | None = Field(default=None, max_length=500)
    tech_id: int | None = Field(default=None, gt=0, description="技师；仅管理员可指定，店员默认本人负责")
    # 兼容旧客户端：仍可回传期望时间，但只允许与现状一致（接单不改约）
    appointment_time: datetime | None = Field(default=None, description="仅接受与现状相同的时间")


@router.post("/{appointment_id}/accept")
def accept_appointment(appointment_id: int, body: AcceptIn, db: DbSession, user: User = Depends(require_roles("staff", "admin"))) -> dict:
    """接单即负责：接单同时由工单服务创建并派发工单（事务与预约状态校验在 work_orders）。"""
    a = _get_appointment(db, appointment_id, user)
    if body.tech_id is not None and user.role != "admin":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "仅管理员可指定技师，店员接单即由本人负责")
    if body.appointment_time is not None:
        want = _naive(body.appointment_time)
        current = a.appointment_time
        same = current is not None and (
            want.replace(second=0, microsecond=0) == current.replace(second=0, microsecond=0)
        )
        if not same:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "接单不允许修改预约时间，请在工单中改约")

    # 惰性导入：work_orders 反向不依赖 appointments，避免循环导入；函数自带事务与归属锁
    from backend.api.work_orders import accept_and_create

    return accept_and_create(
        db,
        user,
        appointment_id,
        duration_minutes=body.duration_minutes,
        bay_no=body.bay_no,
        shop_note=body.shop_note,
        tech_id=body.tech_id,
    )


class CompleteIn(BaseModel):
    repair_result: str = Field(min_length=1, max_length=2000)


@router.post("/{appointment_id}/complete")
def complete_appointment(appointment_id: int, body: CompleteIn, db: DbSession, user: User = Depends(require_roles("staff", "admin"))) -> dict:
    """旧预约完工入口已停用：接单即生成工单，完工统一走工单回填。"""
    _get_appointment(db, appointment_id, user)
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        "预约已改为工单流程，请在自动生成的工单中完工并回填结果",
    )


class CancelIn(BaseModel):
    reason: str = Field(default="", max_length=500)


@router.post("/{appointment_id}/cancel")
def cancel_appointment(appointment_id: int, body: CancelIn, db: DbSession, user: User = Depends(require_roles("owner", "staff", "admin"))) -> dict:
    # 归属/交接类写操作：先取写锁再读预约，避免检查与写入之间被转单/接单穿插
    from backend.api.work_orders import close_pending_transfers, lock_dispatch

    lock_dispatch(db)
    a = _get_appointment(db, appointment_id, user)
    if a.status not in APPT_ACTIVE_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, f"当前状态为 {a.status}，不能取消")

    linked = _linked_work_order(db, a.id)
    # 历史遗留：已接单但无关联工单（旧流程遗留），仅管理员可处理
    if linked is None and a.status == "accepted" and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "历史接单未生成工单，仅管理员可处理")
    # 到店后取消须在工单侧走取消，避免绕过工单进度
    if linked is not None and linked.status != "pending":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "车辆已到店，请在关联工单中办理取消",
        )

    a.status = "cancelled"
    # 取消原因单独留痕，不覆盖店员已有的 shop_note
    card = dict(a.summary_card) if isinstance(a.summary_card, dict) else {}
    card["cancel"] = {
        "reason": body.reason,
        "by": user.role,
        "at": datetime.now().isoformat(timespec="seconds"),
    }
    a.summary_card = card
    if linked is not None and linked.status in WORK_ORDER_ACTIVE_STATUSES:
        before = linked.status
        linked.status = "cancelled"
        linked.cancel_reason = body.reason or "预约取消"
        db.add(WorkOrderTimeline(
            tenant_id=linked.tenant_id,
            work_order_id=linked.id,
            actor_id=user.id,
            actor_name=user.display_name or user.username or "",
            action="cancelled",
            from_status=before,
            to_status="cancelled",
            note="预约取消同步",
        ))
    # 关闭该工单尚未完成的交接请求，保留既有时间线不改写
    if linked is not None:
        close_pending_transfers(db, linked, user)
    db.add(AuditLog(
        tenant_id=a.tenant_id, user_id=user.id, action="appointment_cancel",
        detail={"appointment_id": a.id, "by": user.role},
    ))
    db.commit()
    return {"id": a.id, "status": a.status}


@router.get("/{appointment_id}/dialog")
def appointment_dialog(appointment_id: int, db: DbSession, user: User = Depends(require_roles("staff", "admin"))) -> dict:
    """店员查看预约关联会话的对话原文：仅当车主隐私开关开启。"""
    a = _get_appointment(db, appointment_id, user)
    if not a.session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "该预约没有关联诊断会话")
    owner = db.get(User, a.owner_id)
    if owner is None or not owner.privacy_share_dialog:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "车主已关闭「店员可见对话记录」，仅可查看诊断摘要卡",
        )
    rows = db.execute(
        select(Message).where(
            Message.session_id == a.session_id,
            Message.role.in_(["user", "assistant"]),
            Message.content != "",
        ).order_by(Message.id)
    ).scalars().all()
    return {
        "session_id": a.session_id,
        "messages": [{"role": m.role, "content": m.content} for m in rows],
    }
