"""附件解析编排：按来源分派 → DTC/检测数据抽取 → 车辆标识识别与比对。"""
from __future__ import annotations

import re

from backend.core.inspection.csv_parser import parse_csv
from backend.core.inspection.dtc_extract import find_dtcs
from backend.core.inspection.image_ocr import OcrUnavailable, ocr_image
from backend.core.inspection.measurements import find_measurements
from backend.core.inspection.pdf_parser import parse_pdf
from backend.core.inspection.textnorm import normalize_text
from backend.core.inspection.types import (
    PARSE_FAILED,
    PARSE_OK,
    PARSE_PARTIAL,
    PageText,
    ParseError,
    ParseOutcome,
    ParsedEntry,
)

SOURCE_PDF = "pdf"
SOURCE_CSV = "csv"
SOURCE_IMAGE = "image"
SOURCE_TYPES = (SOURCE_PDF, SOURCE_CSV, SOURCE_IMAGE)

MAX_ENTRIES = 2000

_VIN_CHARS = set("ABCDEFGHJKLMNPRSTUVWXYZ0123456789")
_PLATE_PROVINCES = "京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼"
_PLATE_RE = re.compile(
    rf"(?<![A-Z0-9])(?P<plate>[{_PLATE_PROVINCES}][A-HJ-NP-Z][A-HJ-NP-Z0-9]{{4,5}}[A-HJ-NP-Z0-9挂学警港澳])(?![A-Z0-9])"
)


def _normalize_ascii(value: str) -> str:
    return str(value or "").upper().translate(str.maketrans({"I": "1", "O": "0", "Q": "0"}))


def normalize_vin(value: str) -> str:
    compact = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    return _normalize_ascii(compact)


def normalize_plate(value: str) -> str:
    compact = re.sub(r"[\s·.\-]", "", str(value or "")).upper()
    return _normalize_ascii(compact)


def _valid_vin(candidate: str) -> bool:
    return (
        len(candidate) == 17
        and all(char in _VIN_CHARS for char in candidate)
        and sum(char.isdigit() for char in candidate) >= 5
        and any(char.isalpha() for char in candidate)
    )


def detect_vin(text: str) -> str:
    """优先识别完整 17 位独立 token；否则只认带 VIN 标记的行，避免跨词拼接误报。"""
    for line in str(text or "").splitlines():
        upper = line.upper()
        for token in re.findall(r"(?<![A-Z0-9])[A-Z0-9]{17}(?![A-Z0-9])", upper):
            candidate = _normalize_ascii(token)
            if _valid_vin(candidate):
                return candidate
        marker = upper.find("VIN")
        if marker < 0:
            continue
        compact = re.sub(r"[^A-Z0-9]", "", upper[marker + 3:])
        candidate = _normalize_ascii(compact[:17])
        if _valid_vin(candidate):
            return candidate
    return ""


def detect_plate(text: str) -> str:
    for line in str(text or "").splitlines():
        compact = re.sub(r"[\s·.\-]", "", line.upper())
        compact = _normalize_ascii(compact)
        match = _PLATE_RE.search(compact)
        if match:
            return match.group("plate")
    return ""


def extract_entries(pages: list[PageText], *, ocr: bool = False) -> list[ParsedEntry]:
    """按页/行抽取；同一行可同时产出故障码与检测数据。"""
    entries: list[ParsedEntry] = []
    for page in pages:
        for line_no, raw_line in enumerate(page.lines, start=1):
            if not raw_line.strip():
                continue
            line = normalize_text(raw_line, ocr=ocr)
            if not line:
                continue
            entries.extend(find_dtcs(line, page.page_no, line_no))
            entries.extend(find_measurements(line, page.page_no, line_no))
    return _deduplicate(entries)


def _deduplicate(entries: list[ParsedEntry]) -> list[ParsedEntry]:
    seen: set[tuple[object, ...]] = set()
    unique: list[ParsedEntry] = []
    for entry in entries:
        key = (entry.kind, entry.code, entry.label, entry.value, entry.unit,
               entry.page_no, entry.line_no)
        if key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique


def compare_vehicle(
    profile_vin: str | None,
    profile_plate: str | None,
    detected_vin: str,
    detected_plate: str,
) -> list[dict[str, str]]:
    """档案有值且附件也识别到、且不一致时才提示，避免空档案误报。"""
    mismatches: list[dict[str, str]] = []
    if profile_vin and detected_vin and normalize_vin(profile_vin) != normalize_vin(detected_vin):
        mismatches.append({"field": "vin", "profile": profile_vin, "detected": detected_vin})
    if profile_plate and detected_plate and normalize_plate(profile_plate) != normalize_plate(detected_plate):
        mismatches.append({"field": "plate", "profile": profile_plate, "detected": detected_plate})
    return mismatches


def parse_document(data: bytes, source_type: str, suffix: str = "") -> ParseOutcome:
    """解析附件；可预期的格式错误返回 failed，不向接口层抛 500。"""
    if source_type not in SOURCE_TYPES:
        raise ValueError(f"unsupported source_type: {source_type}")

    outcome = ParseOutcome(source_type=source_type)
    try:
        if source_type == SOURCE_PDF:
            pages, status, message = parse_pdf(data)
            outcome.pages = pages
            outcome.status = status
            outcome.message = message
            outcome.entries = extract_entries(pages)
        elif source_type == SOURCE_CSV:
            entries, pages, status, message = parse_csv(data)
            outcome.pages = pages
            outcome.status = status
            outcome.message = message
            outcome.entries = entries
        else:
            ocr_lines = ocr_image(data, suffix)
            texts = [line.text for line in ocr_lines if line.text.strip()]
            if not texts:
                outcome.status = PARSE_FAILED
                outcome.message = "OCR 未识别到文字，请确认截图清晰、方向正确"
            else:
                text = "\n".join(texts)
                outcome.pages = [PageText(page_no=1, text=text, lines=text.splitlines())]
                outcome.entries = extract_entries(outcome.pages, ocr=True)
                outcome.status = PARSE_OK
    except (ParseError, OcrUnavailable) as exc:
        outcome.status = PARSE_FAILED
        outcome.message = str(exc)

    if len(outcome.entries) > MAX_ENTRIES:
        outcome.entries = outcome.entries[:MAX_ENTRIES]
        outcome.status = PARSE_PARTIAL
        outcome.message = (outcome.message + "；" if outcome.message else "") + \
            f"识别结果超过 {MAX_ENTRIES} 条，仅保留前 {MAX_ENTRIES} 条"

    combined = "\n".join(page.text for page in outcome.pages)
    outcome.detected_vin = detect_vin(combined)
    outcome.detected_plate = detect_plate(combined)
    return outcome
