"""门店工单表：临时客户、预约/工位、检测到交车、假设与案例关联。

本模块只定义新表，不反向 import models；模型注册由 models.py 末尾导入本模块完成。
所有表带 tenant_id，查询在 API 层强制按租户隔离。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base

# 工单生命周期：检测 → 待客户确认 → 维修 → 待交车 → 完成；
# 到店前可爽约，任意未终态可取消。
WORK_ORDER_STATUSES = (
    "pending",  # 待接车
    "arrived",  # 已到店 / 检测中
    "awaiting_confirm",  # 检测完成，待客户确认
    "repairing",  # 维修中
    "awaiting_delivery",  # 待交车
    "completed",  # 已完成
    "cancelled",  # 已取消
    "no_show",  # 客户爽约
)
ACTIVE_STATUSES = ("pending", "arrived", "awaiting_confirm", "repairing", "awaiting_delivery")
TERMINAL_STATUSES = ("completed", "cancelled", "no_show")

# 工位编号固定集合：容量 = 每个工位同一时段只接一台车；API 层自动分配时遍历此表。
SHOP_BAYS = ("1", "2", "3")


def _now() -> datetime:
    return datetime.now()


class WorkOrder(Base):
    """门店工单：一车一单，承载预约、检测、维修、交车与回访。

    customer_id 可空 → 临时客户（姓名/电话快照 + contact_authorized 授权标记）。
    vehicle_id 可空 → 未建档车辆（plate/brand/model/year 快照）。
    appointment_id 可空 → 从旧预约转入时留痕；session_id 可空 → 无诊断会话的接诊单。
    """

    __tablename__ = "work_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    order_no: Mapped[str] = mapped_column(String(40), default="", index=True)

    customer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(64), default="")
    customer_phone: Mapped[str] = mapped_column(String(32), default="")
    # 记录联系方式必须由客户明确授权；未授权时 phone 一律为空（API 校验）
    contact_authorized: Mapped[bool] = mapped_column(Boolean, default=False)
    contact_note: Mapped[str] = mapped_column(String(200), default="")

    vehicle_id: Mapped[int | None] = mapped_column(
        ForeignKey("vehicle_profiles.id"), nullable=True, index=True
    )
    vehicle_plate: Mapped[str] = mapped_column(String(16), default="")
    vehicle_brand: Mapped[str] = mapped_column(String(64), default="")
    vehicle_model: Mapped[str] = mapped_column(String(64), default="")
    vehicle_year: Mapped[str] = mapped_column(String(16), default="")

    appointment_id: Mapped[int | None] = mapped_column(
        ForeignKey("appointments.id"), nullable=True, index=True
    )
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(16), default="staff")  # staff / walk_in / appointment / rework

    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    note: Mapped[str] = mapped_column(Text, default="")

    assigned_tech_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    appointment_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=60)
    bay_no: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)

    arrived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # None = 尚未询问客户；True/False = 客户确认/不确认
    customer_confirmed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancel_reason: Mapped[str] = mapped_column(String(500), default="")
    no_show_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # 检测事实（人工记录，与 AI 假设分开）：[{"item": ..., "value": ...}] 或字符串列表
    inspection_facts: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # 建单时的 AI 诊断快照（latest_usable_diag 归一化；无会话为 None）
    ai_diag_snapshot: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    repair_result: Mapped[str] = mapped_column(Text, default="")
    # 完工后对 AI 结论的人工纠正（不改原始 AI 快照）
    corrected_result: Mapped[str] = mapped_column(Text, default="")

    # 复核门槛：案例沉淀要求 completed + reviewed_at 非空 + review_approved
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    review_note: Mapped[str] = mapped_column(String(500), default="")

    # 回访/返修：rework_of_id 指向被返修的源工单
    rework_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("work_orders.id"), nullable=True, index=True
    )
    follow_up_result: Mapped[str] = mapped_column(String(32), default="")
    follow_up_note: Mapped[str] = mapped_column(Text, default="")
    follow_up_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    follow_up_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class WorkOrderTimeline(Base):
    """工单时间线：谁在什么状态做了什么（责任人追溯）。"""

    __tablename__ = "work_order_timeline"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    work_order_id: Mapped[int] = mapped_column(
        ForeignKey("work_orders.id"), index=True
    )
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    actor_name: Mapped[str] = mapped_column(String(64), default="")
    action: Mapped[str] = mapped_column(String(32), index=True)
    from_status: Mapped[str] = mapped_column(String(16), default="")
    to_status: Mapped[str] = mapped_column(String(16), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)


class WorkOrderHypothesis(Base):
    """工单级假设状态：确认 / 排除 / 重开（与 AI 快照分开，可反复调整）。"""

    __tablename__ = "work_order_hypotheses"
    __table_args__ = (
        UniqueConstraint("work_order_id", "title", name="uq_work_order_hypothesis"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    work_order_id: Mapped[int] = mapped_column(
        ForeignKey("work_orders.id"), index=True
    )
    title: Mapped[str] = mapped_column(String(256), default="")
    state: Mapped[str] = mapped_column(String(16), default="proposed")  # proposed/confirmed/excluded/reopened
    note: Mapped[str] = mapped_column(Text, default="")
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class WorkOrderCase(Base):
    """工单 ↔ 案例关联（不改 cases 老表）。

    active=True 表示该工单当前有效的案例；驳回时置 False，允许重新提交。
    部分唯一索引在数据库层防并发重复提交（同一工单同时只有一条 active）。
    """

    __tablename__ = "work_order_cases"
    __table_args__ = (
        Index(
            "ix_work_order_cases_active",
            "work_order_id",
            unique=True,
            sqlite_where=text("active = 1"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    work_order_id: Mapped[int] = mapped_column(ForeignKey("work_orders.id"), index=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


# 转交申请/紧急转派状态：
# pending 待审批；approved 管理员已批准；rejected 管理员驳回；withdrawn 申请人撤回；
# closed 工单结束时自动关闭；reassigned 管理员紧急转派留痕。
TRANSFER_STATUSES = ("pending", "approved", "rejected", "withdrawn", "closed", "reassigned")


class WorkOrderTransfer(Base):
    """工单负责人转交申请与管理员紧急转派留痕。

    店员只能对本人负责的在办工单提交原因（不指定接手人），由管理员选人审批：
    - from_tech_id：申请时的原负责人（申请/驳回/撤回后仍为其，维持负责关系）；
    - to_tech_id：审批批准或紧急转派后确定的接手人，申请阶段为空；
    - requested_by：发起人（店员申请或管理员紧急转派）；
    - decided_by / decided_at / decision_note：审批或撤回的处理人与说明。

    同一工单同一时刻最多一条 pending：部分唯一索引（见 __table_args__ 与
    migrations._ensure_transfer_indexes）在数据库层兜底并发重复申请。
    """

    __tablename__ = "work_order_transfers"
    __table_args__ = (
        Index(
            "ix_work_order_transfers_pending",
            "order_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("work_orders.id"), index=True)
    from_tech_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    to_tech_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    decision_note: Mapped[str] = mapped_column(Text, default="")
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
