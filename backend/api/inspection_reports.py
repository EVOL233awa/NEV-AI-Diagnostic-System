"""工单检测附件接口：导入（PDF/CSV/截图 OCR）、原件回查、校正、确认与比较。

附件落在 data/inspection/<tenant>/<order>/，仅本工单可见；不进共享知识库、不外发。
角色限店员/管理员，所有读写都带 tenant_id 过滤。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.api.deps import DbSession, require_roles
from backend.core.inspection import (
    ENTRY_DTC,
    ENTRY_MEASUREMENT,
    ParseOutcome,
    compare_vehicle,
    normalize_dtc_code,
    parse_document,
)
from backend.core.inspection.measurements import canonical_unit
from backend.core.inspection.storage import (
    MAX_BYTES,
    delete_original,
    detect_source,
    resolve_original,
    safe_download_name,
    save_original,
)
from backend.db import inspection as repo
from backend.db.models import AuditLog, User, VehicleProfile
from backend.core.work_orders import record_inspection
from backend.db.work_orders import WorkOrder

router = APIRouter(prefix="/api/inspection-reports", tags=["inspection-reports"])

# 读：店员与管理员（管理员只读全店）；写：仅店员，且须为工单当前负责人
StaffUser = Annotated[User, Depends(require_roles("staff", "admin"))]
WriteUser = Annotated[User, Depends(require_roles("staff"))]

_SOURCE_LABEL = {"pdf": "文本 PDF", "csv": "标准 CSV", "image": "截图 OCR"}
_FIELD_LABEL = {"vin": "VIN", "plate": "车牌"}
_ALLOWED_HINT = "支持文本型 PDF、标准 CSV（code/label+value+unit 表头）与 PNG/JPG/BMP/TIFF/WebP 截图"


class EntryPatchIn(BaseModel):
    code: str | None = Field(default=None, max_length=32)
    label: str | None = Field(default=None, max_length=128)
    value: str | None = Field(default=None, max_length=64)
    unit: str | None = Field(default=None, max_length=32)
    reset: bool = False


class EntryCreateIn(BaseModel):
    kind: Literal["dtc", "measurement", "note"]
    code: str = Field(default="", max_length=32)
    label: str = Field(default="", max_length=128)
    value: str = Field(default="", max_length=64)
    unit: str = Field(default="", max_length=32)


class ConfirmIn(BaseModel):
    note: str = Field(default="", max_length=500)
    acknowledge_mismatch: bool = Field(
        default=False,
        description="车辆信息与档案不符时必须显式确认继续",
    )


class ReportPatchIn(BaseModel):
    vehicle_id: int | None = Field(default=None, description="重新关联车辆档案；显式 null 表示解除")


def _audit(db, user: User, action: str, detail: dict) -> None:
    db.add(AuditLog(
        tenant_id=user.tenant_id,
        user_id=user.id,
        action=action,
        detail=detail,
        ip="",
    ))


def _order_for(db, user: User, order_id: int) -> WorkOrder:
    """按归属取工单：管理员可读全店，店员仅本人负责；越权返回 404 隐藏存在性。"""
    from backend.api.work_orders import _get_order as wo_get_order

    return wo_get_order(db, order_id, user)


def _require_operator(order: WorkOrder, user: User) -> None:
    from backend.api.work_orders import require_operator

    require_operator(order, user)


def _lock_dispatch(db) -> None:
    """归属写操作前取写锁，串行化与转单/接单的并发（可重复调用）。"""
    from backend.api.work_orders import lock_dispatch

    lock_dispatch(db)


def _resolve_vehicle(db, user: User, vehicle_id: int | None) -> VehicleProfile | None:
    if vehicle_id is None:
        return None
    if vehicle_id <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "车辆 id 不合法")
    vehicle = db.get(VehicleProfile, vehicle_id)
    if vehicle is None or vehicle.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "车辆不存在")
    return vehicle


def _require_report(db, user: User, report_id: int, *, write: bool = False):
    report = repo.get_report(db, user.tenant_id, report_id)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "附件不存在")
    order = _order_for(db, user, report.order_id)
    if write:
        _require_operator(order, user)
    return report


def _ensure_editable(report) -> None:
    """已人工确认的附件锁定识别结果，避免确认摘要与正文不一致。"""
    if report.status == "confirmed":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "附件已人工确认，识别结果已锁定；如需修改请删除后重新导入",
        )


def _mismatch(vehicle: VehicleProfile | None, outcome: ParseOutcome) -> list[dict[str, str]]:
    if vehicle is None:
        return []
    return compare_vehicle(
        vehicle.vin, vehicle.plate_no, outcome.detected_vin, outcome.detected_plate,
    )


def _pages_json(outcome: ParseOutcome) -> list[dict]:
    return [
        {"page_no": page.page_no, "text": page.text.replace("\x00", "")}
        for page in outcome.pages
    ]


def _build_summary(report, note: str) -> str:
    entries = list(report.entries)
    dtc = [entry for entry in entries if entry.kind == ENTRY_DTC]
    measurements = [entry for entry in entries if entry.kind == ENTRY_MEASUREMENT]
    parts = [
        f"附件「{report.original_filename}」"
        f"（{_SOURCE_LABEL.get(report.source_type, report.source_type)}）人工确认"
    ]
    codes: list[str] = []
    for entry in dtc:
        code = repo.effective_entry(entry)["code"]
        if code and code not in codes:
            codes.append(code)
    if codes:
        shown = "、".join(codes[:6]) + ("…" if len(codes) > 6 else "")
        parts.append(f"故障码 {len(codes)} 项（{shown}）")
    else:
        parts.append("未识别到故障码")

    values: list[str] = []
    for entry in measurements:
        effective = repo.effective_entry(entry)
        text = " ".join(part for part in (
            effective["label"], effective["value"], effective["unit"],
        ) if part).strip()
        if text and text not in values:
            values.append(text)
    if values:
        shown = "、".join(values[:5]) + ("…" if len(values) > 5 else "")
        parts.append(f"检测数据 {len(values)} 项（{shown}）")
    else:
        parts.append("未识别到带单位检测数据")

    corrected = sum(1 for entry in entries if entry.corrected)
    if corrected:
        parts.append(f"已人工校正 {corrected} 项")

    if report.vehicle_mismatch:
        detail = report.mismatch_detail or []
        description = "；".join(
            f"{_FIELD_LABEL.get(item.get('field', ''), item.get('field', ''))} "
            f"附件 {item.get('detected', '')} ≠ 档案 {item.get('profile', '')}"
            for item in detail
            if isinstance(item, dict)
        ) or "识别值与车辆档案不一致"
        parts.append(f"⚠ 车辆信息不符：{description}")
    elif report.detected_vin or report.detected_plate:
        parts.append("未发现车辆信息不符")
    else:
        parts.append("未识别到车辆标识")
    if note:
        parts.append(f"确认备注：{note}")
    return "；".join(parts) + "。"


@router.get("")
def list_order_reports(
    db: DbSession,
    user: StaffUser,
    order_id: Annotated[int, Query(gt=0, description="工单 id")],
) -> dict:
    _order_for(db, user, order_id)
    reports = repo.list_reports(db, user.tenant_id, order_id)
    return {
        "order_id": order_id,
        "reports": [repo.report_payload(report) for report in reports],
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_report(
    db: DbSession,
    user: WriteUser,
    file: Annotated[UploadFile, File(description=_ALLOWED_HINT)],
    order_id: Annotated[int, Form(gt=0, description="工单 id")],
    vehicle_id: Annotated[int | None, Form(description="车辆档案 id；空则取工单关联车辆")] = None,
) -> dict:
    order = _order_for(db, user, order_id)
    _require_operator(order, user)

    if file.size is not None and file.size > MAX_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"附件超过 {MAX_BYTES // 1048576} MiB 限制",
        )
    data = await file.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "附件为空")
    if len(data) > MAX_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"附件超过 {MAX_BYTES // 1048576} MiB 限制",
        )
    filename = (file.filename or "attachment").replace("\\", "/").split("/")[-1].strip()
    filename = (filename or "attachment")[:255]
    spec = detect_source(filename, data[:32])
    if spec is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            f"不支持的文件类型；{_ALLOWED_HINT}",
        )

    # PDF/OCR 是阻塞操作（OCR 还要起 PowerShell 子进程）：放线程池，避免卡住单进程事件循环
    outcome = await run_in_threadpool(parse_document, data, spec.source_type, spec.suffix)
    # 解析耗时期间可能发生转单：取写锁后重核归属与车辆（仅在解析后重核，避免长时间持锁）
    _lock_dispatch(db)
    order = _order_for(db, user, order_id)
    _require_operator(order, user)
    if vehicle_id is None:
        vehicle_id = order.vehicle_id
    vehicle = _resolve_vehicle(db, user, vehicle_id)
    mismatches = _mismatch(vehicle, outcome)
    try:
        storage_path = save_original(user.tenant_id, order_id, data, spec.suffix)
    except OSError as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "附件保存失败") from exc

    try:
        report = repo.create_report(
            db,
            tenant_id=user.tenant_id,
            order_id=order_id,
            vehicle_id=vehicle.id if vehicle else None,
            created_by=user.id,
            source_type=spec.source_type,
            original_filename=filename,
            content_type=spec.content_type,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            storage_path=storage_path,
            parse_status=outcome.status,
            parse_message=outcome.message,
            detected_vin=outcome.detected_vin,
            detected_plate=outcome.detected_plate,
            vehicle_mismatch=bool(mismatches),
            mismatch_detail=mismatches,
            pages=_pages_json(outcome),
            parsed_entries=outcome.entries,
        )
        _audit(db, user, "inspection_upload", {
            "report_id": report.id,
            "order_id": order_id,
            "source_type": spec.source_type,
            "size_bytes": len(data),
            "parse_status": outcome.status,
        })
        db.commit()
    except Exception:
        db.rollback()
        delete_original(storage_path)
        raise
    return repo.report_payload(report, include_entries=True, include_pages=True)


@router.get("/compare")
def compare_order_reports(
    db: DbSession,
    user: StaffUser,
    order_id: Annotated[int, Query(gt=0)],
    ids: Annotated[str | None, Query(description="逗号分隔的报告 id；空=该工单全部附件")] = None,
) -> dict:
    _order_for(db, user, order_id)
    reports = repo.list_reports(db, user.tenant_id, order_id)
    if ids:
        wanted: set[int] = set()
        for raw in ids.split(","):
            raw = raw.strip()
            if not raw:
                continue
            if not raw.isdigit():
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "报告 id 列表不合法")
            wanted.add(int(raw))
        if not wanted:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "报告 id 列表不合法")
        reports = [report for report in reports if report.id in wanted]
    if len(reports) < 2:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "至少选择两份附件才能比较")
    reports = sorted(reports, key=lambda report: report.id)[:5]
    payload = repo.compare_reports(reports)
    payload["order_id"] = order_id
    return payload


@router.get("/{report_id}/file")
def download_report_file(report_id: int, db: DbSession, user: StaffUser) -> FileResponse:
    report = _require_report(db, user, report_id)
    try:
        path = resolve_original(report.storage_path)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "附件路径不可用") from exc
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "附件文件缺失")
    fallback = safe_download_name(report.original_filename).encode("ascii", "ignore").decode().strip()
    fallback = fallback or "attachment"
    utf8_name = quote(report.original_filename or "attachment", safe="")
    headers = {
        "Content-Disposition": f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{utf8_name}",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(
        path,
        media_type=report.content_type or "application/octet-stream",
        headers=headers,
    )


@router.patch("/{report_id}/entries/{entry_id}")
def correct_entry(
    report_id: int,
    entry_id: int,
    body: EntryPatchIn,
    db: DbSession,
    user: WriteUser,
) -> dict:
    _lock_dispatch(db)
    report = _require_report(db, user, report_id, write=True)
    _ensure_editable(report)
    entry = repo.get_entry(db, user.tenant_id, report_id, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "识别条目不存在")
    if body.reset:
        repo.clear_correction(entry)
    else:
        if all(value is None for value in (body.code, body.label, body.value, body.unit)):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "没有可更新的字段")
        code = body.code
        if code is not None and entry.kind == ENTRY_DTC:
            code = normalize_dtc_code(code)
            if not code:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "故障码格式不合法（如 P0A80）")
        unit = canonical_unit(body.unit) if body.unit is not None else None
        repo.apply_correction(
            entry, code=code, label=body.label, value=body.value, unit=unit,
        )
    repo.touch(report)
    _audit(db, user, "inspection_correct", {
        "report_id": report_id,
        "entry_id": entry_id,
        "corrected": bool(entry.corrected),
    })
    db.commit()
    return {
        "entry": repo.entry_payload(entry),
        "counts": repo.counts_of(report.entries),
    }


@router.post("/{report_id}/entries", status_code=status.HTTP_201_CREATED)
def add_entry(
    report_id: int,
    body: EntryCreateIn,
    db: DbSession,
    user: WriteUser,
) -> dict:
    _lock_dispatch(db)
    report = _require_report(db, user, report_id, write=True)
    _ensure_editable(report)
    code = normalize_dtc_code(body.code) if body.code else ""
    label = body.label.strip()
    value = body.value.strip()
    unit = canonical_unit(body.unit) if body.unit else ""
    if body.kind == ENTRY_DTC and not code:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "故障码格式不合法（如 P0A80）")
    if body.kind == ENTRY_MEASUREMENT and not (label and value):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "检测数据至少填写项目与数值")
    if body.kind == "note" and not (label or value):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "备注内容不能为空")

    entry = repo.InspectionEntry(
        tenant_id=user.tenant_id,
        kind=body.kind,
        code=code[:32],
        label=(label or value)[:128],
        value="" if body.kind != ENTRY_MEASUREMENT else value[:64],
        unit=unit[:32],
        raw_text="手动添加",
    )
    report.entries.append(entry)
    repo.touch(report)
    db.flush()
    _audit(db, user, "inspection_entry_add", {
        "report_id": report_id,
        "entry_id": entry.id,
        "kind": body.kind,
    })
    db.commit()
    return {"entry": repo.entry_payload(entry), "counts": repo.counts_of(report.entries)}


@router.delete("/{report_id}/entries/{entry_id}")
def delete_entry(
    report_id: int,
    entry_id: int,
    db: DbSession,
    user: WriteUser,
) -> dict:
    _lock_dispatch(db)
    report = _require_report(db, user, report_id, write=True)
    _ensure_editable(report)
    entry = repo.get_entry(db, user.tenant_id, report_id, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "识别条目不存在")
    db.delete(entry)
    repo.touch(report)
    _audit(db, user, "inspection_entry_delete", {
        "report_id": report_id,
        "entry_id": entry_id,
    })
    db.commit()
    return {"ok": True, "counts": repo.counts_of(report.entries)}


@router.post("/{report_id}/confirm")
def confirm_report(
    report_id: int,
    body: ConfirmIn,
    db: DbSession,
    user: WriteUser,
) -> dict:
    _lock_dispatch(db)
    report = _require_report(db, user, report_id, write=True)
    if report.status == "confirmed":
        return {
            "id": report.id,
            "status": report.status,
            "summary": report.summary,
            "already_confirmed": True,
            "counts": repo.counts_of(report.entries),
        }
    counts = repo.counts_of(report.entries)
    if counts["total"] == 0:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "附件没有识别条目，不能确认；请先校正或手动添加识别结果",
        )
    if report.vehicle_mismatch and not body.acknowledge_mismatch:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "车辆信息与档案不符，请先核对车辆档案，或显式确认车辆不符后继续",
        )
    order = _order_for(db, user, report.order_id)
    if order.status not in ("arrived", "awaiting_confirm"):
        raise HTTPException(status.HTTP_409_CONFLICT, "请在已到店或待客户确认阶段确认检测报告")
    summary = _build_summary(report, body.note.strip())
    record_inspection(db, order, user, [summary], f"检测报告 #{report.id} 确认回填")
    report.status = "confirmed"
    report.summary = summary
    report.confirmed_by = user.id
    report.confirmed_at = datetime.now()
    repo.touch(report)
    _audit(db, user, "inspection_confirm", {
        "report_id": report.id,
        "order_id": report.order_id,
    })
    db.commit()
    return {
        "id": report.id,
        "status": report.status,
        "summary": summary,
        "already_confirmed": False,
        "counts": repo.counts_of(report.entries),
    }


@router.patch("/{report_id}")
def patch_report(
    report_id: int,
    body: ReportPatchIn,
    db: DbSession,
    user: WriteUser,
) -> dict:
    _lock_dispatch(db)
    report = _require_report(db, user, report_id, write=True)
    _ensure_editable(report)
    if "vehicle_id" not in body.model_fields_set:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "没有可更新的字段")
    vehicle = _resolve_vehicle(db, user, body.vehicle_id)
    report.vehicle_id = vehicle.id if vehicle else None
    mismatches = compare_vehicle(
        vehicle.vin if vehicle else None,
        vehicle.plate_no if vehicle else None,
        report.detected_vin,
        report.detected_plate,
    )
    report.vehicle_mismatch = bool(mismatches)
    report.mismatch_detail = mismatches or None
    repo.touch(report)
    _audit(db, user, "inspection_relink_vehicle", {
        "report_id": report.id,
        "vehicle_id": report.vehicle_id,
        "mismatch": report.vehicle_mismatch,
    })
    db.commit()
    return repo.report_payload(report, include_entries=True, include_pages=True)


@router.delete("/{report_id}")
def delete_report(report_id: int, db: DbSession, user: WriteUser) -> dict:
    _lock_dispatch(db)
    report = _require_report(db, user, report_id, write=True)
    storage_path = report.storage_path
    db.delete(report)
    _audit(db, user, "inspection_delete", {
        "report_id": report_id,
        "order_id": report.order_id,
    })
    db.commit()
    delete_original(storage_path)
    return {"ok": True}


@router.get("/{report_id}")
def get_report_detail(report_id: int, db: DbSession, user: StaffUser) -> dict:
    report = _require_report(db, user, report_id)
    return repo.report_payload(report, include_entries=True, include_pages=True)
