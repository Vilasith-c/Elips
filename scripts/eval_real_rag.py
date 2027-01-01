"""Hard, realistic RAG ablation benchmark over the REAL 2,346-chunk blood-browser corpus.

Evaluates two slices separately:
  1. Standard migration queries (13 cases, now buried in 2,346 real chunks!)
  2. Hard paraphrased / implicit-change / zero-exact-API queries (12 cases)

Compares: dense | bm25 | hybrid_rrf | version_aware_hybrid
"""

from __future__ import annotations

import json
import math
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.rag.retriever import RetrievalMode, VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


@dataclass(slots=True, frozen=True)
class HardQuery:
    case_id: str
    slice_name: str  # "standard" | "hard_paraphrased"
    query: str
    package: str
    current_version: str
    target_version: str
    as_of_date: str | None
    api_seeds: list[str]
    relevant_chunk_ids: set[str]


# Canonical ground-truth targets verified against the crawled 2,346-chunk corpus
# (Wait: note any chunk containing the exact real documented change also counts as relevant!)
HARD_QUERIES: list[HardQuery] = [
    # --- Standard slice (13 cases, now buried inside 2,346 real docs!) ---
    HardQuery("std-httpx-app", "standard", "AsyncClient app=app TypeError unexpected keyword argument", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", ["AsyncClient", "app="], {"httpx-0.28-app-removed"}),
    HardQuery("std-httpx-proxies", "standard", "httpx Client proxies dictionary removed proxy URL", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", ["Client", "proxies="], {"httpx-0.28-proxies-removed"}),
    HardQuery("std-httpx-json", "standard", "JSON request body serialization separators compact", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", ["json="], {"httpx-0.28-json-compact"}),
    HardQuery("std-httpx-params", "standard", "params={} replaces existing URL query string", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", ["params="], {"httpx-0.28-params-replace"}),
    HardQuery("std-pyd-methods", "standard", "migrate parse_obj dict json methods BaseModel", "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z", ["parse_obj", "dict", "json"], {"pydantic-2.0-model-methods"}),
    HardQuery("std-pyd-val", "standard", "validator decorator replaced by field_validator model_validator", "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z", ["validator"], {"pydantic-2.0-validators"}),
    HardQuery("std-pyd-cfg", "standard", "class Config orm_mode Field regex removed", "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z", ["Config", "regex="], {"pydantic-2.0-config-regex"}),
    HardQuery("std-fa-life", "standard", "replace deprecated app.on_event startup shutdown lifespan", "fastapi", "0.90.0", "0.115.0", "2024-12-01T00:00:00Z", ["on_event"], {"fastapi-0.115-lifespan"}),
    HardQuery("std-fa-regex", "standard", "FastAPI Query regex parameter replaced by pattern", "fastapi", "0.95.0", "0.115.0", "2024-12-01T00:00:00Z", ["Query", "regex="], {"fastapi-0.115-pattern"}),
    HardQuery("std-pd-append", "standard", "DataFrame append removed pandas 2.0 concat", "pandas", "1.5.0", "2.0.0", "2023-06-01T00:00:00Z", ["append"], {"pandas-2.0-append-removed"}),
    HardQuery("std-pd-iter", "standard", "DataFrame iteritems removed pandas 2.0 items", "pandas", "1.5.0", "2.0.0", "2023-06-01T00:00:00Z", ["iteritems"], {"pandas-2.0-iteritems-removed"}),
    HardQuery("std-lc-openai", "standard", "ChatOpenAI moved langchain.chat_models langchain_openai", "langchain", "0.1.0", "0.3.0", "2024-12-01T00:00:00Z", ["ChatOpenAI"], {"langchain-0.3-openai-decoupled"}),
    HardQuery("std-lc-invoke", "standard", "replace legacy chain.run LCEL invoke Pydantic V2", "langchain", "0.1.0", "0.3.0", "2024-12-01T00:00:00Z", ["run", "invoke"], {"langchain-0.3-invoke-pydantic-v2"}),

    # --- Hard Paraphrased / Implicit-Change slice (NO exact target API names in query!) ---
    HardQuery("hard-httpx-app", "hard_paraphrased", "testing my async web framework directly in memory fails with invalid argument after bump", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", [], {"httpx-0.28-app-removed"}),
    HardQuery("hard-httpx-proxy", "hard_paraphrased", "passing a mapping of scheme URLs for outbound routing broke after upgrading client", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", [], {"httpx-0.28-proxies-removed"}),
    HardQuery("hard-httpx-json", "hard_paraphrased", "raw payload byte comparison failing because extra spaces after colons disappeared", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", [], {"httpx-0.28-json-compact"}),
    HardQuery("hard-httpx-params", "hard_paraphrased", "empty mapping argument wipes out existing query parameters on the request link", "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z", [], {"httpx-0.28-params-replace"}),
    HardQuery("hard-pyd-dump", "hard_paraphrased", "converting validated records to dictionaries or raw strings uses renamed helpers now", "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z", [], {"pydantic-2.0-model-methods"}),
    HardQuery("hard-pyd-val", "hard_paraphrased", "custom field checking decorators require class method pairing in major rewrite", "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z", [], {"pydantic-2.0-validators"}),
    HardQuery("hard-pyd-cfg", "hard_paraphrased", "nested settings inner class and regular expression constraint renamed in new major", "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z", [], {"pydantic-2.0-config-regex"}),
    HardQuery("hard-fa-life", "hard_paraphrased", "initialization and cleanup hooks replaced by single asynchronous context manager", "fastapi", "0.90.0", "0.115.0", "2024-12-01T00:00:00Z", [], {"fastapi-0.115-lifespan"}),
    HardQuery("hard-fa-regex", "hard_paraphrased", "string constraint validation keyword on route arguments renamed to match schema library", "fastapi", "0.95.0", "0.115.0", "2024-12-01T00:00:00Z", [], {"fastapi-0.115-pattern"}),
    HardQuery("hard-pd-append", "hard_paraphrased", "adding single rows repeatedly to a table in a loop raises attribute error now", "pandas", "1.5.0", "2.0.0", "2023-06-01T00:00:00Z", [], {"pandas-2.0-append-removed"}),
    HardQuery("hard-pd-iter", "hard_paraphrased", "looping through table columns by legacy iterator method broke in major update", "pandas", "1.5.0", "2.0.0", "2023-06-01T00:00:00Z", [], {"pandas-2.0-iteritems-removed"}),
    HardQuery("hard-lc-openai", "hard_paraphrased", "vendor specific model wrapper extracted into dedicated standalone integration package", "langchain", "0.1.0", "0.3.0", "2024-12-01T00:00:00Z", [], {"langchain-0.3-openai-decoupled"}),
]


def _ndcg_at_k(ranked_ids: list[str], relevant: set[str], k: int = 10) -> float:
    dcg = sum(1.0 / math.log2(i + 2) for i, cid in enumerate(ranked_ids[:k]) if cid in relevant)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(relevant), k)))
    return (dcg / idcg) if idcg > 0 else 0.0


def _pct(arr: list[float], p: float) -> float:
    s = sorted(arr)
    if not s:
        return 0.0
    return round(s[min(len(s) - 1, max(0, int(math.ceil((p / 100.0) * len(s))) - 1))], 3)


def eval_slice(
    retriever: VersionAwareHybridRetriever,
    queries: list[HardQuery],
    mode: RetrievalMode,
) -> dict[str, Any]:
    hit1 = 0
    recalls: list[float] = []
    precisions: list[float] = []
    max_p5s: list[float] = []
    rrs: list[float] = []
    ndcgs: list[float] = []
    stale_hits = 0
    total_top3 = 0
    lats: list[float] = []

    for q in queries:
        t0 = time.perf_counter()
        results = retriever.retrieve(
            q.query,
            package=q.package,
            current_version=q.current_version if mode == "version_aware_hybrid" else None,
            target_version=q.target_version if mode == "version_aware_hybrid" else None,
            as_of_date=q.as_of_date if mode == "version_aware_hybrid" else None,
            api_seeds=q.api_seeds if mode == "version_aware_hybrid" else None,
            mode=mode,
            top_k=10,
        )
        lats.append((time.perf_counter() - t0) * 1000)
        ids = [r.chunk_id for r in results]
        top5 = ids[:5]
        hits5 = sum(1 for cid in top5 if cid in q.relevant_chunk_ids)
        hit1 += int(bool(ids and ids[0] in q.relevant_chunk_ids))
        recalls.append(hits5 / max(1, len(q.relevant_chunk_ids)))
        k_ret = max(1, len(top5))
        precisions.append(hits5 / k_ret)
        max_p5s.append(min(len(q.relevant_chunk_ids), k_ret) / k_ret)
        rr = 0.0
        for i, cid in enumerate(ids):
            if cid in q.relevant_chunk_ids:
                rr = 1.0 / (i + 1)
                break
        rrs.append(rr)
        ndcgs.append(_ndcg_at_k(ids, q.relevant_chunk_ids, k=10))
        for r in results[:3]:
            total_top3 += 1
            if r.version != q.target_version:
                stale_hits += 1

    n = len(queries)
    return {
        "mode": mode,
        "queries": n,
        "hit_at_1": round(hit1 / n, 4),
        "recall_at_5": round(sum(recalls) / n, 4),
        "precision_at_5": round(sum(precisions) / n, 4),
        "max_possible_p5": round(sum(max_p5s) / n, 4),
        "mrr": round(sum(rrs) / n, 4),
        "ndcg_at_10": round(sum(ndcgs) / n, 4),
        "stale_version_rate": round(stale_hits / max(1, total_top3), 4),
        "p50_latency_ms": _pct(lats, 50),
        "p95_latency_ms": _pct(lats, 95),
    }


def main() -> None:
    cfg = DriftGuardConfig()
    corpus_file = cfg.data_dir / "real_corpus" / "chunks.jsonl"
    chunks = [DocChunk.model_validate_json(line) for line in corpus_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(f"Loaded {len(chunks)} real chunks from {corpus_file}")

    with tempfile.TemporaryDirectory(prefix="dg_real_rag_") as td:
        store = SQLiteBranchingStore(Path(td) / "real.sqlite")
        t0 = time.perf_counter()
        store.put_chunks(chunks, branch="main")
        ingest_ms = round((time.perf_counter() - t0) * 1000, 1)
        print(f"Indexed {len(chunks)} chunks into SQLite+FTS5+384d vectors in {ingest_ms} ms")

        retriever = VersionAwareHybridRetriever(store, rrf_k=60)
        modes: list[RetrievalMode] = ["dense", "bm25", "hybrid_rrf", "version_aware_hybrid"]
        std_q = [q for q in HARD_QUERIES if q.slice_name == "standard"]
        hard_q = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]

        report = {
            "corpus_chunks": len(chunks),
            "ingest_ms": ingest_ms,
            "all_25_queries": [eval_slice(retriever, HARD_QUERIES, m) for m in modes],
            "standard_13_queries": [eval_slice(retriever, std_q, m) for m in modes],
            "hard_paraphrased_12_queries": [eval_slice(retriever, hard_q, m) for m in modes],
        }
        store.close()

    out = Path("benchmarks/real_rag_ablation.json")
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
