# Module 04 — Version-Aware Hybrid RAG, Fusion & Reranking

## The Core Problem: Version Conflation
Standard semantic RAG fails catastrophically on software docs because documentation for `pydantic 1.10` and `pydantic 2.9` (or `httpx 0.27` vs `0.28`) look nearly identical in embedding space. Retrieving a v1 snippet during a v2 migration causes subtle, confident hallucinations.

---

## Foundational Retrieval Components

### 4.1 Hybrid First-Stage Retrieval
1. **Lexical Search (BM25 / SQLite FTS5 / Postgres FTS):** Catches exact API names (`ASGITransport`, `model_validate_json`, `proxies=`), error codes, and version strings where dense embeddings smear semantics.
2. **Dense Vector Search:** Captures paraphrased migration intent (*"pass FastAPI test app to async client"* ↔ `ASGITransport`).
   - Text embeddings candidates: `sentence-transformers/all-MiniLM-L6-v2` (fast, 384d), `BAAI/bge-base-en-v1.5` (stronger, 768d).
   - Code embeddings candidate: `microsoft/unixcoder-base` (bridges NL queries & Python code).
3. **Graph / Lineage Traversal:** Follows edges between `(package, version) → (breaking_change) → (affected_api) → (replacement_api)` and repository caller graphs.

### 4.2 Reciprocal Rank Fusion (RRF) — Cormack, Clarke & Büttcher (SIGIR 2009)
- Unbounded BM25 scores and bounded cosine similarities `[-1, 1]` cannot be summed directly without calibration bias.
- RRF merges ranked lists using rank positions only:
  $$\text{RRF}(d) = \sum_{r \in R} \frac{1}{k + \text{rank}_r(d)}, \quad k = 60$$
- Simple, hyperparameter-light, robust across heterogeneous signals (BM25 + Dense + Graph + Version match).

### 4.3 Cross-Encoder Second-Stage Reranking
- Model: `cross-encoder/ms-marco-MiniLM-L-6-v2`
- Takes `(query, passage)` jointly with full cross-attention over top ~30 RRF candidates → outputs top ~5 high-precision chunks.
- Trade-off: far stronger precision than bi-encoders, higher latency—keep candidate pool bounded (20–30 chunks) for `< 1s` P95 retrieval.

---

## Cutting-Edge Version-Aware & Temporal RAG Papers (2025)

### `VersionRAG` — *Version-Aware RAG for Evolving Documents*
- **arXiv:** [`arXiv:2510.08109`](https://arxiv.org/abs/2510.08109) (Oct 2025)
- **Key idea:** Directly targets **version conflation** in software docs & API specs. Models the corpus as an explicit **version lineage graph** with a dedicated **change layer** tracking explicit and implicit modifications across versions, plus intent routing to the right version node(s).
- **Benchmarks introduced:** `VersionQA-Software` and `VersionQA-Legal`.
- **Direct DriftGuard adoption:** Tag every chunk with `(package, version, semver_tuple, published_at, change_type, affected_api, replacement_api, superseded_by)` and route queries `(current_version, target_version, as_of_date)` across the version lineage edge *before* scoring!

### `TG-RAG` — *RAG Meets Temporal Graphs*
- **arXiv:** [`arXiv:2510.13590`](https://arxiv.org/abs/2510.13590) · **Code:** https://github.com/hanjiale/Temporal-GraphRAG
- **Key idea:** Bi-level temporal graph (timestamped KG + hierarchical time summary graph) enabling incremental updates as docs evolve.

### `T-GRAG` — *Dynamic GraphRAG for Temporal Conflicts*
- **arXiv:** [`arXiv:2508.01680`](https://arxiv.org/abs/2508.01680) (Aug 2025)
- **Key idea:** Temporal query decomposition + 3-layer interactive subgraph retriever to resolve temporal conflicts and redundancy.

### `STAR-RAG` — *Temporal RAG via Graph Summarization*
- **arXiv:** [`arXiv:2510.16715`](https://arxiv.org/abs/2510.16715) (Oct 2025)
- **Key idea:** Time-aligned rule graph with propagation enforcing temporal proximity without fine-tuning.

---

## Storage Engine Comparison: `BloodDB` vs `PostgreSQL + pgvector` vs `SQLite FTS5`

| Criterion | `BloodDB v0.9.0` (`.bdb`) | `PostgreSQL + pgvector` | `SQLite + FTS5 + NumPy` |
|---|---|---|---|
| RAM / Setup Overhead | Single embedded file, zero daemon | Heavy service (fine in cloud/prod) | Zero daemon, stdlib Python |
| Native Hybrid + Explain | **Yes** (`--where`, `--explain`, BM25 + SIMD cosine) | Yes (`tsvector` + HNSW + custom RRF SQL) | Custom Python BM25/FTS5 + cosine + RRF |
| Graph Context in 1 Call | **Yes** (directed edges + seeds + neighbors) | Needs recursive CTEs or separate graph | Needs NetworkX adjacency dict |
| Git-style Branching & O(1) Snapshots | **Yes** (4.5 KiB snapshots, 3-way JSON merge, `blame`) | Manual schema/table versioning | Manual branch/snapshot column |
| Built-in RAG Regression | **Yes** (`search-diff`, `bisect`, `eval`, merge gates) | Build yourself | Build yourself |
| Production Multi-Tenant / JD Signal | Emerging (pre-alpha) | **Gold standard** | Great local/edge baseline |

**Recommended DriftGuard pattern:** Abstract storage behind a `VersionedRAGStore` interface implementing:
1. Local fast-path SQLite+FTS5+branching-snapshot store (zero-build guaranteed baseline on Windows & WSL2).
2. **`BloodDB` adapter** (native `.bdb` via BloodDB CLI/Python in WSL2) for side-by-side latency & snapshot-size benchmarking!
3. **`pgvector` adapter** stub/Docker profile for production Postgres portability.

---

## Relations to Other Modules
- Consumes Markdown crawled by **`blood-browser` (Module 01)** and JSON/release metadata from **PyPI/GitHub (Module 03)**.
- Uses exact symbol seeds from **AST/RepoGraph (Module 02)** for graph-expanded retrieval.
- Enforces `as_of_date` filtering so **Migration Time Machine (Module 06)** never leaks future docs.
- Outputs structured citation records (`source_url`, `package`, `version`, `excerpt`, `rank_breakdown`) into **Module 05** prompts and **Module 06** citation checks.
