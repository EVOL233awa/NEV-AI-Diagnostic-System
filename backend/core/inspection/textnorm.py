"""文本归一化：全角转半角、CJK 字间空格清理、常见 OCR 误识别修正。

只做解析前的最小必要清洗；原文另存 reports.pages 供回查，不在原文上做替换。
"""
from __future__ import annotations

import re
import unicodedata

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_GAP_RE = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])")
_SPACE_RE = re.compile(r"[ \t\u00a0\u3000]+")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# OCR 常把小数点识别成居中点或带空格的点：356 · 4 / 356 . 4 → 356.4
_DOT_OCR_RE = re.compile(r"(?<=\d)\s*[.·•・]\s*(?=\d)")
# OCR 常把摄氏度的「°」识别成 0：32.5 0C → 32.5 °C
_TEMP_OCR_RE = re.compile(r"(?<=\d)\s+0\s*[cC](?![A-Za-z0-9])")
_MINUS_OCR_RE = re.compile(r"(?<=\s)一(?=\s*[-+]?\d)")


def normalize_text(text: str, *, ocr: bool = False) -> str:
    """逐行归一化；保留换行，供页码/行号对齐。"""
    if not text:
        return ""
    result = unicodedata.normalize("NFKC", text)
    result = _CONTROL_RE.sub(" ", result)
    lines: list[str] = []
    for raw_line in result.splitlines():
        line = raw_line
        if ocr:
            line = _MINUS_OCR_RE.sub("-", line)
            line = _DOT_OCR_RE.sub(".", line)
            line = _TEMP_OCR_RE.sub(" °C", line)
        line = _CJK_GAP_RE.sub("", line)
        line = _SPACE_RE.sub(" ", line).strip()
        lines.append(line)
    return "\n".join(lines)


def split_lines(text: str) -> list[str]:
    """保留行号：不去空行，空行也占一个行号。"""
    return text.splitlines()


def clean_label(text: str, limit: int = 40) -> str:
    """清洗测量项/故障码后的说明文本。"""
    label = _SPACE_RE.sub(" ", text or "").strip(" \t:：=,，;；、-—()（）[]【】")
    # 一行里并列多个量时，标签只取最后一个分隔符后的片段，避免把上一个量带进来
    for sep in ("/", "；", ";", "，", ",", "、"):
        if sep in label:
            label = label.rsplit(sep, 1)[1].strip()
    return label[:limit]
