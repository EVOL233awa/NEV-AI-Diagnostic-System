"""轻量列迁移：SQLite 场景在 alembic 引入前的务实方案。

只做三类变更：加列（ALTER TABLE ADD COLUMN）、users 表的约束放宽重建
（phone NOT NULL → 可空，账号登录迁移）、cases 表的部分唯一索引（案例审批流）。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

# 表名 -> [(列名, DDL 类型)]
_PLANNED: dict[str, list[tuple[str, str]]] = {
    "sessions": [
        ("case_notes", "JSON"),  # 诊断状态卡（update_case_notes 维护）
        ("context_summary", "TEXT"),  # 前情摘要（双阀门压缩）
        ("summarized_until_id", "INTEGER"),  # 已压缩消息边界
    ],
    "users": [
        ("privacy_share_admin", "BOOLEAN NOT NULL DEFAULT 0"),  # 历史兼容列（已并入 dialog）
        ("theme", "VARCHAR(16) NOT NULL DEFAULT 'system'"),  # 界面主题偏好
    ],
    "kb_documents": [("applicability", "JSON")],
    "vehicle_profiles": [
        ("trim_name", "VARCHAR(80) NOT NULL DEFAULT ''"),
        ("mileage", "INTEGER"),  # 里程 km（可选）
    ],
    "usage_stats": [
        ("duration_ms", "INTEGER NOT NULL DEFAULT 0"),  # ASR 音频时长
    ],
    "cases": [
        # 存量案例已摄入知识库，迁移后一律视为 approved；新提交由代码显式写 pending
        ("status", "VARCHAR(16) NOT NULL DEFAULT 'approved'"),
        ("kb_document_id", "INTEGER"),
        ("reviewed_by", "INTEGER"),
        ("reviewed_at", "DATETIME"),
        ("review_note", "VARCHAR(500)"),
    ],
}

# JSON 列旧行把 None 存成了文本 'null'（SQLAlchemy JSON 默认 none_as_null=False），
# 使 `col IS NOT NULL` 对所有行成立。模型已改为 none_as_null=True，这里清理存量。
_JSON_NULL_COLUMNS = (
    ("sessions", "pending_questions"),
    ("sessions", "case_notes"),
    ("messages", "tool_calls"),
    ("messages", "diag_json"),
    ("appointments", "summary_card"),
    ("provider_configs", "params"),
    ("audit_logs", "detail"),
)

_USERS_REBUILD_SQL = """
CREATE TABLE users_new (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL,
    username VARCHAR(32),
    phone VARCHAR(32),
    password_hash VARCHAR(256) NOT NULL,
    role VARCHAR(16) NOT NULL,
    display_name VARCHAR(64) NOT NULL,
    privacy_share_dialog BOOLEAN NOT NULL,
    privacy_share_admin BOOLEAN NOT NULL DEFAULT 0,
    theme VARCHAR(16) NOT NULL DEFAULT 'system',
    disabled BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    last_login_at DATETIME
)
"""


def ensure_columns(db: Session) -> None:
    for table, columns in _PLANNED.items():
        existing = {row[1] for row in db.execute(text(f"PRAGMA table_info({table})")).fetchall()}
        if not existing:
            continue
        for col, ddl in columns:
            if col not in existing:
                db.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))

    user_cols = {row[1] for row in db.execute(text("PRAGMA table_info(users)")).fetchall()}
    if user_cols:
        if "username" not in user_cols:
            db.execute(text("ALTER TABLE users ADD COLUMN username VARCHAR(32)"))
        db.execute(text("UPDATE users SET username = phone WHERE username IS NULL OR username = ''"))

        # phone NOT NULL 约束无法用 ALTER 放宽：整表重建（SQLite 标准十二步法）
        phone_notnull = db.execute(
            text("PRAGMA table_info(users)")
        ).fetchall()
        needs_rebuild = any(row[1] == "phone" and row[3] == 1 for row in phone_notnull)
        if needs_rebuild:
            db.execute(text(_USERS_REBUILD_SQL))
            db.execute(
                text(
                    "INSERT INTO users_new (id, tenant_id, username, phone, password_hash, role,"
                    " display_name, privacy_share_dialog, privacy_share_admin, theme, disabled, created_at, last_login_at)"
                    " SELECT id, tenant_id, username, phone, password_hash, role, display_name,"
                    " privacy_share_dialog, privacy_share_admin, theme, disabled, created_at, last_login_at FROM users"
                )
            )
            db.execute(text("DROP TABLE users"))
            db.execute(text("ALTER TABLE users_new RENAME TO users"))

        db.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users(username)"))
        db.execute(text("CREATE INDEX IF NOT EXISTS ix_users_tenant_id ON users(tenant_id)"))

    for table, col in _JSON_NULL_COLUMNS:
        cols = {row[1] for row in db.execute(text(f"PRAGMA table_info({table})")).fetchall()}
        if col in cols:
            db.execute(text(f"UPDATE {table} SET {col} = NULL WHERE {col} = 'null'"))
    # 先落盘列迁移与清理，再单独尝试建索引：SQLite 的 DDL 也在事务里，
    # 索引失败若回滚会把前面已做的加列一起撤掉
    db.commit()

    _ensure_case_indexes(db)
    _ensure_transfer_indexes(db)


def _ensure_case_indexes(db: Session) -> None:
    """案例审批流：一个会话同时只允许一条未驳回的案例。

    应用层「先查再插」有竞态窗口（嵌入耗时期间另一请求也能通过检查），
    并发沉淀会产出重复案例 + 重复 KB 文档；部分唯一索引在数据库层兜底，
    被驳回的案例不占位，允许重新提交。
    """
    case_cols = {row[1] for row in db.execute(text("PRAGMA table_info(cases)")).fetchall()}
    if not case_cols or "status" not in case_cols:
        return
    # 存量案例的 KB 文档 id 按 source_note 约定回填（审批流之前案例是直接入库的）
    db.execute(text(
        "UPDATE cases SET kb_document_id = ("
        "  SELECT d.id FROM kb_documents d"
        "  WHERE d.source_note = '会话 #' || cases.session_id || ' 技师确认沉淀'"
        "  ORDER BY d.id DESC LIMIT 1)"
        " WHERE kb_document_id IS NULL AND session_id IS NOT NULL"
    ))
    db.commit()
    try:
        db.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_cases_session_active "
            "ON cases(session_id) WHERE session_id IS NOT NULL AND status != 'rejected'"
        ))
        db.commit()
    except IntegrityError:
        # 历史重复数据会让索引建不出来：不能因此卡住启动，索引缺失时仍靠应用层 check
        db.rollback()
        print("[migrations] cases 存在同一会话的重复案例，部分唯一索引未创建，请先清理重复数据")


def _ensure_transfer_indexes(db: Session) -> None:
    """转交审批：一张工单同一时刻最多一条 pending 申请。

    应用层「先查再插」在并发下仍有窗口（两个店员几乎同时提交），部分唯一索引
    在数据库层兜底；已处理（approved/rejected/withdrawn/closed/reassigned）不占位，
    允许再次申请。新建表由 models 的 __table_args__ 建同名索引，这里保证旧库补齐。
    """
    cols = {
        row[1]
        for row in db.execute(text("PRAGMA table_info(work_order_transfers)")).fetchall()
    }
    if not cols:
        return
    try:
        db.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_work_order_transfers_pending "
            "ON work_order_transfers(order_id) WHERE status = 'pending'"
        ))
        db.commit()
    except IntegrityError:
        db.rollback()
        print(
            "[migrations] work_order_transfers 存在同一工单的重复待审批申请，"
            "部分唯一索引未创建，请先清理重复数据"
        )
