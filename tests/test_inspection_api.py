"""检测附件接口：导入/解析、原件回查、校正、确认锁、车辆不符、比较与安全限制。"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.config import DATA_DIR
from backend.core.inspection.storage import MAX_BYTES, resolve_original
from backend.db import inspection as repo

SAMPLE_VIN = "LSGAB1234MN000001"
SAMPLE_PLATE = "粤B12345"
OTHER_VIN = "LGAOTHER000000001"
OTHER_PLATE = "粤B99999"

# 每个工单测试用例独占一个远期时段（见 _create_order）
_SLOT_BASE = (datetime.now() + timedelta(days=20)).replace(minute=0, second=0, microsecond=0)
_SLOT_SEQ = itertools.count()


def make_text_pdf(lines: list[str]) -> bytes:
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


def sample_csv(vin: str = SAMPLE_VIN, plate: str = SAMPLE_PLATE) -> bytes:
    return (
        "故障码,检测项,数值,单位,页码,行号,备注\n"
        f"P0A80,绝缘电阻,500,MOhm,2,1,VIN {vin}\n"
        f"U0111,电池包电压,356.4,V,2,2,车牌 {plate}\n"
        ",最高温度,32.5,°C,2,3,\n"
    ).encode("utf-8")


def _create_vehicle(api: TestClient, headers: dict[str, str], vin: str, plate: str) -> int:
    response = api.post("/api/vehicles", json={
        "brand": "检测测试车", "model_name": "INSP-1", "model_year": "2025",
        "power_type": "EV", "vin": vin, "plate_no": plate, "notes": "inspection test",
    }, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _create_order(api: TestClient, headers: dict[str, str], vehicle_id: int) -> int:
    """检测报告测试只需一张已到店工单。

    新工位规则下未排期单到店会按当前时间占位且测试不释放，多个用例会互相占满工位；
    这里给每个用例一个唯一的远期时段，到店不改写时间，避免跨用例占位污染。
    """
    slot = _SLOT_BASE + timedelta(hours=next(_SLOT_SEQ))
    response = api.post("/api/work-orders", json={
        "customer_name": "检测附件测试客户",
        "vehicle_id": vehicle_id,
        "appointment_time": slot.isoformat(),
    }, headers=headers)
    assert response.status_code == 201, response.text
    order_id = response.json()["id"]
    arrived = api.post(f"/api/work-orders/{order_id}/arrive", headers=headers, json={})
    assert arrived.status_code == 200, arrived.text
    return order_id


def _upload(
    api: TestClient,
    headers: dict[str, str],
    order_id: int,
    content: bytes,
    filename: str,
    content_type: str,
    vehicle_id: int | None = None,
):
    data = {"order_id": str(order_id)}
    if vehicle_id is not None:
        data["vehicle_id"] = str(vehicle_id)
    return api.post(
        "/api/inspection-reports",
        data=data,
        files={"file": (filename, content, content_type)},
        headers=headers,
    )


def _find_entry(report: dict, kind: str, **fields) -> dict:
    for entry in report.get("entries", []):
        if entry["kind"] != kind:
            continue
        if all(entry.get(key) == value for key, value in fields.items()):
            return entry
    raise AssertionError(f"未找到 {kind} 条目：{fields}")


@pytest.fixture(scope="module")
def api(client: TestClient) -> TestClient:
    """create_app 已注册 inspection 路由；若主线程尚未注册则此处补挂。"""
    from backend.app import create_app

    app = create_app()
    if not any(getattr(route, "path", "").startswith("/api/inspection-reports") for route in app.routes):
        from backend.api import inspection_reports

        app.include_router(inspection_reports.router)
    with TestClient(app) as test_client:
        yield test_client


class TestUploadAndLookup:
    def test_csv_upload_detail_and_original_file(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        content = sample_csv()
        response = _upload(api, staff_headers, order_id, content, "report.csv", "text/csv", vehicle_id)
        assert response.status_code == 201, response.text
        report = response.json()
        assert report["source_type"] == "csv"
        assert report["parse_status"] == "ok"
        assert report["counts"] == {"dtc": 2, "measurement": 3, "note": 0, "corrected": 0, "total": 5}
        assert report["detected_vin"] == SAMPLE_VIN
        assert report["detected_plate"] == SAMPLE_PLATE
        assert report["vehicle_mismatch"] is False
        assert "storage_path" not in report
        assert "\\" not in str(report.get("parse_message", ""))

        detail = api.get(f"/api/inspection-reports/{report['id']}", headers=staff_headers)
        assert detail.status_code == 200
        body = detail.json()
        assert len(body["entries"]) == 5
        assert body["pages"][0]["page_no"] == 1
        assert body["entries"][0]["page_no"] == 2
        assert body["entries"][0]["line_no"] == 1  # CSV 显式行号列优先

        original = api.get(f"/api/inspection-reports/{report['id']}/file", headers=staff_headers)
        assert original.status_code == 200
        assert original.content == content
        disposition = original.headers["content-disposition"]
        assert "attachment" in disposition
        assert "D:" not in disposition
        assert str(DATA_DIR) not in disposition

    def test_pdf_upload_parses_pages(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        pdf = make_text_pdf([
            "DTC P0A80 battery pack fault",
            "VIN LSGAB1234MN000001",
            "Voltage 356.4 V",
        ])
        response = _upload(api, staff_headers, order_id, pdf, "report.pdf", "application/pdf", vehicle_id)
        assert response.status_code == 201, response.text
        report = response.json()
        assert report["source_type"] == "pdf"
        assert report["counts"]["dtc"] == 1
        assert report["counts"]["measurement"] >= 1
        assert report["detected_vin"] == SAMPLE_VIN
        assert report["pages"][0]["page_no"] == 1


class TestCorrectionAndConfirm:
    def test_correction_reset_and_confirm_lock(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        report = _upload(api, staff_headers, order_id, sample_csv(), "report.csv", "text/csv", vehicle_id).json()
        report_id = report["id"]
        entry = _find_entry(report, "measurement", label="绝缘电阻")

        corrected = api.patch(
            f"/api/inspection-reports/{report_id}/entries/{entry['id']}",
            json={"value": "520", "unit": "MΩ"},
            headers=staff_headers,
        )
        assert corrected.status_code == 200, corrected.text
        body = corrected.json()
        assert body["entry"]["corrected"] is True
        assert body["entry"]["value"] == "520"
        assert body["entry"]["unit"] == "MΩ"
        assert body["entry"]["base"]["value"] == "500"
        assert body["counts"]["corrected"] == 1

        reset = api.patch(
            f"/api/inspection-reports/{report_id}/entries/{entry['id']}",
            json={"reset": True},
            headers=staff_headers,
        )
        assert reset.status_code == 200
        assert reset.json()["entry"]["corrected"] is False
        assert reset.json()["entry"]["value"] == "500"

        confirm = api.post(
            f"/api/inspection-reports/{report_id}/confirm",
            json={"note": "已人工核对"},
            headers=staff_headers,
        )
        assert confirm.status_code == 200, confirm.text
        result = confirm.json()
        assert result["status"] == "confirmed"
        assert "P0A80" in result["summary"] and "U0111" in result["summary"]
        assert "故障码 2 项" in result["summary"]
        assert "检测数据 3 项" in result["summary"]
        assert "已人工核对" in result["summary"]

        assert api.patch(
            f"/api/inspection-reports/{report_id}/entries/{entry['id']}",
            json={"value": "530"},
            headers=staff_headers,
        ).status_code == 409
        assert api.post(
            f"/api/inspection-reports/{report_id}/entries",
            json={"kind": "measurement", "label": "内阻", "value": "1", "unit": "mΩ"},
            headers=staff_headers,
        ).status_code == 409
        assert api.delete(
            f"/api/inspection-reports/{report_id}/entries/{entry['id']}",
            headers=staff_headers,
        ).status_code == 409

    def test_confirm_rejects_empty_entries(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        empty_csv = "故障码,检测项,数值,单位\n".encode("utf-8")
        report = _upload(api, staff_headers, order_id, empty_csv, "empty.csv", "text/csv", vehicle_id).json()
        assert report["counts"]["total"] == 0
        assert report["parse_status"] == "partial"
        blocked = api.post(
            f"/api/inspection-reports/{report['id']}/confirm",
            json={},
            headers=staff_headers,
        )
        assert blocked.status_code == 409
        assert "没有识别条目" in blocked.json()["detail"]


class TestVehicleMismatch:
    def test_mismatch_requires_ack_and_can_relink(self, api, owner_headers, staff_headers):
        vehicle_a = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        vehicle_b = _create_vehicle(api, owner_headers, OTHER_VIN, OTHER_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_b)

        report = _upload(api, staff_headers, order_id, sample_csv(), "mismatch.csv", "text/csv", vehicle_b).json()
        assert report["vehicle_mismatch"] is True
        assert {item["field"] for item in report["mismatch_detail"]} == {"vin", "plate"}

        blocked = api.post(
            f"/api/inspection-reports/{report['id']}/confirm",
            json={},
            headers=staff_headers,
        )
        assert blocked.status_code == 409
        assert "车辆信息与档案不符" in blocked.json()["detail"]

        relinked = api.patch(
            f"/api/inspection-reports/{report['id']}",
            json={"vehicle_id": vehicle_a},
            headers=staff_headers,
        )
        assert relinked.status_code == 200, relinked.text
        assert relinked.json()["vehicle_mismatch"] is False

        confirmed = api.post(
            f"/api/inspection-reports/{report['id']}/confirm",
            json={},
            headers=staff_headers,
        )
        assert confirmed.status_code == 200

        second = _upload(api, staff_headers, order_id, sample_csv(), "mismatch2.csv", "text/csv", vehicle_b).json()
        assert second["vehicle_mismatch"] is True
        acknowledged = api.post(
            f"/api/inspection-reports/{second['id']}/confirm",
            json={"acknowledge_mismatch": True, "note": "已知晓车牌差异"},
            headers=staff_headers,
        )
        assert acknowledged.status_code == 200, acknowledged.text
        assert "车辆信息不符" in acknowledged.json()["summary"]


class TestCompare:
    def test_compare_two_attachments(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        first = _upload(api, staff_headers, order_id, sample_csv(), "a.csv", "text/csv", vehicle_id).json()
        second_csv = (
            "故障码,检测项,数值,单位\n"
            "P0A80,绝缘电阻,520,MΩ\n"
            "P0A80,电池包电压,350,V\n"
        ).encode("utf-8")
        second = _upload(api, staff_headers, order_id, second_csv, "b.csv", "text/csv", vehicle_id).json()

        response = api.get(
            "/api/inspection-reports/compare",
            params={"order_id": order_id},
            headers=staff_headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert {report["id"] for report in body["reports"]} == {first["id"], second["id"]}
        codes = {row["code"] for row in body["dtc"]}
        assert {"P0A80", "U0111"} <= codes
        insulation = next(row for row in body["measurements"] if row["label"] == "绝缘电阻")
        assert insulation["cells"][str(first["id"])]["value"] == "500"
        assert insulation["cells"][str(second["id"])]["value"] == "520"
        assert insulation["cells"][str(first["id"])]["unit"] == "MΩ"

    def test_compare_requires_two_reports(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        _upload(api, staff_headers, order_id, sample_csv(), "only.csv", "text/csv", vehicle_id)
        response = api.get(
            "/api/inspection-reports/compare",
            params={"order_id": order_id},
            headers=staff_headers,
        )
        assert response.status_code == 400


class TestSecurityAndIsolation:
    def test_admin_can_read_but_not_modify_inspection(
        self, api: TestClient, owner_headers: dict[str, str], staff_headers: dict[str, str],
        admin_headers: dict[str, str],
    ) -> None:
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        content = sample_csv()
        assert _upload(api, admin_headers, order_id, content, "admin.csv", "text/csv").status_code == 403
        report = _upload(api, staff_headers, order_id, content, "staff.csv", "text/csv").raise_for_status().json()
        path = f"/api/inspection-reports/{report['id']}"
        assert api.get(path, headers=admin_headers).status_code == 200
        assert api.post(path + "/confirm", headers=admin_headers, json={}).status_code == 403
        assert api.delete(path, headers=admin_headers).status_code == 403
        assert api.get(path + "/file", headers=staff_headers).content == content

    def test_role_and_file_type_and_size_limits(self, api, owner_headers, staff_headers):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)

        forbidden = _upload(api, owner_headers, order_id, sample_csv(), "report.csv", "text/csv", vehicle_id)
        assert forbidden.status_code == 403

        wrong_type = _upload(api, staff_headers, order_id, b"hello", "notes.txt", "text/plain", vehicle_id)
        assert wrong_type.status_code == 415

        oversized = b"%PDF-1.4\n" + b"A" * MAX_BYTES
        too_large = _upload(api, staff_headers, order_id, oversized, "big.pdf", "application/pdf", vehicle_id)
        assert too_large.status_code == 413

    def test_tenant_isolation_and_delete_cleans_file(self, api, owner_headers, staff_headers, db_session):
        vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
        order_id = _create_order(api, staff_headers, vehicle_id)
        report = _upload(api, staff_headers, order_id, sample_csv(), "delete.csv", "text/csv", vehicle_id).json()
        report_id = report["id"]

        storage_path = db_session.execute(
            select(repo.InspectionReport.storage_path).where(repo.InspectionReport.id == report_id)
        ).scalar_one()
        path = resolve_original(storage_path)
        assert path.is_file()
        assert DATA_DIR in path.parents

        foreign = repo.InspectionReport(
            tenant_id=999,
            order_id=order_id,
            source_type="csv",
            original_filename="foreign.csv",
            content_type="text/csv",
            size_bytes=0,
            storage_path="",
        )
        db_session.add(foreign)
        db_session.commit()
        assert api.get(
            f"/api/inspection-reports/{foreign.id}", headers=staff_headers,
        ).status_code == 404

        deleted = api.delete(f"/api/inspection-reports/{report_id}", headers=staff_headers)
        assert deleted.status_code == 200
        assert not path.exists()
        assert api.get(f"/api/inspection-reports/{report_id}", headers=staff_headers).status_code == 404
        remaining = db_session.execute(
            select(func.count(repo.InspectionEntry.id)).where(repo.InspectionEntry.report_id == report_id)
        ).scalar_one()
        assert remaining == 0


def _render_ascii_image(lines: list[str]) -> bytes:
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


def test_image_upload_runs_local_ocr(api, owner_headers, staff_headers):
    vehicle_id = _create_vehicle(api, owner_headers, SAMPLE_VIN, SAMPLE_PLATE)
    order_id = _create_order(api, staff_headers, vehicle_id)
    png = _render_ascii_image([
        "DTC P0A80 battery pack fault",
        "VIN LSGAB1234MN000001",
        "Voltage 356.4 V",
    ])
    response = _upload(api, staff_headers, order_id, png, "shot.png", "image/png", vehicle_id)
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["source_type"] == "image"
    if report["parse_status"] == "failed":
        pytest.skip(f"本机 OCR 不可用：{report['parse_message']}")
    assert any(entry["code"] == "P0A80" for entry in report["entries"] if entry["kind"] == "dtc")
    assert report["detected_vin"] == SAMPLE_VIN
