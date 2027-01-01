# DriftGuard AI

**Version-aware dependency migration & compatibility intelligence platform** — Hybrid **Python (`ast` / `LibCST` / `NetworkX` / `FastAPI` / `pytest`)** core paired with **Blood systems stack** hot-path adapters (`blood-browser-0.1.10`, `BloodDB v0.9.0`, `llama.blood`, `blood-gateway`).

> Full architecture & roadmap: [ARCHITECTURE.md](ARCHITECTURE.md)  
> Sourced research archive (papers, arXiv IDs, repos, benchmarks): [research/README.md](research/README.md)

## Features

- **Deterministic-First Migration Pipeline** (`Agentless` + `RepairAgent` FSM):
  1. Live PyPI JSON / GitHub Releases metadata (`as_of_date` temporal freezing) + **`blood-browser-0.1.10`** Markdown doc crawler (WSL2, zero Chromium)
  2. Python `ast` symbol extraction + Aider-style RepoMap + `NetworkX` ego-graph blast radius (`RepoGraph`)
  3. **Version-Aware Hybrid RAG**: `VersionRAG` lineage filter + BM25 + code-aware dense vectors + graph boost + **Reciprocal Rank Fusion (`k=60`)** + transparent rank explanations (`--explain`)
  4. **LibCST Codemods** preserving comments & formatting across **7 Python libraries** (`HTTPX`, `Pydantic V1→V2` incl. `ConfigDict`/`pre=True → mode='before'`/`@classmethod`, structural **`FastAPI @app.on_event → lifespan`**, `Pandas 2.0`, `LangChain`, `NumPy 2.0`, plus `SQLAlchemy 2.0` detection) in **topological dependency order**, with AST-gated Tier-2 LLM fallback
  5. **Isolated `pytest` Validation Sandbox** (scrubbed env, temp copy, optional Docker `--network none`) + bounded review/repair loop (`≤ 3` retries) → human approval
- **Zero-PyTorch Minimal Footprint**: `int8` scalar-quantized vectors (**~4× smaller storage, 100% fidelity**), content-hash incremental embedding cache (**36 ms re-ingest on 2,346 chunks**), `bm25s`, **`Model2Vec` (`minishlab/potion-retrieval-32M` / `potion-base-8M`)**, and `FastEmbed` INT8 ONNX
- **Cross-Platform & Agent-Ready**: Graceful `httpx` + stdlib HTML→Markdown fallback with per-hop SSRF redirect validation & 2 MB cap when WSL2 `blood-browser` is absent, zero-dependency JSON-RPC 2.0 stdio **MCP server** (`driftguard mcp`), and lean non-root **`Dockerfile`**
- **Fast Inference Gateway**: Prefix-ordered prompt assembly (`SGLang RadixAttention` / `llama.blood` shared KV cache) routing `llama.blood` → OpenRouter → deterministic local fallback
- **Branching Versioned Store**: SQLite + FTS5 copy-on-write branches & snapshots + native `BloodDB v0.9.0` (`.bdb`) WSL2 adapter
- **Security & LLMOps**: Gitleaks-style secret redaction (incl. `ANTHROPIC_KEY`/`OPENROUTER_KEY`/`HF_TOKEN`), `BIPIA`/`SecAlign` indirect prompt injection flagging & `<untrusted_doc>` wrapping, **pre-execution** AST+regex CWE patch gate (`eval`/`exec`/`os.system`/`shell=True`/`verify=False`/`yaml.load`/`getattr`), slopsquatting import checks, and OpenTelemetry `gen_ai.*` JSONL traces (Langfuse OTLP ready)
- **DriftBench & Web Dashboard**: Runnable historical migration fixtures, retrieval ablations (`dense`, `bm25`, `hybrid_rrf`, `version_aware_hybrid`), CI eval gate, and zero-build dark-mode FastAPI dashboard

## Quick Start

```powershell
# Setup with uv (Python 3.11+)
uv venv --python 3.11 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"

# Verify lint & tests
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m pytest -v

# Check Blood stack & store health
.venv\Scripts\driftguard.exe health

# Crawl public docs via native blood-browser-0.1.10 (WSL2)
.venv\Scripts\driftguard.exe crawl https://www.python-httpx.org/

# Run DriftBench ablations + Migration Time Machine
.venv\Scripts\driftguard.exe bench

# Launch FastAPI backend + interactive dashboard at http://127.0.0.1:8000
.venv\Scripts\driftguard.exe serve
```

## Real-World Benchmarks (Apples-to-Apples)

### 1. Scaled Real RAG Corpus — `2,346` Crawled Chunks (`blood-browser-0.1.10`, 49 s)
Full crawled docs/changelogs for HTTPX, Pydantic, FastAPI, Pandas, and LangChain ([benchmarks/real_rag_ablation.json](benchmarks/real_rag_ablation.json) · [benchmarks/fast_neural_ablation.json](benchmarks/fast_neural_ablation.json) · [benchmarks/v4_storage_speed_ablation.json](benchmarks/v4_storage_speed_ablation.json) · [benchmarks/v5_loop2_ablation.json](benchmarks/v5_loop2_ablation.json)):

**Architecture Evolution (All 25 Queries — 13 standard + 12 hard paraphrased):**

| Config | Vec Storage | Cold Ingest | Cached Re-Ingest | All-25 R@5 | All-25 MRR | Hard-12 MRR | Stale Rate | P95 Latency |
|---|---|---|---|---|---|---|---|---|
| Old `hybrid_rrf` (`rank_bm25`, no lineage) | ~3,519 KB | 6,420.5 ms | — | 0.720 | 0.612 | 0.247 | 37.33% | 726.9 ms |
| Old `version_aware_hybrid` (`rank_bm25`) | ~3,519 KB | 6,420.5 ms | — | 0.800 | 0.717 | 0.410 | 4.00% | 288.4 ms |
| v3 `fastembed` + unblended rerank *(rejected)* | ~3,519 KB | 247,207.4 ms | — | 0.840 | 0.689 | 0.353 | 10.67% | 1,142.6 ms |
| v4 `potion-base-8M` + `int8` *(pre-FTS-fix)* | 595.7 KB | 4,239.9 ms | 14,404.2 ms | 0.880 | 0.682 | 0.337 | 1.33% | 14.7 ms |
| v5 `hashed_int8` *(offline zero-download)* | 888.9 KB | 3,539.7 ms | **38.0 ms** | 0.800 | 0.693 | 0.361 | 2.67% | **14.5 ms** |
| v5 `model2vec_potion8m_int8` | **595.7 KB** | 2,588.9 ms | **36.1 ms** | 0.880 | 0.745 | 0.469 | **0.00%** | **15.2 ms** |
| **v5 `model2vec_potion_ret32m_int8`** *(fast winner)* | 1,182.2 KB | **760.2 ms** | **36.4 ms** | **0.920** | **0.782** | **0.545** | **0.00%** | **13.0 ms** |
| **v5 `m2v_ret32m_int8_blended_rerank`** *(max accuracy)* | 1,182.2 KB | **760.2 ms** | **37.3 ms** | **1.000** | **0.843** | **0.674** | 2.67%\* | 450.1 ms |
| v5 `fastembed_bge_small_int8` | 888.9 KB | 252,619.5 ms | **35.6 ms** | 0.840 | 0.762 | 0.505 | **0.00%** | 26.6 ms |
| v5 `fastembed_bge_int8_blended_rerank` | 888.9 KB | 252,619.5 ms | 92.4 ms | 0.920 | 0.818 | 0.621 | **0.00%** | 468.4 ms |

**Key measured wins from v4 → v5 (Loop 2):**
- **`int8` scalar quantization:** `3,519.0 KB → 888.9 KB` (**3.96× smaller**) with **0.00 MRR loss** (`0.6833 → 0.6833`).
- **Fixed $O(N^2)$ FTS5 `DELETE` scan on re-ingest:** `14,404.2 ms → 36.4 ms` (**396× faster** incremental ingest!).
- **Retrieval-tuned `Model2Vec` (`potion-retrieval-32M`) + `int8`:** **332× faster cold ingest** than `FastEmbed` (`760 ms` vs `252.6 s`), **55.9× faster P95** than old `hybrid_rrf` (`13.0 ms` vs `726.9 ms`), and higher accuracy (`R@5 0.920`, `MRR 0.782`, `0.00%` stale).
- **Lineage-preserving blended ONNX rerank (`pool_k=10`, `alpha=0.55`):** Turned the rejected v3 reranker into **`1.000 Recall@5` (25/25)**, **`0.843 MRR`**, **`0.674 Hard-12 MRR`**, and **2.5× faster P95** (`450.1 ms` vs `1,142.6 ms`).

*\* Honest note on the `2.67%` figure in `m2v_ret32m_int8_blended_rerank`: diagnostic inspection confirmed **0 out-of-range stale-lineage hits** — the 2 flagged chunks were `fastapi 0.93.0` (the release that introduced `lifespan` in `0.90.0 → 0.115.0`) and `langchain 0.2.0` (the release that extracted `langchain_openai` in `0.1.0 → 0.3.0`), counted by strict `version != target_version` scoring.*

### 2. Massive Scale Stress Test — `13,260` Real Chunks (`27` Ecosystems, `145` Queries)
Scaled **5.65×** beyond `2,346` chunks using official release notes, migration guides, and changelogs across 27 Python ecosystems (`pandas` 2,176, `fastapi` 2,023, `sqlalchemy` 2,010, `pydantic` 1,130, `python` 689, `numpy` 617, `mypy` 599, `django` 463, `scikit-learn` 446, `aiohttp` 369, `poetry` 355, `pytest` 352, `httpx` 337, +14 more; **4 real prompt-injection-flagged chunks caught**). Data: [benchmarks/v6_scale_ablation.json](benchmarks/v6_scale_ablation.json) · [benchmarks/v6_weighted_rrf_ablation.json](benchmarks/v6_weighted_rrf_ablation.json).

*(FastEmbed `BAAI/bge-small-en-v1.5` CPU throughput probe: `128` chunks in `4,275 ms` → projected **`~7.4 min`** full cold ingest vs **`2.96 s`** for `Model2Vec potion-retrieval-32M` = **150× faster**!)*

| Config (`int8` vectors) | Vec RAM | Cold Ingest | `orig_25` R@5 / MRR | `hard_12` R@5 / MRR | `blind_kw_60` R@5 / MRR | `blind_masked_60` R@5 / MRR | Out-of-Range Stale |
|---|---:|---:|---:|---:|---:|---:|---:|
| `bm25_only_no_lineage` | 4.91 MB | 19.1 s | 0.680 / 0.635 | 0.333 / 0.281 | 0.983 / 0.930 | 0.983 / 0.914 | **0.000** |
| `hashed_int8_versionrag` | 4.91 MB | 0.1 s\* | 0.760 / 0.686 | 0.500 / 0.345 | 0.967 / 0.866 | 0.917 / 0.737 | **0.000** |
| `potion8m_int8_versionrag` | **3.29 MB** | 2.75 s | 0.840 / 0.708 | 0.667 / 0.392 | 0.950 / 0.792 | 0.833 / 0.692 | **0.000** |
| **`potion_ret32m_int8_versionrag`** | 6.53 MB | **2.96 s** | **0.880 / 0.770** | **0.750 / 0.522** | 0.950 / 0.825 | 0.800 / 0.671 | **0.000** |
| **`ret32m_int8_blended_rerank_k10`** | 6.53 MB | 0.1 s\* | **0.880 / 0.804** | **0.750 / 0.591** | 0.967 / 0.865 | 0.800 / 0.749 | **0.000** |
| **`ret32m_int8_blended_rerank_k20`** | 6.53 MB | 0.2 s\* | **0.880 / 0.778** | **0.750 / 0.537** | **1.000 / 0.935** | **0.917 / 0.847** | **0.000** |

*\* Reused on-disk content-hash SQLite store. Note: `blind_masked_60` strips identifiers/title/package from verbatim prose sentences (still favors BM25), whereas `orig_hard_12` tests true zero-keyword semantic paraphrases.*

**What 5.65× more data actually proved & fixed:**
- **Real distractor headroom exposed:** `ret32m + blended rerank (k=10)` dropped honestly on `orig_25` from **`1.000 → 0.880 R@5`** (`hard_12`: **`1.000 → 0.750`**), confirming `1.000` at 2,346 chunks was a small-corpus ceiling!
- **Per-package base index cache + SQL package filter:** Fixed a real multi-version cache thrash bug in [retriever.py](src/driftguard/rag/retriever.py) (previously rebuilt `bm25s` + reloaded SQLite on every `(current_version, target_version)` pair) and pushed `package` filtering into SQL in [store.py](src/driftguard/rag/store.py) — cutting `blind_kw_60` warm P95 from **`671.5 ms → 110.2 ms` (6.1× faster!)** and cold `httpx` miss on a 13.3k-chunk DB to **`361.1 ms`**.
- **Weighted RRF frontier (`potion-retrieval-32M`, `int8`):** Default `1.0 / 1.0` maximizes paraphrased semantic recall (`hard_12 R@5 0.750, MRR 0.537`); balanced `1.4 / 0.85` lifts `blind_kw_60` (`R@5 0.967, MRR 0.849`) and `blind_masked_60` (`R@5 0.883, MRR 0.716`) while keeping `hard_12 MRR 0.531`; `2.2 / 0.60` reaches `0.983 R@5` on both blind sets.
- **Zero out-of-range stale lineage hits (`0.000`)** across every architecture and slice on all 145 queries!
- **v0.7 Breakthrough — `BM25F` + Unsupervised Confidence-Gated Fusion (`adaptive_cov_z_gate`, default in `retriever.py`)** ([benchmarks/v7_fusion_ablation.json](benchmarks/v7_fusion_ablation.json) · [benchmarks/v7_adaptive_fusion_loop2.json](benchmarks/v7_adaptive_fusion_loop2.json)):
  - Combines BM25F field weighting (`title ×2`, `API ×3`) with a zero-label statistical gate (`coverage` + BM25 peak `z-score`) that stays on `RRF(k=60)` for paraphrases and unlocks linear `min-max` gap preservation when BM25 locks on.
  - **`13,260` chunks × `145` queries:** **`orig_25` `0.880 R@5 / 0.781 MRR`**, **`hard_12` `0.750 R@5 / 0.544 MRR`**, **`blind_kw_60` `0.983 R@5 / 0.927 MRR`**, **`blind_masked_60` `0.967 R@5 / 0.860 MRR`** — **4-slice mean `R@5 = 0.8950`, mean `MRR = 0.7781`** (**`+0.153 MRR`** over `rrf_k60` `0.6251`, and **beats the `1,504 ms` `k=20` ONNX cross-encoder** `0.8868 / 0.7743`) at **`13.3 ms P95` (`113×` faster!)**.
- **v0.8 Sensitivity & Max-Accuracy Check** ([benchmarks/v8_sensitivity_and_rerank.json](benchmarks/v8_sensitivity_and_rerank.json)):
  - **Broad plateau (no overfit):** Across `(cov=0.40..0.50, z=3.0..4.0)`, `orig_25` held flat at **`0.880 / 0.781`** and `hard_12` held flat at **`0.750 / 0.544`** (mean MRR `0.7644–0.7781`).
  - **With optional Stage-2 blended ONNX rerank (`k=10`, `alpha=0.50`):** New all-time high — **`blind_kw_60 = 1.000 R@5 / 0.987 MRR`**, **`blind_masked_60 = 0.983 R@5 / 0.908 MRR`**, **4-slice mean `R@5 = 0.9033 / MRR = 0.8026`**, **`0.000` stale lineage** (`k=10` matches `k=20` at half the CPU rerank cost!).

### 3. `DriftBench-Real` — `46` Mined Merged GitHub PRs (`21` Confirmed Migrations)
Evaluated against real human-written diffs ([benchmarks/driftbench_real_prs.json](benchmarks/driftbench_real_prs.json)):
- **Breaking-change detection rate:** **`90.48%` (19/21)** — FastAPI `100%` (12/12), Pandas `100%` (4/4), HTTPX `66.7%` (2/3), Pydantic `50%` (1/2)
- **Deterministic LibCST target-API match:** **`90.48%` (19/21)** (up from **`33.33%` / 7/21** after adding structural `FastAPILifespanTransformer` — `12/12` FastAPI `on_event → lifespan` PRs now rewrite cleanly!)
- **AST validity:** **`100.0%`** across all generated rewrites
- **Failure taxonomy:** `2/21` truncated multi-line diffs / custom wrappers
- *Honest caveat:* `DriftBench-Real` evaluates single removed diff lines wrapped in minimal parseable stubs and checks target-API token match; it does **not** run each external repo's full test suite or cross-file closure wiring.

### 4. `10,000 × 768-d` Scale Benchmark — Native `BloodDB v0.9.0` vs SQLite (WSL2 / Ryzen 7 7735HS)
Reproducible script: [benchmarks/scale_10k_768d.py](benchmarks/scale_10k_768d.py) · Data: [benchmarks/scale_10k_768d.json](benchmarks/scale_10k_768d.json):

| Metric | Official BloodDB (Apple M4) | **Our Local `BloodDB v0.9.0`** | SQLite + Pure-Python Scan |
|---|---|---|---|
| Exact Cosine Search `p95` (10k × 768-d) | 14.08 ms | **32.80 ms** *(incl. CLI spawn)* | 574.71 ms (**17.5× slower**) |
| Hybrid BM25 + Vector + `--where` `p95` | — | **46.53 ms** *(incl. CLI spawn)* | — |
| Snapshot Delta (10,000 docs) | ~4,608 B | **4,546 B** *(~4.44 KiB CoW)* | metadata row |
| DB Size (10k × 768-d + docs) | — | **32.63 MB** | 39.35 MB |

### 5. CI Smoke / Regression Gate (`benchmarks/latest.json`)
End-to-end runnable `pytest` Time Machine fixtures (`ci_eval_gate_passed: true`, **13/13** standard queries at `MRR 1.00`, `version_aware_hybrid` P95 **`4.47 ms`**):
- `httpx-0.27-to-0.28`: `0/3` → LibCST `2/3` → Repair `3/3` (`human_approval`, `11.1 s`)
- `pydantic-1.10-to-2.0`: `0/1` → LibCST `2/2` (`human_approval`, `6.2 s`, single pass!)
- `fastapi-0.95-to-0.115`: `1/2` → LibCST `2/2` (`human_approval`, `8.0 s`)

## Remaining Honest Limitations
- **Evaluation size:** 25-query real corpus ablation now hits `1.000 R@5` with blended reranking; further hyperparameter tuning on these 25 queries would overfit — next milestone is expanding to 100+ blind queries across NumPy/SQLAlchemy/Torch.
- **Live LLM patching:** Tier-2 LLM fallback (`_extract_python_code_block`) and pre-execution CWE gating are wired, but end-to-end non-mechanical patch quality still requires a running `llama.blood` GPU server or `OPENROUTER_API_KEY`.
- **Full-repo historical execution:** `DriftBench-Real` checks stubbed diff-line target tokens rather than spinning up isolated Docker builds of all 21 external repositories.
- **DNS rebinding:** `validate_outbound_url` validates DNS per redirect hop; full socket-pinned IP transport would further harden against TOCTOU DNS rebinding.

## License

MIT
