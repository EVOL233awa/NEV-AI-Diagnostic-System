"""检测附件本地存储：data/inspection/<tenant>/<order>/<uuid>.<ext>。

附件只为本工单回查保留，不进入共享知识库、不外发；路径由服务端生成，
不接受客户端文件名参与拼接，读取时再做一次目录逃逸校验。
"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from backend import config
from backend.core.inspection.parser import SOURCE_CSV, SOURCE_IMAGE, SOURCE_PDF

MAX_BYTES = 10 * 1024 * 1024

_IMAGE_MAGIC: tuple[tuple[bytes, str, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
    (b"BM", ".bmp", "image/bmp"),
    (b"II*\x00", ".tif", "image/tiff"),
    (b"MM\x00*", ".tif", "image/tiff"),
)


@dataclass(frozen=True)
class SourceSpec:
    source_type: str
    suffix: str
    content_type: str


def inspection_root() -> Path:
    """每次调用实时取 config.DATA_DIR（测试夹具会把它指向临时目录）。"""
    return Path(config.DATA_DIR) / "inspection"


def detect_source(filename: str, head: bytes) -> SourceSpec | None:
    """按 magic bytes 判定类型，扩展名只用于 CSV（纯文本无 magic）。"""
    if head.startswith(b"%PDF-"):
        return SourceSpec(SOURCE_PDF, ".pdf", "application/pdf")
    for magic, suffix, content_type in _IMAGE_MAGIC:
        if head.startswith(magic):
            return SourceSpec(SOURCE_IMAGE, suffix, content_type)
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return SourceSpec(SOURCE_IMAGE, ".webp", "image/webp")
    name = (filename or "").lower()
    if name.endswith(".csv") and b"\x00" not in head[:2048]:
        return SourceSpec(SOURCE_CSV, ".csv", "text/csv")
    return None


def save_original(tenant_id: int, order_id: int, data: bytes, suffix: str) -> str:
    root = inspection_root()
    folder = root / str(int(tenant_id)) / str(int(order_id))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{uuid.uuid4().hex}{suffix}"
    temp = folder / f".{uuid.uuid4().hex}.tmp"
    temp.write_bytes(data)
    os.replace(temp, target)
    return target.relative_to(root).as_posix()


def resolve_original(storage_path: str) -> Path:
    root = inspection_root().resolve()
    candidate = (root / storage_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("附件路径越界")
    return candidate


def delete_original(storage_path: str) -> bool:
    try:
        path = resolve_original(storage_path)
    except ValueError:
        return False
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def safe_download_name(filename: str) -> str:
    """Content-Disposition 的 ASCII 兜底名：去掉引号/换行等头注入字符。"""
    cleaned = "".join(
        char for char in (filename or "attachment")
        if char.isprintable() and char not in '"\\'
    ).strip()
    return cleaned[:120] or "attachment"
