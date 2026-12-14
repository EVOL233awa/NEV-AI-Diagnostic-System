"""SQLite 在线备份 / 附件清单一致性校验 / 保留策略 / 恢复到新目录。

隔离原则
--------
- 每个路径都能由调用方显式传入；模块 import 时不创建任何目录、不读取 config.json 内容。
- `NEV_BACKUP_DIR` / `NEV_BACKUP_SOURCE_DB` / `NEV_BACKUP_INSPECTION_DIR` 等环境变量可
  覆盖默认值；未覆盖时才回退 `backend.config.DATA_DIR`（运行时是 data/，测试由
  conftest 重定向到临时目录）。所有测试只使用临时 SQLite 库与临时目录。

快照布局（每个快照一个专属子目录，目录内含管理标记，保留策略只清理带此标记的快照）
------------------------------------------------------------------------------
    <root>/<snapshot_id>/
        data.db            # sqlite3 在线备份（backup API，含 WAL/并发写时仍一致）
        manifest.json      # 清单：schema、创建时间、数据库校验、附件清单（相对路径+大小+sha256）
        inspection/        # 附件子目录（可选；目录树结构与来源保持一致）
            <file>...

安全边界
--------
- 清单里的附件相对路径会做越界校验（resolve 后必须仍位于 inspection/ 内），拒绝 `..` 逃逸。
- 数据库文件名固定为 data.db，不信任清单里的 file 字段，避免通过清单注入外部路径。
- `status()` 只回状态标签，不含任何路径或配置值，可直接供健康接口使用。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import sys
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Iterable

from backend import config as _cfg

MANAGED_MARKER = "nev-diag-backup"
MANIFEST_NAME = "manifest.json"
MANIFEST_SCHEMA = 1
DB_NAME = "data.db"
INSPECTION_DIRNAME = "inspection"
STATE_NAME = "backup_state.json"

# 保留策略默认值：0/负数 = 不自动删除（默认保留全部历史，绝不误删非本功能管理的目录）
DEFAULT_RETENTION = 0

TRUE_WORDS = {"1", "true", "on", "yes", "y"}


class BackupError(RuntimeError):
    """备份/校验/恢复中的可预期失败（路径非法、目标非空、清单不一致等）。"""


# ─────────────────────────── 数据类 ───────────────────────────


@dataclass(frozen=True)
class DatabaseCopy:
    size: int
    sha256: str
    integrity: bool


@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_id: str
    created_at: str
    database_size: int
    inspection_count: int
    path: Path


@dataclass(frozen=True)
class SnapshotResult:
    snapshot_id: str
    path: Path
    created_at: str
    database_size: int
    inspection_count: int


@dataclass(frozen=True)
class Problem:
    code: str
    detail: str


@dataclass(frozen=True)
class ValidationReport:
    ok: bool
    snapshot_id: str
    database_ok: bool
    inspection_ok: bool
    inspection_count: int
    problems: list[Problem] = field(default_factory=list)


@dataclass(frozen=True)
class RetentionResult:
    removed: list[str]
    kept: list[str]
    dry_run: bool


@dataclass(frozen=True)
class RestoreResult:
    target: Path
    database_size: int
    inspection_count: int
    integrity_ok: bool


@dataclass(frozen=True)
class ScheduleConfig:
    enabled: bool
    interval_seconds: int
    keep: int
    source_db: Path
    root: Path
    inspection_dir: Path | None


# ─────────────────────────── 基础工具 ───────────────────────────


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _default_root() -> Path:
    """快照根目录：NEV_BACKUP_DIR 优先，否则 config.DATA_DIR/backups（运行时不创建）。"""
    env = os.environ.get("NEV_BACKUP_DIR")
    if env:
        return Path(env)
    return Path(_cfg.DATA_DIR) / "backups"


def _default_source_db() -> Path:
    env = os.environ.get("NEV_BACKUP_SOURCE_DB")
    if env:
        return Path(env)
    return Path(_cfg.DB_PATH)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _new_snapshot_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"snap-{stamp}-{secrets.token_hex(3)}"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            with suppress(OSError):
                tmp.unlink()


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_manifest(snapshot_dir: Path) -> dict[str, Any] | None:
    return _read_json(snapshot_dir / MANIFEST_NAME)


def _is_managed(manifest: dict[str, Any] | None) -> bool:
    return bool(manifest) and manifest.get("managed_by") == MANAGED_MARKER


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


# ─────────────────────────── 在线备份 ───────────────────────────


def _connect_source(path: Path) -> sqlite3.Connection:
    """尽量以只读 URI 打开源库，避免在线备份给源库留下 wal/shm 副作用。"""
    try:
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return sqlite3.connect(str(path))


def sqlite_online_backup(source_db: str | Path, dest_db: str | Path) -> DatabaseCopy:
    """用 sqlite3.backup() 做一致性快照；返回目标库大小、sha256 与完整性结果。"""
    src_path = Path(source_db)
    dst_path = Path(dest_db)
    if not src_path.is_file():
        raise BackupError("源数据库不存在")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if dst_path.exists():
        raise BackupError("备份目标已存在，拒绝覆盖")

    src = _connect_source(src_path)
    try:
        dst = sqlite3.connect(str(dst_path))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()

    integrity = _integrity_ok(dst_path)
    if not integrity:
        raise BackupError("备份副本完整性检查未通过")
    return DatabaseCopy(size=dst_path.stat().st_size, sha256=_sha256_file(dst_path), integrity=True)


def _integrity_ok(db_path: Path) -> bool:
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return bool(row) and row[0] == "ok"


# ─────────────────────────── 附件收集 ───────────────────────────


def _collect_files(base: Path) -> list[dict[str, Any]]:
    """递归收集 base 下的普通文件，记录相对 posix 路径、大小与 sha256（按路径排序）。"""
    files: list[dict[str, Any]] = []
    if not base.is_dir():
        return files
    for item in sorted(base.rglob("*")):
        # 符号链接可能指向目录外部，既不登记也不复制，避免读取真实环境文件
        if item.is_symlink() or not item.is_file():
            continue
        rel = item.relative_to(base).as_posix()
        files.append({"path": rel, "size": item.stat().st_size, "sha256": _sha256_file(item)})
    return files


def _copy_inspection(source: Path, target: Path) -> list[dict[str, Any]]:
    """把来源附件目录复制进快照 inspection/，返回与清单一致的记录。"""
    if not source.is_dir():
        return []
    target.mkdir(parents=True, exist_ok=True)
    for item in sorted(source.rglob("*")):
        if item.is_symlink() or not item.is_file():
            continue
        rel = item.relative_to(source)
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
    return _collect_files(target)


# ─────────────────────────── 创建快照 ───────────────────────────


def create_snapshot(
    source_db: str | Path,
    *,
    inspection_dir: str | Path | None = None,
    root: str | Path | None = None,
    snapshot_id: str | None = None,
    created_at: str | None = None,
) -> SnapshotResult:
    """创建一份专属快照；成功后返回快照信息并更新 root/backup_state.json。

    附件目录（inspection_dir）存在时复制进快照的 inspection/ 子目录，并把每个附件的
    相对路径、大小、sha256 写入 manifest；校验阶段据此做一致性比对。
    """
    root_path = Path(root) if root is not None else _default_root()
    sid = snapshot_id or _new_snapshot_id()
    if any(ch in sid for ch in ("/", "\\", "..")):
        raise BackupError("非法快照 ID")
    snap_dir = root_path / sid
    if snap_dir.exists():
        raise BackupError("快照已存在，拒绝覆盖")

    created = created_at or _utc_iso()
    root_path.mkdir(parents=True, exist_ok=True)
    snap_dir.mkdir()
    try:
        db_copy = sqlite_online_backup(source_db, snap_dir / DB_NAME)
        inspection_ref = Path(inspection_dir) if inspection_dir is not None else Path(source_db).parent / INSPECTION_DIRNAME
        inspection_files: list[dict[str, Any]] = []
        if inspection_ref.is_dir():
            inspection_files = _copy_inspection(inspection_ref, snap_dir / INSPECTION_DIRNAME)

        manifest = {
            "schema": MANIFEST_SCHEMA,
            "managed_by": MANAGED_MARKER,
            "snapshot_id": sid,
            "created_at": created,
            "app_version": str(getattr(_cfg, "APP_VERSION", "") or ""),
            "database": {"file": DB_NAME, "size": db_copy.size, "sha256": db_copy.sha256},
            "inspection": {"dir": INSPECTION_DIRNAME, "files": inspection_files},
        }
        _atomic_write_json(snap_dir / MANIFEST_NAME, manifest)
    except BaseException:
        # 半成品快照没有 manifest，不会被当成受管快照；仍清理掉避免占位
        with suppress(OSError):
            shutil.rmtree(snap_dir)
        _update_state(root_path, last_status="error", last_at=_utc_iso(), last_error="create_failed")
        raise

    _update_state(root_path, last_status="ok", last_at=created, last_error=None, last_snapshot_id=sid)
    return SnapshotResult(
        snapshot_id=sid,
        path=snap_dir,
        created_at=created,
        database_size=db_copy.size,
        inspection_count=len(inspection_files),
    )


# ─────────────────────────── 状态文件 ───────────────────────────


def _state_path(root: Path) -> Path:
    return root / STATE_NAME


def _update_state(root: Path, **fields: Any) -> None:
    """写 root/backup_state.json（旁路观测，失败不影响备份结果）。"""
    try:
        current = _read_json(_state_path(root)) or {}
        current.update(fields)
        current["updated_at"] = _utc_iso()
        _atomic_write_json(_state_path(root), current)
    except OSError:
        pass


def _read_state(root: Path) -> dict[str, Any]:
    return _read_json(_state_path(root)) or {}


# ─────────────────────────── 列出受管快照 ───────────────────────────


def list_snapshots(root: str | Path | None = None) -> list[SnapshotInfo]:
    """列出 root 下带管理标记的快照，按创建时间倒序（最新在前）。"""
    root_path = Path(root) if root is not None else _default_root()
    if not root_path.is_dir():
        return []
    snapshots: list[SnapshotInfo] = []
    for entry in root_path.iterdir():
        if not entry.is_dir():
            continue
        manifest = _read_manifest(entry)
        if not _is_managed(manifest):
            continue
        db_info = manifest.get("database") if isinstance(manifest.get("database"), dict) else {}
        insp = manifest.get("inspection") if isinstance(manifest.get("inspection"), dict) else {}
        files = insp.get("files") if isinstance(insp.get("files"), list) else []
        try:
            size = int(db_info.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        snapshots.append(
            SnapshotInfo(
                snapshot_id=str(manifest.get("snapshot_id") or entry.name),
                created_at=str(manifest.get("created_at") or ""),
                database_size=size,
                inspection_count=len(files),
                path=entry,
            )
        )
    snapshots.sort(key=lambda s: (s.created_at, s.snapshot_id), reverse=True)
    return snapshots


# ─────────────────────────── 清单一致性校验 ───────────────────────────


def _safe_join(base: Path, rel: str) -> Path | None:
    """把清单里的相对路径安全拼到 base 下；越界（.. / 绝对路径）返回 None。"""
    if not rel or rel.startswith(("/", "\\")) or rel.startswith(".."):
        return None
    if (base / rel).is_symlink():
        return None
    candidate = (base / rel).resolve()
    try:
        if not candidate.is_relative_to(base.resolve()):
            return None
    except ValueError:
        return None
    return candidate


def validate_snapshot(snapshot_dir: str | Path) -> ValidationReport:
    """校验快照的数据库校验和与附件清单一致性（存在性、大小、sha256、多余文件）。"""
    snap = Path(snapshot_dir)
    problems: list[Problem] = []
    manifest = _read_manifest(snap)
    if manifest is None:
        return ValidationReport(
            ok=False, snapshot_id=snap.name, database_ok=False, inspection_ok=False,
            inspection_count=0, problems=[Problem("manifest_missing", "缺少或无法解析 manifest.json")],
        )
    sid = str(manifest.get("snapshot_id") or snap.name)
    if not _is_managed(manifest):
        problems.append(Problem("not_managed", "不是本功能管理的快照"))

    # 数据库：固定文件名 data.db，不信任清单自报 path
    db_path = snap / DB_NAME
    db_info = manifest.get("database") if isinstance(manifest.get("database"), dict) else {}
    db_ok = True
    if not db_path.is_file():
        db_ok = False
        problems.append(Problem("database_missing", "缺少 data.db"))
    else:
        try:
            expected_size = int(db_info.get("size")) if db_info.get("size") is not None else None
        except (TypeError, ValueError):
            expected_size = None
        actual_size = db_path.stat().st_size
        if expected_size is not None and actual_size != expected_size:
            db_ok = False
            problems.append(Problem("database_size_mismatch", f"数据库大小不符：清单 {expected_size}，实际 {actual_size}"))
        expected_sha = db_info.get("sha256")
        if isinstance(expected_sha, str) and expected_sha:
            if _sha256_file(db_path) != expected_sha:
                db_ok = False
                problems.append(Problem("database_checksum_mismatch", "数据库 sha256 不符"))
        if not _integrity_ok(db_path):
            db_ok = False
            problems.append(Problem("database_integrity", "数据库完整性检查未通过"))

    # 附件：逐条比对清单与磁盘
    insp_dir = snap / INSPECTION_DIRNAME
    insp_meta = manifest.get("inspection") if isinstance(manifest.get("inspection"), dict) else {}
    expected_files = insp_meta.get("files") if isinstance(insp_meta.get("files"), list) else []
    insp_ok = True
    expected_paths: set[str] = set()
    for item in expected_files:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path") or "")
        expected_paths.add(rel)
        target = _safe_join(insp_dir, rel)
        if target is None:
            insp_ok = False
            problems.append(Problem("unsafe_path", f"附件路径越界：{rel}"))
            continue
        if not target.is_file():
            insp_ok = False
            problems.append(Problem("missing_file", f"附件缺失：{rel}"))
            continue
        try:
            expected_size = int(item.get("size")) if item.get("size") is not None else None
        except (TypeError, ValueError):
            expected_size = None
        if expected_size is not None and target.stat().st_size != expected_size:
            insp_ok = False
            problems.append(Problem("file_size_mismatch", f"附件大小不符：{rel}"))
        expected_sha = item.get("sha256")
        if isinstance(expected_sha, str) and expected_sha:
            if _sha256_file(target) != expected_sha:
                insp_ok = False
                problems.append(Problem("file_checksum_mismatch", f"附件 sha256 不符：{rel}"))

    # 磁盘上存在但清单未登记的多余文件
    if insp_dir.is_dir():
        for actual in insp_dir.rglob("*"):
            if actual.is_symlink():
                insp_ok = False
                problems.append(Problem("unsafe_symlink", f"拒绝符号链接：{actual.relative_to(insp_dir).as_posix()}"))
                continue
            if not actual.is_file():
                continue
            rel = actual.relative_to(insp_dir).as_posix()
            if rel not in expected_paths:
                insp_ok = False
                problems.append(Problem("unexpected_file", f"清单外文件：{rel}"))
    elif expected_paths:
        insp_ok = False
        problems.append(Problem("inspection_dir_missing", "缺少 inspection 目录"))

    return ValidationReport(
        ok=db_ok and insp_ok and not any(p.code == "not_managed" for p in problems),
        snapshot_id=sid,
        database_ok=db_ok,
        inspection_ok=insp_ok,
        inspection_count=len(expected_files),
        problems=problems,
    )


# ─────────────────────────── 保留策略 ───────────────────────────


def apply_retention(
    root: str | Path | None = None,
    keep: int = DEFAULT_RETENTION,
    *,
    dry_run: bool = False,
) -> RetentionResult:
    """只清理本功能管理的快照：保留最新 keep 份，其余删除。

    keep <= 0 = 关闭自动清理（默认，保留全部历史）；永远不触碰非受管目录。
    """
    root_path = Path(root) if root is not None else _default_root()
    snapshots = list_snapshots(root_path)
    if keep <= 0:
        return RetentionResult(removed=[], kept=[s.snapshot_id for s in snapshots], dry_run=dry_run)

    kept = snapshots[:keep]
    victims = snapshots[keep:]
    removed: list[str] = []
    for snap in victims:
        # 二次确认：仍带管理标记且确为 root 直接子目录才删除
        manifest = _read_manifest(snap.path)
        if not _is_managed(manifest):
            continue
        try:
            if snap.path.resolve().parent != root_path.resolve():
                continue
        except OSError:
            continue
        if not dry_run:
            with suppress(OSError):
                shutil.rmtree(snap.path)
        removed.append(snap.snapshot_id)
    return RetentionResult(removed=removed, kept=[s.snapshot_id for s in kept], dry_run=dry_run)


# ─────────────────────────── 恢复到新目录 ───────────────────────────


def restore_snapshot(
    snapshot_dir: str | Path,
    target_dir: str | Path,
) -> RestoreResult:
    """把校验通过的快照恢复到「新的空目录」；先校验，目标非空则拒绝，绝不覆盖。"""
    snap = Path(snapshot_dir)
    report = validate_snapshot(snap)
    if not report.ok:
        raise BackupError("快照校验未通过，拒绝恢复：" + "; ".join(f"{p.code}" for p in report.problems))

    target = Path(target_dir)
    if target.exists():
        if not target.is_dir():
            raise BackupError("恢复目标已存在且不是目录")
        if any(target.iterdir()):
            raise BackupError("恢复目标目录非空，拒绝覆盖")
    else:
        target.mkdir(parents=True, exist_ok=True)

    shutil.copy2(snap / DB_NAME, target / DB_NAME)
    src_insp = snap / INSPECTION_DIRNAME
    insp_count = 0
    if src_insp.is_dir():
        shutil.copytree(src_insp, target / INSPECTION_DIRNAME)
        insp_count = sum(1 for p in (target / INSPECTION_DIRNAME).rglob("*") if p.is_file())

    integrity = _integrity_ok(target / DB_NAME)
    if not integrity:
        raise BackupError("恢复后的数据库完整性检查未通过")
    return RestoreResult(
        target=target,
        database_size=(target / DB_NAME).stat().st_size,
        inspection_count=insp_count,
        integrity_ok=True,
    )


# ─────────────────────────── 健康状态（仅标签，无路径/配置值） ───────────────────────────


def status(root: str | Path | None = None) -> dict[str, Any]:
    """返回备份子系统状态：只含状态标签与计数，不含任何路径或配置值。"""
    try:
        root_path = Path(root) if root is not None else _default_root()
        snapshots = list_snapshots(root_path)
        state = _read_state(root_path)
        last_status = state.get("last_status")
        last_at = state.get("last_at")
        if not last_status:
            last_status = "ok" if snapshots else "none"
        if not last_at and snapshots:
            last_at = snapshots[0].created_at
        age = None
        parsed = _parse_iso(last_at)
        if parsed is not None:
            age = max(0, int((datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()))
        cfg = schedule_config_from_env()
        return {
            "available": True,
            "last_status": str(last_status),
            "last_at": last_at if isinstance(last_at, str) else None,
            "last_age_seconds": age,
            "managed_count": len(snapshots),
            "scheduled": cfg.enabled,
            "retention_keep": cfg.keep,
        }
    except Exception:
        # 健康检查永远不得因备份子系统异常而 500
        return {
            "available": False,
            "last_status": "unknown",
            "last_at": None,
            "last_age_seconds": None,
            "managed_count": 0,
            "scheduled": False,
            "retention_keep": 0,
        }


# ─────────────────────────── opt-in 定时运行（默认关） ───────────────────────────


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in TRUE_WORDS


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def schedule_config_from_env() -> ScheduleConfig:
    enabled = _env_flag("NEV_BACKUP_SCHEDULE", False)
    interval = max(60, _env_int("NEV_BACKUP_INTERVAL_SECONDS", 86400))
    keep = max(0, _env_int("NEV_BACKUP_KEEP", DEFAULT_RETENTION))
    source_env = os.environ.get("NEV_BACKUP_SOURCE_DB")
    source = Path(source_env) if source_env else Path(_cfg.DB_PATH)
    insp_env = os.environ.get("NEV_BACKUP_INSPECTION_DIR")
    inspection = Path(insp_env) if insp_env else None
    return ScheduleConfig(
        enabled=enabled,
        interval_seconds=interval,
        keep=keep,
        source_db=source,
        root=_default_root(),
        inspection_dir=inspection,
    )


def run_backup_once(cfg: ScheduleConfig) -> SnapshotResult | None:
    """执行一次备份 + 保留策略；源库缺失则跳过（返回 None）。"""
    if not cfg.source_db.is_file():
        _update_state(cfg.root, last_status="error", last_at=_utc_iso(), last_error="source_missing")
        return None
    result = create_snapshot(
        cfg.source_db,
        inspection_dir=cfg.inspection_dir,
        root=cfg.root,
    )
    if cfg.keep > 0:
        apply_retention(cfg.root, cfg.keep)
    return result


async def _scheduler_loop(cfg: ScheduleConfig) -> None:
    while True:
        try:
            await asyncio.to_thread(run_backup_once, cfg)
        except Exception:  # pragma: no cover - 定时任务异常不应终止进程
            _update_state(cfg.root, last_status="error", last_at=_utc_iso(), last_error="scheduled_failed")
        await asyncio.sleep(cfg.interval_seconds)


@asynccontextmanager
async def lifespan(_app: Any = None) -> AsyncIterator[None]:
    """FastAPI lifespan：按环境变量可选启动备份调度（默认关）。

    在 app.py 以 `FastAPI(lifespan=backend.backup.lifespan)` 或
    `app.router.lifespan_context` 组合使用；未开启 NEV_BACKUP_SCHEDULE 时不创建任务。
    """
    cfg = schedule_config_from_env()
    task: asyncio.Task[None] | None = None
    if cfg.enabled:
        task = asyncio.create_task(_scheduler_loop(cfg))
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


# ─────────────────────────── CLI ───────────────────────────


def _cmd_create(args: argparse.Namespace) -> int:
    result = create_snapshot(
        args.source,
        inspection_dir=args.inspection,
        root=args.root,
        snapshot_id=args.id,
    )
    print(f"已创建快照 {result.snapshot_id}")
    print(f"  路径：{result.path}")
    print(f"  数据库：{result.database_size} 字节；附件：{result.inspection_count} 个")
    if args.keep > 0:
        ret = apply_retention(args.root, args.keep)
        print(f"  保留策略 keep={args.keep}：保留 {len(ret.kept)}，清理 {len(ret.removed)}")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    snapshots = list_snapshots(args.root)
    if not snapshots:
        print("（无受管快照）")
        return 0
    print(f"{'snapshot_id':<34} {'created_at':<26} {'db_bytes':>10} {'files':>6}  path")
    for snap in snapshots:
        print(f"{snap.snapshot_id:<34} {snap.created_at:<26} {snap.database_size:>10} {snap.inspection_count:>6}  {snap.path}")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    report = validate_snapshot(args.snapshot)
    print(f"快照 {report.snapshot_id}：{'通过' if report.ok else '未通过'}")
    print(f"  数据库校验：{'ok' if report.database_ok else 'fail'}；附件校验：{'ok' if report.inspection_ok else 'fail'}；附件数：{report.inspection_count}")
    for problem in report.problems:
        print(f"  - [{problem.code}] {problem.detail}")
    return 0 if report.ok else 1


def _cmd_restore(args: argparse.Namespace) -> int:
    result = restore_snapshot(args.snapshot, args.target)
    print(f"已恢复到 {result.target}")
    print(f"  数据库：{result.database_size} 字节；附件：{result.inspection_count} 个；完整性：{'ok' if result.integrity_ok else 'fail'}")
    return 0


def _cmd_retention(args: argparse.Namespace) -> int:
    result = apply_retention(args.root, args.keep, dry_run=args.dry_run)
    verb = "将清理" if args.dry_run else "已清理"
    print(f"保留 {len(result.kept)}，{verb} {len(result.removed)}")
    for sid in result.removed:
        print(f"  - {sid}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    print(json.dumps(status(args.root), ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m backend.backup", description="SQLite 在线备份 / 校验 / 保留 / 恢复")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="创建一份快照")
    p_create.add_argument("--source", default=str(_default_source_db()), help="源 SQLite 库路径")
    p_create.add_argument("--inspection", default=os.environ.get("NEV_BACKUP_INSPECTION_DIR"), help="附件目录（可选）")
    p_create.add_argument("--root", default=str(_default_root()), help="快照根目录")
    p_create.add_argument("--id", default=None, help="自定义快照 ID（默认自动生成）")
    p_create.add_argument("--keep", type=int, default=0, help="创建后执行的保留份数（0=不清理）")
    p_create.set_defaults(func=_cmd_create)

    p_list = sub.add_parser("list", help="列出受管快照")
    p_list.add_argument("--root", default=str(_default_root()))
    p_list.set_defaults(func=_cmd_list)

    p_validate = sub.add_parser("validate", help="校验指定快照清单一致性")
    p_validate.add_argument("snapshot")
    p_validate.set_defaults(func=_cmd_validate)

    p_restore = sub.add_parser("restore", help="恢复到新空目录")
    p_restore.add_argument("snapshot")
    p_restore.add_argument("--target", required=True)
    p_restore.set_defaults(func=_cmd_restore)

    p_ret = sub.add_parser("retention", help="按保留份数清理受管快照")
    p_ret.add_argument("--root", default=str(_default_root()))
    p_ret.add_argument("--keep", type=int, required=True)
    p_ret.add_argument("--dry-run", action="store_true")
    p_ret.set_defaults(func=_cmd_retention)

    p_status = sub.add_parser("status", help="输出备份状态（仅标签）")
    p_status.add_argument("--root", default=str(_default_root()))
    p_status.set_defaults(func=_cmd_status)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return int(args.func(args))
    except BackupError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
