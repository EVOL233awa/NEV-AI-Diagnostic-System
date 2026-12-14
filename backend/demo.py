"""仅监听本机的隔离演示：每次启动均为新库，不复用部署配置。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def run(port: int) -> None:
    import uvicorn

    # 引擎、附件目录、种子在模块加载时绑定。必须在任何业务模块导入前隔离。
    with TemporaryDirectory(prefix="nev-demo-") as folder:
        config = Path(folder) / "demo.json"
        config.write_text(json.dumps({
            "demo_replay": True,
            "cases": {"settle_enabled": True},
            "deepseek": {"main_model": "offline-replay"},
            "local_models": {"rerank_enabled": False},
            "server": {"host": "127.0.0.1", "port": port},
        }), encoding="utf-8")
        os.environ.update(NEV_CONFIG_PATH=str(config), NEV_DATA_DIR=folder,
                          NEV_SUPERADMIN_PASSWORD="LocalDemo230", NEV_BACKUP_SCHEDULE="0")
        from backend.config import DB_PATH, settings

        if DB_PATH.parent != Path(folder) or settings.raw.get("demo_replay") is not True:
            raise RuntimeError("未建立独立演示环境，拒绝启动")
        from backend.app import create_app
        from backend.db.base import SessionLocal, engine
        from backend.db.models import User
        from backend.security import hash_password
        from backend.seed.demo_vehicles import seed_demo_vehicles
        from backend.seed.load_corpus import load_all

        try:
            app = create_app()
            load_all()
            with SessionLocal() as db:
                owner = db.query(User).filter_by(username="user001").one()
                if not db.query(User).filter_by(username="staff002").first():
                    db.add(User(tenant_id=owner.tenant_id, role="staff", username="staff002",
                                display_name="店员002", password_hash=hash_password("staff002")))
                seed_demo_vehicles(db, owner.id)
                db.commit()
            print(f"[demo] http://127.0.0.1:{port} · 模拟响应，关闭后清除本次临时数据")
            uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
        finally:
            engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8610)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须为 1～65535")
    run(args.port)


if __name__ == "__main__":
    main()
