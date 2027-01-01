"""DriftBench evaluation harness: Recall@5, Precision@5, MRR, NDCG@10 & Ablation Matrix."""

from __future__ import annotations

import math
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from driftguard.agents.workflow import MigrationWorkflow
from driftguard.bench.fixtures import (
    RETRIEVAL_BENCH_CASES,
    materialize_fastapi_fixture,
    materialize_httpx_fixture,
    materialize_pydantic_fixture,
)
from driftguard.config import DriftGuardConfig
from driftguard.rag.retriever import RetrievalMode, VersionAwareHybridRetriever
from driftguard.telemetry import OTelTracer


@dataclass(slots=True)
class RetrievalMetrics:
    mode: str
    recall_at_5: float
    precision_at_5: float
    mrr: float
    ndcg_at_10: float
    stale_version_rate: float
    p95_latency_ms: float


def _ndcg_at_k(ranked_ids: list[str], relevant: set[str], k: int = 10) -> float:
    dcg = 0.0
    for i, cid in enumerate(ranked_ids[:k]):
        if cid in relevant:
            dcg += 1.0 / math.log2(i + 2)
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
    return (dcg / idcg) if idcg > 0 else 0.0


def evaluate_retrieval_mode(
    retriever: VersionAwareHybridRetriever,
    mode: RetrievalMode,
    branch: str = "main",
) -> RetrievalMetrics:
    recalls: list[float] = []
    precisions: list[float] = []
    rrs: list[float] = []
    ndcgs: list[float] = []
    stale_hits = 0
    total_returned = 0
    latencies: list[float] = []

    for case in RETRIEVAL_BENCH_CASES:
        t0 = time.perf_counter()
        results = retriever.retrieve(
            case.query,
            package=case.package,
            current_version=case.current_version if mode == "version_aware_hybrid" else None,
            target_version=case.target_version if mode == "version_aware_hybrid" else None,
            as_of_date=case.as_of_date if mode == "version_aware_hybrid" else None,
            api_seeds=case.api_seeds if mode == "version_aware_hybrid" else None,
            mode=mode,
            branch=branch,
            top_k=10,
        )
        latencies.append((time.perf_counter() - t0) * 1000)

        ids = [r.chunk_id for r in results]
        top5 = ids[:5]
        hits_5 = sum(1 for cid in top5 if cid in case.relevant_chunk_ids)
        recalls.append(hits_5 / max(1, len(case.relevant_chunk_ids)))
        precisions.append(hits_5 / max(1, len(top5)))
        rr = 0.0
        for idx, cid in enumerate(ids):
            if cid in case.relevant_chunk_ids:
                rr = 1.0 / (idx + 1)
                break
        rrs.append(rr)
        ndcgs.append(_ndcg_at_k(ids, case.relevant_chunk_ids, k=10))

        # Measure true wrong-version / stale-doc conflation in top-3 across ALL modes
        for r in results[:3]:
            total_returned += 1
            if r.version != case.target_version:
                stale_hits += 1

    lat_sorted = sorted(latencies)
    p95 = lat_sorted[min(len(lat_sorted) - 1, int(len(lat_sorted) * 0.95))] if lat_sorted else 0.0
    n = len(RETRIEVAL_BENCH_CASES)
    return RetrievalMetrics(
        mode=mode,
        recall_at_5=round(sum(recalls) / n, 4),
        precision_at_5=round(sum(precisions) / n, 4),
        mrr=round(sum(rrs) / n, 4),
        ndcg_at_10=round(sum(ndcgs) / n, 4),
        stale_version_rate=round(stale_hits / max(1, total_returned), 4),
        p95_latency_ms=round(p95, 3),
    )


def run_full_driftbench(
    config: DriftGuardConfig,
    retriever: VersionAwareHybridRetriever,
    tracer: OTelTracer,
) -> dict[str, Any]:
    """Run retrieval ablation matrix (A-D) + end-to-end Migration Time Machine fixtures."""
    modes: list[RetrievalMode] = ["dense", "bm25", "hybrid_rrf", "version_aware_hybrid"]
    ablations = [asdict(evaluate_retrieval_mode(retriever, m)) for m in modes]

    wf = MigrationWorkflow(config, retriever, tracer)
    e2e_results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="driftbench_") as tmp:
        root = Path(tmp)
        httpx_repo = materialize_httpx_fixture(root / "httpx_app")
        pyd_repo = materialize_pydantic_fixture(root / "pydantic_app")
        fa_repo = materialize_fastapi_fixture(root / "fastapi_app")

        for label, path, pkg, cur, tgt, expected_files, as_of in [
            (
                "httpx-0.27-to-0.28",
                httpx_repo,
                "httpx",
                "0.27.0",
                "0.28.0",
                {"client_factory.py"},
                "2024-12-01T00:00:00Z",
            ),
            (
                "pydantic-1.10-to-2.0",
                pyd_repo,
                "pydantic",
                "1.10.0",
                "2.0.0",
                {"schemas.py"},
                "2023-08-01T00:00:00Z",
            ),
            (
                "fastapi-0.95-to-0.115",
                fa_repo,
                "fastapi",
                "0.95.0",
                "0.115.0",
                {"routes.py"},
                "2024-12-01T00:00:00Z",
            ),
        ]:
            rep = wf.run(path, pkg, cur, tgt, as_of_date=as_of, run_tests=True)
            found_set = set(rep.impact.affected_files)
            file_recall = len(expected_files & found_set) / max(1, len(expected_files))
            e2e_results.append(
                {
                    "case": label,
                    "state": rep.state,
                    "affected_file_recall": round(file_recall, 4),
                    "affected_files": rep.impact.affected_files,
                    "transitive_dependents": rep.impact.transitive_dependents,
                    "findings": len(rep.impact.findings),
                    "patches": len(rep.patches),
                    "attempts": rep.attempts,
                    "tests_before": f"{rep.tests_before.passed}/{rep.tests_before.total}" if rep.tests_before else "n/a",
                    "tests_after_initial": f"{rep.tests_after_initial.passed}/{rep.tests_after_initial.total}"
                    if rep.tests_after_initial
                    else "n/a",
                    "tests_after_final": f"{rep.tests_after_final.passed}/{rep.tests_after_final.total}"
                    if rep.tests_after_final
                    else "n/a",
                    "duration_ms": rep.total_duration_ms,
                    "prefix_cache_hits": rep.prefix_cache_hits,
                    "injection_flagged_docs": rep.injection_flagged_docs,
                }
            )

    best_rag = next(a for a in ablations if a["mode"] == "version_aware_hybrid")
    gate_passed = (
        best_rag["recall_at_5"] >= 0.85
        and best_rag["mrr"] >= 0.80
        and all(r["state"] == "human_approval" for r in e2e_results)
    )
    return {
        "retrieval_ablations": ablations,
        "time_machine_e2e": e2e_results,
        "ci_eval_gate_passed": gate_passed,
    }
