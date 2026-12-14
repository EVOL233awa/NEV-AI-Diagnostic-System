"""演示数据：3 个明确标记虚构的车系 + 不同配置对照的演示知识、车辆。

供 `python -m backend.demo` 在隔离库调用（seed_demo_vehicles(db, owner_id)）。
约束：全部名称带「【演示·虚构】」标记，绝不外联、不触碰真实 data；嵌入向量故意不写
（只入 BM25 关键词路），使演示检索在离线/无嵌入时也稳定命中，且不会与他源向量混淆。
默认车：先把该 owner 名下所有绑定取消默认（不删除现有车），再指定车系#1 的
长续航版为唯一默认车——保证演示中有一台明确默认车。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import KbChunk, KbDocument, OwnerVehicle, User, VehicleProfile
from backend.rag.bm25 import bm25_index

MARK = "【演示·虚构】"
BRAND = f"星澜汽车{MARK}"

# 3 个虚构车系：X1（长续航版 / 标准版 两个配置对照）、X2、X3
DEMO_VEHICLES: list[dict] = [
    {
        "vin": "DEMOX1LONG0000001", "plate_no": "演A·X1001", "brand": BRAND,
        "model_name": f"星澜 X1{MARK}", "model_year": "2024", "trim_name": "长续航版",
        "power_type": "EV", "notes": f"{MARK}演示默认车：长续航配置，家用慢充为主",
    },
    {
        "vin": "DEMOX1STD00000001", "plate_no": "演A·X1002", "brand": BRAND,
        "model_name": f"星澜 X1{MARK}", "model_year": "2024", "trim_name": "标准版",
        "power_type": "EV", "notes": f"{MARK}演示对照车：标准配置，与长续航版对比充电行为",
    },
    {
        "vin": "DEMOX20000000001", "plate_no": "演A·X2001", "brand": BRAND,
        "model_name": f"星澜 X2{MARK}", "model_year": "2023", "trim_name": "舒适版",
        "power_type": "EV", "notes": f"{MARK}演示车：X2 车系",
    },
    {
        "vin": "DEMOX30000000001", "plate_no": "演A·X3001", "brand": BRAND,
        "model_name": f"星澜 X3{MARK}", "model_year": "2025", "trim_name": "高性能版",
        "power_type": "EV", "notes": f"{MARK}演示车：X3 车系（800V 高压平台）",
    },
]

# 演示知识：1 条通用 + X1 车系 + X1 两个配置对照 + X2 + X3。均含「充电慢」类检索词。
DEMO_DOCS: list[dict] = [
    {
        "title": f"充电慢通用排查{MARK}",
        "category": "charging",
        "section_path": "充电系统 > 充电慢通用排查",
        "applicability": None,  # 通用：任何车 / 无车都可用
        "content": (
            f"充电慢通用排查{MARK}：遇到充电慢、充电速度慢、快充变慢，先确认充电桩功率、"
            "枪线与充电口温度。冬季低温充电慢属常见现象，电池预热后可恢复；充电到80%后变慢"
            "多为涓流保护，属正常。通用资料适用于所有车型；车辆档案缺失时仅提供本通用信息。"
        ),
    },
    {
        "title": f"星澜 X1 充电策略{MARK}",
        "category": "charging",
        "section_path": "充电系统 > X1 车系",
        "applicability": {"brand": BRAND, "series": f"星澜 X1{MARK}"},
        "content": (
            f"星澜 X1 充电策略{MARK}：X1 车系出现快充变慢，常见于电池温度过高，建议降至常温后再充；"
            "充电到80%后变慢属正常保护。本资料用于 X1 车系（不分配置）。"
        ),
    },
    {
        "title": f"星澜 X1 长续航版 快充说明{MARK}",
        "category": "charging",
        "section_path": "充电系统 > X1 长续航版",
        "applicability": {"brand": BRAND, "series": f"星澜 X1{MARK}", "trim": "长续航版"},
        "content": (
            f"星澜 X1 长续航版 快充说明{MARK}：长续航版采用磷酸铁锂，充电慢集中在低电量冷态；"
            "快充峰值约 120kW，充电到80%后变慢明显。冬季低温充电慢建议先预热电池。"
        ),
    },
    {
        "title": f"星澜 X1 标准版 充电说明{MARK}",
        "category": "charging",
        "section_path": "充电系统 > X1 标准版",
        "applicability": {"brand": BRAND, "series": f"星澜 X1{MARK}", "trim": "标准版"},
        "content": (
            f"星澜 X1 标准版 充电说明{MARK}：标准版快充峰值约 60kW，充电速度慢于长续航版；"
            "冬季低温充电慢更明显，快充变慢时先检查充电口与桩端功率。"
        ),
    },
    {
        "title": f"星澜 X2 充电说明{MARK}",
        "category": "charging",
        "section_path": "充电系统 > X2 车系",
        "applicability": {"brand": BRAND, "series": f"星澜 X2{MARK}"},
        "content": (
            f"星澜 X2 充电说明{MARK}：X2 充电慢多与车载充电机降额有关，快充变慢时先看充电口温度；"
            "充电到80%后变慢属正常。本资料仅适用于 X2 车系。"
        ),
    },
    {
        "title": f"星澜 X3 充电说明{MARK}",
        "category": "charging",
        "section_path": "充电系统 > X3 车系",
        "applicability": {"brand": BRAND, "series": f"星澜 X3{MARK}"},
        "content": (
            f"星澜 X3 充电说明{MARK}：X3 支持 800V 高压快充，若出现充电速度慢先确认桩端电压匹配；"
            "低温下充电慢可先预热电池。本资料仅适用于 X3 车系。"
        ),
    },
]


def _ensure_vehicle(db: Session, tenant_id: int, spec: dict) -> VehicleProfile:
    existing = db.execute(
        select(VehicleProfile).where(VehicleProfile.vin == spec["vin"])
    ).scalar()
    if existing is not None:
        return existing
    profile = VehicleProfile(tenant_id=tenant_id, **spec)
    db.add(profile)
    db.flush()
    return profile


def _ensure_doc(db: Session, tenant_id: int, spec: dict) -> KbDocument | None:
    existing = db.execute(
        select(KbDocument).where(KbDocument.title == spec["title"])
    ).scalar()
    if existing is not None:
        return None
    doc = KbDocument(
        tenant_id=tenant_id,
        title=spec["title"],
        filename="",
        category=spec["category"],
        source_url="",
        source_note=spec["title"],
        status="ready",
        chunk_count=1,
        applicability=spec["applicability"],
    )
    db.add(doc)
    db.flush()
    chunk = KbChunk(
        tenant_id=tenant_id,
        document_id=doc.id,
        seq=0,
        content=spec["content"],
        section_path=spec["section_path"],
        tokens=len(spec["content"]),
    )
    db.add(chunk)
    db.flush()
    # 只入 BM25 关键词路（不写向量）：离线可检索，且不与他源向量混淆
    bm25_index.add(chunk.id, chunk.content, spec["category"])
    return doc


def seed_demo_vehicles(db: Session, owner_id: int) -> None:
    """插入演示车辆与演示知识（幂等）。owner_id 必须存在，否则静默返回。"""
    owner = db.get(User, owner_id)
    if owner is None:
        return
    tenant_id = owner.tenant_id

    # 1) 取消该 owner 名下所有车辆的默认标记（保留现有车，不删除）
    for bind in db.execute(
        select(OwnerVehicle).where(OwnerVehicle.owner_id == owner_id)
    ).scalars():
        bind.is_default = False
    db.flush()

    # 2) 车辆 + 绑定（车系#1 长续航版设为唯一默认车）
    for index, spec in enumerate(DEMO_VEHICLES):
        profile = _ensure_vehicle(db, tenant_id, spec)
        bind = db.execute(
            select(OwnerVehicle).where(
                OwnerVehicle.owner_id == owner_id,
                OwnerVehicle.vehicle_id == profile.id,
            )
        ).scalar()
        if bind is None:
            bind = OwnerVehicle(owner_id=owner_id, vehicle_id=profile.id, is_default=False)
            db.add(bind)
            db.flush()
        bind.is_default = index == 0

    # 3) 演示知识（文档 + 单块，仅 BM25）
    for spec in DEMO_DOCS:
        _ensure_doc(db, tenant_id, spec)

    db.commit()

    # 4) 重建内存 BM25，加载演示块（进程内索引懒加载时 add 会空转，这里强制装载）
    bm25_index.rebuild(db)
