"""工单共享逻辑：诊断快照、工位冲突、脱敏、案例内容生成。

放在 core 层供 api/work_orders.py 与 api/cases.py 共用，避免两个路由相互 import。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.orm import Session

from backend.core.agent.runner import normalize_diag
from backend.db.models import RetrievalTrace, User, VehicleProfile
from backend.db.work_orders import (
    WorkOrderTimeline,
    ACTIVE_STATUSES,
    SHOP_BAYS,
    WorkOrder,
    WorkOrderHypothesis,
)

STATUS_LABELS = {
    "pending": "待接车",
    "arrived": "已到店",
    "awaiting_confirm": "待客户确认",
    "repairing": "维修中",
    "awaiting_delivery": "待交车",
    "completed": "已完成",
    "cancelled": "已取消",
    "no_show": "未到店",
}

# 前端状态机提示（后端仍逐一校验，不依赖前端传值）
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "pending": ("arrived", "cancelled", "no_show"),
    "arrived": ("awaiting_confirm", "completed", "cancelled"),
    "awaiting_confirm": ("repairing", "arrived", "completed", "cancelled"),
    "repairing": ("awaiting_delivery", "completed", "cancelled"),
    "awaiting_delivery": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
    "no_show": (),
}

MAX_DURATION_MINUTES = 480


def record_inspection(db: Session, order: WorkOrder, user: User, facts: list[str], note: str) -> None:
    existing = list(order.inspection_facts or [])
    for fact in facts:
        if fact and fact not in existing:
            existing.append(fact)
    order.inspection_facts = existing
    before = order.status
    order.status = "awaiting_confirm"
    order.started_at = order.started_at or datetime.now()
    db.add(WorkOrderTimeline(
        tenant_id=order.tenant_id, work_order_id=order.id, actor_id=user.id,
        actor_name=user.display_name or user.username, action="inspected", from_status=before,
        to_status=order.status, note=note or f"{len(existing)} 条检测事实",
    ))


def reviewed_repairs(db: Session, vehicle: VehicleProfile, exclude_id: int | None = None) -> list[dict]:
    stmt = select(WorkOrder).where(
        WorkOrder.vehicle_id == vehicle.id, WorkOrder.tenant_id == vehicle.tenant_id,
        WorkOrder.status == "completed", WorkOrder.review_approved.is_(True),
        WorkOrder.reviewed_at.is_not(None),
    )
    if exclude_id is not None:
        stmt = stmt.where(WorkOrder.id != exclude_id)
    return [
        {"id": order.id, "completed_at": order.completed_at, "result": order.corrected_result or order.repair_result,
         "rework": order.rework_of_id is not None}
        for order in db.scalars(stmt.order_by(WorkOrder.completed_at.desc()).limit(5))
    ]


def diagnostic_sources(db: Session, order: WorkOrder) -> list[str]:
    # 仅展示已引用的知识库标题；不下发内部编号、检索词或对话原文。
    if not order.session_id or not isinstance(order.ai_diag_snapshot, dict):
        return []
    keys = {key for h in normalize_diag(order.ai_diag_snapshot)["hypotheses"] for key in h.get("evidence_ids", [])}
    if not keys:
        return []
    return list(db.scalars(select(RetrievalTrace.title).where(
        RetrievalTrace.tenant_id == order.tenant_id, RetrievalTrace.session_id == order.session_id,
        RetrievalTrace.kind == "kb", RetrievalTrace.evidence_key.in_(keys), RetrievalTrace.title != "",
    ).distinct().order_by(RetrievalTrace.title)))


def slot_end(start: datetime, duration_minutes: int | None) -> datetime:
    return start + timedelta(minutes=int(duration_minutes or 60))


def slot_start(order: WorkOrder) -> datetime | None:
    """排期起点：真实预约时间优先，未填时间的临时单用实际到店时间。

    两者都为空（未排期的待接单）不占任何时段。
    """
    return order.appointment_time or order.arrived_at


def _overlapping_orders(
    db: Session, tenant_id: int, resource: ColumnElement[bool], start: datetime,
    duration_minutes: int, exclude_id: int | None,
) -> list[WorkOrder]:
    """工位与人员共用左闭右开的时段，相邻工单不冲突。

    起点统一按 coalesce(appointment_time, arrived_at)：未填时间的临时单不写虚构预约，
    到店后以 arrived_at 作为占用起点。
    """
    end = slot_end(start, duration_minutes)
    window_start = start - timedelta(minutes=MAX_DURATION_MINUTES)
    effective_start = func.coalesce(WorkOrder.appointment_time, WorkOrder.arrived_at)
    rows = db.execute(
        select(WorkOrder).where(
            WorkOrder.tenant_id == tenant_id,
            resource,
            WorkOrder.status.in_(ACTIVE_STATUSES),
            effective_start.is_not(None),
            effective_start >= window_start,
            effective_start <= end,
        )
    ).scalars().all()
    result = []
    for order in rows:
        if exclude_id is not None and order.id == exclude_id:
            continue
        other_start = slot_start(order)
        assert other_start is not None  # where 已过滤
        if other_start < end and slot_end(other_start, order.duration_minutes) > start:
            result.append(order)
    return result


def conflicting_orders(
    db: Session,
    tenant_id: int,
    bay_no: str,
    start: datetime,
    duration_minutes: int,
    exclude_id: int | None = None,
) -> list[WorkOrder]:
    """同租户同工位、与 [start, start+duration) 时间重叠的未终态工单。"""
    return _overlapping_orders(db, tenant_id, WorkOrder.bay_no == bay_no, start, duration_minutes, exclude_id)


def tech_busy(
    db: Session, tenant_id: int, tech_id: int, start: datetime | None,
    duration_minutes: int, exclude_id: int | None = None,
) -> bool:
    if start is None:
        return False
    return bool(_overlapping_orders(
        db, tenant_id, WorkOrder.assigned_tech_id == tech_id, start, duration_minutes, exclude_id,
    ))


def available_bays(
    db: Session,
    tenant_id: int,
    start: datetime,
    duration_minutes: int,
    exclude_id: int | None = None,
) -> list[str]:
    return [
        bay
        for bay in SHOP_BAYS
        if not conflicting_orders(db, tenant_id, bay, start, duration_minutes, exclude_id)
    ]


_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_LANDLINE_RE = re.compile(r"(?<!\d)0\d{2,3}-?\d{7,8}(?!\d)")
_VIN_RE = re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])")
_PLATE_RE = re.compile(
    r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领]"
    r"[A-Z][A-Z0-9·]{4,6}"
)


def desensitize(text: str | None) -> str:
    """案例入库前脱敏：手机号、座机、VIN、车牌均不进入全店共享知识库。"""
    if not text:
        return ""
    cleaned = _PHONE_RE.sub("[手机号已脱敏]", text)
    cleaned = _LANDLINE_RE.sub("[电话已脱敏]", cleaned)
    cleaned = _VIN_RE.sub("[VIN已脱敏]", cleaned)
    cleaned = _PLATE_RE.sub("[车牌已脱敏]", cleaned)
    return cleaned


def _hypotheses(db: Session, work_order_id: int) -> list[WorkOrderHypothesis]:
    return db.execute(
        select(WorkOrderHypothesis)
        .where(WorkOrderHypothesis.work_order_id == work_order_id)
        .order_by(WorkOrderHypothesis.id)
    ).scalars().all()


def build_case_content(db: Session, order: WorkOrder) -> dict:
    """从工单生成脱敏案例内容。

    只采用已确认假设、人工纠正或（未被排除的）AI 结论；被排除的假设不会作为
    正确知识沉淀。没有任何可用结论时抛 ValueError，由 API 转 400。
    """
    hypotheses = _hypotheses(db, order.id)
    confirmed = [h.title for h in hypotheses if h.state == "confirmed"]
    excluded = [h.title for h in hypotheses if h.state == "excluded"]

    ai = normalize_diag(order.ai_diag_snapshot) if isinstance(order.ai_diag_snapshot, dict) else {}
    # 信息不足的 AI 结论不作为知识沉淀依据
    ai_summary = (
        "" if ai.get("outcome") == "insufficient" else str(ai.get("summary") or "").strip()
    )

    if confirmed:
        diagnosis = "已确认：" + "\n".join(f"- {title}" for title in confirmed)
        if order.corrected_result.strip():
            diagnosis += f"\n人工纠正：{order.corrected_result.strip()}"
    elif order.corrected_result.strip():
        diagnosis = order.corrected_result.strip()
    elif excluded and not order.repair_result.strip():
        # AI 假设被否定且没有人工结论：不能把否定结论当正确知识
        raise ValueError("工单仅有被排除的假设，没有可沉淀的已确认结论")
    elif excluded:
        diagnosis = f"人工结论：{order.repair_result.strip()}"
    elif ai_summary:
        diagnosis = ai_summary
    elif order.repair_result.strip():
        diagnosis = f"人工结论：{order.repair_result.strip()}"
    else:
        raise ValueError("工单还没有可沉淀的结论（需确认假设、人工纠正或完工结果）")

    facts = order.inspection_facts if isinstance(order.inspection_facts, list) else []
    fact_lines = []
    for fact in facts:
        if isinstance(fact, str) and fact.strip():
            fact_lines.append(fact.strip())
        elif isinstance(fact, dict):
            item = str(fact.get("item") or "").strip()
            value = str(fact.get("value") or "").strip()
            if item or value:
                fact_lines.append(f"{item}：{value}" if item and value else (item or value))

    symptoms_parts = []
    if order.note.strip():
        symptoms_parts.append(order.note.strip())
    if fact_lines:
        symptoms_parts.append("检测事实：\n" + "\n".join(f"- {line}" for line in fact_lines))
    symptoms = "\n".join(symptoms_parts)

    vehicle_line = " ".join(
        part for part in (order.vehicle_brand, order.vehicle_model, order.vehicle_year) if part
    )
    if not order.vehicle_id and vehicle_line:
        # 临时客户/未建档车辆：车型信息写进症状，避免批准时按 vehicle_id 取不到档案而丢失
        symptoms = f"车辆：{vehicle_line}\n{symptoms}" if symptoms else f"车辆：{vehicle_line}"

    repair = order.repair_result.strip() or order.corrected_result.strip()

    if confirmed:
        title = confirmed[0][:120]
    elif order.corrected_result.strip():
        title = order.corrected_result.strip()[:120]
    elif ai_summary and not excluded:
        title = ai_summary[:120]
    elif order.repair_result.strip():
        title = order.repair_result.strip()[:120]
    else:
        title = f"工单 {order.order_no} 维修案例"
    title = f"工单案例：{title}"[:200]

    return {
        "title": desensitize(title),
        "symptoms": desensitize(symptoms),
        "diagnosis": desensitize(diagnosis),
        "repair_result": desensitize(repair),
        "vehicle_line": desensitize(vehicle_line),
    }
