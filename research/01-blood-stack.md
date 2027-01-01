# Module 01 — The Blood Systems Stack (Speed & Agent Infrastructure)

## Overview
**Blood** (`anomalyco/blood`, created by Anomaly / Context.dev ecosystem) is a pre-alpha, memory-safe systems programming language compiling to native code (LLVM) and WebAssembly—with **no garbage collector**, **no Rust-style lifetime annotations**, **explicit typed side effects** (e.g., omitting `.Net` forbids network calls at compile time), and fast incremental feedback loops designed for AI coding agents.

**Local availability:** `blood 0.0.28 (#de7e0ab5)` and `blood-browser-0.1.10` (27.6 MB) are already installed inside **WSL2 Ubuntu** on this machine.

---

## Sub-Modules & Repositories

### 1.1 Core Language — `anomalyco/blood`
- **URL:** https://github.com/anomalyco/blood
- **Key traits:** Compile-time ownership without explicit lifetimes, no GC, LLVM native + WASM targets, AWS-LC / Argon2 backends (`crypto.awslc` / `tls.awslc`), capability-based effect system (`.Net`, `.Process`, FS, clock), LSP support, pure-Blood SQLite package (`pkg/bsqlite`).
- **Pre-alpha caveats:** Pre-1.0 breaking changes between `0.0.25` and `0.0.28`; Windows x64 is experimental; TLS/crypto stacks have **not** had formal security audits.
- **Role in DriftGuard AI:** Builds ultra-low-overhead native tools (browser, DB, inference, gateway) without Python runtime bloat—critical on a 15 GB RAM laptop.

### 1.2 Headless Browser — `context-dot-dev/blood-browser`
- **URL:** https://github.com/context-dot-dev/blood-browser
- **Local binary:** `~/.local/bin/blood-browser-0.1.10` (WSL2 Ubuntu, ~27.6 MB)
- **Features:** Written from scratch in Blood (zero Chromium/WebKit). Custom HTML/CSS/layout/JS engine, Markdown/JSON extraction, screenshots, PDFs, local CDP/WebDriver compatibility (Playwright/Puppeteer/Selenium), **built-in MCP server**.
- **Reported benchmarks (vendor/internal):**
  - RAM: **~29 MB** vs headless Chromium **1,011 MB** on a 933-page crawl (~35× less RAM).
  - Throughput: **8.60 pages/s** vs Chromium **4.67 pages/s** (~1.84× faster).
- **Windows/Security caveats:**
  - Native Windows x64 build is CLI-only (single page, screenshot, PDF, text). Server mode, MCP, worker pools, and saved scripts require Unix processes → **use WSL2 Ubuntu or Docker**.
  - Do not run unaudited browser against untrusted arbitrary URLs on hosts holding secrets; restrict to public docs (PyPI, GitHub releases, HTTPX/Pydantic docs).
- **Role in DriftGuard AI:** Clean, fast Markdown documentation crawler for the ingestion pipeline.

### 1.3 Versioned Embedded Vector + Graph DB — `0xkernveil/BloodDB` (v0.9.0)
- **URL:** https://github.com/0xkernveil/BloodDB
- **Blood version:** Written in **Blood `0.0.28`** (matches our WSL2 toolchain!).
- **License:** MIT. Bindings: CLI, C, **Python**, WASM, Node/TS, **MCP (stdio)**.
- **Core features (verified from README):**
  - Single `.bdb` file, zero daemon, *"Git for local data and AI agent memory"*.
  - **O(1) snapshots:** ~**4.5 KiB** delta overhead on a 1 GiB database.
  - **Writable branches:** Fork per agent run (`branch create agent-1`), field-level `diff --values`, guarded 3-way JSON field merge (`merge --dry-run --json-fields`), optimistic concurrency (`--if-head` / `--if-source`), `blame` for field provenance.
  - **Atomic multi-modal commits (`batch --atomic`):** JSON docs + UTF-8 text + raw bytes + `f32` vector embeddings + directed graph edges.
  - **Retrieval & explainability:** Exact SIMD cosine vector search + BM25/hybrid search + `--where` metadata filter + **`--explain`** (prints TF, cosine, and fused rank contributions!) + **single-call graph context retrieval** (seeds + neighbors + edges from one version snapshot).
  - **Built-in RAG regression tooling:** `search-diff`, `bisect`, `eval`, **merge gates**, and **stale embedding review**!
- **Reported benchmarks (Apple M4):**
  - Point get (1 GiB DB): **2.01 ms p95**.
  - Exact vector search (10,000 × 768-dim): **14.08 ms p95**.
- **Role in DriftGuard AI:** Game-changing fit for **Migration Time Machine (`DriftBench`)**—pin frozen pre-migration doc snapshots by date, isolate every agent run on its own branch, inspect stale embeddings, and compare against `pgvector`/SQLite in ablations!

### 1.4 Bare-Metal LLM Inference — `Heman10x-NGU/llama.blood`
- **URL:** https://github.com/Heman10x-NGU/llama.blood
- **Blood version:** `0.0.25` (check PR #43 / bumps for `0.0.28` compatibility).
- **Verified latest commit from `blood-browser`:** `c2ef293` — *"Run llama.blood on Windows x64 with an NVIDIA GPU (#24)"*!
- **Supported architectures & formats:**
  - Unmodified GGUF (`Q4_0`, `Q4_1`, `Q4_K`, `Q6_K`, `Q8_0`, `F16`, `BF16`): **Llama 3.2, Llama 3.1 8B, Qwen3, Mistral Nemo 12B** (Tekken tokenizer).
  - Raw **Inkling 2 Mini** (26.4B Looped MoE, 128 experts, NVFP4/MXFP8) on Blackwell/H100 (NOT Windows yet).
  - CUDA kernels compiled for **`sm_80`, `sm_89`, `sm_90`** — **our RTX 4050 is `sm_89`!**
- **Why shared-prefix decode matters (exact README insight):**
  - Most engines share the KV cache in memory across agents, **but still read it once per agent per decode step**.
  - `llama.blood` batches query rows of **up to 8 agents in one GPU thread group**, reading the shared KV cache **once** per step for 1–8 agents (twice for 9–16 = **8× fewer reads** at 16 agents). Quantized weights are also decoded once per step across rows.
  - Persistent SSD KV cache (`--kv-cache-dir`, macOS/Linux/WSL2 only): 3,106-token prompt TTFT dropped **9.06 s → 0.42 s (21.6× faster)** on M4 MacBook Air. Refused on Windows until file-permission checks are implemented (in-memory prefix sharing works on Windows).
- **Security design:** CLI `src/package.blood` omits `.Net` capability → compile-time zero-network guarantee, verified by `tests/check_seal.sh`. Server exposes OpenAI & Anthropic APIs on `127.0.0.1:8080`.
- **Build prerequisites:** Blood 0.0.25, `nvcc` (CUDA Toolkit), C++ Build Tools + `clang` + `lld-link` + `xxd` (on Windows), or WSL2 CUDA build.
- **Role in DriftGuard AI:** Primary local fast-path backend behind an OpenAI-compatible gateway adapter for Research, Impact, Migration, and Review agents sharing the same repo/docs prefix!

### 1.5 AI Gateway — `krishhgg/blood-gateway`
- **URL:** https://github.com/krishhgg/blood-gateway
- **Features:** Native Blood binary (`app/gateway`, `bench/proxy_spike`), sub-millisecond proxying, multi-provider failover, streaming SSE, observability & eval hooks, zero Python/Node overhead. Built on early toolchain (`0.0.23+`).
- **Role in DriftGuard AI:** Conceptual blueprint & optional native proxy routing between local `llama.blood` (fast/free shared-prefix path) and hosted OpenRouter coding models (hard-patch fallback).

---

## Relations to Other Modules
- `blood-browser` → feeds clean Markdown into **Module 04 (Hybrid RAG)** ingestion.
- `BloodDB` → stores chunks, `f32` vectors, directed edges, **and** historical snapshots for **Module 04 (VersionRAG)** & **Module 06 (Migration Time Machine)**.
- `llama.blood` → executes shared-prefix multi-agent prompts from **Module 05 (LangGraph / FSM agents)**, conceptually mirroring **SGLang RadixAttention** (`arXiv:2312.07104`).
- `blood-gateway` → enforces failover, budgets, and telemetry linking **Module 05** to **Module 07 (LLMOps)**.
