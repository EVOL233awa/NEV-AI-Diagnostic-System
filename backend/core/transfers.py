"""转交只变更当前负责人；事务与审批前的排期校验由工单接口统一协调。"""
from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException, status as http_status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import User
from backend.db.work_orders import (
    ACTIVE_STATUSES,
    WorkOrder,
    WorkOrderTransfer,
)

# 审批动作：撤回只能由申请人发起，批准/驳回只能由管理员发起。
TRANSFER_ACTIONS = ("withdraw", "approve", "reject")


def _now() -> datetime:
    return datetime.now()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def _user_name(user: User | None) -> str:
    if user is None:
        return ""
    return user.display_name or user.username or ""


def _names(db: Session, ids: set[int]) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {
        u.id: _user_name(u)
        for u in db.execute(select(User).where(User.id.in_(ids))).scalars().all()
    }


def _require_same_tenant(order: WorkOrder, user: User) -> None:
    # 外层已取工单，这里再兜一次跨租户访问
    if order.tenant_id != user.tenant_id:
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "工单不存在")


def _get_transfer(db: Session, order: WorkOrder, transfer_id: int) -> WorkOrderTransfer:
    transfer = db.execute(
        select(WorkOrderTransfer).where(
            WorkOrderTransfer.id == transfer_id,
            WorkOrderTransfer.order_id == order.id,
            WorkOrderTransfer.tenant_id == order.tenant_id,
        )
    ).scalar_one_or_none()
    if transfer is None:
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "转交申请不存在")
    return transfer


def transfer_rows(db: Session, order: WorkOrder) -> list[dict]:
    """工单的全部转交记录，最新在前（id 倒序），供详情页回显。"""
    rows = db.execute(
        select(WorkOrderTransfer)
        .where(
            WorkOrderTransfer.order_id == order.id,
            WorkOrderTransfer.tenant_id == order.tenant_id,
        )
        .order_by(WorkOrderTransfer.id.desc())
    ).scalars().all()
    names = _names(
        db,
        {r.from_tech_id for r in rows} | {r.to_tech_id for r in rows},
    )
    return [
        {
            "id": r.id,
            "status": r.status,
            "reason": r.reason,
            "note": r.note,
            "decision_note": r.decision_note,
            "from_name": names.get(r.from_tech_id, "") if r.from_tech_id else "",
            "to_name": names.get(r.to_tech_id, "") if r.to_tech_id else "",
            "created_at": _iso(r.created_at),
            "decided_at": _iso(r.decided_at),
        }
        for r in rows
    ]


def close_pending_transfers(db: Session, order: WorkOrder, user: User) -> int:
    """工单结束或被管理员直接转派时，旧申请不再有效。"""
    rows = db.execute(
        select(WorkOrderTransfer).where(
            WorkOrderTransfer.order_id == order.id,
            WorkOrderTransfer.status == "pending",
        )
    ).scalars().all()
    if not rows:
        return 0
    now = _now()
    for row in rows:
        row.status = "closed"
        row.decided_by = user.id
        row.decided_at = now
        row.decision_note = ("工单已重新指派" if order.status in ACTIVE_STATUSES else "工单已结束") + "，转交申请自动关闭"

    from backend.api.work_orders import _audit, _timeline

    _timeline(
        db, order, user, "transfer_closed",
        from_status=order.status, to_status=order.status,
        note=f"{len(rows)} 条待审批转交申请自动关闭",
    )
    _audit(
        db, user, "work_order_transfer_close",
        {"work_order_id": order.id, "count": len(rows)},
    )
    return len(rows)


def request_transfer(
    db: Session, order: WorkOrder, user: User, reason: str, note: str = ""
) -> WorkOrderTransfer:
    """店员对本人负责的在办工单提转交申请（不指定接手人）。"""
    reason = (reason or "").strip()
    note = (note or "").strip()
    if not reason:
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "请填写转交原因")
    _require_same_tenant(order, user)
    if user.role != "staff":
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "只有店员可以申请转交")
    if order.assigned_tech_id != user.id:
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "只有当前负责人可以申请转交")
    if order.status not in ACTIVE_STATUSES:
        raise HTTPException(http_status.HTTP_409_CONFLICT, "工单已结束，不能申请转交")

    pending = db.execute(
        select(WorkOrderTransfer.id)
        .where(
            WorkOrderTransfer.order_id == order.id,
            WorkOrderTransfer.status == "pending",
        )
        .limit(1)
    ).scalar()
    if pending is not None:
        raise HTTPException(http_status.HTTP_409_CONFLICT, "已有待审批的转交申请")

    transfer = WorkOrderTransfer(
        tenant_id=order.tenant_id,
        order_id=order.id,
        from_tech_id=order.assigned_tech_id,
        to_tech_id=None,
        status="pending",
        reason=reason,
        note=note,
        requested_by=user.id,
    )
    db.add(transfer)
    db.flush()

    from backend.api.work_orders import _audit, _timeline

    _timeline(
        db, order, user, "transfer_requested",
        from_status=order.status, to_status=order.status,
        note=f"申请转交：{reason}",
    )
    _audit(
        db, user, "work_order_transfer_request",
        {"work_order_id": order.id, "transfer_id": transfer.id},
    )
    return transfer


def decide_transfer(
    db: Session,
    order: WorkOrder,
    user: User,
    transfer_id: int,
    action: str,
    tech_id: int | None = None,
    note: str = "",
) -> WorkOrderTransfer:
    """处理转交申请：withdraw（申请人撤回）/ approve（管理员批准）/ reject（管理员驳回）。"""
    note = (note or "").strip()
    if action not in TRANSFER_ACTIONS:
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "转交操作不合法")
    _require_same_tenant(order, user)
    transfer = _get_transfer(db, order, transfer_id)
    if transfer.status != "pending":
        raise HTTPException(http_status.HTTP_409_CONFLICT, "转交申请已处理")

    from backend.api.work_orders import _audit, _timeline

    if action == "withdraw":
        if user.role != "staff" or user.id != transfer.from_tech_id:
            raise HTTPException(http_status.HTTP_403_FORBIDDEN, "只有申请人可以撤回转交申请")
        transfer.status = "withdrawn"
        transfer.decided_by = user.id
        transfer.decided_at = _now()
        transfer.decision_note = note
        _timeline(
            db, order, user, "transfer_withdrawn",
            from_status=order.status, to_status=order.status,
            note="撤回转交申请" + (f"：{note}" if note else ""),
        )
        _audit(
            db, user, "work_order_transfer_withdraw",
            {"work_order_id": order.id, "transfer_id": transfer.id},
        )
        return transfer

    # 批准 / 驳回均属管理操作
    if user.role != "admin":
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "只有管理员可以审批转交申请")

    if action == "reject":
        if not note:
            raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "驳回转交需填写原因")
        transfer.status = "rejected"
        transfer.decided_by = user.id
        transfer.decided_at = _now()
        transfer.decision_note = note
        _timeline(
            db, order, user, "transfer_rejected",
            from_status=order.status, to_status=order.status,
            note=f"驳回转交申请：{note}",
        )
        _audit(
            db, user, "work_order_transfer_reject",
            {"work_order_id": order.id, "transfer_id": transfer.id},
        )
        return transfer

    # action == "approve"
    if tech_id is None:
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "请选择接手店员")
    if order.assigned_tech_id != transfer.from_tech_id:
        raise HTTPException(http_status.HTTP_409_CONFLICT, "原负责人已变更，无法批准该申请")

    from backend.api.work_orders import validate_assignee

    tech = validate_assignee(db, order, user, tech_id)
    transfer.to_tech_id = tech.id
    transfer.status = "approved"
    transfer.decided_by = user.id
    transfer.decided_at = _now()
    transfer.decision_note = note
    # 只改负责人：预约接单人 accepted_by、工位、报告、进度均保持原样
    order.assigned_tech_id = tech.id
    _timeline(
        db, order, user, "transfer_approved",
        from_status=order.status, to_status=order.status,
        note=f"转交给 {_user_name(tech)}" + (f"：{note}" if note else ""),
    )
    _audit(
        db, user, "work_order_transfer_approve",
        {"work_order_id": order.id, "transfer_id": transfer.id, "to_tech_id": tech.id},
    )
    return transfer


def reassign(
    db: Session,
    order: WorkOrder,
    user: User,
    tech_id: int,
    reason: str,
) -> WorkOrderTransfer:
    """管理员紧急转派：直接改负责人并留 status=reassigned 记录，关闭未决申请。"""
    reason = (reason or "").strip()
    _require_same_tenant(order, user)
    if user.role != "admin":
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "只有管理员可以紧急转派")
    if not reason:
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "请填写转派原因")
    if order.status not in ACTIVE_STATUSES:
        raise HTTPException(http_status.HTTP_409_CONFLICT, "工单已结束，不能转派")

    from backend.api.work_orders import _audit, _timeline, validate_assignee

    tech = validate_assignee(db, order, user, tech_id)
    # 紧急转派后旧申请失去意义，先关闭再留新记录，避免过期审批改动负责人
    close_pending_transfers(db, order, user)

    transfer = WorkOrderTransfer(
        tenant_id=order.tenant_id,
        order_id=order.id,
        from_tech_id=order.assigned_tech_id,
        to_tech_id=tech.id,
        status="reassigned",
        reason=reason,
        note="",
        requested_by=user.id,
        decided_by=user.id,
        decided_at=_now(),
    )
    order.assigned_tech_id = tech.id
    db.add(transfer)
    db.flush()
    _timeline(
        db, order, user, "reassigned",
        from_status=order.status, to_status=order.status,
        note=f"紧急转派给 {_user_name(tech)}：{reason}",
    )
    _audit(
        db, user, "work_order_reassign",
        {"work_order_id": order.id, "to_tech_id": tech.id, "transfer_id": transfer.id},
    )
    return transfer
