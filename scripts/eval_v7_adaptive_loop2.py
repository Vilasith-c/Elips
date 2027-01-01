"""v7 Loop 2: Principled BM25F + Adaptive Confidence-Gated Fusion (zero cross-encoder latency!).

Hypothesis from Loop 1 (v7_fusion_ablation.json):
  - Fixed RRF(k=60) excels on zero-keyword paraphrases (h12: 0.750 R@5 / 0.542 MRR)
    because it caps noisy BM25 spikes.
  - Fixed MinMax/DBSF excels on exact keyword/prose queries (bKW: 0.952 MRR, bMK: 0.912 MRR)
    because it preserves genuine BM25 confidence gaps.
  - Hypothesis: Gate the blend weight `w_lex` smoothly using BM25 query-match confidence
    (e.g., max BM25 z-score + query-token hit coverage of the top BM25 document) — completely
    unsupervised, zero query labels, <0.05 ms overhead!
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
from eval_v7_fusion_loop import _dbsf_norm, _minmax_norm, _ndcg_at_k, build_pkg_caches

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import HashedCodeEmbedder, Model2VecEmbedder, tokenize
from driftguard.rag.retriever import _version_lineage_match


def eval_adaptive(
    caches: dict[str, dict[str, Any]],
    queries: list[HardQuery],
    q_embs: dict[str, tuple[np.ndarray, np.ndarray, list[str]]],
    mode: str,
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
        q_tok_set = set(q_toks)
        b_scores = np.zeros(n, dtype=np.float32)
        if q_toks:
            k = min(n, 256)
            d_idxs, d_scs = pkg["bm25"].retrieve([q_toks], k=k, show_progress=False)
            for di, ds in zip(d_idxs[0], d_scs[0], strict=True):
                b_scores[int(di)] = float(ds)

        m_scores = pkg["m_mat"] @ qm
        h_scores = pkg["h_mat"] @ qh
        v_scores = m_scores if "dual_" not in mode else (0.75 * m_scores + 0.25 * h_scores)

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
        b_mm = _minmax_norm(b_scores, mask)
        v_mm = _minmax_norm(v_scores, mask)
        g_mm = _minmax_norm(g_scores, mask)

        # Unsupervised lexical confidence signal: top-1 BM25 token coverage of the query!
        top_b_idx = int(np.argmax(b_masked))
        cov = (len(q_tok_set & pkg["token_sets"][top_b_idx]) / max(1, len(q_tok_set))) if q_tok_set else 0.0
        b_active = b_scores[mask]
        z_top = float((np.max(b_active) - np.mean(b_active)) / (np.std(b_active) + 1e-6)) if b_active.size else 0.0

        if mode == "rrf60_plus_mm_50_50":
            fused = (0.50 * rrf60 + 0.50 * (0.55 * b_mm + 0.45 * v_mm + 0.08 * g_mm)) * v_weights
        elif mode == "adaptive_cov_gate":
            # Smoothly switch from RRF(k=60) + semantic (low cov) -> BM25+vec minmax (high cov >= 0.55)
            w_mm = float(np.clip((cov - 0.35) / 0.35, 0.0, 1.0))
            lin = 0.60 * b_mm + 0.40 * v_mm + 0.08 * g_mm
            fused = ((1.0 - w_mm) * rrf60 + w_mm * lin) * v_weights
        elif mode == "adaptive_cov_z_gate":
            # Require BOTH decent query token coverage AND a decisive BM25 peak (z-score)!
            c_gate = float(np.clip((cov - 0.40) / 0.30, 0.0, 1.0))
            z_gate = float(np.clip((z_top - 3.0) / 4.0, 0.0, 1.0))
            w_mm = c_gate * z_gate
            lin = 0.65 * b_mm + 0.35 * v_mm + 0.08 * g_mm
            fused = ((1.0 - w_mm) * rrf60 + w_mm * lin) * v_weights
        elif mode == "dual_adaptive_cov_z_gate":
            c_gate = float(np.clip((cov - 0.40) / 0.30, 0.0, 1.0))
            z_gate = float(np.clip((z_top - 3.0) / 4.0, 0.0, 1.0))
            w_mm = c_gate * z_gate
            lin = 0.65 * b_mm + 0.35 * v_mm + 0.08 * g_mm
            fused = ((1.0 - w_mm) * rrf60 + w_mm * lin) * v_weights
        elif mode == "adaptive_cov_dbsf":
            c_gate = float(np.clip((cov - 0.40) / 0.30, 0.0, 1.0))
            lin = 0.65 * _dbsf_norm(b_scores, mask) + 0.35 * _dbsf_norm(v_scores, mask) + 0.08 * g_mm
            fused = ((1.0 - c_gate) * rrf60 + c_gate * lin) * v_weights
        elif mode == "adaptive_cov_strict_z":
            # Even sharper: only unlock BM25-heavy linear fusion when BM25 clearly locked on (>=50% coverage AND z>=4)
            w_mm = 1.0 if (cov >= 0.50 and z_top >= 4.0) else 0.0
            lin = 0.70 * b_mm + 0.30 * v_mm + 0.08 * g_mm
            fused = ((1.0 - w_mm) * rrf60 + w_mm * lin) * v_weights
        else:
            raise ValueError(mode)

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
    q_embs = {
        q.case_id: (
            m32.embed(q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")),
            hashed.embed(q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")),
            tokenize(q.query + (" " + " ".join(q.api_seeds) if q.api_seeds else "")),
        )
        for q in all_q
    }

    caches = build_pkg_caches(chunks, m32, hashed, bm25f=True)
    modes = [
        "rrf60_plus_mm_50_50",
        "adaptive_cov_gate",
        "adaptive_cov_z_gate",
        "dual_adaptive_cov_z_gate",
        "adaptive_cov_dbsf",
        "adaptive_cov_strict_z",
    ]
    results = []
    for mode in modes:
        o25 = eval_adaptive(caches, HARD_QUERIES, q_embs, mode)
        h12 = eval_adaptive(caches, hard12, q_embs, mode)
        bkw = eval_adaptive(caches, kw60, q_embs, mode)
        bmk = eval_adaptive(caches, mask60, q_embs, mode)
        avg_mrr = round((o25["mrr"] + h12["mrr"] + bkw["mrr"] + bmk["mrr"]) / 4.0, 4)
        avg_r5 = round((o25["recall_at_5"] + h12["recall_at_5"] + bkw["recall_at_5"] + bmk["recall_at_5"]) / 4.0, 4)
        print(
            f"{mode:26s} | o25 R5={o25['recall_at_5']:.3f} MRR={o25['mrr']:.3f} | "
            f"h12 R5={h12['recall_at_5']:.3f} MRR={h12['mrr']:.3f} | "
            f"bKW R5={bkw['recall_at_5']:.3f} MRR={bkw['mrr']:.3f} | "
            f"bMK R5={bmk['recall_at_5']:.3f} MRR={bmk['mrr']:.3f} | "
            f"AVG_R5={avg_r5:.4f} AVG_MRR={avg_mrr:.4f} | p95={bkw['p95_ms']:.1f}ms"
        )
        results.append(
            {
                "mode": mode,
                "bm25f": True,
                "avg_r5_4slices": avg_r5,
                "avg_mrr_4slices": avg_mrr,
                "orig_25": o25,
                "orig_hard_12": h12,
                "blind_kw_60": bkw,
                "blind_masked_60": bmk,
            }
        )

    best = max(results, key=lambda r: (r["avg_mrr_4slices"], r["avg_r5_4slices"]))
    print(f"\nBEST ADAPTIVE FUSION: {best['mode']} -> AVG_R5={best['avg_r5_4slices']} AVG_MRR={best['avg_mrr_4slices']}")
    out = Path("benchmarks/v7_adaptive_fusion_loop2.json")
    out.write_text(json.dumps({"corpus_chunks": len(chunks), "best": best["mode"], "results": results}, indent=2), encoding="utf-8")
    print(f"SAVED -> {out}")


if __name__ == "__main__":
    main()
