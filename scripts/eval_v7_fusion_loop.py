"""v7 Loop 1: Head-to-head fusion & field-weighting ablation on 13,260 real chunks x 145 queries.

Compares (strictly apples-to-apples, zero per-query hacks, single shared package index per variant):
  - RRF k=60 (current default) vs top-heavy RRF k=20 / k=10
  - Qdrant DBSF: clamp((s - mean)/(6*std) + 0.5, 0, 1) with equal (0.5/0.5), BM25 (0.6/0.4), semantic (0.4/0.6)
  - Hybrid RRF(k=20) + DBSF(0.5/0.5)
  - BM25F-style field weighting (title x2, affected_api/replacement_api x3, body x1)
  - Dual-static vector signal: Model2Vec potion-retrieval-32M + HashedCodeEmbedder (offline exact-code boost!)
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_real_rag import HARD_QUERIES, HardQuery
from eval_v6_scale import build_blind_queries

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import HashedCodeEmbedder, Model2VecEmbedder, tokenize
from driftguard.rag.retriever import _version_lineage_match


def _dbsf_norm(scores: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Qdrant Distribution-Based Score Fusion: clamp((s - mu)/(6*sigma) + 0.5, 0, 1) over active docs."""
    vals = scores[mask]
    if vals.size == 0:
        return np.zeros_like(scores)
    mu = float(np.mean(vals))
    sigma = float(np.std(vals))
    if sigma < 1e-8:
        return np.where(mask, 0.5, 0.0).astype(np.float32)
    normed = np.clip((scores - mu) / (6.0 * sigma) + 0.5, 0.0, 1.0)
    return np.where(mask, normed, 0.0).astype(np.float32)


def _minmax_norm(scores: np.ndarray, mask: np.ndarray) -> np.ndarray:
    vals = scores[mask]
    if vals.size == 0:
        return np.zeros_like(scores)
    lo, hi = float(np.min(vals)), float(np.max(vals))
    span = hi - lo
    if span < 1e-8:
        return np.where(mask, 0.0, 0.0).astype(np.float32)
    return np.where(mask, (scores - lo) / span, 0.0).astype(np.float32)


def _ndcg_at_k(ranked_ids: list[str], relevant: set[str], k: int = 10) -> float:
    dcg = sum(1.0 / math.log2(i + 2) for i, cid in enumerate(ranked_ids[:k]) if cid in relevant)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(relevant), k)))
    return (dcg / idcg) if idcg > 0 else 0.0


def build_pkg_caches(chunks: list[DocChunk], m32: Model2VecEmbedder, hashed: HashedCodeEmbedder, bm25f: bool) -> dict[str, dict[str, Any]]:
    import bm25s

    by_pkg: dict[str, list[DocChunk]] = {}
    for ch in chunks:
        by_pkg.setdefault(ch.package.lower(), []).append(ch)

    caches: dict[str, dict[str, Any]] = {}
    for pkg, items in by_pkg.items():
        if bm25f:
            # BM25F-style field weighting inside bm25s: title x2 + API symbols x3 + body x1
            texts = [
                f"{ch.package} {ch.version} {(ch.title + ' ') * 2}{(' '.join(ch.affected_api + ch.replacement_api) + ' ') * 3}{ch.content}"
                for ch in items
            ]
        else:
            texts = [
                f"{ch.package} {ch.version} {ch.title} {' '.join(ch.affected_api + ch.replacement_api)} {ch.content}"
                for ch in items
            ]
        doc_tokens = [tokenize(t) for t in texts]
        bm = bm25s.BM25()
        bm.index(doc_tokens, show_progress=False)

        embed_texts = [f"{ch.package} {ch.version} {ch.title} {' '.join(ch.affected_api)} {ch.content}" for ch in items]
        m_mat = m32.embed_batch(embed_texts)
        h_mat = hashed.embed_batch(embed_texts)

        caches[pkg] = {
            "chunks": items,
            "ids": [ch.chunk_id for ch in items],
            "bm25": bm,
            "m_mat": m_mat,
            "h_mat": h_mat,
            "token_sets": [frozenset(ts) for ts in doc_tokens],
            "title_sets": [frozenset(tokenize(ch.title)) for ch in items],
            "api_lower": [tuple(a.lower() for a in ch.affected_api if a) for ch in items],
            "api_norm": [frozenset(a.lower().strip("()=.") for a in (ch.affected_api + ch.replacement_api) if a) for ch in items],
            "is_breaking": np.array([1.0 if ch.change_type == "breaking_change" else 0.0 for ch in items], dtype=np.float32),
        }
    return caches


def eval_method(
    caches: dict[str, dict[str, Any]],
    queries: list[HardQuery],
    q_embs: dict[str, tuple[np.ndarray, np.ndarray, list[str]]],
    method: str,
) -> dict[str, Any]:
    hit1 = 0
    recalls: list[float] = []
    rrs: list[float] = []
    ndcgs: list[float] = []
    stale_lin = 0
    top3_tot = 0
    lats: list[float] = []

    for q in queries:
        t0 = time.perf_counter()
        pkg = caches.get(q.package.lower())
        if not pkg:
            continue
        items: list[DocChunk] = pkg["chunks"]
        n = len(items)
        v_matches = [True] * n
        v_weights = np.ones(n, dtype=np.float32)
        for i, ch in enumerate(items):
            vm, vw = _version_lineage_match(ch, q.target_version, q.current_version)
            v_matches[i] = vm
            v_weights[i] = vw
        mask = np.array(v_matches, dtype=bool)
        if not np.any(mask):
            mask = np.ones(n, dtype=bool)

        qm, qh, q_toks = q_embs[q.case_id]
        # BM25S scores
        b_scores = np.zeros(n, dtype=np.float32)
        if q_toks:
            k = min(n, 256)
            d_idxs, d_scs = pkg["bm25"].retrieve([q_toks], k=k, show_progress=False)
            for di, ds in zip(d_idxs[0], d_scs[0], strict=True):
                b_scores[int(di)] = float(ds)

        # Dense scores
        m_scores = pkg["m_mat"] @ qm
        h_scores = pkg["h_mat"] @ qh
        if "dual_" in method:
            v_scores = 0.72 * m_scores + 0.28 * h_scores
        else:
            v_scores = m_scores

        # Graph boost
        g_scores = np.zeros(n, dtype=np.float32)
        if q.api_seeds:
            ns = {s.lower().strip("()=.") for s in q.api_seeds if s}
            for i in range(n):
                ov = len(ns & pkg["api_norm"][i])
                if ov:
                    g_scores[i] = float(ov)
        g_scores = g_scores + (pkg["is_breaking"] * 0.25)

        b_masked = np.where(mask, b_scores, -1e9)
        v_masked = np.where(mask, v_scores, -1e9)
        g_masked = np.where(mask, g_scores, -1e9)

        def _ranks(arr: np.ndarray) -> np.ndarray:
            ord_i = np.argsort(-arr)
            r = np.empty(n, dtype=np.int32)
            r[ord_i] = np.arange(1, n + 1, dtype=np.int32)
            return r

        br, vr, gr = _ranks(b_masked), _ranks(v_masked), _ranks(g_masked)
        g_term = np.where(g_scores > 0, 0.75 / (60 + gr), 0.0)

        if method == "rrf_k60":
            fused = (1.0 / (60 + br) + 1.0 / (60 + vr) + g_term) * v_weights
        elif method == "rrf_k20":
            fused = (1.0 / (20 + br) + 1.0 / (20 + vr) + 0.5 * np.where(g_scores > 0, 1.0 / (20 + gr), 0.0)) * v_weights
        elif method == "rrf_k10":
            fused = (1.0 / (10 + br) + 1.0 / (10 + vr) + 0.4 * np.where(g_scores > 0, 1.0 / (10 + gr), 0.0)) * v_weights
        elif method in {"dbsf_50_50", "dual_dbsf_50_50"}:
            fused = (0.50 * _dbsf_norm(b_scores, mask) + 0.50 * _dbsf_norm(v_scores, mask) + 0.08 * _minmax_norm(g_scores, mask)) * v_weights
        elif method == "dbsf_60_40":
            fused = (0.60 * _dbsf_norm(b_scores, mask) + 0.40 * _dbsf_norm(v_scores, mask) + 0.08 * _minmax_norm(g_scores, mask)) * v_weights
        elif method == "dbsf_40_60":
            fused = (0.40 * _dbsf_norm(b_scores, mask) + 0.60 * _dbsf_norm(v_scores, mask) + 0.08 * _minmax_norm(g_scores, mask)) * v_weights
        elif method == "dbsf_minmax_50_50":
            fused = (0.50 * _minmax_norm(b_scores, mask) + 0.50 * _minmax_norm(v_scores, mask) + 0.08 * _minmax_norm(g_scores, mask)) * v_weights
        elif method in {"rrf20_plus_dbsf", "dual_rrf20_plus_dbsf"}:
            rrf_part = _minmax_norm(1.0 / (20 + br) + 1.0 / (20 + vr) + g_term, mask)
            dbsf_part = 0.50 * _dbsf_norm(b_scores, mask) + 0.50 * _dbsf_norm(v_scores, mask)
            fused = (0.45 * rrf_part + 0.55 * dbsf_part) * v_weights
        elif method == "dbsf_bm25f_55_45":
            fused = (0.55 * _dbsf_norm(b_scores, mask) + 0.45 * _dbsf_norm(v_scores, mask) + 0.08 * _minmax_norm(g_scores, mask)) * v_weights
        else:
            raise ValueError(method)

        fused = np.where(mask, fused, -1e9)
        top_idx = np.argsort(-fused)[:10]
        lats.append((time.perf_counter() - t0) * 1000)

        top_ids = [pkg["ids"][int(i)] for i in top_idx]
        hits5 = sum(1 for cid in top_ids[:5] if cid in q.relevant_chunk_ids)
        hit1 += int(bool(top_ids and top_ids[0] in q.relevant_chunk_ids))
        recalls.append(hits5 / max(1, len(q.relevant_chunk_ids)))
        rr = next((1.0 / (idx + 1) for idx, cid in enumerate(top_ids) if cid in q.relevant_chunk_ids), 0.0)
        rrs.append(rr)
        ndcgs.append(_ndcg_at_k(top_ids, q.relevant_chunk_ids, k=10))
        for raw_i in top_idx[:3]:
            top3_tot += 1
            if not v_matches[int(raw_i)]:
                stale_lin += 1

    nq = max(1, len(queries))
    s_lat = sorted(lats)
    p95 = s_lat[min(len(s_lat) - 1, max(0, int(math.ceil(0.95 * len(s_lat))) - 1))] if s_lat else 0.0
    return {
        "queries": len(queries),
        "hit_at_1": round(hit1 / nq, 4),
        "recall_at_5": round(sum(recalls) / nq, 4),
        "mrr": round(sum(rrs) / nq, 4),
        "ndcg_at_10": round(sum(ndcgs) / nq, 4),
        "stale_lineage_rate": round(stale_lin / max(1, top3_tot), 4),
        "p95_ms": round(p95, 2),
    }


def main() -> None:
    cfg = DriftGuardConfig()
    chunks = [
        DocChunk.model_validate_json(l)
        for l in (cfg.data_dir / "scale_corpus" / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    kw60, mask60 = build_blind_queries(chunks, seed=2026)
    hard12 = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]
    all_q = HARD_QUERIES + kw60 + mask60

    m32 = Model2VecEmbedder("minishlab/potion-retrieval-32M")
    hashed = HashedCodeEmbedder(384)
    q_embs: dict[str, tuple[np.ndarray, np.ndarray, list[str]]] = {}
    for q in all_q:
        aug = q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")
        q_embs[q.case_id] = (m32.embed(aug), hashed.embed(aug), tokenize(aug))

    results: list[dict[str, Any]] = []
    for use_bm25f in (False, True):
        print(f"\n=== BUILDING PKG CACHES (bm25f={use_bm25f}, {len(chunks)} chunks) ===")
        t0 = time.perf_counter()
        caches = build_pkg_caches(chunks, m32, hashed, bm25f=use_bm25f)
        print(f"Built {len(caches)} package caches in {time.perf_counter()-t0:.2f}s")
        methods = (
            ["rrf_k60", "rrf_k20", "rrf_k10", "dbsf_50_50", "dbsf_60_40", "dbsf_40_60", "dbsf_minmax_50_50", "rrf20_plus_dbsf", "dual_dbsf_50_50", "dual_rrf20_plus_dbsf"]
            if not use_bm25f
            else ["rrf_k60", "rrf_k20", "dbsf_50_50", "dbsf_bm25f_55_45", "dual_rrf20_plus_dbsf"]
        )
        for meth in methods:
            o25 = eval_method(caches, HARD_QUERIES, q_embs, meth)
            h12 = eval_method(caches, hard12, q_embs, meth)
            bkw = eval_method(caches, kw60, q_embs, meth)
            bmk = eval_method(caches, mask60, q_embs, meth)
            avg_mrr = round((o25["mrr"] + h12["mrr"] + bkw["mrr"] + bmk["mrr"]) / 4.0, 4)
            tag = f"{'bm25f_' if use_bm25f else ''}{meth}"
            print(
                f"{tag:28s} | o25 R5={o25['recall_at_5']:.3f} MRR={o25['mrr']:.3f} | "
                f"h12 R5={h12['recall_at_5']:.3f} MRR={h12['mrr']:.3f} | "
                f"bKW R5={bkw['recall_at_5']:.3f} MRR={bkw['mrr']:.3f} | "
                f"bMK R5={bmk['recall_at_5']:.3f} MRR={bmk['mrr']:.3f} | "
                f"AVG_MRR={avg_mrr:.4f} | p95={bkw['p95_ms']:.1f}ms"
            )
            results.append(
                {
                    "label": tag,
                    "bm25f": use_bm25f,
                    "method": meth,
                    "avg_mrr_4slices": avg_mrr,
                    "orig_25": o25,
                    "orig_hard_12": h12,
                    "blind_kw_60": bkw,
                    "blind_masked_60": bmk,
                }
            )

    best = max(results, key=lambda r: r["avg_mrr_4slices"])
    print(f"\nBEST OVERALL (4-slice mean MRR): {best['label']} -> AVG_MRR={best['avg_mrr_4slices']}")
    out = Path("benchmarks/v7_fusion_ablation.json")
    out.write_text(json.dumps({"corpus_chunks": len(chunks), "best": best["label"], "results": results}, indent=2), encoding="utf-8")
    print(f"SAVED -> {out}")


if __name__ == "__main__":
    main()
