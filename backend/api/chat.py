"""诊断会话路由：会话 CRUD + 流式对话（SSE）+ ask_user 离线续答。"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime
from typing import Annotated, AsyncIterator, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.api.deps import CurrentUser, DbSession
from backend.core.agent.extractor import extract_case_notes, generate_session_title
from backend.core.agent.runner import AgentRunner, public_diag
from backend.core.triage import (
    TriageResult,
    assess as assess_triage,
    clarify_for,
    danger_category,
    emergency_for,
    unresolved,
)
from backend.db.base import SessionLocal
from backend.db.models import Message, OwnerVehicle, Session as ChatSession, VehicleProfile

router = APIRouter(prefix="/api/chat", tags=["chat"])
logger = logging.getLogger(__name__)

# 历史里工具结果全文保留的最近轮数（当轮全文 + 2 轮后历史瘦身）
SLIM_TOOL_ROUNDS = 2

# 独立安全事件：用现有 messages 表存一条 role=safety 的记录（不改 DB 模型）。
# 结构化分流信息放在 tool_calls JSON 里，正文放标题，刷新后由 list_messages 还原。
SAFETY_ROLE = "safety"


class CreateSessionIn(BaseModel):
    title: str = Field(default="新诊断会话", max_length=128)


class SendIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


class AnswerItem(BaseModel):
    """ask_user 续答单项：id 对应 pending_questions 里的问题编号，value 是车主输入。

    长度上限是成本边界：value 直接拼进模型 prompt 并落库，不限长会被用来放大
    token 消耗与库体积（搜索/ASR 限额不覆盖这个入口）。
    """

    id: str = Field(max_length=64)
    value: str = Field(default="", max_length=2000)


class AnswerIn(BaseModel):
    answers: list[AnswerItem] = Field(min_length=1, max_length=10)


def _get_session(db: DbSession, session_id: int, user: CurrentUser) -> ChatSession:
    session = db.get(ChatSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    return session


def _record_safety_event(db: DbSession, session: ChatSession, triage: TriageResult, trigger: str) -> None:
    """落一条独立安全事件（role=safety），不改 DB 模型。"""
    payload = dict(triage.to_dict())
    payload["status"] = "active" if triage.level == "emergency" else "clarify"
    payload["trigger"] = (trigger or "")[:500]
    payload["at"] = datetime.now().isoformat(timespec="seconds")
    db.add(
        Message(
            tenant_id=session.tenant_id,
            session_id=session.id,
            role=SAFETY_ROLE,
            content=triage.title,
            tool_calls=[payload],
        )
    )
    session.updated_at = datetime.now()
    db.commit()


def _latest_safety_event(db: DbSession, session: ChatSession) -> Message | None:
    return db.execute(
        select(Message)
        .where(Message.session_id == session.id, Message.role == SAFETY_ROLE)
        .order_by(Message.id.desc())
        .limit(1)
    ).scalar()


def _active_safety(db: DbSession, session: ChatSession) -> Message | None:
    """最近一条仍然未决的安全事件（active/clarify）；已更正的不算。"""
    row = _latest_safety_event(db, session)
    if row is None or not row.tool_calls:
        return None
    if row.tool_calls[0].get("status") in ("active", "clarify"):
        return row
    return None


# 只有明确的否定 / 误报 / 历史处置才允许解除暂停；「还能开吗」「是」这类追问不算。
_RESOLUTION_CUES = (
    "已经安全", "已安全", "安全了", "没事了", "已处理", "处理好了", "已恢复", "恢复正常",
    "危险解除", "已撤离", "已经离开", "已经没有危险", "没有危险了", "没问题了", "不要紧",
    "已经不冒烟", "已经没冒烟", "已经不起火", "已经没起火",
)
_ANSWER_NEGATIVE = (
    "否", "没有", "不是", "没", "不", "无", "没了", "不再", "安全了", "没事", "已经好了",
)
_ANSWER_AFFIRMATIVE = (
    "是", "有", "对", "嗯", "是的", "有的", "还在", "正在", "在冒", "还有", "确实", "没错", "在",
)
_ANSWER_UNCERTAIN = (
    "不确定", "不太确定", "不知道", "不清楚", "不记得", "可能", "好像", "记不清",
    "没注意", "说不好", "也许", "说不上",
)


def _is_explicit_resolution(text: str, triage: TriageResult) -> bool:
    if triage.is_correction:
        return True
    if triage.level == "normal" and triage.reason == "negation":
        return True
    return any(cue in (text or "") for cue in _RESOLUTION_CUES)


def _answer_kind(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return "other"
    if any(cue in v for cue in _ANSWER_UNCERTAIN):
        return "uncertain"
    if any(cue in v for cue in _ANSWER_NEGATIVE):
        return "negative"
    if any(cue in v for cue in _ANSWER_AFFIRMATIVE):
        return "affirmative"
    return "other"


def _triage_answers(
    pending_ids: dict,
    answers: list[AnswerItem],
) -> tuple[TriageResult | None, bool]:
    """续答分流：结合问题语境判断「是/否」。

    返回 (需要拦截的分流结果, 是否已明确否定全部危险问题)。
    危险问题被肯定 → 紧急；不确定/含糊 → 待确认；全部否定 → 可解除暂停。
    """
    affirmative_cat: str | None = None
    uncertain_cat: str | None = None
    danger_questions = 0
    negative_answers = 0
    for a in answers:
        value = (a.value or "").strip()
        direct = assess_triage(value)
        if direct.level in ("emergency", "clarify"):
            return direct, False
        q = pending_ids.get(a.id)
        qtext = q.get("question", "") if isinstance(q, dict) else ""
        qcat = danger_category(qtext)
        if not qcat:
            continue
        danger_questions += 1
        kind = _answer_kind(value)
        if kind == "negative":
            negative_answers += 1
        elif kind == "affirmative":
            affirmative_cat = affirmative_cat or qcat
        else:
            uncertain_cat = uncertain_cat or qcat
    if affirmative_cat:
        return emergency_for(affirmative_cat), False
    if uncertain_cat:
        return clarify_for(uncertain_cat), False
    return None, danger_questions > 0 and negative_answers == danger_questions


def _clear_active_safety(db: DbSession, session: ChatSession) -> None:
    """车主明确否定/更正后，把最近一条未决安全事件标记为已更正（可更正、可重复）。"""
    row = _latest_safety_event(db, session)
    if row is None or not row.tool_calls:
        return
    payload = dict(row.tool_calls[0])
    if payload.get("status") in ("active", "clarify"):
        payload["status"] = "corrected"
        payload["corrected_at"] = datetime.now().isoformat(timespec="seconds")
        row.tool_calls = [payload]
        db.add(row)
        db.commit()


def _safety_response(triage: TriageResult) -> StreamingResponse:
    """紧急/澄清分流的事件流：不触碰模型与待回答问题。"""
    body = dict(triage.to_dict())
    body["status"] = "active" if triage.level == "emergency" else "clarify"
    payload = json.dumps(body, ensure_ascii=False)

    async def _gen() -> AsyncIterator[str]:
        yield f"event: safety\ndata: {payload}\n\n"
        yield "event: done\ndata: {}\n\n"
        yield 'event: stream_end\ndata: {"status": "safety"}\n\n'

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def build_history(db: DbSession, session: ChatSession) -> list[dict]:
    """messages 表 → OpenAI 消息序列。

    工具结果按 tool_call_id 与 assistant.tool_calls 严格配对重放（超过 2 轮的
    检索结果瘦身为一行摘要；ask_user 的车主回答不瘦身——那是诊断事实，丢了压缩也补不回）。
    模型端要求每个 tool_call 都有配对的 tool 消息：用户跳过提问直接发新消息、ask_user
    超限、同批并行调用未执行、中途异常等留下的无响应调用一律补合成存根，
    否则下一轮请求会被 API 以 400 拒收。
    每条带 "_id" 内部键供压缩边界定位（发送前由 compressor._strip_internal 剥除；
    合成行沿用所属 assistant 的 _id，保证压缩边界不拆散配对）。
    """
    rows = db.execute(
        select(Message).where(Message.session_id == session.id).order_by(Message.id)
    ).scalars().all()
    tool_results = {
        m.tool_call_id: m.content
        for m in rows
        if m.role == "tool" and m.tool_call_id
    }
    history: list[dict] = []
    tool_round = 0
    for m in rows:
        if m.role == "user":
            history.append({"_id": m.id, "role": "user", "content": m.content})
        elif m.role == "assistant":
            calls = m.tool_calls or []
            if calls:
                # ask_user 的调用同样重放：OpenAI 格式要求后续 tool 消息有配对的 assistant tool_calls
                tool_round += 1
                history.append(
                    {
                        "_id": m.id,
                        "role": "assistant",
                        "content": m.content,
                        "tool_calls": [
                            {"id": c["id"], "type": "function",
                             "function": {"name": c["name"], "arguments": c["arguments"]}}
                            for c in calls
                        ],
                    }
                )
                for c in calls:
                    content = tool_results.get(c["id"])
                    if content is None:
                        content = "（该调用未执行或未回答，用户已跳过）"
                    elif tool_round > SLIM_TOOL_ROUNDS and c.get("name") != "ask_user":
                        content = "（已查证并引用，原文已瘦身）"
                    history.append({"_id": m.id, "role": "tool", "tool_call_id": c["id"], "content": content})
            elif m.content:
                history.append({"_id": m.id, "role": "assistant", "content": m.content})
        # role == "tool"：已按 tool_call_id 并入上方 assistant 的配对输出，不再单独重放
    return history


@router.post("/sessions")
def create_session(body: CreateSessionIn, user: CurrentUser, db: DbSession) -> dict:
    # 新会话自动绑定车主默认车辆（按车归档，历史诊断跨会话可查）
    default_vehicle_id = db.execute(
        select(OwnerVehicle.vehicle_id)
        .where(OwnerVehicle.owner_id == user.id, OwnerVehicle.is_default.is_(True))
        .limit(1)
    ).scalar()
    # channel 决定案例沉淀的隐私门槛：店员/管理员自建的店内诊断不含车主原文，
    # 写死 owner 会让「店员自建诊断 → 沉淀案例」必然撞上已完成工单/车主授权校验
    session = ChatSession(
        tenant_id=user.tenant_id, user_id=user.id, title=body.title,
        channel="owner" if user.role == "owner" else "staff",
        vehicle_id=default_vehicle_id,
    )
    db.add(session)
    db.commit()
    return {"id": session.id, "title": session.title}


@router.get("/sessions")
def list_sessions(user: CurrentUser, db: DbSession) -> dict:
    rows = db.execute(
        select(ChatSession, VehicleProfile)
        .outerjoin(VehicleProfile, ChatSession.vehicle_id == VehicleProfile.id)
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc())
        .limit(50)
    ).all()
    return {
        "sessions": [
            {
                "id": s.id,
                "title": s.title,
                "status": s.status,
                "has_pending": bool(s.pending_questions),
                "vehicle": {
                    "id": v.id,
                    "brand": v.brand,
                    "model_name": v.model_name,
                    "plate_no": v.plate_no or "",
                    "mileage": v.mileage,
                } if v else None,
            }
            for s, v in rows
        ]
    }


@router.get("/sessions/{session_id}/messages")
def list_messages(session_id: int, user: CurrentUser, db: DbSession) -> dict:
    """历史消息回放：assistant 条目附带 tools 轨迹（工具调用+结果摘要），
    前端重开会话时才能还原查证时间线。ask_user 由前端渲染为提问卡片，不进轨迹。
    """
    session = _get_session(db, session_id, user)
    rows = db.execute(
        select(Message).where(Message.session_id == session.id).order_by(Message.id)
    ).scalars().all()
    tool_results = {
        m.tool_call_id: m.content
        for m in rows
        if m.role == "tool" and m.tool_call_id
    }

    def _traces(calls: list[dict] | None) -> list[dict]:
        return [
            {
                "name": c.get("name", ""),
                "arguments": c.get("arguments", ""),
                # 结果只回传前 200 字（前端只用完成态做展示），整段结果留库
                "result": (tool_results.get(c.get("id", "")) or "")[:200],
            }
            for c in (calls or [])
            if c.get("name") != "ask_user"
        ]

    messages: list[dict] = []
    pending_traces: list[dict] = []

    def _flush() -> None:
        # 纯工具轮（正文为空）也要回传轨迹，否则重开后查证过程消失
        if pending_traces:
            messages.append({"id": 0, "role": "assistant", "content": "", "diag": None, "tools": list(pending_traces)})
            pending_traces.clear()

    for m in rows:
        if m.role == "user":
            _flush()
            if m.content:
                messages.append({"id": m.id, "role": "user", "content": m.content, "diag": None, "tools": []})
        elif m.role == "assistant":
            pending_traces.extend(_traces(m.tool_calls))
            if m.content or m.diag_json:
                messages.append({
                    "id": m.id,
                    "role": "assistant",
                    "content": m.content,
                    # 车主/店员接口不暴露内部证据编号；管理员走 /api/admin/diagnosis
                    "diag": public_diag(m.diag_json) if isinstance(m.diag_json, dict) else None,
                    "tools": list(pending_traces),
                })
                pending_traces.clear()
        elif m.role == SAFETY_ROLE:
            _flush()
            payload = dict(m.tool_calls[0]) if m.tool_calls else {}
            messages.append({
                "id": m.id,
                "role": SAFETY_ROLE,
                "content": m.content,
                "diag": None,
                "tools": [],
                "safety": payload,
            })
    _flush()
    return {"messages": messages, "pending_questions": session.pending_questions}


def _spawn_case_notes_extraction(session_id: int, content: str) -> None:
    """新会话首条描述 → 小模型异步抽取状态卡初稿（不阻塞主对话，失败留空）。

    v2.1.0 起走主模型（辅助 key 优先），失败留空、不阻塞主对话。
    """

    async def _run() -> None:
        notes = await extract_case_notes(content)
        if not notes:
            return
        db = SessionLocal()
        try:
            session = db.get(ChatSession, session_id)
            if session is not None and not session.case_notes:
                session.case_notes = notes
                db.commit()
        finally:
            db.close()

    asyncio.create_task(_run())


def _spawn_title_generation(session_id: int, content: str) -> None:
    """新会话首条描述 → 小模型异步生成会话标题。

    只覆盖默认标题「新诊断会话」；用户建会话时自定义的名字不覆盖。失败静默保留原标题。
    """

    async def _run() -> None:
        db = SessionLocal()
        try:
            session = db.get(ChatSession, session_id)
            if session is None or session.title != "新诊断会话":
                return
        finally:
            db.close()
        title = await generate_session_title(content)
        if not title:
            return
        db = SessionLocal()
        try:
            session = db.get(ChatSession, session_id)
            # 双检：等待模型期间用户可能已手动改名，不再覆盖
            if session is not None and session.title == "新诊断会话":
                session.title = title
                db.commit()
        finally:
            db.close()

    asyncio.create_task(_run())


@router.post("/sessions/{session_id}/safety")
def record_safety(session_id: int, body: SendIn, user: CurrentUser, db: DbSession) -> dict:
    session = _get_session(db, session_id, user)
    triage = assess_triage(body.content)
    if triage.level == "normal":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "未识别到需要记录的安全事件")
    _record_safety_event(db, session, triage, body.content)
    return {"level": triage.level}


@router.post("/sessions/{session_id}/safety/correct")
def correct_safety(session_id: int, user: CurrentUser, db: DbSession) -> dict:
    session = _get_session(db, session_id, user)
    _clear_active_safety(db, session)
    return {"status": "corrected"}


@router.post("/sessions/{session_id}/send")
async def send_message(session_id: int, body: SendIn, user: CurrentUser, db: DbSession) -> StreamingResponse:
    session = _get_session(db, session_id, user)
    # 任何模型调用之前先分流：当前危险或语境不清直接给安全提示，暂停常规问诊
    triage = assess_triage(body.content)
    if triage.level in ("emergency", "clarify"):
        _record_safety_event(db, session, triage, body.content)
        return _safety_response(triage)
    # 已有未决安全事件时，只有明确的否定/误报/历史处置才继续；「还能开吗」等追问保持暂停
    active = _active_safety(db, session)
    if active is not None:
        if _is_explicit_resolution(body.content, triage):
            _clear_active_safety(db, session)
        else:
            category = active.tool_calls[0].get("category", "normal") if active.tool_calls else "normal"
            return _safety_response(unresolved(str(category)))
    first_user_message = not db.execute(
        select(Message.id)
        .where(Message.session_id == session.id, Message.role == "user")
        .limit(1)
    ).scalar()
    if first_user_message and not session.case_notes:
        _spawn_case_notes_extraction(session.id, body.content)
    if first_user_message:
        _spawn_title_generation(session.id, body.content)
    history = build_history(db, session)
    return StreamingResponse(
        _stream_turn(db, session, history, body.content, None),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/sessions/{session_id}/answers")
async def answer_questions(session_id: int, body: AnswerIn, user: CurrentUser, db: DbSession) -> StreamingResponse:
    """ask_user 离线续答：回答作为工具结果回填，Agent 循环继续出结论。"""
    session = _get_session(db, session_id, user)
    pending = session.pending_questions
    if not pending:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "当前没有待回答的问题")

    pending_ids = {p.get("id"): p for p in pending if isinstance(p, dict)}
    if len({a.id for a in body.answers}) != len(body.answers):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "回答重复")
    # 续答同样在调用模型前分流：结合问题语境判断「是/否」，紧急/澄清时保留待回答问题
    combined_answers = " ".join(a.value for a in body.answers if a.value)
    triage, resolved = _triage_answers(pending_ids, body.answers)
    if triage is not None:
        _record_safety_event(db, session, triage, combined_answers)
        return _safety_response(triage)
    active = _active_safety(db, session)
    if active is not None:
        if resolved:
            _clear_active_safety(db, session)
        else:
            category = active.tool_calls[0].get("category", "normal") if active.tool_calls else "normal"
            return _safety_response(unresolved(str(category)))
    lines = []
    for a in body.answers:
        q = pending_ids.get(a.id)
        if q is None:
            continue
        lines.append(f"- {q.get('question', a.id)}：{a.value}")
    if not lines:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "回答与问题不匹配")
    tool_text = "车主已补充回答：\n" + "\n".join(lines) + "\n请结合这些信息继续诊断。"

    # 找到挂起的 ask_user 调用 id（最近一条含 ask_user 的 assistant 消息）
    ask_msg = db.execute(
        select(Message)
        .where(Message.session_id == session.id, Message.role == "assistant")
        .order_by(Message.id.desc())
        .limit(10)
    ).scalars().all()
    tool_call_id = ""
    for m in ask_msg:
        for c in m.tool_calls or []:
            if c.get("name") == "ask_user":
                tool_call_id = c["id"]
                break
        if tool_call_id:
            break
    if not tool_call_id:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "找不到挂起的提问调用")

    session.pending_questions = None
    db.add(Message(tenant_id=session.tenant_id, session_id=session.id, role="tool",
                   content=tool_text, tool_call_id=tool_call_id))
    # 续答也是新消息：updated_at 不刷新会让会话沉在列表底部
    session.updated_at = datetime.now()
    db.commit()

    history = build_history(db, session)
    return StreamingResponse(
        _stream_turn(db, session, history, None, None),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _stream_turn(
    db: DbSession,
    session: ChatSession,
    history: list[dict],
    user_content: str | None,
    prefill: list[dict] | None,
) -> AsyncIterator[str]:
    """把 AgentRunner 的事件经队列桥接为 SSE 字节流。"""
    queue: asyncio.Queue = asyncio.Queue()
    runner = AgentRunner()

    async def emit(event: str, payload: dict) -> None:
        await queue.put((event, payload))

    async def run() -> None:
        try:
            final = await runner.run_turn(db, session, history, user_content, emit)
            await queue.put(("stream_end", {"status": final}))
        except Exception:  # noqa: BLE001  兜底转 SSE 错误事件
            # 完整堆栈只进服务端日志；客户端拿编号便于支持定位，不回传内部异常文本
            request_id = uuid.uuid4().hex[:8]
            logger.exception(
                "对话流处理失败 request_id=%s session_id=%s", request_id, session.id
            )
            await queue.put(("error", {
                "message": f"服务内部错误，请稍后重试（编号 {request_id}）",
            }))
            await queue.put(("stream_end", {"status": "error"}))

    task = asyncio.create_task(run())
    try:
        while True:
            event, payload = await queue.get()
            if event == "stream_end":
                yield f"event: stream_end\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                break
            yield f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
    finally:
        task.cancel()
