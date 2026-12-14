"""车型适用范围（applicability）：规范化、通用判定、审核门槛与车辆匹配。

KbDocument.applicability（JSON）描述一条知识适用的车型范围；空/缺省＝通用。
匹配键 brand/series/model_year/trim/power_type 对应 VehicleProfile 字段：
    brand→brand、series→model_name、trim→trim_name、model_year、power_type。
source_version 为来源版本（provenance），只存储/展示，不参与车辆匹配。
review_status 为审核范围：approved/待审 pending/驳回 rejected。

检索门槛：只有 review_status 为空（旧版通用/未定义）或 approved 的知识可被检索；
pending 与 rejected 均不进入检索。

匹配语义（不混车型、缺资料退回通用）：
- 通用知识（无匹配键）：任何车都适用；无车检索只返回通用。
- 专车知识（有匹配键）：需车辆对应字段全部可确认且相等才命中；
  车辆缺该字段（资料不足）或值冲突或属他车型 → 不命中，由通用知识兜底。
"""
from __future__ import annotations

from typing import Any

MATCH_KEYS: tuple[str, ...] = ("brand", "series", "model_year", "trim", "power_type")
POWER_TYPES: tuple[str, ...] = ("EV", "PHEV", "REEV", "ICE")
REVIEW_STATUSES: tuple[str, ...] = ("approved", "pending", "rejected")
# 可检索的审核状态：空（旧版通用/未定义）与 approved
_RETRIEVABLE_STATUSES: frozenset[str] = frozenset({"", "approved"})

# 匹配键 → VehicleProfile 属性名
_VEHICLE_ATTR: dict[str, str] = {
    "brand": "brand",
    "series": "model_name",
    "trim": "trim_name",
    "model_year": "model_year",
    "power_type": "power_type",
}


def _clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _norm(value: Any) -> str:
    return _clean(value).casefold()


def normalize_applicability(raw: dict | None) -> dict | None:
    """规范化 applicability：去空白、丢弃空匹配键、校验动力/审核枚举。

    返回 None 表示“通用且无审核标记”（等同于不设范围）。
    非法 review_status / power_type 抛 ValueError（接口层转 400）。
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("applicability 需为对象")
    out: dict[str, Any] = {}
    for key in MATCH_KEYS:
        value = _clean(raw.get(key))
        if key == "power_type":
            value = value.upper()
            if value and value not in POWER_TYPES:
                raise ValueError(f"动力形式不合法：{value}（可选 {', '.join(POWER_TYPES)}）")
        if value:
            out[key] = value
    source_version = _clean(raw.get("source_version"))
    if source_version:
        out["source_version"] = source_version
    review_status = _clean(raw.get("review_status")).lower()
    if review_status:
        if review_status not in REVIEW_STATUSES:
            raise ValueError(f"审核状态不合法：{review_status}")
        out["review_status"] = review_status
    if raw.get("reviewed_by") not in (None, ""):
        try:
            out["reviewed_by"] = int(raw["reviewed_by"])
        except (TypeError, ValueError):
            pass
    reviewed_at = _clean(raw.get("reviewed_at"))
    if reviewed_at:
        out["reviewed_at"] = reviewed_at
    review_note = _clean(raw.get("review_note"))
    if review_note:
        out["review_note"] = review_note
    return out or None


def scope_fields(applicability: dict | None) -> dict[str, str]:
    """取出参与车辆匹配的非空字段（不含 source_version / 审核字段）。"""
    if not isinstance(applicability, dict):
        return {}
    return {key: _clean(applicability.get(key)) for key in MATCH_KEYS if _clean(applicability.get(key))}


def is_general(applicability: dict | None) -> bool:
    """无任何匹配键＝通用知识。"""
    return not scope_fields(applicability)


def is_eligible(applicability: dict | None) -> bool:
    """审核门槛：空（旧版通用）或 approved 可检索；pending/rejected 排除。"""
    if not isinstance(applicability, dict):
        return True
    return _clean(applicability.get("review_status")).lower() in _RETRIEVABLE_STATUSES


def _vehicle_value(vehicle: Any, key: str) -> str:
    return _clean(getattr(vehicle, _VEHICLE_ATTR[key], ""))


def matches(applicability: dict | None, vehicle: Any | None) -> bool:
    """该 applicability 是否适用于给定车辆（vehicle 为 None 表示无车）。"""
    if not is_eligible(applicability):
        return False
    fields = scope_fields(applicability)
    if not fields:
        return True  # 通用知识：任何车（含无车）都适用
    if vehicle is None:
        return False  # 专车知识在无车时不可用
    for key, want in fields.items():
        have = _vehicle_value(vehicle, key)
        if not have:
            return False  # 资料不足：无法确认，退回通用
        if key == "power_type":
            if have.upper() != want.upper():
                return False
        elif _norm(have) != _norm(want):
            return False
    return True


def match_type(applicability: dict | None, vehicle: Any | None) -> str:
    """命中的知识类型：general（通用）/ vehicle（专车范围匹配）。"""
    return "general" if is_general(applicability) else "vehicle"


def describe(applicability: dict | None) -> str:
    """人类可读的范围摘要，供管理端/测试台展示。"""
    if not isinstance(applicability, dict):
        return "通用"
    parts = []
    labels = {
        "brand": "品牌", "series": "车系", "model_year": "年款",
        "trim": "配置", "power_type": "动力",
    }
    for key in MATCH_KEYS:
        value = _clean(applicability.get(key))
        if value:
            parts.append(f"{labels[key]} {value}")
    summary = " / ".join(parts) if parts else "通用"
    source_version = _clean(applicability.get("source_version"))
    if source_version:
        summary += f"（来源 {source_version}）"
    return summary
