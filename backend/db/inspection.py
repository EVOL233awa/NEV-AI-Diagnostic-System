"""工单检测附件数据层：报告（一次导入）与识别条目（DTC / 带单位检测数据）。

不复用知识库表：附件只为当前工单服务，tenant_id 全程隔离，删除工单附件不影响 KB。
报告外键指向 work_orders / vehicle_profiles / users，条目指向 inspection_reports。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload

from backend.core.inspection.types import (
    ENTRY_DTC,
    ENTRY_MEASUREMENT,
    ParsedEntry,
)
from backend.db.base import Base


def _now() -> datetime:
    return datetime.now()


class InspectionReport(Base):
    __tablename__ = "inspection_reports"
    __table_args__ = (
        Index("ix_inspection_reports_tenant_order", "tenant_id", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("work_orders.id", ondelete="CASCADE"), index=True
    )
    vehicle_id: Mapped[int | None] = mapped_column(
        ForeignKey("vehicle_profiles.id"), nullable=True
    )
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    source_type: Mapped[str] = mapped_column(String(16))  # pdf / csv / image
    original_filename: Mapped[str] = mapped_column(String(255), default="")
    content_type: Mapped[str] = mapped_column(String(64), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    storage_path: Mapped[str] = mapped_column(String(512), default="")

    status: Mapped[str] = mapped_column(String(16), default="parsed")  # parsed / confirmed
    parse_status: Mapped[str] = mapped_column(String(16), default="ok")  # ok / partial / failed
    parse_message: Mapped[str] = mapped_column(String(500), default="")

    detected_vin: Mapped[str] = mapped_column(String(32), default="")
    detected_plate: Mapped[str] = mapped_column(String(16), default="")
    vehicle_mismatch: Mapped[bool] = mapped_column(Boolean, default=False)
    mismatch_detail: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    pages: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    summary: Mapped[str] = mapped_column(Text, default="")
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    entries: Mapped[list["InspectionEntry"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="InspectionEntry.id",
    )


class InspectionEntry(Base):
    __tablename__ = "inspection_entries"
    __table_args__ = (
        Index("ix_inspection_entries_tenant_report", "tenant_id", "report_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    report_id: Mapped[int] = mapped_column(
        ForeignKey("inspection_reports.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # dtc / measurement / note

    code: Mapped[str] = mapped_column(String(32), default="")
    label: Mapped[str] = mapped_column(String(128), default="")
    value: Mapped[str] = mapped_column(String(64), default="")
    unit: Mapped[str] = mapped_column(String(32), default="")
    raw_text: Mapped[str] = mapped_column(Text, default="")
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    corrected: Mapped[bool] = mapped_column(Boolean, default=False)
    corrected_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    corrected_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    corrected_value: Mapped[str | None] = mapped_column(String(64), nullable=True)
    corrected_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    report: Mapped[InspectionReport] = relationship(back_populates="entries")


def effective_entry(entry: InspectionEntry) -> dict[str, str]:
    if not entry.corrected:
        return {"code": entry.code, "label": entry.label, "value": entry.value, "unit": entry.unit}
    return {
        "code": entry.corrected_code if entry.corrected_code is not None else entry.code,
        "label": entry.corrected_label if entry.corrected_label is not None else entry.label,
        "value": entry.corrected_value if entry.corrected_value is not None else entry.value,
        "unit": entry.corrected_unit if entry.corrected_unit is not None else entry.unit,
    }


def entry_payload(entry: InspectionEntry) -> dict:
    effective = effective_entry(entry)
    return {
        "id": entry.id,
        "report_id": entry.report_id,
        "kind": entry.kind,
        "code": effective["code"],
        "label": effective["label"],
        "value": effective["value"],
        "unit": effective["unit"],
        "base": {
            "code": entry.code,
            "label": entry.label,
            "value": entry.value,
            "unit": entry.unit,
        },
        "raw_text": entry.raw_text,
        "page_no": entry.page_no,
        "line_no": entry.line_no,
        "confidence": entry.confidence,
        "corrected": bool(entry.corrected),
        "created_at": entry.created_at.isoformat(timespec="minutes") if entry.created_at else None,
    }


def counts_of(entries: Iterable[InspectionEntry]) -> dict[str, int]:
    result = {"dtc": 0, "measurement": 0, "note": 0, "corrected": 0, "total": 0}
    for entry in entries:
        result[entry.kind] = result.get(entry.kind, 0) + 1
        result["total"] += 1
        if entry.corrected:
            result["corrected"] += 1
    return result


def report_payload(
    report: InspectionReport,
    *,
    include_entries: bool = False,
    include_pages: bool = False,
) -> dict:
    entries = list(report.entries)
    payload = {
        "id": report.id,
        "order_id": report.order_id,
        "vehicle_id": report.vehicle_id,
        "created_by": report.created_by,
        "source_type": report.source_type,
        "original_filename": report.original_filename,
        "content_type": report.content_type,
        "size_bytes": report.size_bytes,
        "sha256": report.sha256,
        "status": report.status,
        "parse_status": report.parse_status,
        "parse_message": report.parse_message,
        "detected_vin": report.detected_vin,
        "detected_plate": report.detected_plate,
        "vehicle_mismatch": bool(report.vehicle_mismatch),
        "mismatch_detail": report.mismatch_detail or [],
        "summary": report.summary,
        "confirmed_by": report.confirmed_by,
        "confirmed_at": report.confirmed_at.isoformat(timespec="minutes") if report.confirmed_at else None,
        "created_at": report.created_at.isoformat(timespec="minutes") if report.created_at else None,
        "updated_at": report.updated_at.isoformat(timespec="minutes") if report.updated_at else None,
        "counts": counts_of(entries),
    }
    if include_entries:
        payload["entries"] = [entry_payload(entry) for entry in entries]
    if include_pages:
        payload["pages"] = report.pages or []
    return payload


def create_report(
    db,
    *,
    tenant_id: int,
    order_id: int,
    vehicle_id: int | None,
    created_by: int | None,
    source_type: str,
    original_filename: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
    storage_path: str,
    parse_status: str,
    parse_message: str,
    detected_vin: str,
    detected_plate: str,
    vehicle_mismatch: bool,
    mismatch_detail: list[dict],
    pages: list[dict],
    parsed_entries: Iterable[ParsedEntry],
) -> InspectionReport:
    report = InspectionReport(
        tenant_id=tenant_id,
        order_id=order_id,
        vehicle_id=vehicle_id,
        created_by=created_by,
        source_type=source_type,
        original_filename=original_filename[:255],
        content_type=content_type,
        size_bytes=size_bytes,
        sha256=sha256,
        storage_path=storage_path,
        status="parsed",
        parse_status=parse_status,
        parse_message=parse_message[:500],
        detected_vin=detected_vin[:32],
        detected_plate=detected_plate[:16],
        vehicle_mismatch=vehicle_mismatch,
        mismatch_detail=mismatch_detail or None,
        pages=pages or None,
    )
    db.add(report)
    db.flush()
    for item in parsed_entries:
        report.entries.append(InspectionEntry(
            tenant_id=tenant_id,
            kind=item.kind,
            code=item.code[:32],
            label=item.label[:128],
            value=item.value[:64],
            unit=item.unit[:32],
            raw_text=item.raw_text,
            page_no=item.page_no,
            line_no=item.line_no,
            confidence=item.confidence,
        ))
    db.flush()
    return report


def get_report(db, tenant_id: int, report_id: int) -> InspectionReport | None:
    report = db.get(InspectionReport, report_id)
    if report is None or report.tenant_id != tenant_id:
        return None
    return report


def get_entry(db, tenant_id: int, report_id: int, entry_id: int) -> InspectionEntry | None:
    entry = db.get(InspectionEntry, entry_id)
    if entry is None or entry.tenant_id != tenant_id or entry.report_id != report_id:
        return None
    return entry


def list_reports(db, tenant_id: int, order_id: int, limit: int = 100) -> list[InspectionReport]:
    return list(db.execute(
        select(InspectionReport)
        .where(InspectionReport.tenant_id == tenant_id, InspectionReport.order_id == order_id)
        .options(selectinload(InspectionReport.entries))
        .order_by(InspectionReport.id.desc())
        .limit(limit)
    ).scalars().all())


def list_entries(db, tenant_id: int, report_id: int) -> list[InspectionEntry]:
    return list(db.execute(
        select(InspectionEntry)
        .where(InspectionEntry.tenant_id == tenant_id, InspectionEntry.report_id == report_id)
        .order_by(InspectionEntry.id)
    ).scalars().all())


def touch(report: InspectionReport) -> None:
    report.updated_at = _now()


def clear_correction(entry: InspectionEntry) -> None:
    entry.corrected = False
    entry.corrected_code = None
    entry.corrected_label = None
    entry.corrected_value = None
    entry.corrected_unit = None


def apply_correction(
    entry: InspectionEntry,
    *,
    code: str | None = None,
    label: str | None = None,
    value: str | None = None,
    unit: str | None = None,
) -> bool:
    """返回是否实际写入；空串表示清除该字段的修正值（回落到原识别值）。"""
    changed = False
    for field, new_value in (("code", code), ("label", label), ("value", value), ("unit", unit)):
        if new_value is None:
            continue
        setattr(entry, f"corrected_{field}", new_value.strip() or None)
        changed = True
    if changed:
        entry.corrected = True
    return changed


def _measurement_key(label: str) -> str:
    return re.sub(r"[\s:：=]+", "", label or "").lower()


def compare_reports(reports: list[InspectionReport]) -> dict:
    """按故障码 / 检测项做并排比较；同一份报告的重复识别只保留首条。"""
    report_meta = [
        {
            "id": report.id,
            "original_filename": report.original_filename,
            "source_type": report.source_type,
            "status": report.status,
            "created_at": report.created_at.isoformat(timespec="minutes") if report.created_at else None,
            "vehicle_mismatch": bool(report.vehicle_mismatch),
        }
        for report in reports
    ]
    dtc_rows: dict[str, dict] = {}
    measurement_rows: dict[str, dict] = {}
    for report in reports:
        report_key = str(report.id)
        for entry in report.entries:
            effective = effective_entry(entry)
            if entry.kind == ENTRY_DTC:
                if not effective["code"]:
                    continue
                row = dtc_rows.setdefault(effective["code"], {
                    "code": effective["code"], "label": "", "cells": {},
                })
                if not row["label"] and effective["label"]:
                    row["label"] = effective["label"]
                row["cells"].setdefault(report_key, {
                    "label": effective["label"],
                    "page_no": entry.page_no,
                    "line_no": entry.line_no,
                    "corrected": bool(entry.corrected),
                })
            elif entry.kind == ENTRY_MEASUREMENT:
                key = _measurement_key(effective["label"])
                if not key:
                    continue
                row = measurement_rows.setdefault(key, {
                    "label": effective["label"], "cells": {},
                })
                row["cells"].setdefault(report_key, {
                    "value": effective["value"],
                    "unit": effective["unit"],
                    "page_no": entry.page_no,
                    "line_no": entry.line_no,
                    "corrected": bool(entry.corrected),
                })
    return {
        "reports": report_meta,
        "dtc": sorted(dtc_rows.values(), key=lambda row: row["code"]),
        "measurements": list(measurement_rows.values()),
    }
