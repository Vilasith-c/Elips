# Module 08 — Cross-Module Relations, Latency Architecture & Synthesis

## How Every Small Module Connects

```mermaid
flowchart LR
    subgraph INGEST["Ingestion & Ecosystem (Modules 01, 03, 07)"]
        PYPI["PyPI JSON / PEP 691<br/>(requires_dist, upload_time)"]
        GH["GitHub Releases API<br/>(tag, published_at, notes)"]
        BB["blood-browser-0.1.10<br/>(WSL2, ~29 MB RAM)"]
        SEC_IN["Prompt-Injection Flagging<br/>+ SHA-256 Dedup"]
        PYPI --> SEC_IN
        GH --> SEC_IN
        BB --> SEC_IN
    end

    subgraph CODE["Deterministic Code Analysis (Module 02)"]
        AST["Python AST / Symbol Extractor"]
        GRIFFE["API Diff / Breaking-Change Rules"]
        GRAPH["NetworkX Ego-Graph (RepoGraph)"]
        CST["LibCST Codemod Engine<br/>(bump-pydantic / HTTPX)"]
        AST --> GRAPH
        AST --> CST
        GRIFFE --> CST
    end

    subgraph STORE["Version-Aware Hybrid Store (Modules 01, 04)"]
        BDB["BloodDB (.bdb) / SQLite FTS5<br/>O(1) Snapshots & Agent Branches"]
        RRF["Hybrid BM25 + Vector + Graph<br/>RRF (k=60) + Reranker"]
        VER["VersionRAG Lineage Filter<br/>(pkg, cur->tgt, as_of_date)"]
        SEC_IN --> BDB
        VER --> RRF
        BDB --> RRF
        GRAPH -.->|"symbol seeds"| RRF
    end

    subgraph AGENT["Orchestration & Fast Inference (Modules 01, 05)"]
        FSM["Deterministic-First FSM<br/>(Agentless + RepairAgent)"]
        GW["Gateway Router + Telemetry<br/>(blood-gateway pattern)"]
        LB["llama.blood (RTX 4050 sm_89)<br/>Shared-Prefix KV Cache"]
        CLOUD["Hosted LLM Fallback<br/>(OpenRouter, secret-redacted)"]
        RRF --> FSM
        CST --> FSM
        FSM --> GW
        GW -->|"fast path / shared prefix"| LB
        GW -->|"complex / fallback"| CLOUD
    end

    subgraph EVAL["Validation, Time Machine & LLMOps (Modules 06, 07)"]
        SANDBOX["Isolated pytest Runner<br/>(scrubbed env / Docker ready)"]
        BENCH["DriftBench Ablations A->F<br/>(Recall@5, MRR, NDCG, F1, Pass%)"]
        OTEL["OTel gen_ai.* Traces<br/>(Langfuse-ready JSONL)"]
        HITL["Human Approval & Diff Report"]
        FSM --> SANDBOX
        SANDBOX -->|"fail & retry<=3"| FSM
        SANDBOX -->|"pass or escalate"| HITL
        SANDBOX --> BENCH
        GW --> OTEL
        RRF --> BENCH
    end
```

---

## Core Architectural Decisions (Research-Backed)

| Decision | Grounded By | Alternative Rejected |
|---|---|---|
| **Hybrid Python Core + Blood Hot Path** | Blood `0.0.28` + `blood-browser-0.1.10` already in WSL2; `llama.blood` added Windows CUDA (`#24`); Python owns `ast`/`LibCST`/`pytest`. | Full rewrite in pre-alpha Blood (too fragile for AST/LibCST ecosystem). |
| **Deterministic-First FSM (`Agentless` + `RepairAgent`)** | `arXiv:2407.01489` & `arXiv:2403.17134` show structured phases + FSM beat unbounded loops on cost/reliability. | Unconstrained ReAct bash-agent loop (slow, expensive, risky). |
| **LibCST Codemods Before LLM Patching** | `pydantic/bump-pydantic` handles mechanical rewrites at $0 and ~10 ms while preserving formatting. | LLM rewriting entire files (formatting drift, high token cost). |
| **Version-Lineage Filtering + RRF + Rerank** | `VersionRAG` (`arXiv:2510.08109`) + Cormack SIGIR 2009 RRF (`k=60`) eliminate version conflation between v1/v2 docs. | Flat cosine vector search (returns wrong-version snippets). |
| **Prefix-Ordered Prompts** | `SGLang RadixAttention` (`arXiv:2312.07104`) + `llama.blood` shared-KV batching (8× fewer KV reads for 16 agents). | Putting dynamic timestamps/task IDs at start of system prompt (breaks cache). |
| **Branching Versioned Store (`BloodDB` + SQLite Parity Adapter)** | `BloodDB v0.9.0` gives 4.5 KiB snapshots, branches, `--explain`, merge gates—and dual adapters allow honest benchmarks vs SQLite/pgvector. | Single opaque SaaS vector DB (costs money, no local snapshots/branching). |
| **Temporal Freezing + Hidden Ground Truth** | `LiveCodeBench` (`arXiv:2403.07974`) & `PyMigBench` (`arXiv:2504.13272`) — disclose LLM pretraining leakage honestly. | Claiming zero-contamination on classic public PRs. |
| **Pre-flight Secret Redaction + IPI Delimiters + OTel JSONL** | `BIPIA` (`arXiv:2312.14197`), `SecAlign` (`arXiv:2410.05451`), Langfuse OTel `gen_ai.*`. | Sending raw repo code + raw web HTML directly to hosted LLMs. |

---

## Target Latency Budget (Local RTX 4050 + Ryzen 7 7735HS)

| Stage | Target | How We Achieve It |
|---|---|---|
| Repo AST + RepoGraph parse (small/med repo) | `< 150 ms` | Python `ast` + incremental content-hash cache |
| PyPI / Release metadata lookup (cached) | `< 10 ms` (miss `< 800 ms`) | Content-hashed local cache + async `httpx` |
| `blood-browser-0.1.10` doc crawl (per page) | `~115–250 ms` (~29 MB RAM) | Native Blood binary in WSL2 vs 1 GB Chromium |
| Version-aware Hybrid RAG + RRF + explain | `< 50 ms` local / `< 500 ms` w/ rerank | Pre-filtered version lineage + bounded top-30 rerank |
| LibCST deterministic codemod pass | `< 50 ms` | Zero LLM calls for known breaking-change rules |
| Residual LLM patch (shared prefix) | TTFT `< 0.5 s` warm / `< 3 s` cold | `llama.blood` prefix sharing / OpenRouter fallback |
| Curated `pytest` validation | `< 2–5 s` | Scrubbed subprocess / Docker `--network none` |
