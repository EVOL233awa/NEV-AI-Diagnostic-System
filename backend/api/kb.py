"""知识库路由：文档上传 / 列表 / 分块预览 / 删除 / 检索测试台 / 车型范围编辑审核。

v2.3.0 增加车型适用范围（applicability）：上传可带品牌/车系/年款/配置/动力形式/
来源版本，管理员可编辑并审核；检索测试台可按车辆过滤（通用+匹配该车，缺资料退回通用）。
"""
from __future__ import annotations

import json

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.api.deps import DbSession, require_roles
from backend.db.models import KbChunk, KbDocument, User, VehicleProfile
from backend.rag import retrieve, vehicle_scope
from backend.rag.ingest import delete_document, ingest_document, set_review, update_document

router = APIRouter(prefix="/api/kb", tags=["kb"])

ALLOWED_SUFFIXES = {".pdf", ".docx", ".md", ".markdown", ".txt", ".csv", ".json"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=512)
    category: str | None = None
    top_k: int = Field(default=5, ge=1, le=20)
    # 车型测试：传车辆 id 时按该车过滤适用性；不传＝只看通用知识
    vehicle_id: int | None = None


class EditDocumentIn(BaseModel):
    title: str | None = Field(default=None, max_length=256)
    category: str | None = Field(default=None, max_length=32)
    source_url: str | None = Field(default=None, max_length=512)
    source_note: str | None = Field(default=None, max_length=512)
    applicability: dict | None = None


class ReviewIn(BaseModel):
    status: str
    note: str = Field(default="", max_length=500)


def _serialize_doc(doc: KbDocument) -> dict:
    return {
        "id": doc.id,
        "title": doc.title,
        "filename": doc.filename,
        "category": doc.category,
        "source_url": doc.source_url,
        "source_note": doc.source_note,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "applicability": doc.applicability if isinstance(doc.applicability, dict) else None,
    }


def _applicability_from_form(
    applicability: str | None,
    *,
    brand: str = "",
    series: str = "",
    model_year: str = "",
    trim: str = "",
    power_type: str = "",
    source_version: str = "",
    review_status: str = "",
) -> dict | None:
    """合并 JSON 串与结构化表单字段，规范化 applicability；非法值转 400。"""
    data: dict = {}
    if applicability:
        try:
            parsed = json.loads(applicability)
        except json.JSONDecodeError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "applicability 需为合法 JSON") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "applicability 需为 JSON 对象")
        data.update(parsed)
    for key, value in (
        ("brand", brand),
        ("series", series),
        ("model_year", model_year),
        ("trim", trim),
        ("power_type", power_type),
        ("source_version", source_version),
        ("review_status", review_status),
    ):
        if value:
            data[key] = value
    try:
        return vehicle_scope.normalize_applicability(data)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.get("/documents")
def list_documents(user: Annotated[User, Depends(require_roles("staff", "admin"))], db: DbSession) -> dict:
    docs = db.execute(
        select(KbDocument).order_by(KbDocument.created_at.desc())
    ).scalars().all()
    return {"documents": [_serialize_doc(d) for d in docs]}


@router.post("/documents", status_code=status.HTTP_201_CREATED)
async def upload_document(
    user: Annotated[User, Depends(require_roles("admin"))],
    db: DbSession,
    file: UploadFile | None = File(default=None),
    title: str | None = Form(default=None),
    category: str = Form(default="general"),
    source_url: str = Form(default=""),
    source_note: str = Form(default=""),
    markdown_text: str | None = Form(default=None),
    applicability: str | None = Form(default=None),
    brand: str = Form(default=""),
    series: str = Form(default=""),
    model_year: str = Form(default=""),
    trim: str = Form(default=""),
    power_type: str = Form(default=""),
    source_version: str = Form(default=""),
    review_status: str = Form(default="pending"),
) -> dict:
    """上传文件（multipart）或直接提交 markdown_text 建文档，可带车型适用范围。"""
    appl = _applicability_from_form(
        applicability, brand=brand, series=series, model_year=model_year,
        trim=trim, power_type=power_type, source_version=source_version,
        review_status=review_status,
    )
    try:
        if file is not None:
            suffix = ("." + (file.filename or "").rsplit(".", 1)[-1]).lower() if file.filename else ""
            if suffix not in ALLOWED_SUFFIXES:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"不支持的文件类型 {suffix}，支持：{sorted(ALLOWED_SUFFIXES)}")
            if file.size is not None and file.size > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    f"文件超过 {MAX_UPLOAD_BYTES // 1048576} MiB 限制",
                )
            data = await file.read(MAX_UPLOAD_BYTES + 1)
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    f"文件超过 {MAX_UPLOAD_BYTES // 1048576} MiB 限制",
                )
            doc, chunks = ingest_document(
                db,
                title=title or (file.filename or "未命名").rsplit(".", 1)[0],
                category=category,
                filename=file.filename or "",
                source_url=source_url,
                source_note=source_note,
                file_bytes=data,
                file_kind=suffix,
                applicability=appl,
            )
        elif markdown_text:
            if len(markdown_text) > MAX_TEXT_CHARS:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    f"文本超过 {MAX_TEXT_CHARS} 字符限制",
                )
            doc, chunks = ingest_document(
                db,
                title=title or "未命名文档",
                category=category,
                source_url=source_url,
                source_note=source_note,
                markdown_text=markdown_text,
                applicability=appl,
            )
        else:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "缺少文件或文本内容")
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return {"id": doc.id, "title": doc.title, "chunk_count": doc.chunk_count, "status": doc.status}


@router.patch("/documents/{doc_id}")
def edit_document(
    doc_id: int,
    body: EditDocumentIn,
    user: Annotated[User, Depends(require_roles("admin"))],
    db: DbSession,
) -> dict:
    """编辑文档元数据与车型范围（不重新分块）。applicability 显式传 null 表示清空为通用。"""
    if db.get(KbDocument, doc_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "文档不存在")
    kwargs: dict = {}
    if body.title is not None:
        kwargs["title"] = body.title
    if body.category is not None:
        kwargs["category"] = body.category
    if body.source_url is not None:
        kwargs["source_url"] = body.source_url
    if body.source_note is not None:
        kwargs["source_note"] = body.source_note
    if "applicability" in body.model_fields_set:
        try:
            vehicle_scope.normalize_applicability(body.applicability)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        scope = {k: v for k, v in (body.applicability or {}).items()
                 if k in (*vehicle_scope.MATCH_KEYS, "source_version")}
        kwargs["applicability"] = {**scope, "review_status": "pending"}
    doc = update_document(db, doc_id, **kwargs)  # type: ignore[arg-type]
    assert doc is not None
    return _serialize_doc(doc)


@router.post("/documents/{doc_id}/review")
def review_document(
    doc_id: int,
    body: ReviewIn,
    user: Annotated[User, Depends(require_roles("admin"))],
    db: DbSession,
) -> dict:
    """管理员审核：approved 可检索 / pending 与 rejected 均不进检索（软撤下）。"""
    if body.status not in vehicle_scope.REVIEW_STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"审核状态需为 {vehicle_scope.REVIEW_STATUSES}")
    doc = set_review(db, doc_id, body.status, reviewer_id=user.id, note=body.note)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "文档不存在")
    return _serialize_doc(doc)


@router.get("/scope-options")
def scope_options(user: Annotated[User, Depends(require_roles("staff", "admin"))], db: DbSession) -> dict:
    """车型范围候选项：从本租户车辆档案与已入库 applicability 汇总去重。"""
    brands: set[str] = set()
    series: set[str] = set()
    years: set[str] = set()
    power_types: set[str] = set()
    trims: set[str] = set()
    for v in db.execute(
        select(VehicleProfile).where(VehicleProfile.tenant_id == user.tenant_id)
    ).scalars():
        if v.brand:
            brands.add(v.brand)
        if v.model_name:
            series.add(v.model_name)
        if v.model_year:
            years.add(v.model_year)
        if v.power_type:
            power_types.add(v.power_type)
        trim_name = str(getattr(v, "trim_name", "") or "")
        if trim_name:
            trims.add(trim_name)
    for appl in db.execute(
        select(KbDocument.applicability).where(KbDocument.tenant_id == user.tenant_id)
    ).scalars():
        if not isinstance(appl, dict):
            continue
        for key, bucket in (
            ("brand", brands), ("series", series), ("model_year", years),
            ("power_type", power_types), ("trim", trims),
        ):
            value = str(appl.get(key) or "").strip()
            if value:
                bucket.add(value)
    return {
        "brands": sorted(brands),
        "series": sorted(series),
        "model_years": sorted(years),
        "power_types": sorted(power_types),
        "trims": sorted(trims),
    }


@router.get("/documents/{doc_id}/chunks")
def list_chunks(doc_id: int, user: Annotated[User, Depends(require_roles("admin"))], db: DbSession) -> dict:
    if db.get(KbDocument, doc_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "文档不存在")
    chunks = db.execute(
        select(KbChunk).where(KbChunk.document_id == doc_id).order_by(KbChunk.seq)
    ).scalars().all()
    return {
        "chunks": [
            {"id": c.id, "seq": c.seq, "section_path": c.section_path, "page_no": c.page_no, "content": c.content}
            for c in chunks
        ]
    }


@router.delete("/documents/{doc_id}")
def remove_document(doc_id: int, user: Annotated[User, Depends(require_roles("admin"))], db: DbSession) -> dict:
    if not delete_document(db, doc_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "文档不存在")
    return {"ok": True}


@router.post("/search")
def kb_search(body: SearchIn, user: Annotated[User, Depends(require_roles("staff", "admin"))], db: DbSession) -> dict:
    """检索测试台：输入查询看命中结果（调参用）；可传 vehicle_id 验证车型范围过滤。"""
    vehicle = None
    if body.vehicle_id is not None:
        vehicle = db.get(VehicleProfile, body.vehicle_id)
        if vehicle is None or vehicle.tenant_id != user.tenant_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "车辆不存在")
    results = retrieve.search(db, body.query, category=body.category, top_k=body.top_k, vehicle=vehicle)
    return {
        "query": body.query,
        "vehicle_id": body.vehicle_id,
        "results": [
            {
                "chunk_id": r.chunk_id,
                "document": r.document_title,
                "category": r.category,
                "section": r.section_path,
                "page_no": r.page_no,
                "score": r.score,
                "legs": r.legs,
                "content": r.content,
                "applicability": r.applicability,
                "scope_match": r.scope_match,
                "scope_label": vehicle_scope.describe(r.applicability),
            }
            for r in results
        ],
    }
