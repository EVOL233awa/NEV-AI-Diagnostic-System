"""诊断结论质控核心：outcome 分类、有效证据判定、latest_usable_diag 统一入口。

本模块是「有效诊断」唯一口径，供三处复用：

- runner：写入结论时用 :func:`finalize_outcome` 计算并落库 outcome；
- 管理员质控 / 统计看板：用 :func:`latest_usable_diags` 取每会话当前有效结论，
  用 :func:`evidence_status` 判定假设是否被「当前会话」的有效知识库证据支撑；
- 预约 / 案例等其他组：用 :func:`latest_usable_diag` 取会话当前可用的结构化结论，
  避免读到「最近一次失败（outcome=incomplete）之前的旧结果」。

口径要点（对齐 2.3.0 诊断结论治理）：

1. 证据编号（E1/E2…）是**会话级**单调递增的，一次 ask_user 续答/下一轮仍可回引上一轮
   的证据，故有效证据必须按整段会话汇总，允许跨轮（:func:`session_evidence`）。
2. 「关联到有效证据」只认落库在 retrieval_traces 里的真实命中，且必须含**知识库(kb)**证据。
   - 模型臆造的编号（如 E999，库里无对应 trace）不能算关联——这正是「虚假证据贡献关联率」的根因；
   - 纯网页(web)证据属不可信外部数据，只算「待确认」，不算有效支撑。
3. outcome 由证据充分性与是否需到店决定，**不按假设数量**简单判定。
"""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Message, RetrievalTrace, Session as ChatSession

# diag_json.outcome 合法取值（legacy = 2.3.0 之前写入、无 outcome 字段的历史行）
OUTCOMES = ("preliminary", "needs_visit", "insufficient", "incomplete", "reviewed", "legacy")

# latest_usable_diag 仍可返回给调用方的 outcome（incomplete 表示最近一次没有产出结论）
_USABLE_OUTCOMES = frozenset({"preliminary", "needs_visit", "insufficient", "reviewed", "legacy"})

# 证据状态
EVIDENCE_LINKED = "linked"          # 至少一条真实知识库证据支撑
EVIDENCE_WEB_PENDING = "web_pending"  # 仅网页证据，需人工确认
EVIDENCE_UNLINKED = "unlinked"      # 无有效编号 / 编号不在会话证据里

_EVIDENCE_KEY_RE = re.compile(r"^E\d{1,3}$")


def _evidence_ids(value: object) -> list[str]:
    """从 evidence_ids / evidence 字段取值，只保留形如 E12 的合法编号（去重保序）。"""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    ids: list[str] = []
    for item in value:
        key = str(item or "").strip().upper()
        if _EVIDENCE_KEY_RE.match(key) and key not in ids:
            ids.append(key)
    return ids


def _hypothesis_ids(hypothesis: dict) -> list[str]:
    return _evidence_ids(
        hypothesis.get("evidence_ids") if hypothesis.get("evidence_ids") is not None
        else hypothesis.get("evidence")
    )


def session_evidence(db: Session, session_id: int) -> dict[str, str]:
    """会话内所有检索证据的编号→类型（kb/web）映射，跨轮汇总。

    证据编号会话级单调递增，一段会话里 E1 属于第一轮、E3 可能来自 ask_user 续答后的
    检索；判定假设是否有有效证据时必须整体看，不能只看最后一次工具结果。
    """
    rows = db.execute(
        select(RetrievalTrace.evidence_key, RetrievalTrace.kind).where(
            RetrievalTrace.session_id == session_id
        )
    ).all()
    out: dict[str, str] = {}
    for key, kind in rows:
        if not isinstance(key, str) or not key:
            continue
        normalized = (kind or "kb").strip().lower() or "kb"
        # 同一编号若既有 kb 又有 web 记录，保留更可信的 kb
        if out.get(key) == "kb":
            continue
        out[key] = normalized
    return out


def evidence_status(evidence_ids: object, evidence_map: dict[str, str]) -> str:
    """单条假设的证据状态：linked（含知识库）/ web_pending（仅网页）/ unlinked（无效）。"""
    ids = _evidence_ids(evidence_ids)
    kinds = [evidence_map[key] for key in ids if key in evidence_map]
    if any(kind == "kb" for kind in kinds):
        return EVIDENCE_LINKED
    if any(kind == "web" for kind in kinds):
        return EVIDENCE_WEB_PENDING
    return EVIDENCE_UNLINKED


def hypothesis_evidence_statuses(diag: object, evidence_map: dict[str, str]) -> list[str]:
    if not isinstance(diag, dict):
        return []
    statuses: list[str] = []
    for hypothesis in diag.get("hypotheses") or []:
        if isinstance(hypothesis, dict):
            statuses.append(evidence_status(_hypothesis_ids(hypothesis), evidence_map))
    return statuses


def classify_outcome(diag: object, evidence_map: dict[str, str]) -> str:
    """结构化结论的 outcome：按证据充分性与是否需到店判定，不按假设数量。

    - 无任何知识库有效证据（空假设 / 仅网页 / 臆造编号）→ insufficient（证据不足待确认）
    - 有知识库证据但仍有待确认项或严重度需检查（yellow/red）→ needs_visit
    - 有知识库证据且无需进一步确认（green）→ preliminary
    reviewed 只能由人工复核流程设置，模型输出一律经 :func:`finalize_outcome` 覆盖。
    """
    if not isinstance(diag, dict):
        return "incomplete"
    statuses = hypothesis_evidence_statuses(diag, evidence_map)
    if EVIDENCE_LINKED not in statuses:
        return "insufficient"
    pending = [
        item for item in (diag.get("pending_checks") or [])
        if isinstance(item, str) and item.strip()
    ]
    severity = diag.get("severity")
    if pending or severity in ("yellow", "red"):
        return "needs_visit"
    return "preliminary"


def finalize_outcome(diag: dict, evidence_map: dict[str, str]) -> dict:
    """写库前计算 outcome；模型自带的 outcome（可能伪造 reviewed）一律丢弃后重算。"""
    result = dict(diag)
    result.pop("outcome", None)
    result["outcome"] = classify_outcome(result, evidence_map)
    return result


def is_legacy_diag(diag: object) -> bool:
    return not (isinstance(diag, dict) and diag.get("outcome") in OUTCOMES)


def with_outcome(diag: object) -> dict:
    """读取侧补齐 outcome：历史行无 outcome 字段 → legacy；已知合法值原样保留。"""
    from backend.core.agent.runner import normalize_diag

    normalized = normalize_diag(diag) if isinstance(diag, dict) else normalize_diag(None)
    if not isinstance(diag, dict) or diag.get("outcome") not in OUTCOMES:
        normalized["outcome"] = "legacy"
    else:
        normalized["outcome"] = diag["outcome"]
    return normalized


def get_diag_marker(notes: object) -> dict | None:
    """读取 case_notes 内 runner 记录的内部诊断状态标记（仅供本模块与 runner 使用）。"""
    if isinstance(notes, dict):
        marker = notes.get("_diag")
        if isinstance(marker, dict):
            return marker
    return None


def with_diag_marker(notes: object, outcome: str, message_id: int | None) -> dict:
    """写入/更新内部诊断状态标记：记录最近一次落定的 outcome 与对应消息 id。

    该键以下划线开头，属内部状态，不进入模型上下文、也不接受模型通过 update_case_notes 写入。
    """
    result = dict(notes or {})
    result["_diag"] = {
        "outcome": outcome if outcome in OUTCOMES else "legacy",
        "message_id": message_id,
        "at": datetime.now().isoformat(timespec="seconds"),
    }
    return result


def latest_usable_diag(db: Session, session_id: int) -> dict | None:
    """会话当前可用的结构化诊断（含 outcome），无可用时返回 None。

    语义：
    - 最近一次落定 outcome=incomplete（工具耗尽仍未产出结论）→ 返回 None，
      **不回退到失败前的旧结论**；
    - 否则返回当前最新的一条结构化诊断（历史无标记时按最后一条 diag_json 兜底）；
    - 返回值带 outcome 字段，调用方可按 outcome 决定是否可用（如案例沉淀应排除 insufficient）。
    """
    session = db.get(ChatSession, session_id)
    if session is None:
        return None
    marker = get_diag_marker(session.case_notes)
    if marker is not None and marker.get("outcome") == "incomplete":
        return None
    message_id = marker.get("message_id") if marker else None
    if isinstance(message_id, int):
        message = db.get(Message, message_id)
        if message is not None and isinstance(message.diag_json, dict):
            return with_outcome(message.diag_json)
    row = db.execute(
        select(Message.diag_json)
        .where(Message.session_id == session_id, Message.diag_json.is_not(None))
        .order_by(Message.id.desc())
        .limit(1)
    ).scalar()
    return with_outcome(row) if isinstance(row, dict) else None


def latest_usable_diags(db: Session, session_ids: list[int]) -> dict[int, dict]:
    """批量版 latest_usable_diag：返回 {session_id: 归一化诊断}，已剔除 incomplete 会话。"""
    if not session_ids:
        return {}
    session_rows = db.execute(
        select(ChatSession.id, ChatSession.case_notes).where(ChatSession.id.in_(session_ids))
    ).all()
    markers = {int(sid): get_diag_marker(notes) for sid, notes in session_rows}

    diag_rows = db.execute(
        select(Message.session_id, Message.diag_json)
        .where(Message.session_id.in_(session_ids), Message.diag_json.is_not(None))
        .order_by(Message.id)
    ).all()
    latest: dict[int, dict] = {}
    for session_id, diag in diag_rows:
        if isinstance(diag, dict):
            latest[int(session_id)] = diag

    result: dict[int, dict] = {}
    for session_id in session_ids:
        marker = markers.get(session_id)
        if marker is not None and marker.get("outcome") == "incomplete":
            continue
        diag = latest.get(session_id)
        if diag is None:
            continue
        result[session_id] = with_outcome(diag)
    return result


def link_stats(db: Session, diags: dict[int, dict]) -> tuple[int, int, int]:
    """统计假设总数 / 有效关联数（含知识库证据）/ 仅网页待确认数。

    有效关联只认会话内真实知识库证据；臆造编号(E999)与纯网页均不计入关联。
    """
    total = 0
    linked = 0
    web_pending = 0
    for session_id, diag in diags.items():
        evidence_map = session_evidence(db, session_id)
        for status in hypothesis_evidence_statuses(diag, evidence_map):
            total += 1
            if status == EVIDENCE_LINKED:
                linked += 1
            elif status == EVIDENCE_WEB_PENDING:
                web_pending += 1
    return total, linked, web_pending
