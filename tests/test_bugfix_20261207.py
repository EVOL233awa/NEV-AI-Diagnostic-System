"""2026-12-07 审计修复回归：工具结果按块截断、诊断形状兜底、回答限额、
密码来源同步、配置并发写、检索类别下推、会话状态与时间戳。"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

import pytest

import backend.config as config_mod
from backend.core.agent.runner import AgentRunner, normalize_diag, public_diag, truncate_tool_result
from backend.db.models import KbChunk, KbDocument, Message, Session as ChatSession, User
from backend.security import hash_password, verify_password


def _block(key: str, body: str) -> str:
    return (
        f'<untrusted_web_result id="{key}" url="https://example.com/{key}">\n'
        f"标题 {key}\n链接：https://example.com/{key}\n{body}\n"
        "</untrusted_web_result>"
    )


class TestTruncateToolResult:
    def test_keeps_whole_blocks_and_closing_tags(self) -> None:
        result = "\n\n".join(_block(f"E{i}", "证据" * 300) for i in range(1, 6))
        out = truncate_tool_result(result, 2000)
        assert out.count("<untrusted_web_result") == out.count("</untrusted_web_result>")
        assert out.count("<untrusted_web_result") < 5, "预算不足时应整块丢弃，而不是切断某一块"
        assert "未纳入" in out

    def test_single_oversized_block_keeps_boundary(self) -> None:
        out = truncate_tool_result(_block("E1", "证据" * 5000), 800)
        assert out.startswith("<untrusted_web_result")
        assert out.endswith("</untrusted_web_result>")
        assert "内容已截断" in out

    def test_plain_text_and_short_input(self) -> None:
        assert truncate_tool_result("x" * 100, 10) == "x" * 10
        assert truncate_tool_result("short", 10) == "short"


class TestDiagShape:
    def test_non_dict_degrades_to_empty_conclusion(self) -> None:
        for bad in (["旧格式"], "字符串", 3, None):
            norm = normalize_diag(bad)
            assert norm["hypotheses"] == [] and norm["steps"] == [] and norm["pending_checks"] == []
            assert public_diag(bad)["hypotheses"] == []

    def test_legacy_diag_json_does_not_500(self, client, db_session, owner_headers) -> None:
        """历史行里非 dict 的 diag_json：消息列表/车辆历史/预约摘要卡都不能 500。"""
        owner = db_session.query(User).filter_by(username="user001").one()
        vid = client.post("/api/vehicles", headers=owner_headers, json={
            "brand": "广汽埃安", "model_name": "AION S", "model_year": "2024", "power_type": "EV",
            "vin": "LGALEGACY0000001", "plate_no": "桂A·9L001", "notes": "", "mileage": 1000,
        }).json()["id"]
        session = ChatSession(
            tenant_id=owner.tenant_id, user_id=owner.id, vehicle_id=vid, title="旧形状", channel="owner",
        )
        db_session.add(session)
        db_session.flush()
        db_session.add(Message(
            tenant_id=owner.tenant_id, session_id=session.id, role="assistant",
            content="结论", diag_json=["旧格式"],
        ))
        db_session.commit()

        r = client.get(f"/api/chat/sessions/{session.id}/messages", headers=owner_headers)
        assert r.status_code == 200, r.text
        assert r.json()["messages"][-1]["diag"] is None

        r = client.get(f"/api/vehicles/{vid}/history", headers=owner_headers)
        assert r.status_code == 200, r.text

        r = client.post("/api/appointments", headers=owner_headers, json={
            "session_id": session.id,
            "appointment_time": (datetime.now() + timedelta(days=1)).isoformat(timespec="minutes"),
        })
        assert r.status_code == 201, r.text
        detail = client.get(f"/api/appointments/{r.json()['id']}", headers=owner_headers)
        assert detail.status_code == 200
        assert detail.json()["summary_card"] is None


class TestAnswerLimits:
    def test_too_many_answers_rejected(self, client, owner_headers) -> None:
        r = client.post("/api/chat/sessions/1/answers", headers=owner_headers, json={
            "answers": [{"id": f"q{i}", "value": "x"} for i in range(11)],
        })
        assert r.status_code == 422

    def test_oversized_value_rejected(self, client, owner_headers) -> None:
        r = client.post("/api/chat/sessions/1/answers", headers=owner_headers, json={
            "answers": [{"id": "q1", "value": "x" * 2001}],
        })
        assert r.status_code == 422

    def test_non_string_value_rejected(self, client, owner_headers) -> None:
        r = client.post("/api/chat/sessions/1/answers", headers=owner_headers, json={
            "answers": [{"id": "q1", "value": {"nested": 1}}],
        })
        assert r.status_code == 422


class TestSessionState:
    def test_touch_session_refreshes_time_and_status(self, db_session) -> None:
        owner = db_session.query(User).filter_by(username="user001").one()
        session = ChatSession(tenant_id=owner.tenant_id, user_id=owner.id, title="状态", channel="owner")
        db_session.add(session)
        db_session.commit()
        before = session.updated_at

        runner = AgentRunner.__new__(AgentRunner)  # 避开 provider 初始化，只测状态写入
        runner._touch_session(session, concluded=True)
        assert session.status == "closed"
        assert session.updated_at >= before

        runner._touch_session(session, reopen=True)
        assert session.status == "active"


class TestSuperadminPasswordSync:
    def test_config_password_syncs_db_hash(self, db_session, monkeypatch) -> None:
        """config 里的固定密码必须与 DB 哈希一致：恢复的旧库否则登不进去。"""
        from backend.seed import seed as seed_mod

        monkeypatch.delenv(seed_mod.SUPERADMIN_ENV_VAR, raising=False)
        monkeypatch.setitem(
            config_mod.settings.raw, "superadmin",
            {"password": "FixedPass123", "password_source": "config"},
        )
        user = db_session.query(User).filter(User.username == seed_mod.SUPERADMIN_USERNAME).one()
        user.password_hash = hash_password("OtherPass999")
        db_session.commit()

        password, source = seed_mod.apply_superadmin_password()
        assert (password, source) == ("FixedPass123", "config")

        db_session.expire_all()
        user = db_session.query(User).filter(User.username == seed_mod.SUPERADMIN_USERNAME).one()
        assert verify_password("FixedPass123", user.password_hash)


class TestSaveRawConcurrency:
    def test_parallel_writes_do_not_collide(self, tmp_path, monkeypatch) -> None:
        path = tmp_path / "config.json"
        path.write_text('{"v": 0}\n', encoding="utf-8")
        monkeypatch.setattr(config_mod, "CONFIG_PATH", path)
        monkeypatch.setattr(config_mod, "DATA_DIR", tmp_path)

        errors: list[BaseException] = []

        def _write(value: int) -> None:
            try:
                config_mod.save_raw({"v": value})
            except BaseException as exc:  # noqa: BLE001  测试内收集并发异常
                errors.append(exc)

        threads = [threading.Thread(target=_write, args=(i,)) for i in range(1, 9)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert not errors, errors
        assert json.loads(path.read_text(encoding="utf-8"))["v"] in range(1, 9)
        assert not list(tmp_path.glob("*.tmp")), "临时文件必须全部清理"


class TestRetrieveCategory:
    def test_narrow_category_not_starved_by_fusion(self, db_session, monkeypatch) -> None:
        """目标类别的块排在候选第 16 位：融合只取 top_k*3=15，融合后过滤必然漏掉它。"""
        from backend.rag import retrieve

        general = KbDocument(tenant_id=1, title="通用文档", category="general", status="ready")
        maintenance = KbDocument(tenant_id=1, title="保养文档", category="maintenance", status="ready")
        db_session.add_all([general, maintenance])
        db_session.flush()
        g_chunk = KbChunk(tenant_id=1, document_id=general.id, content="通用内容", section_path="")
        m_chunk = KbChunk(tenant_id=1, document_id=maintenance.id, content="保养内容", section_path="")
        db_session.add_all([g_chunk, m_chunk])
        db_session.commit()

        candidates = [(g_chunk.id, 0.1)] * 15 + [(m_chunk.id, 0.9)]
        monkeypatch.setattr(retrieve.vecstore, "ensure_vec_table", lambda db: True)
        monkeypatch.setattr(retrieve.vecstore, "knn_search", lambda db, vec, k: candidates)
        monkeypatch.setattr(retrieve, "rerank_chunks", lambda query, chunks: chunks)

        class _Embedder:
            def embed(self, texts: list[str]) -> list[list[float]]:
                return [[0.0] * 8 for _ in texts]

        hits = retrieve.search(db_session, "保养", category="maintenance", top_k=5, embedder=_Embedder())
        assert [h.chunk_id for h in hits] == [m_chunk.id]
        assert hits[0].category == "maintenance"


@pytest.mark.parametrize("category", [None, "general"])
def test_retrieve_without_category_unchanged(db_session, monkeypatch, category) -> None:
    """不传类别时行为不变：候选原样融合。"""
    from backend.rag import retrieve

    doc = KbDocument(tenant_id=1, title="通用文档", category="general", status="ready")
    db_session.add(doc)
    db_session.flush()
    chunk = KbChunk(tenant_id=1, document_id=doc.id, content="通用内容", section_path="")
    db_session.add(chunk)
    db_session.commit()

    monkeypatch.setattr(retrieve.vecstore, "ensure_vec_table", lambda db: True)
    monkeypatch.setattr(retrieve.vecstore, "knn_search", lambda db, vec, k: [(chunk.id, 0.2)])
    monkeypatch.setattr(retrieve, "rerank_chunks", lambda query, chunks: chunks)

    class _Embedder:
        def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] * 8 for _ in texts]

    hits = retrieve.search(db_session, "通用", category=category, top_k=5, embedder=_Embedder())
    assert [h.chunk_id for h in hits] == [chunk.id]
