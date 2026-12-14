"""管理员「诊断质控」接口：阶段时间线、假设↔证据映射、受控原文。

- 全部接口 require_roles("admin")，按 tenant_id 隔离。
- 对话原文仅在车主 privacy_share_dialog=true 时返回；未授权时 query 脱敏、
  网页证据只显示域名，且不下发标题、状态卡正文与车牌/VIN，避免症状原文与车辆标识泄漏。
  诊断结论（diag）与证据链属质控对象，未授权时仍返回。
- 证据链只读 retrieval_traces，不回填、不猜测；模型未输出编号的假设标记「未关联证据」。
"""
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, case, func, or_, select

from backend.api.deps import DbSession, require_roles
from backend.core.agent.runner import VALID_STAGES, normalize_diag
from backend.core.diagnosis import (
    EVIDENCE_LINKED,
    EVIDENCE_WEB_PENDING,
    evidence_status,
    latest_usable_diag,
    latest_usable_diags,
    session_evidence,
)
from backend.db.models import (
    AuditLog,
    Message,
    RetrievalTrace,
    Session as ChatSession,
    User,
    VehicleProfile,
)

router = APIRouter(prefix="/api/admin/diagnosis", tags=["admin-diagnosis"])

STAGE_ORDER = {"intake": 0, "hypothesis": 1, "verification": 2, "conclusion": 3}

_NO_FLAGS = (False, False, False, False)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def _domain(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower()
    except ValueError:
        return ""


def _message_shape(db, session_ids: list[int]) -> dict[int, tuple[bool, bool, bool, bool]]:
    """每个会话的消息形状标志 (has_diag, has_tool, has_tool_calls, has_assistant)，一次聚合查询。"""
    if not session_ids:
        return {}
    rows = db.execute(
        select(
            Message.session_id,
            func.max(case((Message.diag_json.is_not(None), 1), else_=0)),
            func.max(case((Message.role == "tool", 1), else_=0)),
            func.max(case((Message.tool_calls.is_not(None), 1), else_=0)),
            func.max(case((and_(Message.role == "assistant", Message.content != ""), 1), else_=0)),
        )
        .where(Message.session_id.in_(session_ids))
        .group_by(Message.session_id)
    ).all()
    return {int(row[0]): (bool(row[1]), bool(row[2]), bool(row[3]), bool(row[4])) for row in rows}


def _stage_from(notes: object, flags: tuple[bool, bool, bool, bool]) -> dict:
    """模型记录优先；没记录时按消息形状确定性回退，并标注 inferred。"""
    notes = notes if isinstance(notes, dict) else {}
    recorded = notes.get("stage")
    history = notes.get("stage_history")
    if not isinstance(history, list):
        history = []
    if recorded in VALID_STAGES:
        return {"stage": recorded, "stage_history": history, "stage_inferred": False}

    has_diag, has_tool, has_tool_calls, has_assistant = flags
    if has_diag:
        stage = "conclusion"
    elif has_tool or has_tool_calls or has_assistant:
        stage = "verification"
    else:
        stage = "intake"
    return {"stage": stage, "stage_history": history, "stage_inferred": True}


def _stage_info(db, session: ChatSession) -> dict:
    return _stage_from(session.case_notes, _message_shape(db, [session.id]).get(session.id, _NO_FLAGS))


def _latest_diags(db, session_ids: list[int]) -> dict[int, dict]:
    """每个会话当前可用的结构化诊断（已剔除最近一次 outcome=incomplete 的会话）。"""
    return latest_usable_diags(db, session_ids)


def _counts(db, session_ids: list[int]) -> dict[int, tuple[int, int]]:
    """(消息数, 证据数) 批量聚合，避免逐行 count。"""
    if not session_ids:
        return {}
    messages = dict(db.execute(
        select(Message.session_id, func.count(Message.id))
        .where(Message.session_id.in_(session_ids))
        .group_by(Message.session_id)
    ).all())
    traces = dict(db.execute(
        select(RetrievalTrace.session_id, func.count(RetrievalTrace.id))
        .where(RetrievalTrace.session_id.in_(session_ids))
        .group_by(RetrievalTrace.session_id)
    ).all())
    return {sid: (int(messages.get(sid, 0)), int(traces.get(sid, 0))) for sid in session_ids}


def _vehicle_view(vehicle: VehicleProfile | None, shared: bool) -> dict | None:
    """车辆信息；车主未授权时车牌/VIN 属车辆标识，不下发（品牌车型足够质控复核）。"""
    if vehicle is None:
        return None
    return {
        "id": vehicle.id,
        "brand": vehicle.brand,
        "model_name": vehicle.model_name,
        "model_year": vehicle.model_year,
        "plate_no": (vehicle.plate_no or "") if shared else "",
        "vin": (vehicle.vin or "") if shared else "",
        "mileage": vehicle.mileage,
    }


def _session_row(session: ChatSession, owner: User | None, vehicle: VehicleProfile | None,
                 stage: dict, diag: dict | None, counts: tuple[int, int]) -> dict:
    shared = bool(owner and owner.privacy_share_dialog)
    return {
        "id": session.id,
        # 标题由首条车主原话生成，未授权时与原文同级脱敏
        "title": session.title if shared else "（车主未授权）",
        "status": session.status,
        "channel": session.channel,
        "owner": {
            "id": owner.id if owner else None,
            "username": (owner.display_name or owner.username) if owner else "",
            "privacy_share_admin": shared,
        },
        "vehicle": _vehicle_view(vehicle, shared),
        "severity": (diag or {}).get("severity", ""),
        "summary": (diag or {}).get("summary", ""),
        "outcome": (diag or {}).get("outcome", ""),
        "message_count": counts[0],
        "evidence_count": counts[1],
        "stage": stage["stage"],
        "stage_inferred": stage["stage_inferred"],
        "has_conclusion": diag is not None,
        "updated_at": _iso(session.updated_at),
        "created_at": _iso(session.created_at),
    }


@router.get("/sessions")
def list_diagnosis_sessions(
    db: DbSession,
    admin: User = Depends(require_roles("admin")),
    status_filter: str | None = Query(default=None, alias="status"),
    severity: str | None = None,
    stage: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    if stage is not None and stage not in VALID_STAGES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "诊断阶段不合法")
    if limit < 1 or limit > 200:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "limit 需在 1~200 之间")
    if offset < 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "offset 不能为负")

    query = (
        select(ChatSession, User, VehicleProfile)
        .join(User, ChatSession.user_id == User.id)
        .outerjoin(VehicleProfile, ChatSession.vehicle_id == VehicleProfile.id)
        .where(ChatSession.tenant_id == admin.tenant_id)
    )
    if status_filter in ("active", "closed"):
        query = query.where(ChatSession.status == status_filter)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(
            ChatSession.title.like(like),
            User.username.like(like),
            User.display_name.like(like),
            VehicleProfile.plate_no.like(like),
            VehicleProfile.vin.like(like),
            VehicleProfile.brand.like(like),
            VehicleProfile.model_name.like(like),
        ))
    # 阶段/严重度由消息形状与最新诊断推导，无法下推成 SQL 条件：取全量候选（单店量级），
    # 批量算标志后过滤分页。原先 limit(500) 再过滤会让更早的会话永远翻不到、total 失真。
    rows = db.execute(query.order_by(ChatSession.updated_at.desc())).all()
    session_ids = [session.id for session, _owner, _vehicle in rows]
    shapes = _message_shape(db, session_ids)
    diags = _latest_diags(db, session_ids)

    matched: list[tuple[ChatSession, User | None, VehicleProfile | None, dict, dict | None]] = []
    for session, owner, vehicle in rows:
        info = _stage_from(session.case_notes, shapes.get(session.id, _NO_FLAGS))
        if stage and info["stage"] != stage:
            continue
        diag = diags.get(session.id)
        if severity and (diag or {}).get("severity") != severity:
            continue
        matched.append((session, owner, vehicle, info, diag))

    total = len(matched)
    page = matched[offset:offset + limit]
    counts = _counts(db, [session.id for session, *_rest in page])
    return {
        "total": total,
        "items": [
            _session_row(session, owner, vehicle, info, diag, counts.get(session.id, (0, 0)))
            for session, owner, vehicle, info, diag in page
        ],
    }


@router.get("/overview")
def diagnosis_overview(
    db: DbSession,
    admin: User = Depends(require_roles("admin")),
) -> dict:
    tid = admin.tenant_id
    day_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    total_sessions = int(db.execute(
        select(func.count(ChatSession.id)).where(ChatSession.tenant_id == tid)
    ).scalar() or 0)
    today_sessions = int(db.execute(
        select(func.count(ChatSession.id)).where(
            ChatSession.tenant_id == tid, ChatSession.created_at >= day_start
        )
    ).scalar() or 0)
    active_sessions = int(db.execute(
        select(func.count(ChatSession.id)).where(
            ChatSession.tenant_id == tid, ChatSession.status == "active"
        )
    ).scalar() or 0)
    # 结论统计口径：用每会话「当前可用结论」而非任意历史 diag_json——
    # 工具耗尽仍未产出结论（outcome=incomplete）的会话不算已出结论。
    diag_session_ids = [
        int(sid) for (sid,) in db.execute(
            select(Message.session_id)
            .join(ChatSession, Message.session_id == ChatSession.id)
            .where(ChatSession.tenant_id == tid, Message.diag_json.is_not(None))
            .distinct()
        ).all()
    ]
    usable = latest_usable_diags(db, diag_session_ids)
    conclusion_sessions = len(usable)

    # 假设关联率只认「当前会话真实知识库证据」：臆造编号(E999)与纯网页证据均不计关联，
    # 避免虚假证据抬高关联率。
    hypotheses_total = 0
    hypotheses_linked = 0
    hypotheses_web_pending = 0
    for session_id, diag in usable.items():
        evidence_map = session_evidence(db, session_id)
        for item in diag.get("hypotheses", []):
            if not isinstance(item, dict):
                continue
            hypotheses_total += 1
            status = evidence_status(item.get("evidence_ids") or item.get("evidence"), evidence_map)
            if status == EVIDENCE_LINKED:
                hypotheses_linked += 1
            elif status == EVIDENCE_WEB_PENDING:
                hypotheses_web_pending += 1

    return {
        "today_sessions": today_sessions,
        "active_sessions": active_sessions,
        "total_sessions": total_sessions,
        "conclusion_sessions": conclusion_sessions,
        "conclusion_rate": round(conclusion_sessions / total_sessions, 3) if total_sessions else 0.0,
        "hypotheses_total": hypotheses_total,
        "hypotheses_linked": hypotheses_linked,
        "hypotheses_web_pending": hypotheses_web_pending,
        "evidence_link_rate": round(hypotheses_linked / hypotheses_total, 3) if hypotheses_total else 0.0,
        "evidence_total": int(db.execute(
            select(func.count(RetrievalTrace.id)).where(RetrievalTrace.tenant_id == tid)
        ).scalar() or 0),
    }


@router.get("/sessions/{session_id}")
def diagnosis_detail(
    session_id: int,
    db: DbSession,
    admin: User = Depends(require_roles("admin")),
) -> dict:
    session = db.get(ChatSession, session_id)
    if session is None or session.tenant_id != admin.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    owner = db.get(User, session.user_id)
    vehicle = db.get(VehicleProfile, session.vehicle_id) if session.vehicle_id else None
    raw_included = bool(owner and owner.privacy_share_dialog)
    stage = _stage_info(db, session)

    rows = db.execute(
        select(Message)
        .where(Message.session_id == session.id, Message.role.in_(("user", "assistant")))
        .order_by(Message.id)
    ).scalars().all()

    messages: list[dict] = []
    for row in rows:
        diag = normalize_diag(row.diag_json) if isinstance(row.diag_json, dict) else None
        messages.append({
            "id": row.id,
            "role": row.role,
            "created_at": _iso(row.created_at),
            "content": row.content if raw_included else "[车主未授权查看原文]",
            "diag": diag,
            "raw_included": raw_included,
        })

    trace_rows = db.execute(
        select(RetrievalTrace)
        .where(RetrievalTrace.session_id == session.id)
        .order_by(RetrievalTrace.id)
    ).scalars().all()

    traces: list[dict] = []
    trace_by_key: dict[str, dict] = {}
    for trace in trace_rows:
        item = {
            "id": trace.id,
            "message_id": trace.message_id,
            "evidence_key": trace.evidence_key,
            "kind": trace.kind,
            "provider": trace.provider,
            "rank": trace.rank,
            "domain": _domain(trace.url),
            "doc_id": trace.doc_id,
            "chunk_id": trace.chunk_id,
            "score": round(float(trace.score or 0.0), 6),
            "created_at": _iso(trace.created_at),
        }
        if raw_included:
            item.update({
                "query": trace.query,
                "title": trace.title,
                "url": trace.url,
                "section_path": trace.section_path,
                "snippet": trace.snippet,
            })
        elif trace.kind == "kb":
            # 知识库标题/章节/分数可给管理员复核；片段与 query 可能含车主原话，脱敏
            item.update({
                "query": "（车主未授权）",
                "title": trace.title,
                "url": "",
                "section_path": trace.section_path,
                "snippet": "",
            })
        else:
            item.update({
                "query": "（车主未授权）",
                "title": "",
                "url": "",
                "section_path": "",
                "snippet": "",
            })
        traces.append(item)
        if trace.evidence_key:
            trace_by_key[trace.evidence_key] = item

    evidence_map: list[dict] = []
    for message in messages:
        diag = message.get("diag")
        if not diag:
            continue
        for hypothesis in diag.get("hypotheses", []):
            ids = hypothesis.get("evidence_ids", [])
            linked = [trace_by_key[key] for key in ids if key in trace_by_key]
            # 只有命中真实「知识库」证据才算有效关联；仅网页证据待人工确认
            has_kb = any(item["kind"] == "kb" for item in linked)
            evidence_map.append({
                "message_id": message["id"],
                "title": hypothesis.get("title", ""),
                "evidence": linked,
                "linked": has_kb,
                "web_only": bool(linked) and not has_kb,
            })

    db.add(AuditLog(
        tenant_id=admin.tenant_id, user_id=admin.id,
        action="admin_view_diagnosis",
        detail={"session_id": session.id, "raw_included": raw_included},
    ))
    db.commit()

    notes = session.case_notes if isinstance(session.case_notes, dict) else {}
    session_diag = latest_usable_diag(db, session.id)
    # 状态卡除阶段外都是车主原话派生（vehicle 可能含 VIN，symptoms/checked/pending 是症状描述）：
    # 未授权只保留阶段字段，标题与车牌/VIN 同样不下发；下划线开头的内部标记不对外返回。
    return {
        "session": {
            "id": session.id,
            "title": session.title if raw_included else "（车主未授权）",
            "status": session.status,
            "channel": session.channel,
            "vehicle_id": session.vehicle_id,
            "outcome": (session_diag or {}).get("outcome", ""),
            "case_notes": (
                {k: v for k, v in notes.items() if not str(k).startswith("_")}
                if raw_included else {
                    key: notes[key] for key in ("stage", "stage_history") if key in notes
                }
            ),
            "created_at": _iso(session.created_at),
            "updated_at": _iso(session.updated_at),
            "stage": stage["stage"],
            "stage_history": stage["stage_history"],
            "stage_inferred": stage["stage_inferred"],
        },
        "owner": {
            "id": owner.id if owner else None,
            "username": (owner.display_name or owner.username) if owner else "",
            "privacy_share_admin": raw_included,
        },
        "vehicle": _vehicle_view(vehicle, raw_included),
        "messages": messages,
        "traces": traces,
        "evidence_map": evidence_map,
        "raw_included": raw_included,
        "counts": {
            "kb_hits": sum(1 for trace in traces if trace["kind"] == "kb"),
            "web_hits": sum(1 for trace in traces if trace["kind"] == "web"),
            "hypotheses": len(evidence_map),
            "linked_hypotheses": sum(1 for item in evidence_map if item["linked"]),
        },
    }
