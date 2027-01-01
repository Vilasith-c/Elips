"""Fast Version-Aware Hybrid RAG: cached bm25s + BLAS matrix cosine + RRF + FlashRank ONNX rerank."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from driftguard.ingestion.ecosystem import parse_semver
from driftguard.models import DocChunk, RetrievalExplain
from driftguard.rag.embeddings import FlashRankReranker, tokenize
from driftguard.rag.store import VersionedRAGStore

RetrievalMode = Literal["dense", "bm25", "hybrid_rrf", "version_aware_hybrid"]


def _version_lineage_match(
    chunk: DocChunk,
    target_version: str | None,
    current_version: str | None,
) -> tuple[bool, float]:
    """Implement VersionRAG-style version lineage filtering/scoring to stop version conflation."""
    if not target_version:
        return True, 1.0
    tgt = parse_semver(target_version)
    cur = parse_semver(current_version) if current_version else (0, 0, 0)
    chk = chunk.semver_tuple

    if chk == tgt:
        return True, 1.45
    if chunk.superseded_by and parse_semver(chunk.superseded_by) <= tgt:
        return False, 0.2
    if cur < chk <= tgt:
        return True, 1.15
    if chk < cur:
        return False, 0.15
    if chk > tgt:
        return False, 0.1
    return True, 0.8


@dataclass(slots=True)
class _CachedSubsetIndex:
    chunks: list[DocChunk]
    chunk_ids: list[str]
    emb_matrix: np.ndarray  # contiguous L2-normalized (N, D) float32
    bm25_engine: Any  # bm25s.BM25 or None
    vocab_tokens: list[list[str]]
    token_sets: list[frozenset[str]]
    title_token_sets: list[frozenset[str]]
    api_lower: list[tuple[str, ...]]
    api_norm_sets: list[frozenset[str]]
    is_breaking: np.ndarray  # float32 (N,) 1.0 if breaking_change else 0.0


class VersionAwareHybridRetriever:
    """High-speed retriever using cached sparse BM25S, BLAS mat@q, RRF (k=60), and lineage-blended rerank."""

    def __init__(
        self,
        store: VersionedRAGStore,
        rrf_k: int = 60,
        reranker: FlashRankReranker | None = None,
        rerank_pool_k: int = 12,
        rerank_blend_alpha: float = 0.55,
        bm25_weight: float = 1.0,
        vec_weight: float = 1.0,
        fusion_strategy: Literal["adaptive", "rrf"] = "adaptive",
        use_bm25f: bool = True,
    ) -> None:
        self.store = store
        self.rrf_k = rrf_k
        self.reranker = reranker
        self.rerank_pool_k = rerank_pool_k
        self.rerank_blend_alpha = rerank_blend_alpha
        self.bm25_weight = bm25_weight
        self.vec_weight = vec_weight
        self.fusion_strategy = fusion_strategy
        self.use_bm25f = use_bm25f
        self._cache: dict[tuple[Any, ...], _CachedSubsetIndex] = {}

    def invalidate_cache(self) -> None:
        self._cache.clear()

    def _get_index(
        self,
        *,
        branch: str,
        package: str | None,
        as_of_date: str | None,
    ) -> _CachedSubsetIndex | None:
        # Cache ONCE per (branch, package, as_of_date, doc_count) — version lineage is applied as a fast vectorized mask!
        if hasattr(self.store, "count_chunks"):
            doc_count = self.store.count_chunks(branch=branch, as_of_date=as_of_date, package=package)  # type: ignore[attr-defined]
            if doc_count == 0:
                return None
            key = (branch, package or "", as_of_date or "", doc_count)
            cached = self._cache.get(key)
            if cached is not None:
                return cached
        else:
            key = None

        raw_chunks = self.store.list_chunks(branch=branch, as_of_date=as_of_date, package=package)
        if not raw_chunks:
            return None
        if key is None:
            key = (branch, package or "", as_of_date or "", len(raw_chunks))
            cached = self._cache.get(key)
            if cached is not None:
                return cached

        chunks = raw_chunks
        chunk_ids = [ch.chunk_id for ch in chunks]
        try:
            emb_matrix = self.store.get_embedding_matrix(chunk_ids, branch=branch, package=package)  # type: ignore[call-arg]
        except TypeError:
            emb_matrix = self.store.get_embedding_matrix(chunk_ids, branch=branch)
        # Ensure L2 normalization once at index time so query time is a single BLAS `mat @ q`
        norms = np.linalg.norm(emb_matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        emb_matrix = emb_matrix / norms

        if self.use_bm25f:
            # BM25F-style field weighting: title x2 + API symbols x3 + body x1 (0 ms extra query latency)
            doc_tokens = [
                tokenize(
                    f"{ch.package} {ch.version} {(ch.title + ' ') * 2}"
                    f"{(' '.join(ch.affected_api + ch.replacement_api) + ' ') * 3}{ch.content}"
                )
                for ch in chunks
            ]
        else:
            doc_tokens = [
                tokenize(
                    f"{ch.package} {ch.version} {ch.title} {' '.join(ch.affected_api + ch.replacement_api)} {ch.content}"
                )
                for ch in chunks
            ]
        token_sets = [frozenset(toks) for toks in doc_tokens]
        title_token_sets = [frozenset(tokenize(ch.title)) for ch in chunks]
        api_lower = [tuple(a.lower() for a in ch.affected_api if a) for ch in chunks]
        api_norm_sets = [
            frozenset(a.lower().strip("()=.") for a in (ch.affected_api + ch.replacement_api) if a)
            for ch in chunks
        ]
        is_breaking = np.array(
            [1.0 if ch.change_type == "breaking_change" else 0.0 for ch in chunks],
            dtype=np.float32,
        )
        # Eager sparse BM25S matrix (20x-300x faster than lazy rank_bm25!)
        bm25_engine: Any = None
        try:
            import bm25s  # type: ignore[import-not-found]

            bm25_engine = bm25s.BM25()
            bm25_engine.index(doc_tokens, show_progress=False)
        except Exception:
            bm25_engine = None

        idx = _CachedSubsetIndex(
            chunks=chunks,
            chunk_ids=chunk_ids,
            emb_matrix=emb_matrix,
            bm25_engine=bm25_engine,
            vocab_tokens=doc_tokens,
            token_sets=token_sets,
            title_token_sets=title_token_sets,
            api_lower=api_lower,
            api_norm_sets=api_norm_sets,
            is_breaking=is_breaking,
        )
        self._cache[key] = idx
        return idx

    def _bm25_scores(self, idx: _CachedSubsetIndex, q_tokens: list[str]) -> np.ndarray:
        n = len(idx.chunks)
        if not q_tokens or n == 0:
            return np.zeros(n, dtype=np.float32)
        if idx.bm25_engine is not None:
            scores = np.zeros(n, dtype=np.float32)
            k = min(n, 256)
            doc_idxs, doc_scores = idx.bm25_engine.retrieve([q_tokens], k=k, show_progress=False)
            for d_i, sc in zip(doc_idxs[0], doc_scores[0], strict=True):
                scores[int(d_i)] = float(sc)
            return scores
        # Fallback if bm25s unavailable
        from rank_bm25 import BM25Okapi

        return np.asarray(BM25Okapi(idx.vocab_tokens).get_scores(q_tokens), dtype=np.float32)

    def retrieve(
        self,
        query: str,
        *,
        package: str | None = None,
        current_version: str | None = None,
        target_version: str | None = None,
        as_of_date: str | None = None,
        api_seeds: list[str] | None = None,
        mode: RetrievalMode = "version_aware_hybrid",
        branch: str = "main",
        top_k: int = 5,
    ) -> list[RetrievalExplain]:
        idx = self._get_index(branch=branch, package=package, as_of_date=as_of_date)
        if idx is None:
            return []

        chunks = idx.chunks
        n = len(chunks)
        # Apply VersionRAG lineage filtering/weighting dynamically (<0.05 ms!) on cached base index
        v_matches = [True] * n
        v_weights = np.ones(n, dtype=np.float32)
        if target_version:
            for i, ch in enumerate(chunks):
                vm, vw = _version_lineage_match(ch, target_version, current_version)
                v_matches[i] = vm
                v_weights[i] = vw
        apply_filter = mode == "version_aware_hybrid" and bool(target_version) and any(v_matches)
        active_mask = np.array(v_matches, dtype=bool) if apply_filter else np.ones(n, dtype=bool)

        q_augmented = query + (" " + " ".join(api_seeds) if api_seeds else "")
        q_tokens = tokenize(q_augmented)

        # Stage 1A: Cached sparse BM25S (<1 ms)
        bm25_scores = self._bm25_scores(idx, q_tokens) if mode != "dense" else np.zeros(n, dtype=np.float32)

        # Stage 1B: Single BLAS SIMD matrix multiply mat @ q_vec (<1 ms)
        if mode != "bm25":
            q_vec = self.store.embedder.embed(q_augmented).astype(np.float32, copy=False)  # type: ignore[attr-defined]
            q_norm = float(np.linalg.norm(q_vec))
            if q_norm > 0:
                q_vec = q_vec / q_norm
            vec_scores = idx.emb_matrix @ q_vec
        else:
            vec_scores = np.zeros(n, dtype=np.float32)

        # Stage 1C: Precomputed Graph / API-symbol seed boost (RepoGraph)
        norm_seeds = {s.lower().strip("()=.") for s in (api_seeds or []) if s}
        graph_scores = np.zeros(n, dtype=np.float32)
        if mode == "version_aware_hybrid":
            if norm_seeds:
                for i in range(n):
                    overlap = len(norm_seeds & idx.api_norm_sets[i])
                    if overlap:
                        graph_scores[i] = float(overlap)
            if target_version:
                graph_scores = graph_scores + (idx.is_breaking * 0.25)

        # Mask out-of-range chunks before ranking so they never pollute top ranks
        bm25_masked = np.where(active_mask, bm25_scores, -1e9)
        vec_masked = np.where(active_mask, vec_scores, -1e9)
        graph_masked = np.where(active_mask, graph_scores, -1e9)

        # Fast vectorized argsort for ranks (1-indexed)
        bm25_order = np.argsort(-bm25_masked)
        vec_order = np.argsort(-vec_masked)
        graph_order = np.argsort(-graph_masked)

        bm25_rank = np.empty(n, dtype=np.int32)
        bm25_rank[bm25_order] = np.arange(1, n + 1, dtype=np.int32)
        vec_rank = np.empty(n, dtype=np.int32)
        vec_rank[vec_order] = np.arange(1, n + 1, dtype=np.int32)
        graph_rank = np.empty(n, dtype=np.int32)
        graph_rank[graph_order] = np.arange(1, n + 1, dtype=np.int32)

        if mode == "bm25":
            fused = bm25_scores
        elif mode == "dense":
            fused = vec_scores
        elif mode == "hybrid_rrf":
            fused = (self.bm25_weight / (self.rrf_k + bm25_rank)) + (self.vec_weight / (self.rrf_k + vec_rank))
        else:
            g_term = np.where(graph_scores > 0, 0.75 / (self.rrf_k + graph_rank), 0.0)
            rrf_raw = (
                (self.bm25_weight / (self.rrf_k + bm25_rank))
                + (self.vec_weight / (self.rrf_k + vec_rank))
                + g_term
            )
            if self.fusion_strategy == "adaptive" and n > 1:
                # Unsupervised confidence-gated fusion (v7):
                # - Low BM25 confidence (paraphrased queries) -> RRF(k=60) caps noisy lexical spikes
                # - High BM25 confidence (cov >= 0.40 & peak z-score >= 3.0) -> preserve score gaps via min-max
                def _mm(arr: np.ndarray) -> np.ndarray:
                    vals = arr[active_mask]
                    if vals.size == 0:
                        return np.zeros(n, dtype=np.float32)
                    lo, hi = float(np.min(vals)), float(np.max(vals))
                    span = hi - lo
                    if span < 1e-8:
                        return np.zeros(n, dtype=np.float32)
                    return np.where(active_mask, (arr - lo) / span, 0.0).astype(np.float32)

                top_b_idx = int(np.argmax(bm25_masked))
                q_tok_set_local = set(q_tokens)
                cov = (
                    len(q_tok_set_local & idx.token_sets[top_b_idx]) / max(1, len(q_tok_set_local))
                    if q_tok_set_local
                    else 0.0
                )
                b_active = bm25_scores[active_mask]
                z_top = (
                    float((np.max(b_active) - np.mean(b_active)) / (np.std(b_active) + 1e-6))
                    if b_active.size
                    else 0.0
                )
                c_gate = float(np.clip((cov - 0.40) / 0.30, 0.0, 1.0))
                z_gate = float(np.clip((z_top - 3.0) / 4.0, 0.0, 1.0))
                w_mm = c_gate * z_gate
                if w_mm > 0.0:
                    lin = 0.65 * _mm(bm25_scores) + 0.35 * _mm(vec_scores) + 0.08 * _mm(graph_scores)
                    fused = ((1.0 - w_mm) * _mm(rrf_raw) + w_mm * lin) * v_weights
                else:
                    fused = rrf_raw * v_weights
            else:
                fused = rrf_raw * v_weights
            if apply_filter:
                fused = np.where(active_mask, fused, -1e9)

        # Pre-select top candidate pool (only active/in-range chunks when filtered!)
        avail = int(np.sum(active_mask))
        pool_k = min(
            avail,
            max(top_k, self.rerank_pool_k if (self.reranker and mode == "version_aware_hybrid") else top_k),
        )
        top_indices = np.argsort(-fused)[:pool_k]

        rerank_map: dict[str, float] = {}
        if self.reranker is not None and mode == "version_aware_hybrid":
            passages = [
                (chunks[int(i)].chunk_id, f"{chunks[int(i)].title}\n{chunks[int(i)].content[:600]}")
                for i in top_indices
            ]
            rerank_map = self.reranker.rerank(query, passages)

        # Min-max normalize reranker logits and Stage-1 fused scores so blending preserves VersionRAG lineage!
        rerank_norm: dict[str, float] = {}
        if rerank_map:
            r_vals = list(rerank_map.values())
            r_min, r_max = min(r_vals), max(r_vals)
            r_span = (r_max - r_min) or 1.0
            rerank_norm = {cid: (sc - r_min) / r_span for cid, sc in rerank_map.items()}
        f_vals = [float(fused[int(i)]) for i in top_indices]
        f_min = min(f_vals) if f_vals else 0.0
        f_span = ((max(f_vals) if f_vals else 0.0) - f_min) or 1.0

        explains: list[RetrievalExplain] = []
        q_low = query.lower()
        q_tok_set = set(q_tokens)
        alpha = self.rerank_blend_alpha
        for raw_i in top_indices:
            i = int(raw_i)
            ch = chunks[i]
            v_match, v_weight = v_matches[i], float(v_weights[i])
            rerank_val: float | None = None
            if mode == "version_aware_hybrid":
                if ch.chunk_id in rerank_norm:
                    f_norm = (float(fused[i]) - f_min) / f_span
                    # Lineage-preserving convex blend (never lets generic cross-encoder override target version!)
                    blended = (alpha * rerank_norm[ch.chunk_id] + (1.0 - alpha) * f_norm) * v_weight
                    rerank_val = round(blended, 5)
                else:
                    body_hits = len(q_tok_set & idx.token_sets[i])
                    title_hits = len(q_tok_set & idx.title_token_sets[i])
                    phrase_bonus = 0.35 if any(a in q_low for a in idx.api_lower[i]) else 0.0
                    rerank_val = round(
                        float(fused[i]) * 100.0 + body_hits * 0.12 + title_hits * 0.22 + phrase_bonus,
                        4,
                    )

            explains.append(
                RetrievalExplain(
                    chunk_id=ch.chunk_id,
                    package=ch.package,
                    version=ch.version,
                    title=ch.title,
                    source_url=ch.source_url,
                    bm25_score=round(float(bm25_scores[i]), 4),
                    bm25_rank=int(bm25_rank[i]),
                    vector_score=round(float(vec_scores[i]), 4),
                    vector_rank=int(vec_rank[i]),
                    graph_boost=round(float(graph_scores[i]), 4),
                    graph_rank=int(graph_rank[i]) if graph_scores[i] > 0 else None,
                    rerank_score=rerank_val,
                    rrf_score=round(float(fused[i]), 6),
                    version_match=v_match,
                    affected_api=ch.affected_api,
                    excerpt=ch.content[:280],
                )
            )

        if mode == "version_aware_hybrid":
            explains.sort(key=lambda e: (e.rerank_score or 0.0, e.rrf_score), reverse=True)
        else:
            explains.sort(key=lambda e: e.rrf_score, reverse=True)
        return explains[:top_k]
