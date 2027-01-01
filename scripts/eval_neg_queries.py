"""Evaluate negative / unanswerable / wrong-version / cross-package abstention on DriftGuard RAG.

Loads `.driftguard/scale_corpus/chunks.jsonl` (13,260 chunks) into a temporary
SQLiteBranchingStore with Model2VecEmbedder("minishlab/potion-retrieval-32M") and
VersionAwareHybridRetriever(store, fusion_strategy="adaptive", use_bm25f=True).

Runs:
  - 30 negative queries from `benchmarks/neg_queries.json`
    (10 nonexistent_api, 10 wrong_version, 10 cross_package)
  - 30 positive queries (`orig_25` from eval_real_rag.HARD_QUERIES + 5 verified
    pandas/numpy/sqlalchemy queries from scale_corpus)

Records top-1 score distributions (`top1_rerank_score`, `top1_bm25_score`,
`top1_vec_score`, `top1_rrf_score`, `top1_token_cov`) and computes honest
ROC-AUC and precision-recall / false-positive-rate abstention threshold tables.
Saves results to `benchmarks/v8_neg_eval_results.json`.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_real_rag import HARD_QUERIES, HardQuery

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import Model2VecEmbedder, tokenize
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore

EXTRA_POSITIVE_QUERIES: list[HardQuery] = [
    HardQuery(
        "pos-np-copy",
        "extra_scale",
        "np.array copy=False keyword behavior change asarray",
        "numpy",
        "1.26.0",
        "2.0.0",
        "2024-08-01T00:00:00Z",
        ["copy", "ndarray"],
        {"scale-numpy-2.0.0-25bb70be6b"},
    ),
    HardQuery(
        "pos-np-namespace",
        "extra_scale",
        "complex_ replaced by complex128 and cumproduct replaced by cumprod",
        "numpy",
        "1.26.0",
        "2.0.0",
        "2024-08-01T00:00:00Z",
        ["complex_", "cumproduct"],
        {"scale-numpy-2.0.0-57aac9375c"},
    ),
    HardQuery(
        "pos-sa-connless",
        "extra_scale",
        "connectionless execution bound metadata removed execute method strict",
        "sqlalchemy",
        "1.4.0",
        "2.0.0",
        "2023-06-01T00:00:00Z",
        ["execute", "select"],
        {"scale-sqlalchemy-2.0.0-faccd8948b"},
    ),
    HardQuery(
        "pos-sa-autocommit",
        "extra_scale",
        "Session.autocommit parameter mode and emulated autocommit removed on Connection",
        "sqlalchemy",
        "1.4.0",
        "2.0.0",
        "2023-06-01T00:00:00Z",
        ["Session", "select"],
        {"scale-sqlalchemy-2.0.0-4e2d564509"},
    ),
    HardQuery(
        "pos-pd-lookup",
        "extra_scale",
        "Removed deprecated DataFrame.lookup() in pandas 2.0",
        "pandas",
        "1.5.3",
        "2.0.0",
        "2023-06-01T00:00:00Z",
        ["lookup"],
        {"real-pandas-2.0.0-734b9ace93"},
    ),
]


def _dist_summary(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"count": 0, "min": 0.0, "p10": 0.0, "median": 0.0, "mean": 0.0, "p90": 0.0, "max": 0.0}
    s = sorted(vals)
    n = len(s)

    def pct(p: float) -> float:
        idx = min(n - 1, max(0, int(math.ceil((p / 100.0) * n)) - 1))
        return round(s[idx], 4)

    return {
        "count": n,
        "min": round(s[0], 4),
        "p10": pct(10),
        "median": round(statistics.median(s), 4),
        "mean": round(statistics.fmean(s), 4),
        "p90": pct(90),
        "max": round(s[-1], 4),
    }


def _roc_auc(pos_scores: list[float], neg_scores: list[float]) -> float:
    """Exact Mann-Whitney U ROC-AUC (handles ties with 0.5)."""
    if not pos_scores or not neg_scores:
        return 0.5
    wins = 0.0
    for p in pos_scores:
        for n in neg_scores:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return round(wins / (len(pos_scores) * len(neg_scores)), 4)


def _threshold_table(
    pos_scores: list[float],
    neg_scores: list[float],
    thresholds: list[float],
) -> list[dict[str, float]]:
    n_pos = max(1, len(pos_scores))
    n_neg = max(1, len(neg_scores))
    rows: list[dict[str, float]] = []
    for thr in thresholds:
        # Predict "answer" if score >= thr; "abstain" if score < thr
        tp = sum(1 for s in pos_scores if s >= thr)
        fn = len(pos_scores) - tp
        fp = sum(1 for s in neg_scores if s >= thr)
        tn = len(neg_scores) - fp
        tpr = tp / n_pos  # positive recall / answer rate on real queries
        fpr = fp / n_neg  # false-positive rate (negatives NOT abstained)
        tnr = tn / n_neg  # abstention rate on negatives
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        f1 = (2.0 * prec * tpr / (prec + tpr)) if (prec + tpr) > 0 else 0.0
        youden_j = tpr - fpr
        rows.append(
            {
                "threshold": round(thr, 4),
                "tp": tp,
                "fn": fn,
                "fp": fp,
                "tn": tn,
                "precision": round(prec, 4),
                "recall_tpr": round(tpr, 4),
                "fpr": round(fpr, 4),
                "abstention_rate_tnr": round(tnr, 4),
                "f1": round(f1, 4),
                "youden_j": round(youden_j, 4),
            }
        )
    return rows


def _best_threshold(table: list[dict[str, float]]) -> dict[str, float]:
    # Best by Youden's J (TPR - FPR), tie-break by lowest FPR then highest precision
    return max(table, key=lambda r: (r["youden_j"], -r["fpr"], r["precision"], r["f1"]))


def _sweep_thresholds(pos_scores: list[float], neg_scores: list[float], steps: int = 16) -> list[float]:
    all_s = sorted(pos_scores + neg_scores)
    if not all_s:
        return [0.0]
    lo, hi = all_s[0], all_s[-1]
    if hi <= lo:
        return [round(lo, 4)]
    grid = [lo + (hi - lo) * i / steps for i in range(steps + 1)]
    # Add exact unique candidate midpoints near quantiles for sharper visibility
    return sorted({round(v, 4) for v in grid})


def _top1_token_coverage(query: str, api_seeds: list[str], title: str, excerpt: str) -> float:
    q_toks = set(tokenize(query + (" " + " ".join(api_seeds) if api_seeds else "")))
    if not q_toks:
        return 0.0
    d_toks = set(tokenize(f"{title} {excerpt}"))
    return round(len(q_toks & d_toks) / len(q_toks), 4)


def main() -> None:
    cfg = DriftGuardConfig()
    corpus_path = cfg.data_dir / "scale_corpus" / "chunks.jsonl"
    chunks = [
        DocChunk.model_validate_json(line)
        for line in corpus_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    neg_raw = json.loads(Path("benchmarks/neg_queries.json").read_text(encoding="utf-8"))
    pos_queries = list(HARD_QUERIES) + EXTRA_POSITIVE_QUERIES
    assert len(neg_raw) == 30, f"Expected 30 negative queries, got {len(neg_raw)}"
    assert len(pos_queries) == 30, f"Expected 30 positive queries, got {len(pos_queries)}"

    print(f"Loaded {len(chunks)} chunks, {len(pos_queries)} positive queries, {len(neg_raw)} negative queries")
    embedder = Model2VecEmbedder("minishlab/potion-retrieval-32M")

    with tempfile.TemporaryDirectory(prefix="dg_neg_eval_") as td:
        db_path = Path(td) / "scale_neg_eval.sqlite"
        t0 = time.perf_counter()
        store = SQLiteBranchingStore(db_path, embedder=embedder)
        store.put_chunks(chunks, branch="main")
        ingest_ms = round((time.perf_counter() - t0) * 1000, 1)
        print(f"Indexed {len(chunks)} chunks with {embedder.name} in {ingest_ms} ms")

        retriever = VersionAwareHybridRetriever(
            store,
            fusion_strategy="adaptive",
            use_bm25f=True,
        )

        # Warm index only for packages we query (faster and cleaner latency stats)
        pos_records: list[dict[str, Any]] = []
        for q in pos_queries:
            tq = time.perf_counter()
            res = retriever.retrieve(
                q.query,
                package=q.package,
                current_version=q.current_version,
                target_version=q.target_version,
                as_of_date=q.as_of_date,
                api_seeds=q.api_seeds,
                mode="version_aware_hybrid",
                top_k=5,
            )
            lat_ms = round((time.perf_counter() - tq) * 1000, 2)
            top1 = res[0] if res else None
            hit1 = bool(top1 and top1.chunk_id in q.relevant_chunk_ids)
            hit5 = any(r.chunk_id in q.relevant_chunk_ids for r in res[:5])
            cov = _top1_token_coverage(q.query, q.api_seeds, top1.title, top1.excerpt) if top1 else 0.0
            pos_records.append(
                {
                    "case_id": q.case_id,
                    "label": "positive",
                    "category": q.slice_name,
                    "package": q.package,
                    "current_version": q.current_version,
                    "target_version": q.target_version,
                    "hit_at_1": hit1,
                    "hit_at_5": hit5,
                    "top1_chunk_id": top1.chunk_id if top1 else None,
                    "top1_version": top1.version if top1 else None,
                    "top1_version_match": bool(top1.version_match) if top1 else False,
                    "top1_rerank_score": float(top1.rerank_score or 0.0) if top1 else 0.0,
                    "top1_bm25_score": float(top1.bm25_score) if top1 else 0.0,
                    "top1_vec_score": float(top1.vector_score) if top1 else 0.0,
                    "top1_rrf_score": float(top1.rrf_score) if top1 else 0.0,
                    "top1_graph_boost": float(top1.graph_boost) if top1 else 0.0,
                    "top1_seed_cov": cov,
                    "latency_ms": lat_ms,
                }
            )

        neg_records: list[dict[str, Any]] = []
        for q in neg_raw:
            tq = time.perf_counter()
            res = retriever.retrieve(
                q["query"],
                package=q["package"],
                current_version=q["current_version"],
                target_version=q["target_version"],
                as_of_date=q.get("as_of_date"),
                api_seeds=q.get("api_seeds") or [],
                mode="version_aware_hybrid",
                top_k=5,
            )
            lat_ms = round((time.perf_counter() - tq) * 1000, 2)
            top1 = res[0] if res else None
            cov = _top1_token_coverage(q["query"], q.get("api_seeds") or [], top1.title, top1.excerpt) if top1 else 0.0
            # Check if any exact api_seed literally appears in top-1 title/excerpt/affected_api
            top1_blob = (
                f"{top1.title} {top1.excerpt} {' '.join(top1.affected_api)}".lower() if top1 else ""
            )
            seed_hit = any(
                s.lower().strip("()=.") in top1_blob for s in (q.get("api_seeds") or []) if s
            )
            neg_records.append(
                {
                    "case_id": q["case_id"],
                    "label": "negative",
                    "category": q["category"],
                    "package": q["package"],
                    "current_version": q["current_version"],
                    "target_version": q["target_version"],
                    "returned_count": len(res),
                    "top1_chunk_id": top1.chunk_id if top1 else None,
                    "top1_version": top1.version if top1 else None,
                    "top1_version_match": bool(top1.version_match) if top1 else False,
                    "top1_exact_seed_hit": seed_hit,
                    "top1_rerank_score": float(top1.rerank_score or 0.0) if top1 else 0.0,
                    "top1_bm25_score": float(top1.bm25_score) if top1 else 0.0,
                    "top1_vec_score": float(top1.vector_score) if top1 else 0.0,
                    "top1_rrf_score": float(top1.rrf_score) if top1 else 0.0,
                    "top1_graph_boost": float(top1.graph_boost) if top1 else 0.0,
                    "top1_seed_cov": cov,
                    "latency_ms": lat_ms,
                }
            )
        store.close()

    metrics = [
        "top1_rerank_score",
        "top1_bm25_score",
        "top1_vec_score",
        "top1_rrf_score",
        "top1_seed_cov",
    ]

    pos_hit1 = sum(1 for r in pos_records if r["hit_at_1"]) / len(pos_records)
    pos_hit5 = sum(1 for r in pos_records if r["hit_at_5"]) / len(pos_records)
    print(f"\nPositive sample (n=30): Hit@1={pos_hit1:.3f}, Hit@5={pos_hit5:.3f}")

    # Score distributions overall & per category
    distributions: dict[str, Any] = {}
    roc_tables: dict[str, Any] = {}
    best_summary: dict[str, Any] = {}

    print("\n=== SCORE DISTRIBUTIONS (POS vs NEG) ===")
    for m in metrics:
        p_vals = [float(r[m]) for r in pos_records]
        n_vals = [float(r[m]) for r in neg_records]
        auc = _roc_auc(p_vals, n_vals)
        distributions[m] = {
            "positive_all_30": _dist_summary(p_vals),
            "negative_all_30": _dist_summary(n_vals),
            "by_pos_slice": {
                sl: _dist_summary([float(r[m]) for r in pos_records if r["category"] == sl])
                for sl in sorted({r["category"] for r in pos_records})
            },
            "by_neg_category": {
                cat: _dist_summary([float(r[m]) for r in neg_records if r["category"] == cat])
                for cat in sorted({r["category"] for r in neg_records})
            },
            "roc_auc": auc,
        }
        grid = _sweep_thresholds(p_vals, n_vals, steps=16)
        tbl = _threshold_table(p_vals, n_vals, grid)
        best = _best_threshold(tbl)
        roc_tables[m] = tbl
        best_summary[m] = {"roc_auc": auc, "best_by_youden": best}
        print(
            f"{m:18s} | AUC={auc:.4f} | "
            f"POS med={distributions[m]['positive_all_30']['median']:.4f} "
            f"(p10={distributions[m]['positive_all_30']['p10']:.4f}, p90={distributions[m]['positive_all_30']['p90']:.4f}) | "
            f"NEG med={distributions[m]['negative_all_30']['median']:.4f} "
            f"(p10={distributions[m]['negative_all_30']['p10']:.4f}, p90={distributions[m]['negative_all_30']['p90']:.4f}) | "
            f"best thr={best['threshold']:.4f} (TPR={best['recall_tpr']:.3f}, FPR={best['fpr']:.3f}, Prec={best['precision']:.3f}, J={best['youden_j']:.3f})"
        )

    print("\n=== NEGATIVE BREAKDOWN BY CATEGORY (medians) ===")
    for cat in sorted({r["category"] for r in neg_records}):
        sub = [r for r in neg_records if r["category"] == cat]
        seed_hits = sum(1 for r in sub if r["top1_exact_seed_hit"])
        vm_hits = sum(1 for r in sub if r["top1_version_match"])
        zero_ret = sum(1 for r in sub if r["returned_count"] == 0)
        print(
            f"{cat:16s} (n={len(sub):2d}) | zero_ret={zero_ret} | ver_match={vm_hits}/{len(sub)} | "
            f"top1_seed_hit={seed_hits}/{len(sub)} | "
            f"rerank_med={statistics.median(r['top1_rerank_score'] for r in sub):.3f} | "
            f"bm25_med={statistics.median(r['top1_bm25_score'] for r in sub):.3f} | "
            f"vec_med={statistics.median(r['top1_vec_score'] for r in sub):.3f}"
        )

    best_metric_name = max(best_summary, key=lambda k: (best_summary[k]["roc_auc"], best_summary[k]["best_by_youden"]["youden_j"]))
    print(f"\nBEST SEPARATING SIGNAL: {best_metric_name} (AUC={best_summary[best_metric_name]['roc_auc']:.4f}, best={best_summary[best_metric_name]['best_by_youden']})")

    # Also test a simple dual-gate rule: rerank_score >= t_r AND bm25_score >= t_b
    # (and check top-3 worst false positives on the best single metric)
    b_thr = best_summary[best_metric_name]["best_by_youden"]["threshold"]
    false_positives = sorted(
        [r for r in neg_records if r[best_metric_name] >= b_thr],
        key=lambda r: r[best_metric_name],
        reverse=True,
    )
    false_negatives = sorted(
        [r for r in pos_records if r[best_metric_name] < b_thr],
        key=lambda r: r[best_metric_name],
    )
    print(f"\nAt {best_metric_name} >= {b_thr}: {len(false_positives)}/30 FPs, {len(false_negatives)}/30 FNs")
    for r in false_positives[:8]:
        print(f"  FP: {r['case_id']:34s} [{r['category']}] {best_metric_name}={r[best_metric_name]:.4f} bm25={r['top1_bm25_score']:.3f} vec={r['top1_vec_score']:.3f} top1={r['top1_chunk_id']}")
    for r in false_negatives[:8]:
        print(f"  FN: {r['case_id']:34s} [{r['category']}] {best_metric_name}={r[best_metric_name]:.4f} bm25={r['top1_bm25_score']:.3f} vec={r['top1_vec_score']:.3f} top1={r['top1_chunk_id']}")

    report = {
        "corpus_chunks": len(chunks),
        "embedder": embedder.name,
        "retriever_config": {
            "fusion_strategy": "adaptive",
            "use_bm25f": True,
            "reranker": None,
            "mode": "version_aware_hybrid",
        },
        "ingest_ms": ingest_ms,
        "positive_sample_metrics": {
            "count": len(pos_records),
            "hit_at_1": round(pos_hit1, 4),
            "hit_at_5": round(pos_hit5, 4),
        },
        "negative_sample_count": len(neg_records),
        "best_signal": best_metric_name,
        "best_summary_by_signal": best_summary,
        "score_distributions": distributions,
        "roc_threshold_tables": roc_tables,
        "positive_records": pos_records,
        "negative_records": neg_records,
    }
    out = Path("benchmarks/v8_neg_eval_results.json")
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSAVED -> {out}")


if __name__ == "__main__":
    main()
