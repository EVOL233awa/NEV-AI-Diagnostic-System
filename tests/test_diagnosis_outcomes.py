"""诊断结论 outcome 治理回归（2.3.0）。

覆盖两处已复现缺陷与统一口径：
- 工具耗尽仍无诊断时不得写 diag_json / 不得置 closed / 不得算有结论（改为独立非结论消息 + outcome=incomplete）；
- 臆造编号（E999）与纯网页证据不得计入假设关联率（只认当前会话真实知识库证据）；
- outcome 分类与 latest_usable_diag 语义；
- _merge_case_notes 的待办确认 / 排除 / 重新打开，且模型无法伪造人工复核。

说明：本文件测的是「模型流程与落库口径」，不评估诊断医学准确率。
"""
from __future__ import annotations

import asyncio
import json

import backend.core.agent.runner as runner_mod
from backend.core.agent.runner import AgentRunner
from backend.core.diagnosis import (
    classify_outcome,
    evidence_status,
    finalize_outcome,
    latest_usable_diag,
    with_outcome,
)
from backend.core.providers.llm import ToolCall
from backend.db.models import Message, RetrievalTrace, Session as ChatSession, User
from backend.rag.retrieve import RetrievedChunk


# ---------- 单元：证据判定与 outcome 分类 ----------


class TestEvidenceStatus:
    def test_kb_is_linked(self) -> None:
        assert evidence_status(["E1"], {"E1": "kb"}) == "linked"

    def test_web_only_is_pending(self) -> None:
        assert evidence_status(["E1"], {"E1": "web"}) == "web_pending"

    def test_fabricated_id_is_unlinked(self) -> None:
        # E999 不在会话证据里：臆造编号不得算关联
        assert evidence_status(["E999"], {"E1": "kb"}) == "unlinked"

    def test_mixed_kb_and_web_counts_as_linked(self) -> None:
        assert evidence_status(["E1", "E2"], {"E1": "web", "E2": "kb"}) == "linked"


class TestClassifyOutcome:
    def _diag(self, evidence, severity="yellow", pending=None):
        hyp = {"title": "假设"}
        if evidence is not None:
            hyp["evidence_ids"] = evidence
        return {
            "severity": severity, "summary": "x", "hypotheses": [hyp],
            "steps": [], "pending_checks": pending or [],
        }

    def test_no_kb_evidence_is_insufficient(self) -> None:
        assert classify_outcome(self._diag(["E999"]), {"E1": "kb"}) == "insufficient"
        assert classify_outcome(self._diag(["E1"]), {"E1": "web"}) == "insufficient"
        assert classify_outcome(self._diag(None), {}) == "insufficient"

    def test_kb_with_pending_or_warn_is_needs_visit(self) -> None:
        assert classify_outcome(self._diag(["E1"], "yellow"), {"E1": "kb"}) == "needs_visit"
        assert classify_outcome(
            self._diag(["E1"], "green", pending=["到店读 BMS"]), {"E1": "kb"}
        ) == "needs_visit"

    def test_kb_green_no_pending_is_preliminary(self) -> None:
        assert classify_outcome(self._diag(["E1"], "green"), {"E1": "kb"}) == "preliminary"

    def test_none_is_incomplete(self) -> None:
        assert classify_outcome(None, {}) == "incomplete"

    def test_not_judged_by_hypothesis_count(self) -> None:
        # 三个假设但都没有有效证据，仍是 insufficient，不因数量多就当有结论
        diag = {
            "severity": "yellow", "summary": "x",
            "hypotheses": [{"title": "a"}, {"title": "b", "evidence_ids": ["E999"]}, {"title": "c"}],
            "pending_checks": [],
        }
        assert classify_outcome(diag, {"E1": "kb"}) == "insufficient"


class TestFinalizeOutcome:
    def test_model_supplied_outcome_is_overwritten(self) -> None:
        # 模型可能试图伪造 reviewed（人工复核），最终一律按证据重算
        diag = {
            "severity": "yellow", "summary": "x",
            "hypotheses": [{"title": "a", "evidence_ids": ["E1"]}],
            "pending_checks": [], "outcome": "reviewed",
        }
        out = finalize_outcome(diag, {"E1": "kb"})
        assert out["outcome"] == "needs_visit"

    def test_with_outcome_marks_legacy(self) -> None:
        assert with_outcome({"severity": "yellow", "hypotheses": []})["outcome"] == "legacy"
        assert with_outcome({"severity": "yellow", "outcome": "preliminary"})["outcome"] == "preliminary"


# ---------- latest_usable_diag 语义 ----------


def _owner(db) -> User:
    return db.query(User).filter_by(username="user001").one()


def _session(db, title: str, notes: dict | None = None) -> ChatSession:
    owner = _owner(db)
    session = ChatSession(tenant_id=owner.tenant_id, user_id=owner.id, title=title, channel="owner",
                          case_notes=notes)
    db.add(session)
    db.commit()
    return session


def _diag_msg(db, session: ChatSession, outcome: str | None, evidence_ids: list[str] | None = None) -> Message:
    diag = {
        "severity": "yellow", "summary": "结论",
        "hypotheses": [{"title": "假设", "evidence_ids": evidence_ids or []}],
        "steps": [], "pending_checks": [],
    }
    if outcome is not None:
        diag["outcome"] = outcome
    row = Message(tenant_id=session.tenant_id, session_id=session.id, role="assistant",
                  content="结论", diag_json=diag)
    db.add(row)
    db.commit()
    return row


class TestLatestUsableDiag:
    def test_returns_latest_when_no_marker(self, db_session) -> None:
        session = _session(db_session, "usable-无标记")
        _diag_msg(db_session, session, outcome=None)  # 历史行无 outcome → legacy
        diag = latest_usable_diag(db_session, session.id)
        assert diag is not None and diag["outcome"] == "legacy"

    def test_incomplete_marker_hides_previous_conclusion(self, db_session) -> None:
        # 先有结论，后一轮工具耗尽未出结论：不得回退到失败前的旧结论
        session = _session(db_session, "usable-失败不回退")
        _diag_msg(db_session, session, outcome="needs_visit")
        session.case_notes = {"_diag": {"outcome": "incomplete", "message_id": 1}}
        db_session.commit()
        assert latest_usable_diag(db_session, session.id) is None

    def test_marker_points_to_conclusion(self, db_session) -> None:
        session = _session(db_session, "usable-标记指向")
        row = _diag_msg(db_session, session, outcome="preliminary")
        session.case_notes = {"_diag": {"outcome": "preliminary", "message_id": row.id}}
        db_session.commit()
        diag = latest_usable_diag(db_session, session.id)
        assert diag is not None and diag["outcome"] == "preliminary"


# ---------- _merge_case_notes：待办确认 / 排除 / 重开 / 防伪造人工复核 ----------


class TestMergeCaseNotes:
    def _runner(self) -> AgentRunner:
        return AgentRunner.__new__(AgentRunner)

    def test_confirm_pending_moves_to_checked(self) -> None:
        from types import SimpleNamespace

        session = SimpleNamespace(case_notes={"pending": ["读BMS", "查充电桩"], "checked": []})
        self._runner()._merge_case_notes(session, {"confirm_pending": ["读BMS"], "pending": ["查充电桩"]})
        assert "读BMS" not in session.case_notes["pending"]
        assert any("读BMS" in item and "模型" in item for item in session.case_notes["checked"])

    def test_exclude_then_reopen(self) -> None:
        from types import SimpleNamespace

        session = SimpleNamespace(case_notes={})
        runner = self._runner()
        runner._merge_case_notes(session, {"exclude": ["充电桩故障"]})
        assert session.case_notes["excluded"] == ["充电桩故障"]
        runner._merge_case_notes(session, {"reopen": True})
        assert session.case_notes["reopened"] is True
        assert "reopened_at" in session.case_notes

    def test_model_cannot_forge_human_review(self) -> None:
        from types import SimpleNamespace

        session = SimpleNamespace(case_notes={})
        self._runner()._merge_case_notes(session, {
            "reviewed": True, "human_reviewed": "张三", "verified_by": 9, "confirmed_by_human": True,
            "symptoms": ["续航下降"],
        })
        notes = session.case_notes
        for key in ("reviewed", "human_reviewed", "verified_by", "confirmed_by_human"):
            assert key not in notes
        assert notes["symptoms"] == ["续航下降"]


# ---------- Runner 集成：工具耗尽 / outcome 落库 ----------


class _FakeProvider:
    model = "fake-main"
    base_url = "https://api.deepseek.com"

    def __init__(self, rounds: list[dict]):
        self.rounds = rounds
        self.calls = 0

    async def chat_stream(self, messages, tools=None, **params):
        index = min(self.calls, len(self.rounds) - 1)
        self.calls += 1
        entry = self.rounds[index]
        if entry.get("content"):
            yield {"type": "delta", "content": entry["content"]}
        if entry.get("tool_calls"):
            calls = [
                ToolCall(id=f"call_{i}", name=c["name"], arguments=json.dumps(c["args"], ensure_ascii=False))
                for i, c in enumerate(entry["tool_calls"])
            ]
            yield {"type": "finish", "reason": "tool_calls", "tool_calls": calls, "usage": {}}
        else:
            yield {"type": "finish", "reason": "stop", "tool_calls": [], "usage": {}}


def _chunk(i: int) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=i, document_id=1, document_title="动力电池知识", category="battery",
        section_path="低温衰减", page_no=None, content=f"证据片段{i}", score=0.9, legs=["vec"],
    )


def _tool(name: str, args: dict, content: str | None = None) -> dict:
    entry: dict = {"tool_calls": [{"name": name, "args": args}]}
    if content:
        entry["content"] = content
    return entry


def _final(diag: dict) -> dict:
    body = "解释文字。\n```json\n" + json.dumps(diag, ensure_ascii=False) + "\n```"
    return {"content": body}


def _run(db, session, provider, user_content="电池低温"):
    events: list[tuple[str, dict]] = []

    async def emit(name: str, payload: dict) -> None:
        events.append((name, payload))

    result = asyncio.run(AgentRunner(provider=provider).run_turn(db, session, [], user_content, emit))
    return result, events


DIAG_E1 = {
    "severity": "yellow", "summary": "低温电池活性下降",
    "hypotheses": [{"title": "低温衰减", "evidence": ["E1"]}],
    "steps": ["读 BMS"], "pending_checks": ["到店读 BMS"],
}


class TestRunnerOutcomes:
    def _patch_search(self, monkeypatch, n=1):
        monkeypatch.setattr(
            "backend.rag.retrieve.search",
            lambda *a, **k: [_chunk(i) for i in range(1, n + 1)],
        )

    def test_tool_exhaustion_without_diagnosis_is_incomplete(self, db_session, monkeypatch) -> None:
        self._patch_search(monkeypatch)
        original = runner_mod.agent_param
        monkeypatch.setattr(
            runner_mod, "agent_param",
            lambda key: 2 if key == "max_tool_rounds" else original(key),
        )
        session = _session(db_session, "runner-耗尽无结论")
        provider = _FakeProvider([
            _tool("kb_search", {"query": "低温"}),
            _tool("kb_search", {"query": "续航"}),
            _tool("kb_search", {"query": "电池"}),
        ])
        result, events = _run(db_session, session, provider)
        assert result == "done"
        # 不写 diag_json、不置 closed、不发 diag_final
        last = db_session.query(Message).filter_by(session_id=session.id).order_by(Message.id.desc()).first()
        assert last is not None and last.diag_json is None
        db_session.expire_all()
        refreshed = db_session.get(ChatSession, session.id)
        assert refreshed.status == "active"
        assert (refreshed.case_notes or {})["_diag"]["outcome"] == "incomplete"
        assert latest_usable_diag(db_session, session.id) is None
        assert not any(name == "diag_final" for name, _ in events)

    def test_normal_conclusion_writes_outcome(self, db_session, monkeypatch) -> None:
        self._patch_search(monkeypatch, n=1)
        session = _session(db_session, "runner-正常结论")
        provider = _FakeProvider([
            _tool("kb_search", {"query": "低温"}),
            _final(DIAG_E1),
        ])
        result, events = _run(db_session, session, provider)
        assert result == "done"
        diag_events = [payload for name, payload in events if name == "diag_final"]
        assert diag_events and diag_events[0]["outcome"] == "needs_visit"
        db_session.expire_all()
        refreshed = db_session.get(ChatSession, session.id)
        assert refreshed.status == "closed"
        usable = latest_usable_diag(db_session, session.id)
        assert usable is not None and usable["outcome"] == "needs_visit"

    def test_insufficient_when_only_fabricated_evidence(self, db_session, monkeypatch) -> None:
        self._patch_search(monkeypatch, n=1)
        session = _session(db_session, "runner-臆造证据")
        diag = {
            "severity": "yellow", "summary": "疑似",
            "hypotheses": [{"title": "臆造", "evidence": ["E999"]}],
            "steps": [], "pending_checks": [],
        }
        provider = _FakeProvider([_tool("kb_search", {"query": "低温"}), _final(diag)])
        result, events = _run(db_session, session, provider)
        assert result == "done"
        diag_events = [payload for name, payload in events if name == "diag_final"]
        assert diag_events and diag_events[0]["outcome"] == "insufficient"


# ---------- 管理员概览：关联率只认真实知识库证据 ----------


class TestOverviewLinkRate:
    def _session_with_diag(self, db, title, evidence_ids, trace_kind=None):
        owner = _owner(db)
        session = ChatSession(tenant_id=owner.tenant_id, user_id=owner.id, title=title, channel="owner")
        db.add(session)
        db.flush()
        msg = Message(
            tenant_id=owner.tenant_id, session_id=session.id, role="assistant", content="结论",
            diag_json={
                "severity": "yellow", "summary": title,
                "hypotheses": [{"title": "假设", "evidence_ids": evidence_ids}],
                "steps": [], "pending_checks": [],
            },
        )
        db.add(msg)
        db.flush()
        if trace_kind is not None:
            for idx, key in enumerate(evidence_ids):
                db.add(RetrievalTrace(
                    tenant_id=owner.tenant_id, session_id=session.id, message_id=msg.id,
                    evidence_key=key, kind=trace_kind, query="q", provider="kb", rank=idx + 1,
                    title="t", score=0.8, snippet="s",
                ))
        db.commit()
        return session

    def test_fabricated_and_web_not_counted(self, client, db_session, admin_headers) -> None:
        before = client.get("/api/admin/diagnosis/overview", headers=admin_headers).json()
        self._session_with_diag(db_session, "关联率-kb", ["E1"], trace_kind="kb")
        self._session_with_diag(db_session, "关联率-臆造", ["E999"], trace_kind=None)
        self._session_with_diag(db_session, "关联率-网页", ["E1"], trace_kind="web")
        after = client.get("/api/admin/diagnosis/overview", headers=admin_headers).json()
        assert after["hypotheses_total"] - before["hypotheses_total"] == 3
        # 只有 kb 证据那 1 条计入关联；E999 与纯网页都不算
        assert after["hypotheses_linked"] - before["hypotheses_linked"] == 1
        assert after["hypotheses_web_pending"] - before["hypotheses_web_pending"] == 1

    def test_incomplete_session_not_counted_as_conclusion(self, client, db_session, admin_headers) -> None:
        before = client.get("/api/admin/diagnosis/overview", headers=admin_headers).json()
        owner = _owner(db_session)
        session = ChatSession(tenant_id=owner.tenant_id, user_id=owner.id, title="关联率-未完成", channel="owner",
                              case_notes={"_diag": {"outcome": "incomplete", "message_id": None}})
        db_session.add(session)
        db_session.flush()
        db_session.add(Message(
            tenant_id=owner.tenant_id, session_id=session.id, role="assistant", content="旧结论",
            diag_json={"severity": "yellow", "summary": "旧", "hypotheses": [{"title": "h", "evidence_ids": ["E1"]}],
                       "steps": [], "pending_checks": []},
        ))
        db_session.commit()
        after = client.get("/api/admin/diagnosis/overview", headers=admin_headers).json()
        assert after["conclusion_sessions"] == before["conclusion_sessions"]
        assert after["hypotheses_total"] == before["hypotheses_total"]
