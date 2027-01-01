"""Re-benchmark core fixes on the REAL 2,346-chunk corpus:
  1. int8 scalar quantization vs float32 (exact DB bytes, storage ratio, Recall@5/MRR retention)
  2. Content-hash cache incremental re-ingest speedup
  3. Model2Vec (minishlab/potion-base-8M, Rust SIMD static embeddings) vs hashed-code-384d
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
from driftguard.rag.embeddings import HashedCodeEmbedder, Model2VecEmbedder
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def bench_store(label: str, chunks: list[DocChunk], embedder: Any, use_int8: bool) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="dg_core_v4_") as td:
        db = Path(td) / "store.sqlite"
        store = SQLiteBranchingStore(db, embedder=embedder, use_int8=use_int8)
        t0 = time.perf_counter()
        store.put_chunks(chunks, branch="main")
        cold_ingest_ms = round((time.perf_counter() - t0) * 1000, 1)
        db_bytes = db.stat().st_size

        # Measure incremental re-ingest (100% content-hash cache hit!)
        t0 = time.perf_counter()
        store.put_chunks(chunks, branch="main")
        cached_ingest_ms = round((time.perf_counter() - t0) * 1000, 1)

        ret = VersionAwareHybridRetriever(store, rrf_k=60)
        for q in HARD_QUERIES:
            ret.retrieve(q.query, package=q.package, current_version=q.current_version, target_version=q.target_version, as_of_date=q.as_of_date, api_seeds=q.api_seeds)
        hard_q = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]
        all_res = eval_slice(ret, HARD_QUERIES, "version_aware_hybrid")
        hard_res = eval_slice(ret, hard_q, "version_aware_hybrid")
        hard_dense = eval_slice(ret, hard_q, "dense")
        vec_bytes = int(store._conn.execute("SELECT SUM(length(embedding)) FROM chunks").fetchone()[0] or 0)
        store.close()
        return {
            "label": label,
            "embedder": embedder.name,
            "dim": embedder.dim,
            "use_int8": use_int8,
            "vector_storage_kb": round(vec_bytes / 1024, 1),
            "db_size_mb": round(db_bytes / (1024 * 1024), 2),
            "cold_ingest_ms": cold_ingest_ms,
            "cached_reingest_ms": cached_ingest_ms,
            "all_25": all_res,
            "hard_12": hard_res,
            "hard_12_dense_only": hard_dense,
        }


def main() -> None:
    cfg = DriftGuardConfig()
    corpus_file = cfg.data_dir / "real_corpus" / "chunks.jsonl"
    chunks = [DocChunk.model_validate_json(line) for line in corpus_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(f"Loaded {len(chunks)} real chunks")

    results = []
    # 1) hashed float32 vs int8
    r_h32 = bench_store("hashed_fp32", chunks, HashedCodeEmbedder(384), use_int8=False)
    print(f"[1/4] {r_h32['label']}: vec={r_h32['vector_storage_kb']} KB | cold={r_h32['cold_ingest_ms']} ms | cached={r_h32['cached_reingest_ms']} ms | MRR={r_h32['all_25']['mrr']}")
    results.append(r_h32)

    r_h8 = bench_store("hashed_int8", chunks, HashedCodeEmbedder(384), use_int8=True)
    print(f"[2/4] {r_h8['label']}: vec={r_h8['vector_storage_kb']} KB | cold={r_h8['cold_ingest_ms']} ms | cached={r_h8['cached_reingest_ms']} ms | MRR={r_h8['all_25']['mrr']}")
    results.append(r_h8)

    # 2) Model2Vec potion-base-8M (30 MB static distilled embeddings!) fp32 vs int8
    m2v = Model2VecEmbedder("minishlab/potion-base-8M")
    r_m32 = bench_store("model2vec_potion8m_fp32", chunks, m2v, use_int8=False)
    print(f"[3/4] {r_m32['label']}: vec={r_m32['vector_storage_kb']} KB | cold={r_m32['cold_ingest_ms']} ms | cached={r_m32['cached_reingest_ms']} ms | MRR={r_m32['all_25']['mrr']} | HARD MRR={r_m32['hard_12']['mrr']} | dense HARD MRR={r_m32['hard_12_dense_only']['mrr']}")
    results.append(r_m32)

    r_m8 = bench_store("model2vec_potion8m_int8", chunks, m2v, use_int8=True)
    print(f"[4/4] {r_m8['label']}: vec={r_m8['vector_storage_kb']} KB | cold={r_m8['cold_ingest_ms']} ms | cached={r_m8['cached_reingest_ms']} ms | MRR={r_m8['all_25']['mrr']} | HARD MRR={r_m8['hard_12']['mrr']} | dense HARD MRR={r_m8['hard_12_dense_only']['mrr']}")
    results.append(r_m8)

    out = Path("benchmarks/v4_storage_speed_ablation.json")
    out.write_text(json.dumps({"corpus_chunks": len(chunks), "results": results}, indent=2), encoding="utf-8")
    print(f"\nSAVED -> {out}")


if __name__ == "__main__":
    main()
