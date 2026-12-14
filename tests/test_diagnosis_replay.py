"""独立诊断回放测试：用离线多轮脚本驱动 AgentRunner，回归「模型流程」而非诊断准确率。

数据源：tests/replay/diagnosis_replay_samples.jsonl（>=100 条多轮脚本，覆盖
知识库/故障码/网页/臆造证据/问诊续答/工具耗尽/多轮更新/状态卡排除与待办确认等路径）。

回放全部离线：kb_search / dtc_lookup / web_search 的底层取数被替换为确定性桩，
不触网、不调用任何真实模型。每条脚本的 expect 描述期望的落库口径：
会话状态、是否有可用结论、outcome、最后一轮是否下发 diag_final，以及状态卡排除/确认项。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

import backend.core.agent.runner as runner_mod
from backend.api.chat import build_history
from backend.core.agent.runner import AgentRunner
from backend.core.diagnosis import latest_usable_diag
from backend.core.providers.llm import ToolCall
from backend.core.providers.search.base import SearchHit
from backend.db.models import Message, Session as ChatSession, User
from backend.rag.retrieve import RetrievedChunk

SAMPLE_PATH = Path(__file__).resolve().parent / "replay" / "diagnosis_replay_samples.jsonl"


def _load_scenarios() -> list[dict]:
    with SAMPLE_PATH.open("r", encoding="utf-8") as fp:
        return [json.loads(line) for line in fp if line.strip()]


SCENARIOS = _load_scenarios()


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
                ToolCall(id=f"call_{self.calls}_{i}", name=c["name"],
                         arguments=json.dumps(c["args"], ensure_ascii=False))
                for i, c in enumerate(entry["tool_calls"])
            ]
            yield {"type": "finish", "reason": "tool_calls", "tool_calls": calls, "usage": {}}
        else:
            yield {"type": "finish", "reason": "stop", "tool_calls": [], "usage": {}}


def _to_rounds(script: list[dict]) -> list[dict]:
    rounds: list[dict] = []
    for entry in script:
        if "final" in entry:
            diag = entry["final"]
            body = "说明。\n```json\n" + json.dumps(diag, ensure_ascii=False) + "\n```"
            rounds.append({"content": body})
        elif "text" in entry:
            rounds.append({"content": entry["text"]})
        else:
            rounds.append({
                "tool_calls": entry.get("tool_calls", []),
                "content": entry.get("content", ""),
            })
    return rounds


def _kb_chunks() -> list[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id=i, document_id=1, document_title="知识库文档", category="battery",
            section_path="相关章节", page_no=None, content=f"知识库证据{i}", score=0.9, legs=["vec"],
        )
        for i in (1, 2)
    ]


def _install_offline_tools(monkeypatch) -> None:
    monkeypatch.setattr("backend.rag.retrieve.search", lambda *a, **k: _kb_chunks())
    monkeypatch.setattr(
        "backend.core.dtc.lookup_chunks",
        lambda db, code, **kwargs: [{"doc_title": "码表", "content": f"{code} 定义", "section_path": code}],
    )

    async def _fake_search(query: str):
        return [SearchHit(
            title="网页结果", url="https://example.com/hit", snippet="摘要", content="网页内容",
            score=0.5, authority=1, date=None, provider="fake",
        )]

    monkeypatch.setattr("backend.core.tools.registry.search_with_fallback", _fake_search)


def _apply_answers(db, session: ChatSession, answers: list[dict]) -> None:
    rows = db.query(Message).filter(
        Message.session_id == session.id, Message.role == "assistant"
    ).order_by(Message.id.desc()).limit(10).all()
    tool_call_id = ""
    for row in rows:
        for call in row.tool_calls or []:
            if call.get("name") == "ask_user":
                tool_call_id = call["id"]
                break
        if tool_call_id:
            break
    assert tool_call_id, "续答前没有找到挂起的 ask_user 调用"
    pending = session.pending_questions or []
    by_id = {p.get("id"): p for p in pending if isinstance(p, dict)}
    lines = [f"- {by_id.get(a['id'], {}).get('question', a['id'])}：{a['value']}" for a in answers]
    text = "车主已补充回答：\n" + "\n".join(lines) + "\n请结合这些信息继续诊断。"
    db.add(Message(tenant_id=session.tenant_id, session_id=session.id, role="tool",
                   content=text, tool_call_id=tool_call_id))
    session.pending_questions = None
    session.updated_at = datetime.now()
    db.commit()


def _run_turn(db, session: ChatSession, rounds: list[dict], user_content: str | None):
    events: list[tuple[str, dict]] = []

    async def emit(name: str, payload: dict) -> None:
        events.append((name, payload))

    history = build_history(db, session)
    provider = _FakeProvider(rounds)
    result = asyncio.run(AgentRunner(provider=provider).run_turn(db, session, history, user_content, emit))
    return result, events


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_replay_scenario(db_session, monkeypatch, scenario):
    _install_offline_tools(monkeypatch)

    if "limits" in scenario:
        original = runner_mod.agent_param

        def _param(key: str):
            return scenario["limits"].get(key, original(key))

        monkeypatch.setattr(runner_mod, "agent_param", _param)

    owner = db_session.query(User).filter_by(username="user001").one()
    session = ChatSession(tenant_id=owner.tenant_id, user_id=owner.id,
                          title=scenario["title"], channel="owner")
    db_session.add(session)
    db_session.commit()

    last_events: list[tuple[str, dict]] = []
    for turn in scenario["turns"]:
        rounds = _to_rounds(turn["script"])
        if "answers" in turn:
            _apply_answers(db_session, session, turn["answers"])
            _result, last_events = _run_turn(db_session, session, rounds, None)
        else:
            _result, last_events = _run_turn(db_session, session, rounds, turn["user"])

    db_session.expire_all()
    refreshed = db_session.get(ChatSession, session.id)
    expect = scenario["expect"]

    assert refreshed.status == expect["status"], f"{scenario['id']} 会话状态不符"

    usable = latest_usable_diag(db_session, session.id)
    assert (usable is not None) == expect["has_usable"], f"{scenario['id']} 可用结论有无不符"
    if expect["outcome"] is None:
        assert usable is None
    else:
        assert usable is not None and usable["outcome"] == expect["outcome"], \
            f"{scenario['id']} outcome 期望 {expect['outcome']} 实际 {usable and usable['outcome']}"

    emitted_final = any(name == "diag_final" for name, _ in last_events)
    assert emitted_final == expect["diag_final"], f"{scenario['id']} diag_final 下发不符"

    notes = refreshed.case_notes or {}
    if "excluded_contains" in expect:
        assert any(expect["excluded_contains"] in item for item in notes.get("excluded", [])), \
            f"{scenario['id']} 排除项缺失"
    if "checked_contains" in expect:
        assert any(expect["checked_contains"] in item for item in notes.get("checked", [])), \
            f"{scenario['id']} 待办确认未落入 checked"
