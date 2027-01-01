"""Loop 2 Benchmark: Compare ALL fast/accurate architectures apples-to-apples on 2,346 real chunks:
  1. hashed_int8 (offline zero-download baseline)
  2. model2vec_potion8m_int8 (tiny ~30 MB static model)
  3. model2vec_potion_retrieval_32m_int8 (retrieval-tuned static model)
  4. model2vec_potion_retrieval_32m_int8 + lineage-blended ONNX rerank (pool_k=10)
  5. fastembed_bge_small_int8 (INT8 ONNX bi-encoder + int8 storage)
  6. fastembed_bge_small_int8 + lineage-blended ONNX rerank (pool_k=10)
Measures: vector storage KB, DB MB, cold ingest ms, cached re-ingest ms, All-25 & Hard-12 accuracy/stale/P95.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_real_rag import HARD_QUERIES, eval_slice

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.embeddings import (
    FastEmbedEmbedder,
    HashedCodeEmbedder,
    Model2VecEmbedder,
    OnnxCrossEncoderReranker,
)
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def run_config(
    label: str,
    chunks: list[DocChunk],
    embedder: Any,
    *,
    use_int8: bool = True,
    reranker: Any = None,
    rerank_pool_k: int = 10,
    rerank_alpha: float = 0.55,
    cached_db_dir: Path | None = None,
) -> dict[str, Any]:
    tmp_ctx = tempfile.TemporaryDirectory(prefix="dg_v5_") if cached_db_dir is None else None
    db_path = (Path(tmp_ctx.name) if tmp_ctx else cached_db_dir) / f"{embedder.name.replace('/', '_').replace(':', '_')}_{int(use_int8)}.sqlite"  # type: ignore[operator]
    try:
        store = SQLiteBranchingStore(db_path, embedder=embedder, use_int8=use_int8)
        t0 = time.perf_counter()
        store.put_chunks(chunks, branch="main")
        cold_ingest_ms = round((time.perf_counter() - t0) * 1000, 1)

        t0 = time.perf_counter()
        store.put_chunks(chunks, branch="main")
        cached_reingest_ms = round((time.perf_counter() - t0) * 1000, 1)

        vec_bytes = int(store._conn.execute("SELECT SUM(length(embedding)) FROM chunks").fetchone()[0] or 0)
        db_bytes = db_path.stat().st_size

        ret = VersionAwareHybridRetriever(
            store,
            rrf_k=60,
            reranker=reranker,
            rerank_pool_k=rerank_pool_k,
            rerank_blend_alpha=rerank_alpha,
        )
        # Warm index cache once before latency measurement
        for q in HARD_QUERIES:
            ret.retrieve(
                q.query,
                package=q.package,
                current_version=q.current_version,
                target_version=q.target_version,
                as_of_date=q.as_of_date,
                api_seeds=q.api_seeds,
            )

        hard_q = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]
        std_q = [q for q in HARD_QUERIES if q.slice_name == "standard"]
        all_res = eval_slice(ret, HARD_QUERIES, "version_aware_hybrid")
        std_res = eval_slice(ret, std_q, "version_aware_hybrid")
        hard_res = eval_slice(ret, hard_q, "version_aware_hybrid")
        hard_dense = eval_slice(ret, hard_q, "dense")
        store.close()
        return {
            "label": label,
            "embedder": embedder.name,
            "dim": embedder.dim,
            "use_int8": use_int8,
            "reranker": getattr(reranker, "model_name", None) if reranker else None,
            "rerank_pool_k": rerank_pool_k if reranker else None,
            "rerank_alpha": rerank_alpha if reranker else None,
            "vector_storage_kb": round(vec_bytes / 1024, 1),
            "db_size_mb": round(db_bytes / (1024 * 1024), 2),
            "cold_ingest_ms": cold_ingest_ms,
            "cached_reingest_ms": cached_reingest_ms,
            "all_25": all_res,
            "standard_13": std_res,
            "hard_12": hard_res,
            "hard_12_dense_only": hard_dense,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main() -> None:
    cfg = DriftGuardConfig()
    corpus_file = cfg.data_dir / "real_corpus" / "chunks.jsonl"
    chunks = [
        DocChunk.model_validate_json(line)
        for line in corpus_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    print(f"Loaded {len(chunks)} real chunks")

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="dg_v5_shared_") as shared_td:
        sdir = Path(shared_td)

        # 1. Hashed offline baseline (int8)
        r1 = run_config("hashed_int8", chunks, HashedCodeEmbedder(384), cached_db_dir=sdir)
        print(f"[1/6] {r1['label']:38s} | vec={r1['vector_storage_kb']:6.1f}KB | cold={r1['cold_ingest_ms']:8.1f}ms | cached={r1['cached_reingest_ms']:6.1f}ms | R@5={r1['all_25']['recall_at_5']:.3f} | MRR={r1['all_25']['mrr']:.4f} | HARD_MRR={r1['hard_12']['mrr']:.4f} | stale={r1['all_25']['stale_version_rate']:.3f} | p95={r1['all_25']['p95_latency_ms']:.1f}ms")
        results.append(r1)

        # 2. Model2Vec potion-base-8M (int8)
        m8 = Model2VecEmbedder("minishlab/potion-base-8M")
        r2 = run_config("model2vec_potion8m_int8", chunks, m8, cached_db_dir=sdir)
        print(f"[2/6] {r2['label']:38s} | vec={r2['vector_storage_kb']:6.1f}KB | cold={r2['cold_ingest_ms']:8.1f}ms | cached={r2['cached_reingest_ms']:6.1f}ms | R@5={r2['all_25']['recall_at_5']:.3f} | MRR={r2['all_25']['mrr']:.4f} | HARD_MRR={r2['hard_12']['mrr']:.4f} | stale={r2['all_25']['stale_version_rate']:.3f} | p95={r2['all_25']['p95_latency_ms']:.1f}ms")
        results.append(r2)

        # 3. Model2Vec potion-retrieval-32M (int8)
        m32 = Model2VecEmbedder("minishlab/potion-retrieval-32M")
        r3 = run_config("model2vec_potion_ret32m_int8", chunks, m32, cached_db_dir=sdir)
        print(f"[3/6] {r3['label']:38s} | vec={r3['vector_storage_kb']:6.1f}KB | cold={r3['cold_ingest_ms']:8.1f}ms | cached={r3['cached_reingest_ms']:6.1f}ms | R@5={r3['all_25']['recall_at_5']:.3f} | MRR={r3['all_25']['mrr']:.4f} | HARD_MRR={r3['hard_12']['mrr']:.4f} | stale={r3['all_25']['stale_version_rate']:.3f} | p95={r3['all_25']['p95_latency_ms']:.1f}ms")
        results.append(r3)

        # 4. Model2Vec potion-retrieval-32M + lineage-blended ONNX rerank (pool_k=10)
        reranker = OnnxCrossEncoderReranker("Xenova/ms-marco-MiniLM-L-6-v2")
        r4 = run_config(
            "m2v_ret32m_int8_blended_rerank",
            chunks,
            m32,
            reranker=reranker,
            rerank_pool_k=10,
            rerank_alpha=0.55,
            cached_db_dir=sdir,
        )
        print(f"[4/6] {r4['label']:38s} | vec={r4['vector_storage_kb']:6.1f}KB | cold={r4['cold_ingest_ms']:8.1f}ms | cached={r4['cached_reingest_ms']:6.1f}ms | R@5={r4['all_25']['recall_at_5']:.3f} | MRR={r4['all_25']['mrr']:.4f} | HARD_MRR={r4['hard_12']['mrr']:.4f} | stale={r4['all_25']['stale_version_rate']:.3f} | p95={r4['all_25']['p95_latency_ms']:.1f}ms")
        results.append(r4)

        # 5. FastEmbed bge-small-en-v1.5 INT8 ONNX + int8 vector storage
        fe = FastEmbedEmbedder("BAAI/bge-small-en-v1.5")
        r5 = run_config("fastembed_bge_small_int8", chunks, fe, cached_db_dir=sdir)
        print(f"[5/6] {r5['label']:38s} | vec={r5['vector_storage_kb']:6.1f}KB | cold={r5['cold_ingest_ms']:8.1f}ms | cached={r5['cached_reingest_ms']:6.1f}ms | R@5={r5['all_25']['recall_at_5']:.3f} | MRR={r5['all_25']['mrr']:.4f} | HARD_MRR={r5['hard_12']['mrr']:.4f} | stale={r5['all_25']['stale_version_rate']:.3f} | p95={r5['all_25']['p95_latency_ms']:.1f}ms")
        results.append(r5)

        # 6. FastEmbed bge-small-en-v1.5 + lineage-blended ONNX rerank (pool_k=10)
        r6 = run_config(
            "fastembed_bge_int8_blended_rerank",
            chunks,
            fe,
            reranker=reranker,
            rerank_pool_k=10,
            rerank_alpha=0.55,
            cached_db_dir=sdir,
        )
        print(f"[6/6] {r6['label']:38s} | vec={r6['vector_storage_kb']:6.1f}KB | cold={r6['cold_ingest_ms']:8.1f}ms | cached={r6['cached_reingest_ms']:6.1f}ms | R@5={r6['all_25']['recall_at_5']:.3f} | MRR={r6['all_25']['mrr']:.4f} | HARD_MRR={r6['hard_12']['mrr']:.4f} | stale={r6['all_25']['stale_version_rate']:.3f} | p95={r6['all_25']['p95_latency_ms']:.1f}ms")
        results.append(r6)

    out = Path("benchmarks/v5_loop2_ablation.json")
    out.write_text(json.dumps({"corpus_chunks": len(chunks), "results": results}, indent=2), encoding="utf-8")
    print(f"\nSAVED -> {out}")


if __name__ == "__main__":
    main()
