"""API 权限矩阵与业务流离线测试：角色门禁、会话隔离、案例回流全流程。

全部走 TestClient + 临时库；案例沉淀的嵌入用 FakeEmbedder 注入，检索断言
走 BM25 内存索引（与生产同一路径，且完全离线）。
"""
from __future__ import annotations

import pytest

from backend.db.models import Appointment, AuditLog, Case, Message, Session as ChatSession, User
from backend.security import hash_password
from backend.rag import ingest


class _FakeEmbedder:
    dim = 1024

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.02] * self.dim for _ in texts]


# ---------- 登录与门禁 ----------


def test_unauthenticated_requests_are_rejected(client) -> None:
    assert client.get("/api/chat/sessions").status_code == 401
    assert client.get("/api/kb/documents").status_code == 401
    assert client.get("/api/cases").status_code == 401


def test_login_wrong_password(client, owner_headers) -> None:
    r = client.post("/api/auth/login", json={"username": "user001", "password": "wrong-pass"})
    assert r.status_code == 401


def test_owner_cannot_touch_kb_or_cases(client, owner_headers) -> None:
    assert client.get("/api/kb/documents", headers=owner_headers).status_code == 403
    assert client.post("/api/cases", headers=owner_headers, json={"session_id": 1}).status_code == 403
    assert client.get("/api/cases", headers=owner_headers).status_code == 403


def test_kb_role_matrix(client, staff_headers, admin_headers) -> None:
    assert client.get("/api/kb/documents", headers=staff_headers).status_code == 200
    assert client.get("/api/kb/documents", headers=admin_headers).status_code == 200
    # 分块预览与删除是 admin 专属
    assert client.get("/api/kb/documents/999999/chunks", headers=staff_headers).status_code == 403
    assert client.get("/api/kb/documents/999999/chunks", headers=admin_headers).status_code == 404
    assert client.delete("/api/kb/documents/999999", headers=staff_headers).status_code == 403
    assert client.delete("/api/kb/documents/999999", headers=admin_headers).status_code == 404


def test_kb_upload_size_limits(client, admin_headers, monkeypatch) -> None:
    import backend.api.kb as kb_api

    monkeypatch.setattr(kb_api, "MAX_UPLOAD_BYTES", 16)
    r = client.post(
        "/api/kb/documents",
        headers=admin_headers,
        files={"file": ("a.txt", b"x" * 17, "text/plain")},
    )
    assert r.status_code == 413

    monkeypatch.setattr(kb_api, "MAX_TEXT_CHARS", 10)
    r = client.post(
        "/api/kb/documents",
        headers=admin_headers,
        data={"markdown_text": "x" * 11},
    )
    assert r.status_code == 413


def test_password_change_roundtrip(client, db_session) -> None:
    r = client.post("/api/auth/login", json={"username": "staff001", "password": "staff001"})
    token = r.json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    assert client.post(
        "/api/auth/change-password", headers=h,
        json={"old_password": "staff001", "new_password": "new-pass-123"},
    ).status_code == 200
    # 旧密码失效、新密码可登录
    assert client.post("/api/auth/login", json={"username": "staff001", "password": "staff001"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "staff001", "password": "new-pass-123"}).status_code == 200
    # 弱口令口径：改密码不允许回到「密码 = 账号名」
    assert client.post(
        "/api/auth/change-password", headers=h,
        json={"old_password": "new-pass-123", "new_password": "staff001"},
    ).status_code == 400
    # 还原只能走库层（避免影响同会话其他用例的 staff_headers 登录）
    u = db_session.query(User).filter(User.username == "staff001").first()
    u.password_hash = hash_password("staff001")
    db_session.commit()
    assert client.post("/api/auth/login", json={"username": "staff001", "password": "staff001"}).status_code == 200


def test_privacy_single_switch_syncs_both_flags(client, db_session, owner_headers) -> None:
    """车主只有一个授权开关：写 dialog 时 admin 同步，管理员质控按同一授权判断。"""
    r = client.patch("/api/auth/privacy", headers=owner_headers, json={"privacy_share_dialog": False})
    assert r.status_code == 200
    assert r.json()["privacy_share_dialog"] is False
    db_session.expire_all()
    user = db_session.query(User).filter(User.username == "user001").one()
    assert user.privacy_share_dialog is False and user.privacy_share_admin is False

    r = client.patch("/api/auth/privacy", headers=owner_headers, json={"privacy_share_dialog": True})
    assert r.status_code == 200
    db_session.expire_all()
    user = db_session.query(User).filter(User.username == "user001").one()
    assert user.privacy_share_dialog is True and user.privacy_share_admin is True

    # 旧字段仍可写入，但语义与单一开关一致
    r = client.patch("/api/auth/privacy", headers=owner_headers, json={"privacy_share_admin": False})
    assert r.status_code == 200
    db_session.expire_all()
    user = db_session.query(User).filter(User.username == "user001").one()
    assert user.privacy_share_dialog is False and user.privacy_share_admin is False
    client.patch("/api/auth/privacy", headers=owner_headers, json={"privacy_share_dialog": True})


def test_theme_preference_roundtrip(client, owner_headers) -> None:
    assert client.get("/api/auth/me", headers=owner_headers).json()["user"]["theme"] == "system"
    r = client.patch("/api/auth/preferences", headers=owner_headers, json={"theme": "light"})
    assert r.status_code == 200 and r.json()["theme"] == "light"
    assert client.get("/api/auth/me", headers=owner_headers).json()["user"]["theme"] == "light"
    r = client.patch("/api/auth/preferences", headers=owner_headers, json={"theme": "ba"})
    assert r.status_code == 200 and r.json()["theme"] == "ba"
    assert client.get("/api/auth/me", headers=owner_headers).json()["user"]["theme"] == "ba"
    assert client.patch(
        "/api/auth/preferences", headers=owner_headers, json={"theme": "blue"},
    ).status_code == 422
    assert client.patch(
        "/api/auth/preferences", headers=owner_headers, json={"theme": "system"},
    ).json()["theme"] == "system"


def test_session_isolation_between_users(client, owner_headers, staff_headers) -> None:
    r = client.post("/api/chat/sessions", headers=owner_headers, json={"title": "隔离测试"})
    assert r.status_code == 200
    sid = r.json()["id"]
    # 属主可见
    assert client.get(f"/api/chat/sessions/{sid}/messages", headers=owner_headers).status_code == 200
    # 其他用户（即便更高角色）按"不存在"处理，不泄露
    assert client.get(f"/api/chat/sessions/{sid}/messages", headers=staff_headers).status_code == 404


# ---------- 案例回流全流程（数据飞轮） ----------


def _make_diag_session(db, owner: User, *, with_appointment: bool = True) -> ChatSession:
    session = ChatSession(tenant_id=1, user_id=owner.id, title="案例测试会话", channel="owner")
    db.add(session)
    db.flush()
    db.add(Message(tenant_id=1, session_id=session.id, role="user", content="车在慢充桩充不进电，充电灯闪烁"))
    db.add(Message(
        tenant_id=1, session_id=session.id, role="assistant", content="结论如下",
        diag_json={
            "severity": "yellow",
            "summary": "车载充电机或充电桩通讯故障",
            "hypotheses": [{"title": "充电桩输出异常"}, {"title": "车载充电机OBC故障"}],
            "steps": ["更换充电桩交叉验证", "读取OBC故障码"],
            "pending_checks": ["确认充电桩型号"],
        },
    ))
    if with_appointment:
        db.add(Appointment(
            tenant_id=1, owner_id=owner.id, session_id=session.id, status="completed",
        ))
    db.commit()
    return session


def test_case_create_full_flow(client, staff_headers, admin_headers, db_session, monkeypatch, case_settle_on) -> None:
    monkeypatch.setattr(ingest, "Embedder", _FakeEmbedder)
    owner = db_session.query(User).filter_by(username="user001").first()
    session = _make_diag_session(db_session, owner)

    # 无诊断结论的会话 → 400
    empty = ChatSession(tenant_id=1, user_id=owner.id, title="无诊断", channel="owner")
    db_session.add(empty)
    db_session.commit()
    r = client.post("/api/cases", headers=staff_headers, json={"session_id": empty.id, "repair_result": ""})
    assert r.status_code == 400
    assert client.post("/api/cases", headers=staff_headers, json={"session_id": 999999}).status_code == 404

    # 提交 → pending：只落 cases，未批准前不得进入检索范围
    repair = "更换充电桩后恢复正常（流程用例）"
    r = client.post(
        "/api/cases", headers=staff_headers,
        json={"session_id": session.id, "repair_result": repair},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending"
    case_id = body["id"]
    assert not bm25_hits(db_session, repair), "未批准前案例不得进入检索范围"

    # 重复提交 → 409
    assert client.post(
        "/api/cases", headers=staff_headers, json={"session_id": session.id, "repair_result": "x"}
    ).status_code == 409

    # 店员不能批准
    assert client.post(f"/api/cases/{case_id}/approve", headers=staff_headers, json={}).status_code == 403

    # 管理员批准 → 此刻才摄入知识库
    r = client.post(f"/api/cases/{case_id}/approve", headers=admin_headers, json={"note": "结论清晰"})
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["status"] == "approved" and approved["chunks"] >= 1
    doc_id = approved["kb_document_id"]
    assert client.post(f"/api/cases/{case_id}/approve", headers=admin_headers, json={}).status_code == 409

    case = db_session.get(Case, case_id)
    assert case is not None
    staff = db_session.query(User).filter_by(username="staff001").first()
    assert case.confirmed_by == staff.id
    assert case.status == "approved" and case.kb_document_id == doc_id
    assert "充电" in case.diagnosis
    assert case.repair_result == repair

    # 案例文档以 category=case 入库并进入 BM25 检索范围
    assert bm25_hits(db_session, repair), "批准后案例内容应可被 kb_search 检索命中"

    # 列表可见 + 审计落账
    lst = client.get("/api/cases", headers=staff_headers).json()["cases"]
    assert any(c["id"] == case_id and c["status"] == "approved" for c in lst)
    assert db_session.query(AuditLog).filter_by(action="case_submit").count() >= 1
    assert db_session.query(AuditLog).filter_by(action="case_approve").count() >= 1

    # 清理：删掉案例文档，避免污染同进程后续检索断言
    from backend.rag.ingest import delete_document
    delete_document(db_session, doc_id)


def test_case_requires_completed_appointment_and_owner_consent(
    client, staff_headers, admin_headers, db_session, monkeypatch, case_settle_on
) -> None:
    """案例沉淀不得绕过车主隐私开关：车主会话需已完成工单 + 允许店员看对话。"""
    monkeypatch.setattr(ingest, "Embedder", _FakeEmbedder)
    owner = db_session.query(User).filter_by(username="user001").first()
    owner.privacy_share_dialog = True
    db_session.commit()
    session = _make_diag_session(db_session, owner, with_appointment=False)

    r = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id})
    assert r.status_code == 409 and "已完成工单" in r.json()["detail"]

    db_session.add(Appointment(
        tenant_id=1, owner_id=owner.id, session_id=session.id, status="completed",
    ))
    owner.privacy_share_dialog = False
    db_session.commit()
    r = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id})
    assert r.status_code == 403 and "未授权" in r.json()["detail"]

    owner.privacy_share_dialog = True
    db_session.commit()
    r = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/cases/{r.json()['id']}/approve", headers=admin_headers, json={})
    assert r.status_code == 200, r.text
    from backend.rag.ingest import delete_document
    delete_document(db_session, r.json()["kb_document_id"])


def test_staff_channel_case_does_not_require_owner_appointment(
    client, staff_headers, admin_headers, db_session, monkeypatch, case_settle_on
) -> None:
    """店员自建店内诊断会话不含车主对话，按原有流程可沉淀。"""
    monkeypatch.setattr(ingest, "Embedder", _FakeEmbedder)
    staff = db_session.query(User).filter_by(username="staff001").first()
    session = ChatSession(tenant_id=1, user_id=staff.id, title="店内诊断", channel="staff")
    db_session.add(session)
    db_session.flush()
    db_session.add(Message(
        tenant_id=1, session_id=session.id, role="assistant", content="结论",
        diag_json={"severity": "green", "summary": "店内检查正常", "hypotheses": []},
    ))
    db_session.commit()
    r = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending"
    r = client.post(f"/api/cases/{r.json()['id']}/approve", headers=admin_headers, json={})
    assert r.status_code == 200, r.text
    from backend.rag.ingest import delete_document
    delete_document(db_session, r.json()["kb_document_id"])


def test_case_settle_switch_off_blocks_submit_and_approve(
    client, staff_headers, admin_headers, db_session, monkeypatch
) -> None:
    """总开关默认关：提交与批准都被拒。"""
    monkeypatch.setattr(ingest, "Embedder", _FakeEmbedder)
    owner = db_session.query(User).filter_by(username="user001").first()
    session = _make_diag_session(db_session, owner)
    r = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id})
    assert r.status_code == 403 and "开关" in r.json()["detail"]
    assert client.post("/api/cases/1/approve", headers=admin_headers, json={}).status_code == 403


def test_case_settle_switch_is_admin_only(client, owner_headers, staff_headers, admin_headers, db_session) -> None:
    """总开关由管理员在案例审批页读写：其他角色 403，写入落盘 config.json 并热生效。"""
    import json

    from backend.config import CONFIG_PATH, case_settle_enabled, settings

    previous = settings.raw.get("cases")
    try:
        assert client.get("/api/cases/settle", headers=owner_headers).status_code == 403
        assert client.get("/api/cases/settle", headers=staff_headers).status_code == 403
        assert client.put("/api/cases/settle", headers=staff_headers, json={"settle_enabled": True}).status_code == 403

        before = client.get("/api/cases/settle", headers=admin_headers)
        assert before.status_code == 200 and before.json() == {"settle_enabled": case_settle_enabled()}

        r = client.put("/api/cases/settle", headers=admin_headers, json={"settle_enabled": True})
        assert r.status_code == 200 and r.json()["settle_enabled"] is True
        assert case_settle_enabled() is True
        assert client.get("/api/cases/settle", headers=admin_headers).json() == {"settle_enabled": True}
        assert json.loads(CONFIG_PATH.read_text(encoding="utf-8"))["cases"]["settle_enabled"] is True

        r = client.put("/api/cases/settle", headers=admin_headers, json={"settle_enabled": False})
        assert r.status_code == 200 and case_settle_enabled() is False
        assert db_session.query(AuditLog).filter_by(action="case_settle_switch_update").count() >= 2
    finally:
        if previous is None:
            settings.raw.pop("cases", None)
        else:
            settings.raw["cases"] = previous


def test_case_reject_frees_session_for_resubmit(
    client, staff_headers, admin_headers, db_session, monkeypatch, case_settle_on
) -> None:
    monkeypatch.setattr(ingest, "Embedder", _FakeEmbedder)
    owner = db_session.query(User).filter_by(username="user001").first()
    session = _make_diag_session(db_session, owner)
    first = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id}).json()["id"]

    r = client.post(f"/api/cases/{first}/reject", headers=admin_headers, json={"note": "症状描述不足"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    # 已驳回的案例不能直接批准
    assert client.post(f"/api/cases/{first}/approve", headers=admin_headers, json={}).status_code == 409

    # 驳回后不占位：可重新提交，且同一会话仍只允许一条未驳回案例
    second = client.post("/api/cases", headers=staff_headers, json={"session_id": session.id})
    assert second.status_code == 200 and second.json()["id"] != first
    assert client.post("/api/cases", headers=staff_headers, json={"session_id": session.id}).status_code == 409


def test_staff_created_session_uses_staff_channel(client, owner_headers, staff_headers, db_session) -> None:
    """channel 决定案例沉淀的隐私门槛：店员自建会话不能被当成车主会话。"""
    owner_sid = client.post("/api/chat/sessions", headers=owner_headers, json={"title": "车主自建"}).json()["id"]
    staff_sid = client.post("/api/chat/sessions", headers=staff_headers, json={"title": "店员自建"}).json()["id"]
    assert db_session.get(ChatSession, owner_sid).channel == "owner"
    assert db_session.get(ChatSession, staff_sid).channel == "staff"


def bm25_hits(db, query: str) -> list[tuple[int, float]]:
    from backend.rag.bm25 import bm25_index
    return bm25_index.search(db, query, category="case", top_k=5)
