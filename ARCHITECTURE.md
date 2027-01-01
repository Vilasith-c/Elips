# DriftGuard AI — Architecture, Roadmap & Portfolio Guide

> Hybrid **Python (AST / LibCST / NetworkX / FastAPI / pytest)** + **Blood Systems Stack (`blood-browser-0.1.10`, `BloodDB`, `llama.blood`, `blood-gateway`)** built in [Elips](.). Full sourced research archive lives in [research/](research/README.md).

## 1. What Was Built in This Repo (Working MVP)

| Module | File(s) | Key Pattern / Research Basis |
|---|---|---|
| **Security & Guardrails** | `src/driftguard/security.py` | Gitleaks-style secret redaction + `BIPIA`/`SecAlign` indirect prompt injection scanner & `<untrusted_doc>` delimiter wrapping |
| **LLMOps Telemetry** | `src/driftguard/telemetry.py` | OpenTelemetry `gen_ai.*`-compatible JSONL trace spans (Langfuse OTLP ready) with automatic secret scrubbing |
| **Blood Browser Ingestion** | `src/driftguard/ingestion/blood_browser.py` | Real WSL2 `blood-browser-0.1.10` Markdown crawler (~27 MB binary, zero Chromium) |
| **Live Ecosystem APIs** | `src/driftguard/ingestion/ecosystem.py` | PyPI JSON API (PEP 691-aware) + GitHub Releases API with SHA-256 cache & `as_of_date` cutoff |
| **Static Analysis & RepoGraph** | `src/driftguard/analysis/ast_parser.py`, `repo_graph.py`, `api_rules.py` | Python AST extraction, Aider-style RepoMap, `NetworkX` ego-graph blast radius (`arXiv:2410.14684`), deterministic breaking-change rules |
| **LibCST Codemods** | `src/driftguard/analysis/codemods.py` | Concrete Syntax Tree rewrites preserving comments/quotes (`bump-pydantic` pattern) for HTTPX 0.27→0.28 & Pydantic V1→V2 |
| **Version-Aware Hybrid RAG** | `src/driftguard/rag/embeddings.py`, `store.py`, `blooddb_adapter.py`, `retriever.py` | `VersionRAG` (`arXiv:2510.08109`) lineage filter + BM25 + dense code-aware vector + graph boost + **RRF (`k=60`)** + transparent `--explain` breakdown + branching snapshot store + optional native `BloodDB v0.9.0` adapter |
| **Fast Inference Gateway** | `src/driftguard/gateway/router.py` | Prefix-ordered prompt assembly (`SGLang RadixAttention` `arXiv:2312.07104` / `llama.blood` shared KV cache), routing `llama.blood` → OpenRouter → deterministic local fallback |
| **Sandboxed Validation & FSM** | `src/driftguard/agents/sandbox.py`, `workflow.py` | Scrubbed subprocess / Docker `--network none` `pytest` sandbox + deterministic-first FSM (`Agentless` + `RepairAgent`) with bounded repair retries (`≤ 3`) and HITL approval |
| **DriftBench Time Machine** | `src/driftguard/bench/fixtures.py`, `runner.py` | Runnable multi-file HTTPX & Pydantic fixtures, retrieval ablations (`dense`, `bm25`, `hybrid_rrf`, `version_aware_hybrid`), `Recall@5`, `Precision@5`, `MRR`, `NDCG@10`, stale-version rate, CI eval gate |
| **API + Web Dashboard** | `src/driftguard/api/app.py`, `cli.py` | FastAPI backend + zero-build interactive dark-mode dashboard (Migration Workspace, VersionRAG Search Lab, DriftBench Ablations, OTel Traces) |

## 2. Quick Start

```powershell
# Run tests & lint
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m pytest -v

# Check health (including Blood stack in WSL2)
.venv\Scripts\python.exe -m driftguard.cli health

# Crawl a real docs page using native blood-browser-0.1.10 (~27 MB RAM, no Chromium)
.venv\Scripts\python.exe -m driftguard.cli crawl https://www.python-httpx.org/

# Run Migration Time Machine + full DriftBench ablation suite
.venv\Scripts\python.exe -m driftguard.cli bench

# Launch FastAPI + Interactive Dashboard on http://127.0.0.1:8000
.venv\Scripts\python.exe -m driftguard.cli serve
```

## 3. Completing the JD Mapping (Truncated From Original Proposal)

| Role Archetype | Core Hiring Signal | How DriftGuard AI Demonstrates It |
|---|---|---|
| **Applied AI Engineer (RAG & Agents)** | Hybrid retrieval, reranking, grounded citations, multi-step orchestration | `VersionRAG` lineage + BM25/vector/graph + RRF (`k=60`) + explainable citations + bounded FSM |
| **AI Platform / LLMOps Engineer** | Latency/cost optimization, eval gates, observability, safety | `llama.blood` shared-prefix KV caching, `gen_ai.*` OTel spans, `DriftBench` CI gate, secret redaction & IPI defense |
| **SWE → AI Engineer (DevTools)** | Static analysis, testing, clean architecture, reproducible benchmarks | `ast` + `LibCST` codemods + `NetworkX` blast radius + isolated `pytest` sandbox + ablation studies |

## 4. Next High-Value Iterations (Phased Roadmap)
1. **Build `0xkernveil/BloodDB v0.9.0` with WSL2 `blood 0.0.28`** and benchmark `.bdb` exact SIMD search + 4.5 KiB snapshots vs SQLite FTS5.
2. **Add `sentence-transformers` (`BAAI/bge-base-en-v1.5` & `cross-encoder/ms-marco-MiniLM-L-6-v2`)** behind the existing `Embedder` interface for neural vs hashed-code ablations.
3. **Compile `Heman10x-NGU/llama.blood` for RTX 4050 (`sm_89`)** and measure shared-prefix TTFT/tokens/sec across 4–8 concurrent migration agents.
4. **Expand `DriftBench`** with 25–50 real mined GitHub migration PRs (FastAPI, Pandas, LangChain) + Docker `--network none` execution mode.
5. **Export OTel spans directly to Langfuse** and add PostgreSQL/`pgvector` adapter profile for cloud deployment.
