"""系统级路由：健康检查（无鉴权，供前端「测试连接」与 CORS/混合内容实测）。

- GET /api/health           存活 + 版本 + 供应商就绪摘要（公开，兼容旧前端）。
- GET /api/health/readiness 细分就绪状态（存活 / 数据库 / 外部配置未实测 / 备份），
                            仅回状态标签与计数，绝不泄露路径或配置值；仅 superadmin 可见。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import text

from backend.api.deps import require_roles
from backend.backup import status as backup_status
from backend.config import APP_TITLE, APP_VERSION, settings
from backend.core.providers.asr import is_available as asr_is_available, provider_name as asr_provider_name
from backend.core.providers.search import primary_name, search_available
from backend.db.base import SessionLocal
from backend.db.models import User

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
def health() -> dict:
    return {
        "ok": True,
        "app": APP_TITLE,
        "version": APP_VERSION,
        "time": datetime.now().isoformat(timespec="seconds"),
        # 演示回放开关（仅布尔，来自 config.json demo_replay，不下发任何配置值）
        "demo": settings.raw.get("demo_replay") is True,
        # 前端据此显示供应商就绪状态（key 只在服务端，不回传）
        "providers": {
            "main_model": settings.deepseek.get("main_model", ""),
            # 兼容旧前端字段：当前配置下是否存在可用搜索通道（首选或 Tavily 降级）
            "web_search": search_available(),
            "search_provider": primary_name(),
            "asr_configured": asr_is_available(),
            "asr_provider": asr_provider_name(),
        },
    }


def _database_ready() -> dict:
    """应用主库连通性：能执行一次只读查询即视为就绪；失败只回标签不抛堆栈。"""
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
        return {"ready": True}
    except Exception:
        # 异常文本可能含文件路径，健康接口不返回
        return {"ready": False}


def _external_status() -> dict:
    """外部能力：只回「是否配置」布尔与「未实测」标记，不回 URL/模型名/密钥。"""
    lm = settings.local_models
    embedding_configured = bool(str(lm.get("embedding_model") or "").strip()) and bool(
        str(lm.get("embedding_url") or "").strip()
    )
    rerank_configured = bool(lm.get("rerank_enabled")) and bool(str(lm.get("rerank_url") or "").strip())
    return {
        # 这些只是「已填写配置」，本接口不做真实连通性实测
        "tested": False,
        "configured": {
            "main_model": bool(str(settings.deepseek.get("main_model") or "").strip()),
            "web_search": search_available(),
            "asr": asr_is_available(),
            "embedding": embedding_configured,
            "rerank": rerank_configured,
        },
    }


@router.get("/health/readiness")
def health_readiness(user: User = Depends(require_roles("superadmin"))) -> dict:
    """细分就绪状态。仅状态，不泄露路径与配置值。"""
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "liveness": {"alive": True},
        "database": _database_ready(),
        "external": _external_status(),
        "backup": backup_status(),
    }
