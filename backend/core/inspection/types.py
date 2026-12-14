"""附件解析的中间数据结构（不依赖 backend.config，可独立测试）。"""
from __future__ import annotations

from dataclasses import dataclass, field


ENTRY_DTC = "dtc"
ENTRY_MEASUREMENT = "measurement"
ENTRY_NOTE = "note"
ENTRY_KINDS = (ENTRY_DTC, ENTRY_MEASUREMENT, ENTRY_NOTE)

PARSE_OK = "ok"
PARSE_PARTIAL = "partial"
PARSE_FAILED = "failed"


@dataclass
class ParsedEntry:
    """一条可回溯到页码/行号的识别结果。"""

    kind: str
    code: str = ""
    label: str = ""
    value: str = ""
    unit: str = ""
    raw_text: str = ""
    page_no: int | None = None
    line_no: int | None = None
    confidence: float | None = None


@dataclass
class PageText:
    """一页原文：text 与 lines 同步，line_no 以 lines 的 1 基下标为准。"""

    page_no: int
    text: str
    lines: list[str] = field(default_factory=list)


@dataclass
class ParseOutcome:
    source_type: str
    entries: list[ParsedEntry] = field(default_factory=list)
    pages: list[PageText] = field(default_factory=list)
    detected_vin: str = ""
    detected_plate: str = ""
    status: str = PARSE_OK
    message: str = ""


class ParseError(RuntimeError):
    """附件内容不可解析（格式损坏、表头缺失等可预期失败）。"""
