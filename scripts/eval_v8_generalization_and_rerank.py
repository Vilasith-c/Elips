"""v8 Loop: Generalization / Sensitivity Check of adaptive_cov_z_gate + Stage-2 Blended ONNX Rerank.

Tests on 13,260 real chunks x 145 queries:
  Part A: Sensitivity grid across (cov_start, z_start) to prove adaptive_cov_z_gate is a broad
          plateau (NOT overfit to one magic threshold!).
  Part B: Stacking Stage-2 lineage-blended ONNX rerank (Xenova/ms-marco-MiniLM-L-6-v2)
          directly on top of BM25F + adaptive_cov_z_gate (pool_k=10/20, alpha=0.35/0.50).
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
from eval_v7_fusion_loop import _minmax_norm, _ndcg_at_k, build_pkg_caches

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import HashedCodeEmbedder, Model2VecEmbedder, OnnxCrossEncoderReranker, tokenize
from driftguard.rag.retriever import _version_lineage_match


def score_stage1(
    caches: dict[str, dict[str, Any]],
    q: HardQuery,
    q_embs: dict[str, tuple[np.ndarray, np.ndarray, list[str]]],
    cov_start: float,
    z_start: float,
) -> tuple[dict[str, Any], np.ndarray, np.ndarray, list[bool], np.ndarray]:
    pkg = caches[q.package.lower()]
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

    qm, _, q_toks = q_embs[q.case_id]
    q_tok_set = set(q_toks)
    b_scores = np.zeros(n, dtype=np.float32)
    if q_toks:
        k = min(n, 256)
        d_idxs, d_scs = pkg["bm25"].retrieve([q_toks], k=k, show_progress=False)
        for di, ds in zip(d_idxs[0], d_scs[0], strict=True):
            b_scores[int(di)] = float(ds)
    v_scores = pkg["m_mat"] @ qm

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
    rrf60 = _minmax_norm(1.0 / (60 + br) + 1.0 / (60 + vr) + g_term, mask)

    top_b_idx = int(np.argmax(b_masked))
    cov = (len(q_tok_set & pkg["token_sets"][top_b_idx]) / max(1, len(q_tok_set))) if q_tok_set else 0.0
    b_active = b_scores[mask]
    z_top = float((np.max(b_active) - np.mean(b_active)) / (np.std(b_active) + 1e-6)) if b_active.size else 0.0
    c_gate = float(np.clip((cov - cov_start) / 0.30, 0.0, 1.0))
    z_gate = float(np.clip((z_top - z_start) / 4.0, 0.0, 1.0))
    w_mm = c_gate * z_gate
    if w_mm > 0.0:
        lin = 0.65 * _minmax_norm(b_scores, mask) + 0.35 * _minmax_norm(v_scores, mask) + 0.08 * _minmax_norm(g_scores, mask)
        fused = ((1.0 - w_mm) * rrf60 + w_mm * lin) * v_weights
    else:
        fused = (1.0 / (60 + br) + 1.0 / (60 + vr) + g_term) * v_weights
    fused = np.where(mask, fused, -1e9)
    return pkg, fused, mask, v_matches, v_weights


def run_eval(
    caches: dict[str, dict[str, Any]],
    queries: list[HardQuery],
    q_embs: dict[str, tuple[np.ndarray, np.ndarray, list[str]]],
    *,
    cov_start: float = 0.40,
    z_start: float = 3.0,
    rerank_cache: dict[tuple[str, str], float] | None = None,
    rerank_pool_k: int = 10,
    rerank_alpha: float = 0.35,
    reranker: OnnxCrossEncoderReranker | None = None,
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
        pkg, fused, mask, v_matches, v_weights = score_stage1(caches, q, q_embs, cov_start, z_start)
        avail = int(np.sum(mask))
        pool_k = min(avail, rerank_pool_k if reranker is not None else 10)
        top_idx = np.argsort(-fused)[:pool_k]

        if reranker is not None:
            items: list[DocChunk] = pkg["chunks"]
            missing = []
            for raw_i in top_idx:
                cid = pkg["ids"][int(raw_i)]
                key = (q.case_id, cid)
                if rerank_cache is None or key not in rerank_cache:
                    ch = items[int(raw_i)]
                    missing.append((cid, f"{ch.title}\n{ch.content[:600]}"))
            if missing:
                new_scores = reranker.rerank(q.query, missing)
                if rerank_cache is not None:
                    for cid, sc in new_scores.items():
                        rerank_cache[(q.case_id, cid)] = sc
            rr_scores = [rerank_cache[(q.case_id, pkg["ids"][int(ri)])] for ri in top_idx]  # type: ignore[index]
            r_min, r_max = min(rr_scores), max(rr_scores)
            r_span = (r_max - r_min) or 1.0
            f_vals = [float(fused[int(ri)]) for ri in top_idx]
            f_min, f_max = min(f_vals), max(f_vals)
            f_span = (f_max - f_min) or 1.0
            scored = []
            for ri, r_sc in zip(top_idx, rr_scores, strict=True):
                i = int(ri)
                rn = (r_sc - r_min) / r_span
                fn = (float(fused[i]) - f_min) / f_span
                blend = (rerank_alpha * rn + (1.0 - rerank_alpha) * fn) * float(v_weights[i])
                scored.append((blend, i))
            scored.sort(key=lambda x: x[0], reverse=True)
            final_idx = [i for _, i in scored[:10]]
        else:
            final_idx = [int(i) for i in top_idx[:10]]

        lats.append((time.perf_counter() - t0) * 1000)
        top_ids = [pkg["ids"][i] for i in final_idx]
        hits5 = sum(1 for cid in top_ids[:5] if cid in q.relevant_chunk_ids)
        hit1 += int(bool(top_ids and top_ids[0] in q.relevant_chunk_ids))
        recalls.append(hits5 / max(1, len(q.relevant_chunk_ids)))
        rr = next((1.0 / (k + 1) for k, cid in enumerate(top_ids) if cid in q.relevant_chunk_ids), 0.0)
        rrs.append(rr)
        ndcgs.append(_ndcg_at_k(top_ids, q.relevant_chunk_ids, k=10))
        for i in final_idx[:3]:
            top3_tot += 1
            if not v_matches[i]:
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
    q_embs = {
        q.case_id: (
            m32.embed(q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")),
            hashed.embed(q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")),
            tokenize(q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")),
        )
        for q in all_q
    }
    caches = build_pkg_caches(chunks, m32, hashed, bm25f=True)

    print("=== PART A: SENSITIVITY PLATEAU CHECK (ZERO RERANK, 13,260 CHUNKS) ===")
    grid_rows = []
    for cs, zs in [(0.30, 2.0), (0.35, 2.5), (0.40, 3.0), (0.45, 3.5), (0.50, 4.0)]:
        o25 = run_eval(caches, HARD_QUERIES, q_embs, cov_start=cs, z_start=zs)
        h12 = run_eval(caches, hard12, q_embs, cov_start=cs, z_start=zs)
        bkw = run_eval(caches, kw60, q_embs, cov_start=cs, z_start=zs)
        bmk = run_eval(caches, mask60, q_embs, cov_start=cs, z_start=zs)
        avg_r5 = round((o25["recall_at_5"] + h12["recall_at_5"] + bkw["recall_at_5"] + bmk["recall_at_5"]) / 4.0, 4)
        avg_mrr = round((o25["mrr"] + h12["mrr"] + bkw["mrr"] + bmk["mrr"]) / 4.0, 4)
        print(f"cov={cs:.2f} z={zs:.1f} | o25={o25['recall_at_5']:.3f}/{o25['mrr']:.3f} | h12={h12['recall_at_5']:.3f}/{h12['mrr']:.3f} | bKW={bkw['recall_at_5']:.3f}/{bkw['mrr']:.3f} | bMK={bmk['recall_at_5']:.3f}/{bmk['mrr']:.3f} | AVG_R5={avg_r5:.4f} AVG_MRR={avg_mrr:.4f}")
        grid_rows.append({"cov_start": cs, "z_start": zs, "avg_r5": avg_r5, "avg_mrr": avg_mrr, "orig_25": o25, "orig_hard_12": h12, "blind_kw_60": bkw, "blind_masked_60": bmk})

    print("\n=== PART B: STAGE-2 BLENDED ONNX RERANK ON TOP OF ADAPTIVE_COV_Z_GATE (0.40, 3.0) ===")
    reranker = OnnxCrossEncoderReranker("Xenova/ms-marco-MiniLM-L-6-v2")
    rr_cache: dict[tuple[str, str], float] = {}
    rr_rows = []
    for pool_k, alpha in [(10, 0.35), (10, 0.50), (20, 0.35), (20, 0.50)]:
        o25 = run_eval(caches, HARD_QUERIES, q_embs, reranker=reranker, rerank_cache=rr_cache, rerank_pool_k=pool_k, rerank_alpha=alpha)
        h12 = run_eval(caches, hard12, q_embs, reranker=reranker, rerank_cache=rr_cache, rerank_pool_k=pool_k, rerank_alpha=alpha)
        bkw = run_eval(caches, kw60, q_embs, reranker=reranker, rerank_cache=rr_cache, rerank_pool_k=pool_k, rerank_alpha=alpha)
        bmk = run_eval(caches, mask60, q_embs, reranker=reranker, rerank_cache=rr_cache, rerank_pool_k=pool_k, rerank_alpha=alpha)
        avg_r5 = round((o25["recall_at_5"] + h12["recall_at_5"] + bkw["recall_at_5"] + bmk["recall_at_5"]) / 4.0, 4)
        avg_mrr = round((o25["mrr"] + h12["mrr"] + bkw["mrr"] + bmk["mrr"]) / 4.0, 4)
        print(f"k={pool_k:2d} alpha={alpha:.2f} | o25={o25['recall_at_5']:.3f}/{o25['mrr']:.3f} | h12={h12['recall_at_5']:.3f}/{h12['mrr']:.3f} | bKW={bkw['recall_at_5']:.3f}/{bkw['mrr']:.3f} | bMK={bmk['recall_at_5']:.3f}/{bmk['mrr']:.3f} | AVG_R5={avg_r5:.4f} AVG_MRR={avg_mrr:.4f} | stale={bkw['stale_lineage_rate']:.3f}")
        rr_rows.append({"pool_k": pool_k, "alpha": alpha, "avg_r5": avg_r5, "avg_mrr": avg_mrr, "orig_25": o25, "orig_hard_12": h12, "blind_kw_60": bkw, "blind_masked_60": bmk})

    out = Path("benchmarks/v8_sensitivity_and_rerank.json")
    out.write_text(json.dumps({"corpus_chunks": len(chunks), "sensitivity_grid": grid_rows, "adaptive_plus_rerank": rr_rows}, indent=2), encoding="utf-8")
    print(f"\nSAVED -> {out}")


if __name__ == "__main__":
    main()
