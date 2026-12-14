"""标准 CSV 检测数据解析。

约定表头（中英文均可，大小写/空格不敏感）：
  故障码：code / dtc / 故障码 / 故障代码
  检测项：label / item / name / 项目 / 名称 / 检测项 / 参数
  数值：  value / 数值 / 测量值 / 检测值 / 结果
  单位：  unit / 单位
  可选：  page / 页码；line / 行号；note / 备注
一行可只有故障码，或只有「检测项 + 数值 + 单位」；两者都有时各生成一条。
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata

from backend.core.inspection.dtc_extract import normalize_dtc_code
from backend.core.inspection.measurements import canonical_unit, find_measurements
from backend.core.inspection.textnorm import clean_label
from backend.core.inspection.types import (
    ENTRY_DTC,
    ENTRY_MEASUREMENT,
    PARSE_OK,
    PARSE_PARTIAL,
    PageText,
    ParseError,
    ParsedEntry,
)

_HEADER_ALIASES: dict[str, set[str]] = {
    "code": {"code", "dtc", "dtccode", "faultcode", "故障码", "故障代码", "码", "dtc码"},
    "label": {"label", "item", "name", "项目", "名称", "检测项", "检测项目", "参数", "测量项目"},
    "value": {"value", "数值", "测量值", "检测值", "结果", "读数", "值"},
    "unit": {"unit", "单位"},
    "page": {"page", "页码", "页"},
    "line": {"line", "行号", "行"},
    "note": {"note", "备注", "说明", "描述"},
}
_MAX_ROWS = 5000


def decode_text(data: bytes) -> str:
    """CSV 常见编码：UTF-8（含 BOM）优先，回退 GB18030。"""
    if b"\x00" in data[:2048]:
        raise ParseError("文件包含二进制内容，不是文本 CSV")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ParseError("CSV 编码无法识别（请另存为 UTF-8）")


def _cell_key(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    return re.sub(r"[\s_\-()（）]+", "", text)


def _field_of(value: str) -> str | None:
    key = _cell_key(value)
    if not key:
        return None
    for field, aliases in _HEADER_ALIASES.items():
        if key in aliases:
            return field
    return None


def _detect_delimiter(text: str) -> str:
    for line in text.splitlines():
        if not line.strip():
            continue
        counts = {",": line.count(","), ";": line.count(";"), "\t": line.count("\t")}
        delimiter = max(counts, key=counts.get)
        return delimiter if counts[delimiter] > 0 else ","
    return ","


def _clean_cell(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def _int_or_none(value: str) -> int | None:
    match = re.fullmatch(r"\s*(\d{1,6})\s*", value or "")
    return int(match.group(1)) if match else None


def parse_csv(data: bytes) -> tuple[list[ParsedEntry], list[PageText], str, str]:
    text = decode_text(data)
    delimiter = _detect_delimiter(text)
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header_index = -1
    columns: dict[str, int] = {}
    for index, row in enumerate(rows[:20]):
        found: dict[str, int] = {}
        for column, cell in enumerate(row):
            field = _field_of(cell)
            if field and field not in found:
                found[field] = column
        if found and ("code" in found or ("label" in found and "value" in found)):
            header_index = index
            columns = found
            break
    if header_index < 0:
        raise ParseError(
            "CSV 缺少可识别表头：至少需要 code（故障码）或 label+value（检测项+数值），单位列可选 unit"
        )

    entries: list[ParsedEntry] = []
    invalid_codes = 0
    page = PageText(page_no=1, text=text, lines=text.splitlines())
    for row_index, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        if row_index - header_index > _MAX_ROWS:
            break
        if not any((cell or "").strip() for cell in row):
            continue

        def pick(field: str) -> str:
            column = columns.get(field)
            return _clean_cell(row[column]) if column is not None and column < len(row) else ""

        line_no = _int_or_none(pick("line")) or row_index
        page_no = _int_or_none(pick("page"))
        label = clean_label(pick("label") or pick("note"), limit=60)
        raw_cells = ",".join(_clean_cell(cell) for cell in row).strip()
        raw_text = raw_cells[:500]

        code_cell = pick("code")
        if code_cell:
            code = normalize_dtc_code(code_cell)
            if code:
                entries.append(ParsedEntry(
                    kind=ENTRY_DTC,
                    code=code,
                    label=label,
                    raw_text=raw_text,
                    page_no=page_no,
                    line_no=line_no,
                ))
            else:
                invalid_codes += 1

        value = pick("value")
        if label and value:
            unit = canonical_unit(pick("unit"))
            if not unit:
                # 单位混在数值单元格里（如 356.4 V）时借用行解析器补齐
                parsed = find_measurements(f"{label} {value}", page_no, line_no)
                if len(parsed) == 1:
                    value = parsed[0].value
                    unit = parsed[0].unit
            entries.append(ParsedEntry(
                kind=ENTRY_MEASUREMENT,
                label=label,
                value=value,
                unit=unit,
                raw_text=raw_text,
                page_no=page_no,
                line_no=line_no,
            ))

    status = PARSE_OK
    message = ""
    if invalid_codes:
        status = PARSE_PARTIAL
        message = f"{invalid_codes} 行故障码格式不合法，已跳过"
    if not entries:
        status = PARSE_PARTIAL
        message = (message + "；" if message else "") + "未识别到故障码或带单位检测数据，请检查表头与内容"
    return entries, [page], status, message
