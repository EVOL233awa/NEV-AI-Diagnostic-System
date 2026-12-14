"""检测附件解析：DTC、带单位数据、CSV/PDF 解析、车辆标识与真实 Windows OCR 样张。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.core.inspection import (
    compare_vehicle,
    detect_plate,
    detect_vin,
    normalize_dtc_code,
    normalize_plate,
    normalize_vin,
    parse_document,
)
from backend.core.inspection.csv_parser import parse_csv
from backend.core.inspection.dtc_extract import find_dtcs
from backend.core.inspection.image_ocr import OcrUnavailable
from backend.core.inspection.measurements import canonical_unit, find_measurements
from backend.core.inspection.types import ParseError


def make_text_pdf(lines: list[str]) -> bytes:
    """生成一页 Helvetica 文本 PDF；测试只依赖 pypdf 抽取，不引入额外库。"""
    content = ["BT", "/F1 12 Tf", "72 720 Td"]
    for index, line in enumerate(lines):
        safe = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        if index:
            content.append("0 -20 Td")
        content.append(f"({safe}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def sample_csv(vin: str = "LSGAB1234MN000001", plate: str = "粤B12345") -> bytes:
    return (
        "故障码,检测项,数值,单位,页码,行号,备注\n"
        f"P0A80,绝缘电阻,500,MOhm,2,1,VIN {vin}\n"
        f"U0111,电池包电压,356.4,V,2,2,车牌 {plate}\n"
        ",最高温度,32.5,°C,2,3,\n"
    ).encode("utf-8")


class TestDtc:
    @pytest.mark.parametrize("raw,expected", [
        ("P0A80", "P0A80"),
        ("p0a80", "P0A80"),
        ("POA80", "P0A80"),
        ("U0111", "U0111"),
        ("P 0 A 8 0", "P0A80"),
        ("X1234", ""),
        ("P0A8", ""),
        ("", ""),
    ])
    def test_normalize_code(self, raw: str, expected: str) -> None:
        assert normalize_dtc_code(raw) == expected

    def test_extracts_code_label_and_position(self) -> None:
        entries = find_dtcs("故障码 POA80 动力电池组需要更换", 2, 7)
        assert len(entries) == 1
        assert entries[0].kind == "dtc"
        assert entries[0].code == "P0A80"
        assert entries[0].label == "动力电池组需要更换"
        assert (entries[0].page_no, entries[0].line_no) == (2, 7)

    def test_vin_is_not_read_as_dtc(self) -> None:
        assert find_dtcs("VIN LSGAB1234MN000001", 1, 1) == []


class TestMeasurements:
    def test_value_and_unit(self) -> None:
        entries = find_measurements("绝缘电阻 500 MOhm", 1, 3)
        assert len(entries) == 1
        assert entries[0].label == "绝缘电阻"
        assert entries[0].value == "500"
        assert entries[0].unit == "MΩ"

    def test_negative_and_ocr_variants(self) -> None:
        entries = find_measurements("电流 一 12.5 A", 1, 4)
        assert len(entries) == 1
        assert entries[0].value == "-12.5"
        assert entries[0].unit == "A"

    def test_unit_canonicalization(self) -> None:
        assert canonical_unit("MOhm") == "MΩ"
        assert canonical_unit("mΩ") == "mΩ"
        assert canonical_unit("0C") == "°C"
        assert canonical_unit("kmh") == "km/h"
        assert canonical_unit("Nm") == "N·m"

    def test_fault_code_is_not_a_measurement(self) -> None:
        assert find_measurements("DTC P0A80 battery pack fault", 1, 1) == []

    def test_multiple_values_on_one_line(self) -> None:
        entries = find_measurements("电压 356.4 V / 电流 -12.5 A", 1, 1)
        assert [(item.label, item.value, item.unit) for item in entries] == [
            ("电压", "356.4", "V"),
            ("电流", "-12.5", "A"),
        ]


class TestCsv:
    def test_headers_and_line_numbers(self) -> None:
        entries, pages, status, message = parse_csv(sample_csv())
        assert status == "ok", message
        assert len(pages) == 1 and pages[0].page_no == 1
        assert [(item.kind, item.code or item.label, item.value, item.unit) for item in entries] == [
            ("dtc", "P0A80", "", ""),
            ("measurement", "绝缘电阻", "500", "MΩ"),
            ("dtc", "U0111", "", ""),
            ("measurement", "电池包电压", "356.4", "V"),
            ("measurement", "最高温度", "32.5", "°C"),
        ]
        # CSV 自带「行号」列时以列为准（此处 1/2/3），否则回退物理行号
        assert entries[0].page_no == 2 and entries[0].line_no == 1
        assert entries[-1].line_no == 3

    def test_invalid_code_is_partial(self) -> None:
        data = "code,label,value,unit\nBAD,电压,12,V\n".encode("utf-8")
        entries, _, status, message = parse_csv(data)
        assert entries and entries[0].kind == "measurement"
        assert status == "partial"
        assert "故障码" in message

    def test_missing_header_raises(self) -> None:
        with pytest.raises(ParseError):
            parse_csv(b"a,b,c\n1,2,3\n")

    def test_gbk_csv_is_decoded(self) -> None:
        data = "故障码,检测项,数值,单位\nP0A80,绝缘电阻,500,MOhm\n".encode("gb18030")
        entries, _, status, _ = parse_csv(data)
        assert status == "ok"
        assert entries[0].code == "P0A80"


class TestPdf:
    def test_text_pdf_pages_and_entries(self) -> None:
        data = make_text_pdf([
            "DTC P0A80 battery pack fault",
            "VIN LSGAB1234MN000001",
            "Voltage 356.4 V",
            "Insulation 500 MOhm",
        ])
        outcome = parse_document(data, "pdf")
        assert outcome.status == "ok", outcome.message
        assert len(outcome.pages) == 1
        assert outcome.detected_vin == "LSGAB1234MN000001"
        assert [entry.code for entry in outcome.entries if entry.kind == "dtc"] == ["P0A80"]
        measurements = [(entry.label, entry.value, entry.unit) for entry in outcome.entries
                        if entry.kind == "measurement"]
        assert ("Voltage", "356.4", "V") in measurements
        assert ("Insulation", "500", "MΩ") in measurements
        assert outcome.entries[0].page_no == 1
        assert outcome.entries[0].line_no == 1

    def test_corrupt_pdf_returns_failed_not_raise(self) -> None:
        outcome = parse_document(b"%PDF-1.4 broken", "pdf")
        assert outcome.status == "failed"
        assert outcome.message


class TestVehicleIdentifiers:
    def test_vin_with_marker_and_ocr_spaces(self) -> None:
        assert detect_vin("VIN: LSGABI 234MN000001") == "LSGAB1234MN000001"

    def test_plain_word_is_not_vin(self) -> None:
        assert detect_vin("Insulation 500 MOhm") == ""

    def test_plate_with_spaces(self) -> None:
        assert detect_plate("车牌：粤 BI 2345") == "粤B12345"

    def test_compare_mismatch_only_when_both_present(self) -> None:
        assert compare_vehicle("LSGAB1234MN000001", "粤B12345",
                               "LSGAB1234MN000001", "粤B12345") == []
        mismatches = compare_vehicle("LSGAB1234MN000001", "粤B12345",
                                     "LGAOTHER000000001", "粤B99999")
        assert {item["field"] for item in mismatches} == {"vin", "plate"}
        assert compare_vehicle(None, None, "LSGAB1234MN000001", "粤B12345") == []

    def test_normalizers(self) -> None:
        assert normalize_vin("lsgab-1234 mn000001") == "LSGAB1234MN000001"
        assert normalize_plate("粤B·12345") == "粤B12345"


def _render_ascii_image(lines: list[str]) -> bytes:
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1000, 120 + 70 * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=40)
    y = 40
    for line in lines:
        draw.text((40, y), line, fill="black", font=font)
        y += 70
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.skipif(not Path(r"C:\Windows\Fonts\msyh.ttc").is_file(), reason="缺少微软雅黑字体")
def test_windows_ocr_chinese_sample() -> None:
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    font_path = r"C:\Windows\Fonts\msyh.ttc"
    image = Image.new("RGB", (1000, 620), "white")
    draw = ImageDraw.Draw(image)
    title = ImageFont.truetype(font_path, 30)
    body = ImageFont.truetype(font_path, 26)
    rows = [
        ("车辆检测报告", title),
        ("VIN: LSGAB1234MN000001", body),
        ("车牌: 粤B12345", body),
        ("故障码 P0A80 动力电池组需要更换", body),
        ("故障码 U0111 与电池管理模块通信丢失", body),
        ("电池包电压 356.4 V", body),
        ("绝缘电阻 500 MOhm", body),
        ("SOC 78 %", body),
        ("最高温度 32.5 °C", body),
        ("电流 -12.5 A", body),
    ]
    y = 40
    for text, font in rows:
        draw.text((60, y), text, fill="black", font=font)
        y += 55
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    try:
        outcome = parse_document(buffer.getvalue(), "image", ".png")
    except OcrUnavailable as exc:
        pytest.skip(f"本机无可用 OCR：{exc}")
    if outcome.status == "failed":
        pytest.skip(f"本机 Windows OCR 未启用中文：{outcome.message}")

    codes = [entry.code for entry in outcome.entries if entry.kind == "dtc"]
    assert "P0A80" in codes and "U0111" in codes
    assert outcome.detected_vin == "LSGAB1234MN000001"
    assert outcome.detected_plate == "粤B12345"
    measured = {(entry.label, entry.value, entry.unit) for entry in outcome.entries
                if entry.kind == "measurement"}
    assert ("电池包电压", "356.4", "V") in measured
    assert ("绝缘电阻", "500", "MΩ") in measured
    assert ("SOC", "78", "%") in measured
    assert any(entry.value in ("32.5", "32.50") and entry.unit == "°C" for entry in outcome.entries)
    assert any(entry.value == "-12.5" and entry.unit == "A" for entry in outcome.entries)


def test_windows_ocr_ascii_sample() -> None:
    data = _render_ascii_image([
        "DTC P0A80 battery pack fault",
        "VIN LSGAB1234MN000001",
        "Voltage 356.4 V",
        "Insulation 500 MOhm",
        "SOC 78 %",
    ])
    try:
        outcome = parse_document(data, "image", ".png")
    except OcrUnavailable as exc:
        pytest.skip(f"本机无可用 OCR：{exc}")
    if outcome.status == "failed":
        pytest.skip(f"本机 OCR 不可用：{outcome.message}")
    assert any(entry.kind == "dtc" and entry.code == "P0A80" for entry in outcome.entries)
    assert outcome.detected_vin == "LSGAB1234MN000001"
    units = {entry.unit for entry in outcome.entries if entry.kind == "measurement"}
    assert {"V", "MΩ", "%"} <= units
