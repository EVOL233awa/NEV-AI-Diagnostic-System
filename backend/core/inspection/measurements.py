"""带单位检测数据识别：数值 + 单位 + 前置项目名，支持常见 OCR 变体。"""
from __future__ import annotations

import re

from backend.core.inspection.dtc_extract import normalize_dtc_code
from backend.core.inspection.textnorm import clean_label
from backend.core.inspection.types import ENTRY_MEASUREMENT, ParsedEntry

# 长单位在前，避免 km/h 被 km 抢先匹配、MWh 被 Wh 抢先匹配
_UNITS = (
    "km/h", "N·m", "MOhm", "kOhm", "mOhm", "Ohm", "MΩ", "mΩ", "kΩ", "Ω",
    "kWh", "MWh", "Wh", "mAh", "Ah", "kW", "mV", "kV", "V", "mA", "kA", "A",
    "kPa", "MPa", "Pa", "bar", "rpm", "km", "kHz", "Hz", "ms", "min", "h", "s",
    "%", "°C", "℃", "C",
)
_UNIT_PATTERN = "|".join(re.escape(unit) for unit in sorted(_UNITS, key=len, reverse=True))

# 数值前禁止紧贴 ASCII 字母/数字：避免把 P0A80 里的 "0A" 识别成测量值
_ASCII_ALNUM = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
_MEASURE_RE = re.compile(
    rf"(?P<neg>[-−+一])?\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>{_UNIT_PATTERN})(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def canonical_unit(raw: str) -> str:
    """单位归一；OCR 常输出 MOhm/％/0C 等变体。"""
    unit = (raw or "").strip().replace("Ω", "Ω")
    low = unit.lower()
    if unit in ("mΩ", "mω"):
        return "mΩ"
    if unit == "MΩ":
        return "MΩ"
    if unit == "kΩ":
        return "kΩ"
    if unit == "Ω":
        return "Ω"
    if low == "mohm":
        # 新能源检测报告里的绝缘电阻以兆欧为主；OCR 丢大小写时按 MΩ 处理
        return "MΩ"
    if low == "kohm":
        return "kΩ"
    if low == "ohm":
        return "Ω"
    if low in ("c", "°c", "0c"):
        return "°C"
    simple = {
        "v": "V", "mv": "mV", "kv": "kV",
        "a": "A", "ma": "mA", "ka": "kA",
        "w": "W", "kw": "kW", "wh": "Wh", "kwh": "kWh", "mwh": "MWh",
        "ah": "Ah", "mah": "mAh",
        "hz": "Hz", "khz": "kHz",
        "pa": "Pa", "kpa": "kPa", "mpa": "MPa",
        "kmh": "km/h", "nm": "N·m", "n·m": "N·m",
        "bar": "bar", "rpm": "rpm", "km": "km",
        "ms": "ms", "s": "s", "min": "min", "h": "h",
        "%": "%",
    }
    return simple.get(low, unit)


def _signed(neg: str | None, number: str) -> str:
    if neg in ("-", "−", "一"):
        return f"-{number}"
    return number


def find_measurements(line: str, page_no: int | None, line_no: int | None) -> list[ParsedEntry]:
    entries: list[ParsedEntry] = []
    for match in _MEASURE_RE.finditer(line):
        num_start = match.start("num")
        if num_start > 0 and line[num_start - 1] in _ASCII_ALNUM:
            # 数值紧贴 ASCII 字母/数字：通常是故障码或 VIN 片段（如 P0A80 的 0A）
            continue
        label = clean_label(line[:match.start()], limit=40)
        if not label:
            continue
        if normalize_dtc_code(label):
            continue  # 以故障码当标签的伪测量
        entries.append(ParsedEntry(
            kind=ENTRY_MEASUREMENT,
            label=label,
            value=_signed(match.group("neg"), match.group("num")),
            unit=canonical_unit(match.group("unit")),
            raw_text=line.strip()[:500],
            page_no=page_no,
            line_no=line_no,
        ))
    return entries
