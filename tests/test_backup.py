"""SQLite 在线备份 / 附件清单校验 / 保留策略 / 恢复 / 健康接口。

全部使用 pytest 临时目录与临时 SQLite 库；通过显式传入 root/source 隔离，
绝不读写真实 data/ 与密钥（conftest 已将 backend.config 重定向到临时目录）。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

import backend.config as config_mod
from backend import backup as backup_mod
from backend.backup import BackupError
from backend.seed.seed import SUPERADMIN_ENV_VAR, SUPERADMIN_USERNAME, reset_superadmin_password


def _make_db(path: Path, rows: int = 3) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE things (id INTEGER PRIMARY KEY, name TEXT)")
        conn.executemany("INSERT INTO things(name) VALUES (?)", [(f"row-{i}",) for i in range(rows)])
        conn.commit()
    finally:
        conn.close()


def _read_rows(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[0] for row in conn.execute("SELECT name FROM things ORDER BY id")]
    finally:
        conn.close()


@pytest.fixture
def source_db(tmp_path: Path) -> Path:
    db = tmp_path / "source.db"
    _make_db(db, rows=4)
    return db


@pytest.fixture
def inspection_dir(tmp_path: Path) -> Path:
    base = tmp_path / "inspection_src"
    (base / "nested").mkdir(parents=True)
    (base / "a.txt").write_text("alpha", encoding="utf-8")
    (base / "nested" / "b.bin").write_bytes(b"\x00\x01\x02")
    return base


# ─────────────────────────── 在线备份 ───────────────────────────


def test_online_backup_is_consistent_copy(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, root=root)

    assert (root / result.snapshot_id / "data.db").is_file()
    assert _read_rows(root / result.snapshot_id / "data.db") == [f"row-{i}" for i in range(4)]
    assert result.database_size > 0
    assert result.inspection_count == 0

    manifest = json.loads((root / result.snapshot_id / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["managed_by"] == backup_mod.MANAGED_MARKER
    assert manifest["database"]["file"] == "data.db"
    assert manifest["inspection"]["files"] == []

    # 源库后续变化不影响已生成的快照
    conn = sqlite3.connect(str(source_db))
    conn.execute("INSERT INTO things(name) VALUES ('late')")
    conn.commit()
    conn.close()
    assert "late" not in _read_rows(root / result.snapshot_id / "data.db")


def test_online_backup_missing_source_raises(tmp_path: Path) -> None:
    with pytest.raises(BackupError):
        backup_mod.create_snapshot(tmp_path / "nope.db", root=tmp_path / "backups")


def test_create_refuses_duplicate_snapshot_id(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    backup_mod.create_snapshot(source_db, root=root, snapshot_id="snap-fixed")
    with pytest.raises(BackupError):
        backup_mod.create_snapshot(source_db, root=root, snapshot_id="snap-fixed")


# ─────────────────────────── 清单一致性校验 ───────────────────────────


def test_snapshot_with_inspection_copies_and_validates(source_db: Path, inspection_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, inspection_dir=inspection_dir, root=root)
    snap = root / result.snapshot_id

    assert result.inspection_count == 2
    assert (snap / "inspection" / "a.txt").read_text(encoding="utf-8") == "alpha"
    assert (snap / "inspection" / "nested" / "b.bin").read_bytes() == b"\x00\x01\x02"

    report = backup_mod.validate_snapshot(snap)
    assert report.ok, report.problems
    assert report.database_ok and report.inspection_ok
    assert report.inspection_count == 2


def test_validate_detects_tampered_attachment(source_db: Path, inspection_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, inspection_dir=inspection_dir, root=root)
    snap = root / result.snapshot_id
    (snap / "inspection" / "a.txt").write_text("tampered", encoding="utf-8")

    report = backup_mod.validate_snapshot(snap)
    assert not report.ok
    assert any(p.code in {"file_size_mismatch", "file_checksum_mismatch"} for p in report.problems)


def test_validate_detects_missing_and_unexpected_files(source_db: Path, inspection_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, inspection_dir=inspection_dir, root=root)
    snap = root / result.snapshot_id
    (snap / "inspection" / "a.txt").unlink()
    (snap / "inspection" / "extra.txt").write_text("x", encoding="utf-8")

    report = backup_mod.validate_snapshot(snap)
    codes = {p.code for p in report.problems}
    assert "missing_file" in codes
    assert "unexpected_file" in codes
    assert not report.ok


def test_validate_detects_database_checksum_mismatch(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, root=root)
    snap = root / result.snapshot_id
    with open(snap / "data.db", "ab") as f:
        f.write(b"corruption")

    report = backup_mod.validate_snapshot(snap)
    assert not report.ok
    assert any(p.code in {"database_size_mismatch", "database_checksum_mismatch", "database_integrity"} for p in report.problems)


def test_validate_rejects_manifest_path_traversal(source_db: Path, inspection_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, inspection_dir=inspection_dir, root=root)
    snap = root / result.snapshot_id
    manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    manifest["inspection"]["files"] = [{"path": "../escape.txt", "size": 1, "sha256": "0" * 64}]
    (snap / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    report = backup_mod.validate_snapshot(snap)
    assert not report.ok
    assert any(p.code == "unsafe_path" for p in report.problems)


def test_validate_rejects_symlink_attachment(source_db: Path, inspection_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, inspection_dir=inspection_dir, root=root)
    snap = root / result.snapshot_id
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside", encoding="utf-8")
    link = snap / "inspection" / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")

    report = backup_mod.validate_snapshot(snap)
    assert not report.ok
    assert any(p.code == "unsafe_symlink" for p in report.problems)


def test_validate_missing_manifest(tmp_path: Path) -> None:
    report = backup_mod.validate_snapshot(tmp_path / "empty-snap")
    assert not report.ok
    assert any(p.code == "manifest_missing" for p in report.problems)


# ─────────────────────────── 保留策略 ───────────────────────────


def test_retention_default_keeps_all_history(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    for i in range(3):
        backup_mod.create_snapshot(source_db, root=root, created_at=f"2026-01-0{i + 1}T00:00:00+00:00")

    result = backup_mod.apply_retention(root, keep=0)
    assert result.removed == []
    assert len(result.kept) == 3
    assert len(backup_mod.list_snapshots(root)) == 3


def test_retention_removes_only_managed_beyond_keep(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    for i in range(3):
        backup_mod.create_snapshot(source_db, root=root, created_at=f"2026-01-0{i + 1}T00:00:00+00:00")
    # 非受管目录：普通目录与「有清单但非本功能管理」目录都不得被清理
    (root / "user-archive").mkdir()
    (root / "user-archive" / "keep.txt").write_text("keep", encoding="utf-8")
    foreign = root / "foreign-snap"
    foreign.mkdir()
    (foreign / "manifest.json").write_text(json.dumps({"managed_by": "someone-else"}), encoding="utf-8")

    result = backup_mod.apply_retention(root, keep=2)
    assert len(result.removed) == 1
    assert len(result.kept) == 2
    assert (root / "user-archive" / "keep.txt").is_file()
    assert foreign.is_dir()
    remaining = backup_mod.list_snapshots(root)
    assert len(remaining) == 2
    # 被清理的是最旧一份（created_at 01）
    assert remaining[-1].created_at == "2026-01-02T00:00:00+00:00"


def test_retention_dry_run_does_not_delete(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    for i in range(3):
        backup_mod.create_snapshot(source_db, root=root, created_at=f"2026-01-0{i + 1}T00:00:00+00:00")

    result = backup_mod.apply_retention(root, keep=1, dry_run=True)
    assert len(result.removed) == 2
    assert len(backup_mod.list_snapshots(root)) == 3


# ─────────────────────────── 恢复 ───────────────────────────


def test_restore_to_new_directory(source_db: Path, inspection_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, inspection_dir=inspection_dir, root=root)
    target = tmp_path / "restored"

    restored = backup_mod.restore_snapshot(root / result.snapshot_id, target)
    assert restored.integrity_ok
    assert restored.inspection_count == 2
    assert _read_rows(target / "data.db") == [f"row-{i}" for i in range(4)]
    assert (target / "inspection" / "nested" / "b.bin").is_file()


def test_restore_refuses_non_empty_target(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, root=root)
    target = tmp_path / "occupied"
    target.mkdir()
    (target / "blocker.txt").write_text("occupied", encoding="utf-8")

    with pytest.raises(BackupError):
        backup_mod.restore_snapshot(root / result.snapshot_id, target)


def test_restore_refuses_invalid_snapshot(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    result = backup_mod.create_snapshot(source_db, root=root)
    snap = root / result.snapshot_id
    with open(snap / "data.db", "ab") as f:
        f.write(b"boom")

    with pytest.raises(BackupError):
        backup_mod.restore_snapshot(snap, tmp_path / "restored")


# ─────────────────────────── 状态与调度 ───────────────────────────


def test_status_reports_only_labels_and_no_paths(source_db: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    backup_mod.create_snapshot(source_db, root=root)

    state = backup_mod.status(root)
    assert state["available"] is True
    assert state["last_status"] == "ok"
    assert state["managed_count"] == 1
    assert isinstance(state["last_age_seconds"], int)
    # 不泄露路径
    serialized = json.dumps(state, ensure_ascii=False)
    assert str(root) not in serialized
    assert str(source_db) not in serialized


def test_status_missing_root_is_friendly(tmp_path: Path) -> None:
    state = backup_mod.status(tmp_path / "does-not-exist")
    assert state["available"] is True
    assert state["last_status"] == "none"
    assert state["managed_count"] == 0


def test_schedule_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NEV_BACKUP_SCHEDULE", "NEV_BACKUP_INTERVAL_SECONDS", "NEV_BACKUP_KEEP",
                 "NEV_BACKUP_SOURCE_DB", "NEV_BACKUP_DIR", "NEV_BACKUP_INSPECTION_DIR"):
        monkeypatch.delenv(name, raising=False)
    cfg = backup_mod.schedule_config_from_env()
    assert cfg.enabled is False
    assert cfg.interval_seconds == 86400
    assert cfg.keep == 0


def test_schedule_opt_in_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEV_BACKUP_SCHEDULE", "1")
    monkeypatch.setenv("NEV_BACKUP_INTERVAL_SECONDS", "120")
    monkeypatch.setenv("NEV_BACKUP_KEEP", "3")
    cfg = backup_mod.schedule_config_from_env()
    assert cfg.enabled is True
    assert cfg.interval_seconds == 120
    assert cfg.keep == 3


def test_cli_list_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert backup_mod.main(["list", "--root", str(tmp_path / "backups")]) == 0
    assert "无受管快照" in capsys.readouterr().out


# ─────────────────────────── 健康接口契约 ───────────────────────────


@pytest.fixture
def superadmin_headers(client, monkeypatch):
    monkeypatch.delenv(SUPERADMIN_ENV_VAR, raising=False)
    password = reset_superadmin_password()
    resp = client.post("/api/auth/login", json={"username": SUPERADMIN_USERNAME, "password": password})
    assert resp.status_code == 200, f"superadmin 登录失败: HTTP {resp.status_code}"
    return {"Authorization": f"Bearer {resp.json()['token']}"}


class TestReadinessEndpoint:
    def test_requires_superadmin(self, client) -> None:
        assert client.get("/api/health/readiness").status_code in (401, 403)

    def test_status_only_no_paths_or_config_values(self, client, superadmin_headers) -> None:
        resp = client.get("/api/health/readiness", headers=superadmin_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"time", "liveness", "database", "external", "backup"}
        assert body["liveness"] == {"alive": True}
        assert isinstance(body["database"]["ready"], bool)
        assert body["external"]["tested"] is False
        assert set(body["external"]["configured"]) == {
            "main_model", "web_search", "asr", "embedding", "rerank",
        }
        for value in body["external"]["configured"].values():
            assert isinstance(value, bool)
        backup = body["backup"]
        assert set(backup) == {
            "available", "last_status", "last_at", "last_age_seconds",
            "managed_count", "scheduled", "retention_keep",
        }
        serialized = json.dumps(body, ensure_ascii=False)
        # 不泄露临时数据目录路径、密钥字段名或配置值
        assert str(config_mod.DATA_DIR) not in serialized
        assert "api_key" not in serialized
        assert "password" not in serialized
        assert "jwt_secret" not in serialized


class TestHealthDemoFlag:
    def test_demo_flag_reflects_config(self, client) -> None:
        settings = config_mod.settings
        previous = settings.raw.pop("demo_replay", None)
        try:
            assert client.get("/api/health").json()["demo"] is False
            settings.raw["demo_replay"] = True
            assert client.get("/api/health").json()["demo"] is True
            # 仅严格 True 视为开启，非布尔真值不算
            settings.raw["demo_replay"] = 1
            assert client.get("/api/health").json()["demo"] is False
        finally:
            if previous is None:
                settings.raw.pop("demo_replay", None)
            else:
                settings.raw["demo_replay"] = previous
