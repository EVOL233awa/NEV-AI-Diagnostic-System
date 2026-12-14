"""本地截图 OCR：Windows 自带 OCR 优先，其次 RapidOCR / Tesseract（可选安装）。

不调用任何付费或远端服务；图片只在本机临时目录落盘，识别完即删。
"""
from __future__ import annotations

import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

_WINDOWS_TIMEOUT = 60
_SCRIPT = Path(__file__).with_name("ocr_windows.ps1")
logger = logging.getLogger(__name__)


class OcrUnavailable(RuntimeError):
    """本机没有可用 OCR 引擎，或引擎执行失败。"""


@dataclass
class OcrLine:
    text: str
    confidence: float | None = None


_rapid_engine: object | None = None
_rapid_lock = threading.Lock()


def _temp_image(data: bytes, suffix: str) -> Path:
    fd, name = tempfile.mkstemp(prefix="nev-ocr-", suffix=suffix or ".png")
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return Path(name)


def _ocr_windows(data: bytes, suffix: str) -> list[OcrLine]:
    if not sys.platform.startswith("win"):
        raise OcrUnavailable("当前系统不是 Windows，无法使用 Windows OCR")
    if not _SCRIPT.is_file():
        raise OcrUnavailable("缺少 Windows OCR 脚本 ocr_windows.ps1")
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise OcrUnavailable("找不到 PowerShell，无法调用 Windows OCR")
    image = _temp_image(data, suffix)
    try:
        completed = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(_SCRIPT), "-Path", str(image)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=_WINDOWS_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrUnavailable("Windows OCR 超时") from exc
    finally:
        image.unlink(missing_ok=True)
    if completed.returncode != 0:
        # 引擎报错可能带脚本/临时文件绝对路径：只写日志，不回传接口层
        logger.warning("Windows OCR 失败：%s", (completed.stderr or completed.stdout or "").strip()[-800:])
        raise OcrUnavailable("Windows OCR 执行失败，请确认系统已安装可用的 OCR 语言包")
    payload = (completed.stdout or "").strip().lstrip("\ufeff")
    if not payload:
        return []
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError as exc:
        logger.warning("Windows OCR 返回非法 JSON：%s", exc)
        raise OcrUnavailable("Windows OCR 返回结果无法解析") from exc
    rows = parsed if isinstance(parsed, list) else [parsed]
    lines: list[OcrLine] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "").strip()
        if text:
            lines.append(OcrLine(text=text))
    return lines


def _ocr_rapidocr(data: bytes, suffix: str) -> list[OcrLine]:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise OcrUnavailable("未安装 RapidOCR（见 requirements-ocr.txt）") from exc
    global _rapid_engine
    with _rapid_lock:
        if _rapid_engine is None:
            _rapid_engine = RapidOCR()
        engine = _rapid_engine
    image = _temp_image(data, suffix)
    try:
        result, _ = engine(str(image))  # type: ignore[operator]
    except Exception as exc:
        logger.warning("RapidOCR 失败：%s", exc)
        raise OcrUnavailable("RapidOCR 识别失败，请检查本地模型文件") from exc
    finally:
        image.unlink(missing_ok=True)
    lines: list[OcrLine] = []
    for row in result or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        text = str(row[1] or "").strip()
        if not text:
            continue
        confidence: float | None = None
        if len(row) >= 3:
            try:
                confidence = float(row[2])
            except (TypeError, ValueError):
                confidence = None
        lines.append(OcrLine(text=text, confidence=confidence))
    return lines


def _ocr_pytesseract(data: bytes, suffix: str) -> list[OcrLine]:
    try:
        import pytesseract
        from PIL import Image
    except ImportError as exc:
        raise OcrUnavailable("未安装 pytesseract/Pillow（见 requirements-ocr.txt）") from exc
    binary = shutil.which("tesseract") or str(getattr(pytesseract.pytesseract, "tesseract_cmd", ""))
    if not binary or not Path(binary).is_file():
        raise OcrUnavailable("未找到 tesseract 可执行文件（见 requirements-ocr.txt）")
    try:
        image = Image.open(io.BytesIO(data))
        try:
            text = pytesseract.image_to_string(image, lang="chi_sim+eng")
        except pytesseract.TesseractError:
            text = pytesseract.image_to_string(image, lang="eng")
    except Exception as exc:
        logger.warning("Tesseract 失败：%s", exc)
        raise OcrUnavailable("Tesseract 识别失败，请检查语言包安装") from exc
    return [OcrLine(text=line.strip()) for line in text.splitlines() if line.strip()]


_ENGINES = {
    "windows": _ocr_windows,
    "rapidocr": _ocr_rapidocr,
    "pytesseract": _ocr_pytesseract,
}
_AUTO_ORDER = ("windows", "rapidocr", "pytesseract")


def ocr_image(data: bytes, suffix: str, engine: str | None = None) -> list[OcrLine]:
    """按配置选择本地引擎；auto 依次尝试，全部不可用时抛出可读错误。"""
    selected = (engine or os.environ.get("NEV_INSPECTION_OCR_ENGINE") or "auto").strip().lower()
    if selected != "auto":
        runner = _ENGINES.get(selected)
        if runner is None:
            raise OcrUnavailable(f"未知 OCR 引擎：{selected}")
        return runner(data, suffix)
    errors: list[str] = []
    for name in _AUTO_ORDER:
        try:
            return _ENGINES[name](data, suffix)
        except OcrUnavailable as exc:
            errors.append(f"{name}: {exc}")
    raise OcrUnavailable("本机没有可用 OCR 引擎；" + "；".join(errors))
