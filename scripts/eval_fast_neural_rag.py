"""Speed + accuracy shootout on the REAL 2,346-chunk corpus:
  1. Fast Sparse + BLAS (bm25s + cached mat@q + hashed-code-384d)  vs old baseline (288-727 ms P95!)
  2. Neural FastEmbed (BAAI/bge-small-en-v1.5 INT8 ONNX) + bm25s + VersionRAG
  3. Neural FastEmbed + FlashRank ONNX Cross-Encoder Rerank (ms-marco-MiniLM-L-12-v2)
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Reuse the exact same 25 queries (13 standard + 12 hard paraphrased)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_real_rag import HARD_QUERIES, eval_slice

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import FastEmbedEmbedder, FlashRankReranker, HashedCodeEmbedder
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def run_config(
    label: str,
    chunks: list[DocChunk],
    embedder: Any,
    reranker: FlashRankReranker | None = None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="dg_v4_") as td:
        store = SQLiteBranchingStore(Path(td) / "v4.sqlite", embedder=embedder)
        t0 = time.perf_counter()
        store.put_chunks(chunks, branch="main")
        ingest_ms = round((time.perf_counter() - t0) * 1000, 1)

        ret = VersionAwareHybridRetriever(store, rrf_k=60, reranker=reranker)
        # Warm index caches for all query shapes before measuring hot steady-state latency
        for q in HARD_QUERIES:
            ret.retrieve(
                q.query,
                package=q.package,
                current_version=q.current_version,
                target_version=q.target_version,
                as_of_date=q.as_of_date,
                api_seeds=q.api_seeds,
                mode="version_aware_hybrid",
            )
            ret.retrieve(q.query, package=q.package, mode="dense")

        hard_q = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]
        std_q = [q for q in HARD_QUERIES if q.slice_name == "standard"]

        res_all = eval_slice(ret, HARD_QUERIES, "version_aware_hybrid")
        res_std = eval_slice(ret, std_q, "version_aware_hybrid")
        res_hard = eval_slice(ret, hard_q, "version_aware_hybrid")
        res_dense = eval_slice(ret, hard_q, "dense")
        store.close()
        return {
            "label": label,
            "embedder": embedder.name,
            "reranker": reranker.model_name if reranker else None,
            "ingest_ms": ingest_ms,
            "all_25": res_all,
            "standard_13": res_std,
            "hard_12": res_hard,
            "hard_12_dense_only": res_dense,
        }


def main() -> None:
    cfg = DriftGuardConfig()
    corpus_file = cfg.data_dir / "real_corpus" / "chunks.jsonl"
    chunks = [DocChunk.model_validate_json(line) for line in corpus_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(f"Loaded {len(chunks)} real chunks")

    results: list[dict[str, Any]] = []

    print("\n[1/3] Fast bm25s + BLAS mat@q + hashed-code-384d...")
    r1 = run_config("fast_bm25s_blas_hashed", chunks, HashedCodeEmbedder(384), reranker=None)
    results.append(r1)
    print(f"  ALL25 P95={r1['all_25']['p95_latency_ms']} ms | R@5={r1['all_25']['recall_at_5']} | MRR={r1['all_25']['mrr']} | HARD MRR={r1['hard_12']['mrr']}")

    print("\n[2/3] Neural FastEmbed (BAAI/bge-small-en-v1.5 INT8 ONNX) + bm25s + VersionRAG...")
    neural_emb = FastEmbedEmbedder("BAAI/bge-small-en-v1.5")
    r2 = run_config("fastembed_bge_small_versionrag", chunks, neural_emb, reranker=None)
    results.append(r2)
    print(f"  ALL25 P95={r2['all_25']['p95_latency_ms']} ms | R@5={r2['all_25']['recall_at_5']} | MRR={r2['all_25']['mrr']} | HARD MRR={r2['hard_12']['mrr']}")

    print("\n[3/3] Neural FastEmbed + ONNX Cross-Encoder Rerank (Xenova/ms-marco-MiniLM-L-6-v2)...")
    reranker = FlashRankReranker("Xenova/ms-marco-MiniLM-L-6-v2")
    r3 = run_config("fastembed_bge_small_onnx_rerank", chunks, neural_emb, reranker=reranker)
    results.append(r3)
    print(f"  ALL25 P95={r3['all_25']['p95_latency_ms']} ms | R@5={r3['all_25']['recall_at_5']} | MRR={r3['all_25']['mrr']} | HARD MRR={r3['hard_12']['mrr']}")

    # Compare vs previous unoptimized baseline (288.376 ms P95!)
    prev_p95 = 288.376
    report = {
        "corpus_chunks": len(chunks),
        "previous_unoptimized_p95_ms": prev_p95,
        "previous_hard_12_mrr": 0.4097,
        "previous_hard_12_dense_mrr": 0.1042,
        "configs": results,
    }
    Path("benchmarks/fast_neural_ablation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\nSAVED -> benchmarks/fast_neural_ablation.json")


if __name__ == "__main__":
    main()
