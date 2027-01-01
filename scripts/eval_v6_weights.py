"""Quick principled ablation of weighted RRF + package-filtered SQL cold/warm latency on 13,260 chunks."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_real_rag import HARD_QUERIES
from eval_v6_scale import build_blind_queries, eval_slice_v6

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import Model2VecEmbedder
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def main() -> None:
    cfg = DriftGuardConfig()
    chunks = [
        DocChunk.model_validate_json(line)
        for line in (cfg.data_dir / "scale_corpus" / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    kw60, mask60 = build_blind_queries(chunks, seed=2026)
    hard12 = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]
    m32 = Model2VecEmbedder("minishlab/potion-retrieval-32M")

    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="dg_v6w_") as td:
        st = SQLiteBranchingStore(Path(td) / "s.sqlite", embedder=m32, use_int8=True)
        t0 = time.perf_counter()
        st.put_chunks(chunks, branch="main")
        cold_ingest_ms = round((time.perf_counter() - t0) * 1000, 1)

        for bw, vw in [(1.0, 1.0), (1.4, 0.85), (1.8, 0.7), (2.2, 0.6)]:
            ret = VersionAwareHybridRetriever(st, rrf_k=60, bm25_weight=bw, vec_weight=vw)
            for q in HARD_QUERIES + kw60 + mask60:
                ret.retrieve(
                    q.query,
                    package=q.package,
                    current_version=q.current_version,
                    target_version=q.target_version,
                    mode="version_aware_hybrid",
                    top_k=5,
                )
            o25 = eval_slice_v6(ret, HARD_QUERIES, "version_aware_hybrid")
            h12 = eval_slice_v6(ret, hard12, "version_aware_hybrid")
            bkw = eval_slice_v6(ret, kw60, "version_aware_hybrid")
            bmk = eval_slice_v6(ret, mask60, "version_aware_hybrid")
            row = {
                "bm25_weight": bw,
                "vec_weight": vw,
                "orig_25": o25,
                "orig_hard_12": h12,
                "blind_kw_60": bkw,
                "blind_masked_60": bmk,
            }
            rows.append(row)
            print(
                f"bm25={bw:.1f} vec={vw:.2f} | "
                f"orig25 R5={o25['recall_at_5']:.3f} MRR={o25['mrr']:.3f} | "
                f"hard12 R5={h12['recall_at_5']:.3f} MRR={h12['mrr']:.3f} | "
                f"bKW R5={bkw['recall_at_5']:.3f} MRR={bkw['mrr']:.3f} | "
                f"bMK R5={bmk['recall_at_5']:.3f} MRR={bmk['mrr']:.3f} | "
                f"warmP95={bkw['p95_latency_ms']:.1f}ms (p50={bkw['p50_latency_ms']:.1f}ms)"
            )

        ret_c = VersionAwareHybridRetriever(st, rrf_k=60, bm25_weight=1.4, vec_weight=0.85)
        t0 = time.perf_counter()
        ret_c.retrieve("AsyncClient app=", package="httpx", current_version="0.27.0", target_version="0.28.0", top_k=5)
        httpx_cold_ms = round((time.perf_counter() - t0) * 1000, 1)
        t0 = time.perf_counter()
        ret_c.retrieve("DataFrame append", package="pandas", current_version="1.5.0", target_version="2.0.0", top_k=5)
        pandas_cold_ms = round((time.perf_counter() - t0) * 1000, 1)
        print(f"COLD PKG MISS (13,260-chunk DB): httpx(337)={httpx_cold_ms}ms | pandas(2176)={pandas_cold_ms}ms")
        st.close()

    out = Path("benchmarks/v6_weighted_rrf_ablation.json")
    out.write_text(
        json.dumps(
            {
                "corpus_chunks": len(chunks),
                "cold_ingest_ms": cold_ingest_ms,
                "cold_pkg_miss_httpx_ms": httpx_cold_ms,
                "cold_pkg_miss_pandas_ms": pandas_cold_ms,
                "rows": rows,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"SAVED -> {out}")


if __name__ == "__main__":
    main()
