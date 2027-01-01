"""v6 Massive-Scale RAG Benchmark (15k-25k+ real chunks, 145 queries!).

Evaluates THREE honest query slices on the scaled corpus (`.driftguard/scale_corpus/chunks.jsonl`):
  1. orig_25 (13 std + 12 hard paraphrased from eval_real_rag.py) -- strict apples-to-apples vs 2,346 chunks!
  2. blind_keyword_60 (60 deterministic seed=2026 queries auto-sampled from real breaking/deprecation chunks across ecosystems)
  3. blind_hard_masked_60 (60 disjoint chunks with package name, versions, code identifiers & snake/camel tokens STRIPPED!)

Reports BOTH strict `diff_ver_rate` (version != target) AND true `stale_lineage_rate` (out-of-range: <cur or >target).
Also probes FastEmbed throughput on 128 chunks to project real CPU cold-ingest cost honestly without stalling 30+ min.
"""

from __future__ import annotations

import json
import math
import random
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_real_rag import HARD_QUERIES, HardQuery

from driftguard.config import DriftGuardConfig
from driftguard.ingestion.ecosystem import parse_semver
from driftguard.models import DocChunk
from driftguard.rag.embeddings import (
    FastEmbedEmbedder,
    HashedCodeEmbedder,
    Model2VecEmbedder,
    OnnxCrossEncoderReranker,
)
from driftguard.rag.retriever import RetrievalMode, VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has", "had",
    "not", "but", "you", "your", "can", "will", "would", "should", "could", "may", "might", "also",
    "into", "when", "where", "which", "who", "what", "why", "how", "all", "any", "been", "being",
    "there", "their", "them", "then", "than", "more", "most", "some", "such", "only", "over", "under",
    "used", "using", "use", "uses", "new", "old", "now", "see", "like", "just", "each", "other", "both",
    "make", "made", "does", "did", "doing", "done", "very", "well", "way", "here", "one", "two", "three",
    "its", "it's", "for", "about", "after", "before", "between", "through", "during", "without", "within",
    "because", "while", "since", "until", "same", "different", "note", "example", "following", "default",
    "instead", "please", "true", "false", "none", "self", "cls", "def", "class", "return", "import",
    "http", "https", "www", "org", "com", "github", "issues", "pull", "issue", "docs", "version", "release",
}

SNAKE_OR_CAMEL_RE = re.compile(r"\b(?:[a-z]+_[a-z0-9_]+|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[a-z]+[A-Z][A-Za-z0-9]*)\b")
VER_NUM_RE = re.compile(r"\b\d+\.\d+(?:\.\d+)?\b")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{2,}")


def _ndcg_at_k(ranked_ids: list[str], relevant: set[str], k: int = 10) -> float:
    dcg = sum(1.0 / math.log2(i + 2) for i, cid in enumerate(ranked_ids[:k]) if cid in relevant)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(relevant), k)))
    return (dcg / idcg) if idcg > 0 else 0.0


def _pct(arr: list[float], p: float) -> float:
    s = sorted(arr)
    if not s:
        return 0.0
    return round(s[min(len(s) - 1, max(0, int(math.ceil((p / 100.0) * len(s))) - 1))], 3)


def build_blind_queries(chunks: list[DocChunk], seed: int = 2026) -> tuple[list[HardQuery], list[HardQuery]]:
    """Sample 60 keyword + 60 disjoint masked-lexical blind queries across real breaking/deprecation chunks."""
    rng = random.Random(seed)  # noqa: S311
    excluded_ids = {cid for q in HARD_QUERIES for cid in q.relevant_chunk_ids}

    # Prefer rich breaking_change / deprecation chunks across diverse packages
    pool_by_pkg: dict[str, list[DocChunk]] = {}
    for ch in chunks:
        if ch.chunk_id in excluded_ids or ch.prompt_injection_flagged:
            continue
        if len(ch.content) < 260:
            continue
        if ch.change_type not in {"breaking_change", "deprecation", "behavior_change"}:
            continue
        # Require clean prose sentences (not pure markdown tables / raw hash lists)
        alpha_ratio = sum(c.isalpha() or c.isspace() for c in ch.content) / max(1, len(ch.content))
        if alpha_ratio < 0.72:
            continue
        pool_by_pkg.setdefault(ch.package, []).append(ch)

    eligible_pkgs = sorted(p for p, items in pool_by_pkg.items() if len(items) >= 4)
    for p in eligible_pkgs:
        rng.shuffle(pool_by_pkg[p])

    kw_queries: list[HardQuery] = []
    masked_queries: list[HardQuery] = []

    def _pick_informative_terms(ch: DocChunk, max_terms: int = 8) -> str:
        toks = WORD_RE.findall(ch.content[:550])
        picked: list[str] = []
        seen: set[str] = set()
        for t in toks:
            low = t.lower().strip("._-")
            if len(low) < 4 or low in STOPWORDS or low == ch.package.lower():
                continue
            if VER_NUM_RE.search(low) or low in seen:
                continue
            if re.fullmatch(r"[0-9a-f]{7,}", low):
                continue
            seen.add(low)
            picked.append(t.strip("._-"))
            if len(picked) >= max_terms:
                break
        return " ".join(picked)

    def _pick_masked_prose(ch: DocChunk) -> str:
        text = ch.content.replace("`", " ")
        text = re.sub(r"https?://\S+", " ", text)
        text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
        text = VER_NUM_RE.sub(" ", text)
        text = SNAKE_OR_CAMEL_RE.sub(" ", text)
        # Remove package name & title words to force semantic matching (zero lexical cheat!)
        banned = {ch.package.lower()} | {w.lower() for w in WORD_RE.findall(ch.title)}
        sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
        best = ""
        for sent in sentences:
            words = [
                w.strip(".,;:!?()[]{}\"'")
                for w in sent.split()
                if w.strip(".,;:!?()[]{}\"'").isalpha()
            ]
            filtered = [w for w in words if len(w) >= 3 and w.lower() not in banned and w.lower() not in {"the", "and", "for"}]
            if len(filtered) >= 8 and len(filtered) <= 28:
                best = " ".join(filtered)
                break
        if not best:
            # Fallback: use middle prose tokens
            words = [
                w.strip(".,;:!?()[]{}\"'")
                for w in text.split()
                if w.strip(".,;:!?()[]{}\"'").isalpha() and len(w) >= 4
            ]
            filtered = [w for w in words if w.lower() not in banned][:14]
            best = " ".join(filtered)
        return best

    # Round-robin across eligible packages for balanced ecosystem coverage!
    idx_map = {p: 0 for p in eligible_pkgs}
    while len(kw_queries) < 60:
        progressed = False
        for p in eligible_pkgs:
            if len(kw_queries) >= 60:
                break
            pos = idx_map[p]
            if pos >= len(pool_by_pkg[p]):
                continue
            ch = pool_by_pkg[p][pos]
            idx_map[p] += 1
            qtext = _pick_informative_terms(ch, max_terms=8)
            if len(qtext.split()) >= 5:
                maj, mn, pat = parse_semver(ch.version)
                cur_v = f"{max(0, maj - 1)}.0.0" if maj > 0 else f"0.{max(0, mn - 1)}.0"
                kw_queries.append(
                    HardQuery(
                        f"blind-kw-{len(kw_queries):02d}",
                        "blind_keyword",
                        qtext,
                        ch.package,
                        cur_v,
                        ch.version,
                        None,
                        ch.affected_api[:2],
                        {ch.chunk_id},
                    )
                )
                progressed = True
        if not progressed:
            break

    while len(masked_queries) < 60:
        progressed = False
        for p in eligible_pkgs:
            if len(masked_queries) >= 60:
                break
            pos = idx_map[p]
            if pos >= len(pool_by_pkg[p]):
                continue
            ch = pool_by_pkg[p][pos]
            idx_map[p] += 1
            qtext = _pick_masked_prose(ch)
            if len(qtext.split()) >= 7:
                maj, mn, pat = parse_semver(ch.version)
                cur_v = f"{max(0, maj - 1)}.0.0" if maj > 0 else f"0.{max(0, mn - 1)}.0"
                masked_queries.append(
                    HardQuery(
                        f"blind-mask-{len(masked_queries):02d}",
                        "blind_hard_masked",
                        qtext,
                        ch.package,
                        cur_v,
                        ch.version,
                        None,
                        [],  # ZERO API seeds!
                        {ch.chunk_id},
                    )
                )
                progressed = True
        if not progressed:
            break

    return kw_queries, masked_queries


def eval_slice_v6(
    retriever: VersionAwareHybridRetriever,
    queries: list[HardQuery],
    mode: RetrievalMode,
) -> dict[str, Any]:
    hit1 = 0
    recalls: list[float] = []
    rrs: list[float] = []
    ndcgs: list[float] = []
    diff_ver = 0
    stale_lineage = 0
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
        hits5 = sum(1 for cid in ids[:5] if cid in q.relevant_chunk_ids)
        hit1 += int(bool(ids and ids[0] in q.relevant_chunk_ids))
        recalls.append(hits5 / max(1, len(q.relevant_chunk_ids)))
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
                diff_ver += 1
            if not r.version_match:
                stale_lineage += 1

    n = max(1, len(queries))
    return {
        "mode": mode,
        "queries": len(queries),
        "hit_at_1": round(hit1 / n, 4),
        "recall_at_5": round(sum(recalls) / n, 4),
        "mrr": round(sum(rrs) / n, 4),
        "ndcg_at_10": round(sum(ndcgs) / n, 4),
        "strict_diff_ver_rate": round(diff_ver / max(1, total_top3), 4),
        "stale_lineage_rate": round(stale_lineage / max(1, total_top3), 4),
        "p50_latency_ms": _pct(lats, 50),
        "p95_latency_ms": _pct(lats, 95),
    }


def main() -> None:
    cfg = DriftGuardConfig()
    corpus_file = cfg.data_dir / "scale_corpus" / "chunks.jsonl"
    chunks = [
        DocChunk.model_validate_json(line)
        for line in corpus_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    by_pkg: dict[str, int] = {}
    for ch in chunks:
        by_pkg[ch.package] = by_pkg.get(ch.package, 0) + 1
    kw60, mask60 = build_blind_queries(chunks, seed=2026)
    hard12 = [q for q in HARD_QUERIES if q.slice_name == "hard_paraphrased"]
    print(
        f"Loaded {len(chunks)} real chunks across {len(by_pkg)} packages | "
        f"Queries: orig_25 (hard_12) + blind_kw_{len(kw60)} + blind_mask_{len(mask60)}"
    )

    # Probe FastEmbed throughput on 128 chunks to project honest full-corpus CPU ingest time
    fe_probe = FastEmbedEmbedder("BAAI/bge-small-en-v1.5")
    sample_texts = [c.content[:400] for c in chunks[:128]]
    t0 = time.perf_counter()
    fe_probe.embed_batch(sample_texts)
    fe_128_ms = (time.perf_counter() - t0) * 1000
    fe_proj_min = round((fe_128_ms / 128.0) * len(chunks) / 60000.0, 1)
    print(f"[PROBE] FastEmbed bge-small-en-v1.5 CPU: 128 chunks in {fe_128_ms:.0f} ms -> projected {len(chunks)} chunks ~ {fe_proj_min} min")

    m8 = Model2VecEmbedder("minishlab/potion-base-8M")
    m32 = Model2VecEmbedder("minishlab/potion-retrieval-32M")
    reranker = OnnxCrossEncoderReranker("Xenova/ms-marco-MiniLM-L-6-v2")

    specs = [
        ("bm25_only_no_lineage", HashedCodeEmbedder(384), "bm25", None, 10),
        ("hashed_int8_versionrag", HashedCodeEmbedder(384), "version_aware_hybrid", None, 10),
        ("potion8m_int8_versionrag", m8, "version_aware_hybrid", None, 10),
        ("potion_ret32m_int8_versionrag", m32, "version_aware_hybrid", None, 10),
        ("ret32m_int8_blended_rerank_k10", m32, "version_aware_hybrid", reranker, 10),
        ("ret32m_int8_blended_rerank_k20", m32, "version_aware_hybrid", reranker, 20),
    ]

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="dg_v6_scale_") as td:
        sdir = Path(td)
        for idx_i, (label, emb, mode, rr, pool_k) in enumerate(specs, start=1):
            db_path = sdir / f"{emb.name.replace('/', '_').replace(':', '_')}_int8.sqlite"
            store = SQLiteBranchingStore(db_path, embedder=emb, use_int8=True)
            t0 = time.perf_counter()
            store.put_chunks(chunks, branch="main")
            cold_ms = round((time.perf_counter() - t0) * 1000, 1)

            t0 = time.perf_counter()
            store.put_chunks(chunks, branch="main")
            cached_ms = round((time.perf_counter() - t0) * 1000, 1)

            vec_kb = round(int(store._conn.execute("SELECT SUM(length(embedding)) FROM chunks").fetchone()[0] or 0) / 1024, 1)
            db_mb = round(db_path.stat().st_size / (1024 * 1024), 2)

            ret = VersionAwareHybridRetriever(store, rrf_k=60, reranker=rr, rerank_pool_k=pool_k, rerank_blend_alpha=0.55)
            # Warm index cache for all packages tested
            for q in (HARD_QUERIES + kw60[:12]):
                ret.retrieve(q.query, package=q.package, current_version=q.current_version, target_version=q.target_version, mode=mode, top_k=5)

            orig25_r = eval_slice_v6(ret, HARD_QUERIES, mode)  # type: ignore[arg-type]
            hard12_r = eval_slice_v6(ret, hard12, mode)  # type: ignore[arg-type]
            bkw_r = eval_slice_v6(ret, kw60, mode)  # type: ignore[arg-type]
            bmask_r = eval_slice_v6(ret, mask60, mode)  # type: ignore[arg-type]
            store.close()

            row = {
                "label": label,
                "embedder": emb.name,
                "mode": mode,
                "reranker": getattr(rr, "model_name", None) if rr else None,
                "rerank_pool_k": pool_k if rr else None,
                "vec_storage_kb": vec_kb,
                "db_size_mb": db_mb,
                "cold_ingest_ms": cold_ms,
                "cached_reingest_ms": cached_ms,
                "orig_25": orig25_r,
                "orig_hard_12": hard12_r,
                "blind_kw_60": bkw_r,
                "blind_masked_60": bmask_r,
            }
            results.append(row)
            print(
                f"[{idx_i}/{len(specs)}] {label:32s} | cold={cold_ms:7.0f}ms | cache={cached_ms:5.0f}ms | "
                f"vec={vec_kb/1024:4.2f}MB | orig25 R@5={orig25_r['recall_at_5']:.3f} MRR={orig25_r['mrr']:.3f} | "
                f"blindKW R@5={bkw_r['recall_at_5']:.3f} MRR={bkw_r['mrr']:.3f} | "
                f"blindMASK R@5={bmask_r['recall_at_5']:.3f} MRR={bmask_r['mrr']:.3f} | "
                f"staleLin={bkw_r['stale_lineage_rate']:.3f} | p95={bkw_r['p95_latency_ms']:.1f}ms"
            )

    out = Path("benchmarks/v6_scale_ablation.json")
    out.write_text(
        json.dumps(
            {
                "corpus_chunks": len(chunks),
                "num_packages": len(by_pkg),
                "chunks_by_package": dict(sorted(by_pkg.items(), key=lambda kv: -kv[1])),
                "fastembed_128_chunk_ms": round(fe_128_ms, 1),
                "fastembed_projected_cold_ingest_min": fe_proj_min,
                "query_counts": {"orig_25": len(HARD_QUERIES), "orig_hard_12": len(hard12), "blind_kw": len(kw60), "blind_masked": len(mask60)},
                "results": results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nSAVED -> {out}")


if __name__ == "__main__":
    main()
