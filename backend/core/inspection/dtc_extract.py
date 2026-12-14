"""故障码识别：正则抽取 + OCR 常见字符修正（O→0、I→1 等）。"""
from __future__ import annotations

import re

from backend.core.inspection.textnorm import clean_label
from backend.core.inspection.types import ENTRY_DTC, ParsedEntry

# 首字母 P/B/C/U + 4 位十六进制；允许故障码中间被空格或冒号拆开
_DTC_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<lead>[PBCU])\s*[-–—:：]?\s*(?P<body>[0-9A-Za-z]{4})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
# 只有确定不在十六进制字符集里的误识别才做替换，B/C/D/E/F/A 原样保留
_OCR_BODY_FIX = str.maketrans({
    "O": "0", "o": "0",
    "I": "1", "i": "1", "L": "1", "l": "1",
    "S": "5", "s": "5",
    "Z": "2", "z": "2",
    "G": "6", "g": "6",
    "T": "7", "t": "7",
    "Q": "0", "q": "0",
})
_CODE_RE = re.compile(r"^[PBCU][0-9A-F]{4}$")


def normalize_dtc_code(value: str) -> str:
    """把任意手写/OCR 故障码归一为 P0A80 形式；不合法时返回空串。"""
    text = re.sub(r"\s+", "", str(value or "")).upper()
    if len(text) != 5:
        return ""
    lead = text[0]
    body = text[1:].translate(_OCR_BODY_FIX)
    code = f"{lead}{body}"
    return code if _CODE_RE.match(code) else ""


def find_dtcs(line: str, page_no: int | None, line_no: int | None) -> list[ParsedEntry]:
    matches = list(_DTC_RE.finditer(line))
    entries: list[ParsedEntry] = []
    for index, match in enumerate(matches):
        code = normalize_dtc_code(match.group("lead") + match.group("body"))
        if not code:
            continue
        tail_end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
        label = clean_label(line[match.end():tail_end], limit=60)
        entries.append(ParsedEntry(
            kind=ENTRY_DTC,
            code=code,
            label=label,
            raw_text=line.strip()[:500],
            page_no=page_no,
            line_no=line_no,
        ))
    return entries
