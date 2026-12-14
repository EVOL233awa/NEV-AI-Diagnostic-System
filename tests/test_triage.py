"""分流（triage）单元与接口测试。

覆盖：样例分流正确性（>=50 条）、否定/历史/不确定/更正语义、以及 send/answers
在调用任何模型前的拦截、独立安全事件持久化、待回答问题不被误清。
"""
from __future__ import annotations

import json
from pathlib import Path

from backend.core.triage import CATEGORY_LABEL, assess, load_samples
from backend.db.models import Message, Session as ChatSession, User


# ───────────── 样例与纯函数 ─────────────

def test_samples_have_at_least_fifty_cases() -> None:
    samples = load_samples()
    assert len(samples) >= 50
    ids = [s["id"] for s in samples]
    assert len(ids) == len(set(ids)), "样例 id 不能重复"


def test_every_sample_classifies_as_expected() -> None:
    mismatches = []
    for s in load_samples():
        r = assess(s["text"])
        if r.level != s["level"] or r.category != s["category"]:
            mismatches.append((s["id"], s["text"], s["level"], s["category"], r.level, r.category))
    assert mismatches == [], f"分流与预期不符：{mismatches}"


def test_level_distribution_covers_all_three() -> None:
    levels = {s["level"] for s in load_samples()}
    assert levels == {"emergency", "clarify", "normal"}


def test_emergency_samples_carry_phones_and_advice() -> None:
    for s in load_samples():
        r = assess(s["text"])
        if r.level == "emergency":
            assert r.advice, f"{s['id']} 紧急提示缺少处置建议"
            numbers = {p["number"] for p in r.phones}
            assert {"119", "120"}.issubset(numbers), f"{s['id']} 缺少 119/120 文字提示"
        elif r.level == "clarify":
            assert r.advice, f"{s['id']} 澄清提示缺少问题"
            assert r.phones == [], f"{s['id']} 澄清阶段不应展示拨号信息"
        else:
            assert r.phones == [] and r.advice == [], f"{s['id']} 正常不应展示安全提示"


def test_category_labels_cover_outputs() -> None:
    for s in load_samples():
        assert assess(s["text"]).category in CATEGORY_LABEL


def test_current_danger_is_emergency() -> None:
    r = assess("现在电池在冒烟")
    assert r.level == "emergency"
    assert r.reason == "current"
    assert "冒烟" in r.matched


def test_plain_danger_without_time_cue_is_emergency() -> None:
    assert assess("电池发烫得厉害").level == "emergency"


def test_negation_is_normal() -> None:
    for text in ("没有冒烟", "电池不发烫", "刹车没有失灵", "没有触电"):
        assert assess(text).level == "normal", text


def test_buduan_and_wireless_are_not_negation() -> None:
    # 「不断」「无线」里的「不/无」不是否定，仍属当前危险
    assert assess("不断冒烟").level == "emergency"
    assert assess("无线充电时冒烟了").level == "emergency"


def test_historical_mention_is_clarify() -> None:
    r = assess("昨天车子冒烟了，后来处理了")
    assert r.level == "clarify"
    assert r.reason == "history"


def test_uncertainty_is_clarify() -> None:
    r = assess("不知道有没有冒烟")
    assert r.level == "clarify"
    assert r.reason == "uncertain"


def test_correction_flags_and_normalizes() -> None:
    r = assess("刚才说错了，没有冒烟")
    assert r.level == "normal"
    assert r.is_correction is True


def test_empty_text_is_normal() -> None:
    assert assess("").level == "normal"
    assert assess(None).level == "normal"


def test_samples_file_is_valid_json_array() -> None:
    path = Path(__file__).resolve().parent.parent / "backend" / "core" / "triage_samples.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, list)


def test_build_history_ignores_safety_rows(db_session) -> None:
    """独立安全事件只服务 UI，不进入模型历史。"""
    from backend.api.chat import SAFETY_ROLE, build_history

    owner = _owner(db_session)
    session = _make_session(db_session, owner)
    db_session.add(Message(tenant_id=1, session_id=session.id, role="user", content="你好"))
    db_session.add(Message(
        tenant_id=1, session_id=session.id, role=SAFETY_ROLE, content="紧急",
        tool_calls=[{"level": "emergency", "status": "active"}],
    ))
    db_session.add(Message(tenant_id=1, session_id=session.id, role="user", content="继续"))
    db_session.commit()

    history = build_history(db_session, session)
    assert [m["role"] for m in history] == ["user", "user"]
    assert [m["content"] for m in history] == ["你好", "继续"]


# ───────────── 接口级拦截 ─────────────

def _owner(db) -> User:
    return db.query(User).filter_by(username="user001").one()


def _make_session(db, user) -> ChatSession:
    session = ChatSession(tenant_id=1, user_id=user.id, title="分流测试", channel="owner")
    db.add(session)
    db.commit()
    return session


def _stream_text(client, path: str, headers, body) -> str:
    resp = client.post(path, headers=headers, json=body)
    assert resp.status_code == 200
    return resp.text


def test_send_emergency_intercepts_before_model(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)

    called = {"run": False}

    async def _fail_if_called(*_a, **_k):
        called["run"] = True
        raise AssertionError("紧急分流不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)

    text = _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                        {"content": "现在电池在冒烟，怎么办"})
    assert "event: safety" in text
    assert "紧急" in text
    assert "event: delta" not in text
    assert called["run"] is False

    db_session.expire_all()
    rows = db_session.query(Message).filter_by(session_id=session.id, role="safety").all()
    assert len(rows) == 1
    payload = rows[0].tool_calls[0]
    assert payload["level"] == "emergency"
    assert payload["status"] == "active"


def test_send_normal_proceeds_to_model(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)
    session.case_notes = {"stage": "intake"}  # 避免触发首条描述的后台抽取
    db_session.commit()

    async def _fake_run(self, db, sess, history, user_content, emit):
        return "done"

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fake_run)

    text = _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                        {"content": "冬天续航掉得很厉害"})
    assert "event: safety" not in text
    assert "event: stream_end" in text


def test_answers_emergency_keeps_pending(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)
    pending = [{"id": "q1", "question": "现在车上是否冒烟？", "options": ["是", "否"]}]
    session.pending_questions = pending
    db_session.commit()

    async def _fail_if_called(*_a, **_k):
        raise AssertionError("紧急续答不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)

    text = _stream_text(client, f"/api/chat/sessions/{session.id}/answers", owner_headers,
                        {"answers": [{"id": "q1", "value": "现在还在冒烟"}]})
    assert "event: safety" in text

    db_session.expire_all()
    refreshed = db_session.get(ChatSession, session.id)
    assert refreshed.pending_questions, "紧急续答不得清空待回答问题"


def test_correction_marks_previous_event_corrected(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)

    async def _fail_if_called(*_a, **_k):
        raise AssertionError("紧急分流不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)
    _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                 {"content": "现在电池在冒烟"})

    async def _fake_run(self, db, sess, history, user_content, emit):
        return "done"

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fake_run)
    monkeypatch.setattr("backend.api.chat._spawn_case_notes_extraction", lambda *a, **k: None)
    monkeypatch.setattr("backend.api.chat._spawn_title_generation", lambda *a, **k: None)

    text = _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                        {"content": "刚才说错了，其实没有冒烟"})
    assert "event: safety" not in text

    db_session.expire_all()
    rows = (
        db_session.query(Message)
        .filter_by(session_id=session.id, role="safety")
        .order_by(Message.id)
        .all()
    )
    assert len(rows) == 1
    assert rows[0].tool_calls[0]["status"] == "corrected"


def test_list_messages_returns_safety_events(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)

    async def _fail_if_called(*_a, **_k):
        raise AssertionError("紧急分流不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)
    _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                 {"content": "现在电池在冒烟"})

    resp = client.get(f"/api/chat/sessions/{session.id}/messages", headers=owner_headers)
    assert resp.status_code == 200
    msgs = resp.json()["messages"]
    safety = [m for m in msgs if m["role"] == "safety"]
    assert len(safety) == 1
    assert safety[0]["safety"]["level"] == "emergency"


# ───────────── 跨轮：未决不得自动更正 ─────────────

def _latest_safety(db, session_id: int) -> Message:
    db.expire_all()
    return (
        db.query(Message)
        .filter_by(session_id=session_id, role="safety")
        .order_by(Message.id.desc())
        .first()
    )


def test_query_after_emergency_keeps_paused(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)

    async def _fail_if_called(*_a, **_k):
        raise AssertionError("紧急未决不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)
    _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                 {"content": "车底冒烟了"})

    # 追问「还能开吗」不构成明确解除，必须继续暂停，且不得把事件标记为已更正
    text = _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                        {"content": "还能开吗"})
    assert "event: safety" in text
    assert "尚未确认解除" in text
    assert "event: delta" not in text
    row = _latest_safety(db_session, session.id)
    assert row.tool_calls[0]["status"] == "active"


def test_answers_affirmative_to_danger_question_is_emergency(
    client, db_session, owner_headers, monkeypatch
) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)
    session.pending_questions = [
        {"id": "q1", "question": "现在车上是否冒烟？", "options": ["是", "否"]}
    ]
    db_session.commit()

    async def _fail_if_called(*_a, **_k):
        raise AssertionError("确认危险不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)
    text = _stream_text(client, f"/api/chat/sessions/{session.id}/answers", owner_headers,
                        {"answers": [{"id": "q1", "value": "是"}]})
    assert "event: safety" in text
    assert "紧急" in text

    db_session.expire_all()
    refreshed = db_session.get(ChatSession, session.id)
    assert refreshed.pending_questions, "确认危险后不得清空待回答问题"
    row = _latest_safety(db_session, session.id)
    assert row.tool_calls[0]["level"] == "emergency"


def test_answers_uncertain_to_danger_question_clarifies(
    client, db_session, owner_headers, monkeypatch
) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)
    session.pending_questions = [
        {"id": "q1", "question": "现在车上是否冒烟？", "options": ["是", "否"]}
    ]
    db_session.commit()

    async def _fail_if_called(*_a, **_k):
        raise AssertionError("不确定不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail_if_called)
    text = _stream_text(client, f"/api/chat/sessions/{session.id}/answers", owner_headers,
                        {"answers": [{"id": "q1", "value": "不确定"}]})
    assert "event: safety" in text

    db_session.expire_all()
    refreshed = db_session.get(ChatSession, session.id)
    assert refreshed.pending_questions
    row = _latest_safety(db_session, session.id)
    assert row.tool_calls[0]["level"] == "clarify"


def test_answers_negative_resolves_prior_event(client, db_session, owner_headers, monkeypatch) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)

    async def _fail(*_a, **_k):
        raise AssertionError("紧急分流不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail)
    _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                 {"content": "车底冒烟了"})

    session.pending_questions = [
        {"id": "q1", "question": "现在车上是否冒烟？", "options": ["是", "否"]}
    ]
    # 真实链路里待回答问题来自一次 ask_user 工具调用，这里补上配对消息
    db_session.add(
        Message(
            tenant_id=1,
            session_id=session.id,
            role="assistant",
            content="",
            tool_calls=[{"id": "call-ask", "name": "ask_user", "arguments": "{}"}],
        )
    )
    db_session.commit()

    async def _fake_run(self, db, sess, history, user_content, emit):
        return "done"

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fake_run)
    text = _stream_text(client, f"/api/chat/sessions/{session.id}/answers", owner_headers,
                        {"answers": [{"id": "q1", "value": "没有"}]})
    assert "event: safety" not in text
    assert "event: stream_end" in text

    db_session.expire_all()
    refreshed = db_session.get(ChatSession, session.id)
    assert refreshed.pending_questions is None, "明确否定后应清空并继续"
    row = _latest_safety(db_session, session.id)
    assert row.tool_calls[0]["status"] == "corrected"


def test_answers_unrelated_while_unresolved_keeps_paused(
    client, db_session, owner_headers, monkeypatch
) -> None:
    owner = _owner(db_session)
    session = _make_session(db_session, owner)

    async def _fail(*_a, **_k):
        raise AssertionError("紧急未决不应调用模型")

    monkeypatch.setattr("backend.api.chat.AgentRunner.run_turn", _fail)
    _stream_text(client, f"/api/chat/sessions/{session.id}/send", owner_headers,
                 {"content": "车底冒烟了"})
    session.pending_questions = [
        {"id": "q1", "question": "平时怎么充电？", "options": ["慢充", "快充"]}
    ]
    db_session.commit()

    text = _stream_text(client, f"/api/chat/sessions/{session.id}/answers", owner_headers,
                        {"answers": [{"id": "q1", "value": "快充"}]})
    assert "event: safety" in text
    assert "尚未确认解除" in text
    db_session.expire_all()
    refreshed = db_session.get(ChatSession, session.id)
    assert refreshed.pending_questions
    row = _latest_safety(db_session, session.id)
    assert row.tool_calls[0]["status"] == "active"
