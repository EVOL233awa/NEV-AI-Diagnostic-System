"""工单检测附件解析包（独立于知识库；不依赖 backend.config 即可导入）。"""
from __future__ import annotations

from backend.core.inspection.parser import (
    MAX_ENTRIES,
    SOURCE_CSV,
    SOURCE_IMAGE,
    SOURCE_PDF,
    SOURCE_TYPES,
    compare_vehicle,
    detect_plate,
    detect_vin,
    normalize_plate,
    normalize_vin,
    parse_document,
)
from backend.core.inspection.dtc_extract import normalize_dtc_code
from backend.core.inspection.types import (
    ENTRY_DTC,
    ENTRY_KINDS,
    ENTRY_MEASUREMENT,
    ENTRY_NOTE,
    PARSE_FAILED,
    PARSE_OK,
    PARSE_PARTIAL,
    PageText,
    ParsedEntry,
    ParseError,
    ParseOutcome,
)

__all__ = [
    "ENTRY_DTC",
    "ENTRY_KINDS",
    "ENTRY_MEASUREMENT",
    "ENTRY_NOTE",
    "MAX_ENTRIES",
    "PARSE_FAILED",
    "PARSE_OK",
    "PARSE_PARTIAL",
    "PageText",
    "ParseError",
    "ParseOutcome",
    "ParsedEntry",
    "SOURCE_CSV",
    "SOURCE_IMAGE",
    "SOURCE_PDF",
    "SOURCE_TYPES",
    "compare_vehicle",
    "detect_plate",
    "detect_vin",
    "normalize_plate",
    "normalize_vin",
    "normalize_dtc_code",
    "parse_document",
]
