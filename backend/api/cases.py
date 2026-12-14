"""门店案例回流（数据飞轮）：店员提交 → 管理员批准 → 摄入知识库。

- 总开关 config.cases.settle_enabled（默认关）：关闭时既不能提交也不能批准入库；
  由管理员在「案例审批」页开关，superadmin 不经手。
- 提交只落 cases（status=pending），不碰知识库；管理员批准时才以 category="case" 摄入，
  批准前案例对 kb_search 不可见——避免未审核的维修结论直接进全店共享检索范围。
- 车主会话仍需「已完成工单 + 车主开放对话可见」才允许提交，防止绕过隐私开关。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.api.deps import DbSession, require_roles
from backend.config import CONFIG_WRITE_LOCK, case_settle_enabled, save_raw, settings
from backend.core.agent.runner import normalize_diag
from backend.core.diagnosis import latest_usable_diag
from backend.core.work_orders import build_case_content
from backend.db.models import (
    Appointment,
    AuditLog,
    Case,
    KbDocument,
    Message,
    Session as ChatSession,
    User,
    VehicleProfile,
)
from backend.db.work_orders import WorkOrder, WorkOrderCase
from backend.rag import ingest
from backend.rag.embedder import EmbedderUnavailable

router = APIRouter(prefix="/api/cases", tags=["cases"])

# 诊断结论文本里的严重度前缀用中文动作词（车主/店员都不读英文等级；与前端 SEVERITY_LABEL 同口径）
SEVERITY_ZH = {"red": "需尽快检修", "yellow": "建议到店检查", "green": "正常"}

CASE_STATUSES = ("pending", "approved", "rejected")
_SWITCH_OFF_DETAIL = "案例沉淀总开关未开启（管理员可在「案例审批」页右上角开启），暂不能提交或批准案例"


class CreateCaseIn(BaseModel):
    session_id: int | None = Field(default=None, gt=0, description="会话来源（与工单二选一）")
    work_order_id: int | None = Field(default=None, gt=0, description="工单来源（与会话二选一）")
    repair_result: str = Field(default="", max_length=2000, description="维修/验证结果（可回填）")


class ReviewIn(BaseModel):
    note: str = Field(default="", max_length=500, description="审批意见（驳回时建议填写原因）")


class SettleSwitchIn(BaseModel):
    settle_enabled: bool


@router.get("/settle")
def get_settle_switch(user: User = Depends(require_roles("admin"))) -> dict:
    """案例沉淀总开关当前值：管理员在案例审批页读取。"""
    return {"settle_enabled": case_settle_enabled()}


@router.put("/settle")
def set_settle_switch(
    body: SettleSwitchIn,
    db: DbSession,
    user: User = Depends(require_roles("admin")),
) -> dict:
    """管理员开关案例沉淀：落盘 config.json 并热生效（case_settle_enabled 每次调用实时读）。"""
    with CONFIG_WRITE_LOCK:
        section = dict(settings.cases)
        section["settle_enabled"] = body.settle_enabled
        settings.raw["cases"] = section
        save_raw(settings.raw)
    db.add(AuditLog(
        tenant_id=user.tenant_id, user_id=user.id, action="case_settle_switch_update",
        detail={"enabled": body.settle_enabled},
    ))
    db.commit()
    return {"ok": True, "settle_enabled": body.settle_enabled}


def _case_markdown(symptoms: str, diagnosis: str, repair: str, vehicle: str) -> str:
    parts = []
    if vehicle:
        parts.append(f"## 车辆\n{vehicle}")
    parts.append(f"## 症状\n{symptoms or '（未记录）'}")
    parts.append(f"## 诊断结论\n{diagnosis or '（未记录）'}")
    if repair:
        parts.append(f"## 维修验证\n{repair}")
    return "\n\n".join(parts)


def _diagnosis_text(diag: dict) -> str:
    return "\n".join(
        [f"【{SEVERITY_ZH.get(diag.get('severity', '?'), diag.get('severity', '?'))}】{diag.get('summary', '')}"]
        + [f"- {h.get('title', '')}" for h in diag.get("hypotheses", [])]
        + [f"待确认：{c}" for c in diag.get("pending_checks", [])]
    )


@router.post("")
def create_case(
    body: CreateCaseIn,
    db: DbSession,
    user: User = Depends(require_roles("staff", "admin")),
) -> dict:
    """提交案例申请：只落 pending 记录，等管理员批准后才进知识库。

    来源二选一：诊断会话（需已完成工单 + 车主授权）或无会话工单（需复核通过）。
    """
    if not case_settle_enabled():
        raise HTTPException(status.HTTP_403_FORBIDDEN, _SWITCH_OFF_DETAIL)
    if (body.session_id is None) == (body.work_order_id is None):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "session_id 与 work_order_id 需二选一")

    # 归属相关写入：先取写锁，避免校验后工单被转交导致越权沉淀
    from backend.api.work_orders import lock_dispatch

    lock_dispatch(db)

    if body.work_order_id is not None:
        # 案例只允许工单当前负责人提交（惰性导入 work_orders，避免循环依赖）
        from backend.api.work_orders import _get_order as wo_get_order, require_operator

        order = wo_get_order(db, body.work_order_id, user)
        require_operator(order, user)
        if order.status != "completed":
            raise HTTPException(status.HTTP_409_CONFLICT, "仅已完成工单可沉淀案例")
        if order.reviewed_at is None or not order.review_approved:
            raise HTTPException(status.HTTP_409_CONFLICT, "工单需复核通过后才能沉淀案例")
        linked = db.execute(
            select(WorkOrderCase.id)
            .where(
                WorkOrderCase.work_order_id == order.id,
                WorkOrderCase.active.is_(True),
            )
            .limit(1)
        ).scalar()
        if linked is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "该工单已提交过案例")
        try:
            content = build_case_content(db, order)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

        case = Case(
            tenant_id=order.tenant_id,
            vehicle_id=order.vehicle_id,
            session_id=None,
            title=content["title"][:256],
            symptoms=content["symptoms"],
            diagnosis=content["diagnosis"],
            repair_result=body.repair_result or content["repair_result"],
            confirmed_by=user.id,
            status="pending",
        )
        db.add(case)
        try:
            db.flush()
            db.add(
                WorkOrderCase(
                    tenant_id=order.tenant_id,
                    work_order_id=order.id,
                    case_id=case.id,
                    active=True,
                )
            )
            db.add(
                AuditLog(
                    tenant_id=order.tenant_id,
                    user_id=user.id,
                    action="case_submit_work_order",
                    detail={"case_id": case.id, "work_order_id": order.id},
                    ip="",
                )
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT, "该工单已提交过案例") from exc
        return {
            "id": case.id,
            "status": case.status,
            "created_at": case.created_at.isoformat(),
            "work_order_id": order.id,
        }

    session = db.get(ChatSession, body.session_id)
    if session is None or session.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")

    # 被驳回的案例不占位，允许重新提交；其余状态一律视为已提交
    dup = db.execute(
        select(Case.id)
        .where(Case.session_id == session.id, Case.status != "rejected")
        .limit(1)
    ).scalar()
    if dup:
        raise HTTPException(status.HTTP_409_CONFLICT, "该会话已提交过案例")

    diag = latest_usable_diag(db, session.id)
    if diag is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "会话还没有可用诊断结论，无法沉淀")
    diag = normalize_diag(diag)
    # 车主会话必须先有已完成工单且车主仍开放“对话可见”，否则案例沉淀会绕过隐私开关，
    # 把首条原文写进全店共享知识库。staff 自建的店内诊断会话不涉及车主原文，放行。
    if session.channel != "staff":
        completed = db.execute(
            select(Appointment.id)
            .where(
                Appointment.tenant_id == session.tenant_id,
                Appointment.session_id == session.id,
                Appointment.owner_id == session.user_id,
                Appointment.status == "completed",
            )
            .limit(1)
        ).scalar()
        if completed is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "仅已完成工单可沉淀案例")
        owner = db.get(User, session.user_id)
        if owner is None or not owner.privacy_share_dialog:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "车主未授权店员查看对话原文，不能沉淀案例",
            )
    first_user = db.execute(
        select(Message)
        .where(Message.session_id == session.id, Message.role == "user")
        .order_by(Message.id)
        .limit(1)
    ).scalar()
    symptoms = first_user.content if first_user else ""

    case = Case(
        tenant_id=session.tenant_id,
        vehicle_id=session.vehicle_id,
        session_id=session.id,
        title=diag.get("summary", session.title)[:256],
        symptoms=symptoms,
        diagnosis=_diagnosis_text(diag),
        repair_result=body.repair_result,
        confirmed_by=user.id,
        status="pending",
    )
    db.add(case)
    try:
        db.flush()
        db.add(
            AuditLog(
                tenant_id=session.tenant_id,
                user_id=user.id,
                action="case_submit",
                detail={"case_id": case.id, "session_id": session.id},
                ip="",
            )
        )
        db.commit()
    except IntegrityError as exc:
        # 并发提交：部分唯一索引 ix_cases_session_active 兜底（应用层 check 有竞态窗口）
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "该会话已提交过案例") from exc
    return {"id": case.id, "status": case.status, "created_at": case.created_at.isoformat()}


def _get_case(db: DbSession, case_id: int, user: User) -> Case:
    case = db.get(Case, case_id)
    if case is None or case.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "案例不存在")
    return case


@router.post("/{case_id}/approve")
def approve_case(
    case_id: int,
    body: ReviewIn,
    db: DbSession,
    user: User = Depends(require_roles("admin")),
) -> dict:
    """管理员批准：此刻才把案例摄入知识库（category=case），进入检索范围。"""
    if not case_settle_enabled():
        raise HTTPException(status.HTTP_403_FORBIDDEN, _SWITCH_OFF_DETAIL)

    case = _get_case(db, case_id, user)
    if case.status == "approved":
        raise HTTPException(status.HTTP_409_CONFLICT, "该案例已批准入库")
    if case.status == "rejected":
        raise HTTPException(status.HTTP_409_CONFLICT, "该案例已驳回，需重新提交后才能批准")

    vehicle = db.get(VehicleProfile, case.vehicle_id) if case.vehicle_id else None
    vehicle_text = " ".join(
        part for part in ((vehicle.brand, vehicle.model_name, vehicle.model_year) if vehicle else ()) if part
    )
    # 车型适用范围：避免他车型误引用；工单案例无车辆档案时退回工单车辆快照
    applicability: dict | None = None
    if vehicle is not None:
        applicability = {
            "brand": vehicle.brand,
            "series": vehicle.model_name,
            "model_year": vehicle.model_year,
            "trim": getattr(vehicle, "trim_name", "") or "",
            "power_type": vehicle.power_type,
            "review_status": "approved",
        }
    elif case.session_id is None:
        linked_order = db.execute(
            select(WorkOrder)
            .join(WorkOrderCase, WorkOrderCase.work_order_id == WorkOrder.id)
            .where(WorkOrderCase.case_id == case.id)
            .order_by(WorkOrderCase.id.desc())
            .limit(1)
        ).scalar()
        if linked_order is not None:
            applicability = {
                "brand": linked_order.vehicle_brand,
                "series": linked_order.vehicle_model,
                "model_year": linked_order.vehicle_year,
                "review_status": "approved",
            }
    note = f"案例 #{case.id} 管理员批准沉淀"
    # 嵌入失败时 ingest 会把文档标 failed 并抛错：案例保持 pending，修好嵌入服务后可重试，
    # 不会被“已沉淀”卡死；顺手清掉本次失败文档，避免重试堆积。
    try:
        doc, chunks = ingest.ingest_document(
            db,
            title=f"案例：{case.title}"[:256],
            category="case",
            source_note=note,
            markdown_text=_case_markdown(case.symptoms, case.diagnosis, case.repair_result, vehicle_text),
            applicability=applicability,
            min_chunk_chars=1,
        )
    except EmbedderUnavailable as exc:
        stale_docs = db.execute(
            select(KbDocument).where(
                KbDocument.source_note == note,
                KbDocument.status == "failed",
            )
        ).scalars().all()
        for stale in stale_docs:
            ingest.delete_document(db, stale.id)
        db.commit()
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "知识库向量化暂不可用，请稍后重试",
        ) from exc

    case.status = "approved"
    case.kb_document_id = doc.id
    case.reviewed_by = user.id
    case.reviewed_at = datetime.now()
    case.review_note = body.note or None
    db.add(
        AuditLog(
            tenant_id=case.tenant_id,
            user_id=user.id,
            action="case_approve",
            detail={"case_id": case.id, "kb_document_id": doc.id},
            ip="",
        )
    )
    db.commit()
    return {
        "id": case.id,
        "status": case.status,
        "kb_document_id": doc.id,
        "chunks": len(chunks),
    }


@router.post("/{case_id}/reject")
def reject_case(
    case_id: int,
    body: ReviewIn,
    db: DbSession,
    user: User = Depends(require_roles("admin")),
) -> dict:
    """管理员驳回：案例不入库，会话释放出来可重新提交。"""
    case = _get_case(db, case_id, user)
    if case.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "只有待批准的案例可以驳回")
    case.status = "rejected"
    case.reviewed_by = user.id
    case.reviewed_at = datetime.now()
    case.review_note = body.note or None
    # 驳回释放工单，允许同一工单重新提交新案例
    for link in db.execute(
        select(WorkOrderCase).where(WorkOrderCase.case_id == case.id)
    ).scalars().all():
        link.active = False
    db.add(
        AuditLog(
            tenant_id=case.tenant_id,
            user_id=user.id,
            action="case_reject",
            detail={"case_id": case.id},
            ip="",
        )
    )
    db.commit()
    return {"id": case.id, "status": case.status}


@router.get("")
def list_cases(
    db: DbSession,
    user: User = Depends(require_roles("staff", "admin")),
    status_filter: str | None = Query(default=None, alias="status"),
) -> dict:
    if status_filter is not None and status_filter not in CASE_STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "案例状态不合法")
    query = (
        select(Case, VehicleProfile, WorkOrderCase.work_order_id, WorkOrder.order_no)
        .outerjoin(VehicleProfile, Case.vehicle_id == VehicleProfile.id)
        .outerjoin(WorkOrderCase, WorkOrderCase.case_id == Case.id)
        .outerjoin(WorkOrder, WorkOrder.id == WorkOrderCase.work_order_id)
        .where(Case.tenant_id == user.tenant_id)
    )
    if status_filter:
        query = query.where(Case.status == status_filter)
    rows = db.execute(query.order_by(Case.created_at.desc()).limit(200)).all()
    return {
        "cases": [
            {
                "id": c.id,
                "session_id": c.session_id,
                "work_order_id": work_order_id,
                "work_order_no": work_order_no,
                "source": "work_order" if work_order_id else "session",
                "vehicle_id": c.vehicle_id,
                "title": c.title,
                "symptoms": c.symptoms,
                "diagnosis": c.diagnosis,
                "repair_result": c.repair_result,
                "confirmed_by": c.confirmed_by,
                "status": c.status,
                "kb_document_id": c.kb_document_id,
                "reviewed_by": c.reviewed_by,
                "reviewed_at": c.reviewed_at.isoformat() if isinstance(c.reviewed_at, datetime) else None,
                "review_note": c.review_note,
                "created_at": c.created_at.isoformat() if isinstance(c.created_at, datetime) else None,
                "vehicle": " ".join(
                    part for part in ((v.brand if v else ""), (v.model_name if v else "")) if part
                ) if v else "",
                "plate_no": (v.plate_no or "") if v else "",
            }
            for c, v, work_order_id, work_order_no in rows
        ]
    }
