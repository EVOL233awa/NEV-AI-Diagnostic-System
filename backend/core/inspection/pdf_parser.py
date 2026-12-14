"""文本型 PDF 解析：按页抽取文本，保留页号与行号；扫描件提示改用 OCR。"""
from __future__ import annotations

import io
import logging

from backend.core.inspection.types import (
    PARSE_OK,
    PARSE_PARTIAL,
    PageText,
    ParseError,
)

_MAX_PAGES = 200
_MAX_PAGE_CHARS = 40_000
_MAX_TOTAL_CHARS = 300_000
logger = logging.getLogger(__name__)


def parse_pdf(data: bytes) -> tuple[list[PageText], str, str]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - requirements.txt 已包含 pypdf
        raise ParseError("服务器未安装 pypdf，无法解析 PDF") from exc

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError("PDF 已加密，无法抽取文本")
        page_count = len(reader.pages)
    except ParseError:
        raise
    except Exception as exc:  # pypdf 对损坏文件抛出的异常类型不统一
        logger.warning("PDF 读取失败：%s", exc)
        raise ParseError("PDF 文件损坏或格式不支持") from exc

    pages: list[PageText] = []
    total_chars = 0
    truncated = page_count > _MAX_PAGES
    for index in range(min(page_count, _MAX_PAGES)):
        try:
            raw = reader.pages[index].extract_text() or ""
        except Exception as exc:
            logger.warning("PDF 第 %s 页文本抽取失败：%s", index + 1, exc)
            raise ParseError(f"PDF 第 {index + 1} 页文本抽取失败") from exc
        text = raw.replace("\r\n", "\n").replace("\r", "\n")
        if len(text) > _MAX_PAGE_CHARS:
            text = text[:_MAX_PAGE_CHARS]
            truncated = True
        if total_chars + len(text) > _MAX_TOTAL_CHARS:
            text = text[: max(0, _MAX_TOTAL_CHARS - total_chars)]
            truncated = True
        total_chars += len(text)
        pages.append(PageText(page_no=index + 1, text=text, lines=text.splitlines()))
        if total_chars >= _MAX_TOTAL_CHARS:
            break

    text_chars = sum(1 for page in pages for char in page.text if char.isalnum())
    if text_chars == 0:
        return pages, PARSE_PARTIAL, "PDF 未抽取到可读文本，可能是扫描件；请改用截图 OCR 导入"
    if truncated:
        return pages, PARSE_PARTIAL, "PDF 页数或文本量超过解析上限，仅解析前部内容"
    return pages, PARSE_OK, ""
