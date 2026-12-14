"""检索：向量路为主路，关键词路为降级保底 → 带引用返回。

- 云端 bge-m3 实测纯向量路显著优于双路 RRF 融合（eval_gate：vec_only 100% vs 融合 85%），
  BM25 在当前语料上是负贡献，故健康路径只走向量路（eval_gate.py 同批注释）。
- 向量路不可达（嵌入服务挂 / 扩展缺失）或零召回时，自动退化为 BM25 关键词路，服务不中断。
- 重排：云端 bge-reranker-v2-m3 对 top_k 结果精排（2026-10-02 实测定参，见 reranker.py
  模块注释）；未配置 rerank_url 或重排失败时静默保持原序，显式传入 reranker 参数可覆盖。

车型适用性（v2.3.0）：vehicle 传入当前车辆档案（VehicleProfile|None）。向量路与关键词路
均在候选层先按 applicability 过滤（通用知识恒可用；专车知识需与车辆匹配；无车只返回通用；
缺资料/他车型退回通用），再融合与重排——两条路都不会绕过车型范围与审核门槛。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import KbChunk, KbDocument, VehicleProfile
from backend.rag import vecstore, vehicle_scope
from backend.rag.bm25 import bm25_index
from backend.rag.embedder import Embedder, EmbedderUnavailable
from backend.rag.reranker import rerank_chunks

logger = logging.getLogger(__name__)

# RRF_K：TREC 缺省 60 适用于大候选池；本系统单店万级块内，K 取小值
# 拉大头部排名差距——避免单路 rank0 被另一路 rank9+ 的噪声块淹没（实测教训）
RRF_K = 10
# 数量漏斗：两路各召回候选，融合后取 top_k 注入
CANDIDATE_PER_LEG = 10


@dataclass
class RetrievedChunk:
    chunk_id: int
    document_id: int
    document_title: str
    category: str
    section_path: str
    page_no: int | None
    content: str
    score: float
    legs: list[str]  # 命中来源：vec / bm25
    applicability: dict | None = None  # 该文档的车型适用范围
    scope_match: str = ""  # general（通用）/ vehicle（专车匹配）


def _rrf_fuse(
    ranked_lists: dict[str, list[tuple[int, float]]],
    top_k: int,
) -> list[tuple[int, float, list[str]]]:
    scores: dict[int, float] = {}
    legs: dict[int, list[str]] = {}
    for leg, ranking in ranked_lists.items():
        for rank, (chunk_id, _raw) in enumerate(ranking):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
            legs.setdefault(chunk_id, []).append(leg)
    fused = sorted(scores.items(), key=lambda p: p[1], reverse=True)[:top_k]
    return [(cid, s, legs[cid]) for cid, s in fused]


def _candidate_meta(db: Session, ids: set[int]) -> dict[int, tuple[str, dict | None]]:
    """候选块 →（类别, applicability）。只返回 ready 文档的块。"""
    if not ids:
        return {}
    rows = db.execute(
        select(KbChunk.id, KbDocument.category, KbDocument.applicability)
        .join(KbDocument, KbChunk.document_id == KbDocument.id)
        .where(KbChunk.id.in_(ids), KbDocument.status == "ready")
    ).all()
    return {int(r[0]): (str(r[1]), r[2]) for r in rows}


def _filter_ranked(
    db: Session,
    ranked: dict[str, list[tuple[int, float]]],
    category: str | None,
    vehicle: VehicleProfile | None,
) -> dict[str, list[tuple[int, float]]]:
    """候选层统一过滤：ready + 类别 + 车型适用性（含审核门槛）。"""
    candidate_ids = {cid for ranking in ranked.values() for cid, _s in ranking}
    meta = _candidate_meta(db, candidate_ids)
    filtered: dict[str, list[tuple[int, float]]] = {}
    for leg, ranking in ranked.items():
        kept: list[tuple[int, float]] = []
        for cid, score in ranking:
            info = meta.get(cid)
            if info is None:
                continue  # 未就绪（parsing/failed）或块缺失
            cat, applicability = info
            if category and cat != category:
                continue
            if not vehicle_scope.matches(applicability, vehicle):
                continue
            kept.append((cid, score))
        if kept:
            filtered[leg] = kept
    return filtered


def search(
    db: Session,
    query: str,
    category: str | None = None,
    top_k: int = 5,
    embedder: Embedder | None = None,
    reranker: Callable[[str, list[RetrievedChunk]], list[RetrievedChunk]] | None = None,
    vehicle: VehicleProfile | None = None,
) -> list[RetrievedChunk]:
    """单次混合检索。category 与车型适用性过滤均在候选层做。

    vehicle 为 None 时只返回通用知识（applicability 无车型范围）；
    传入车辆时返回通用 + 匹配该车的专车知识，他车型/审核未过的一律排除。
    """
    t0 = time.perf_counter()
    query = query.strip()
    if not query:
        return []
    ranked: dict[str, list[tuple[int, float]]] = {}
    # 专车检索时放大候选池：范围内块是子集，避免被通用块在 top-N 里挤掉
    candidate_pool = CANDIDATE_PER_LEG * (6 if vehicle is not None else 3)

    # 语义向量路（主路，可退化）
    embedder = embedder or Embedder()
    try:
        if vecstore.ensure_vec_table(db):
            qvec = embedder.embed([query])[0]
            ranked["vec"] = vecstore.knn_search(db, qvec, candidate_pool)
    except EmbedderUnavailable:
        ranked.pop("vec", None)  # 降级：纯关键词

    # 关键词路保底：向量路不可用或零召回时才启用（主路切换依据见模块 docstring）
    if not ranked.get("vec"):
        ranked["bm25"] = bm25_index.search(db, query, category=category, top_k=candidate_pool)

    ranked = _filter_ranked(db, ranked, category, vehicle)
    if not ranked and (category or vehicle is not None):
        # 候选全被类别/车型适用范围过滤掉 = 该范围零召回：关键词路补一次，
        # 避免窄范围（特定车型/类别）因候选池被通用块占满而直接空结果。
        backfill = bm25_index.search(db, query, category=category, top_k=candidate_pool)
        if backfill:
            ranked = _filter_ranked(db, {"bm25": backfill}, category, vehicle)

    fused = _rrf_fuse(ranked, top_k=top_k * 3)
    if not fused:
        logger.info(
            "检索完成 leg=%s rerank=off 命中=0/%d %.0fms%s",
            "+".join(ranked) or "none", top_k, (time.perf_counter() - t0) * 1000,
            " vehicle=yes" if vehicle is not None else "",
        )
        return []

    ids = [cid for cid, _s, _l in fused]
    rows = db.execute(
        select(
            KbChunk.id,
            KbChunk.document_id,
            KbDocument.category,
            KbChunk.section_path,
            KbChunk.page_no,
            KbChunk.content,
            KbDocument.title,
            KbDocument.applicability,
        )
        .join(KbDocument, KbChunk.document_id == KbDocument.id)
        .where(KbChunk.id.in_(ids), KbDocument.status == "ready")
    ).all()
    by_id = {int(r[0]): r for r in rows}

    results: list[RetrievedChunk] = []
    for cid, score, legs in fused:
        row = by_id.get(cid)
        if row is None:
            continue
        if category and row[2] != category:
            continue
        applicability = row[7]
        if not vehicle_scope.matches(applicability, vehicle):
            continue  # 防御性二次校验：最终序列也必须守住车型范围/审核
        results.append(
            RetrievedChunk(
                chunk_id=cid,
                document_id=int(row[1]),
                document_title=str(row[6]),
                category=row[2],
                section_path=row[3],
                page_no=row[4],
                content=row[5],
                score=round(score, 6),
                legs=legs,
                applicability=applicability if isinstance(applicability, dict) else None,
                scope_match=vehicle_scope.match_type(applicability, vehicle),
            )
        )
        if len(results) >= top_k:
            break

    if reranker is None:
        reranker = rerank_chunks  # 未配置 rerank_url 时其内部直接原样返回（零开销）
    reranked = reranker(query, results)
    # rerank_chunks 成功返回新列表、未启用/失败返回原对象——identity 即降级信号
    rerank_applied = reranked is not results
    logger.info(
        "检索完成 leg=%s rerank=%s 命中=%d/%d %.0fms%s",
        "+".join(ranked) or "none",
        "on" if rerank_applied else "off",
        len(reranked), top_k,
        (time.perf_counter() - t0) * 1000,
        " vehicle=yes" if vehicle is not None else "",
    )
    return reranked
