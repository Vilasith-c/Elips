<div align="center">

# DriftGuard AI (Elips)

**Deterministic-first Python dependency migration engine with version-aware hybrid RAG, scope-aware LibCST codemods, and `$0` local-first execution.**

[![Version](https://img.shields.io/badge/version-2.0.0-0969da?style=flat-square)](https://github.com/Vilasith-c/Elips/releases/tag/v2.0.0)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Tests](https://img.shields.io/badge/pytest-133%20passing-2da44e?style=flat-square)](tests/)
[![Cost](https://img.shields.io/badge/default%20LLM%20cost-%240%20free--only-6f42c1?style=flat-square)](src/driftguard/gateway/router.py)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)](https://opensource.org/licenses/MIT)

[Quick Start](#quick-start) · [Architecture](#architecture) · [Usage](#usage) · [Benchmarks](#benchmarks) · [Security](#security--isolation) · [Limitations](#known-limitations)

</div>

---

DriftGuard AI investigates breaking Python dependency upgrades, identifies affected symbols across your repository, retrieves version-filtered release notes and migration docs, generates comment-preserving LibCST patches, and validates them in an isolated sandbox before human review. It is designed for Python engineers who want **repeatable, inspectable migrations without paying for blind whole-file LLM rewrites**.

## Table of Contents

- [What's New in v2.0.0](#whats-new-in-v200)
- [Supported Libraries](#supported-libraries)
- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Usage](#usage)
- [Benchmarks](#benchmarks)
- [Security & Isolation](#security--isolation)
- [Known Limitations](#known-limitations)
- [Project Layout](#project-layout)
- [Contributing & Verification](#contributing--verification)
- [Maintainers & License](#maintainers--license)

## What's New in v2.0.0

- **Scope-Aware LibCST Engine (`scoped.py`):** Replaced broad name matching with import/binding/inheritance resolution, shared `PreparedMigration` plan reuse (cuts rewrite time dramatically inside workflow runs), and support for unambiguous `@property` / `@cached_property` receivers on `RootModel` migrations.
- **FastAPI App-Factory Support:** Refactored `FastAPITransformer` to convert `@app.on_event("startup" / "shutdown")` inside factory functions (e.g., `def create_app():`) as well as module scope.
- **Detector / Codemod Parity:** Fixed detection gaps for `sqlalchemy.orm.declarative_base` and `iterrows()` helper functions calling `.iteritems()`.
- **Secret-Redacting Free-Only Gateway:** `InferenceGateway.complete()` now independently redacts **both** `shared_prefix` and `task_suffix` before sending prompts to `llama.blood` or OpenRouter, and defaults to `openrouter/free` (`allow_paid_models=False`).
- **Docker No-Fallback Hardening:** Requesting Docker isolation (`use_docker_sandbox=True`) refuses host execution if Docker is absent and runs containers with `--network none --security-opt no-new-privileges --cap-drop ALL --pids-limit 64 --memory 512m`.
- **Corpus Label Guard:** Added `validate_doc_package_label()` to reject mislabeled ingestion URLs (e.g., `alembic` tagged onto `docs.sqlalchemy.org`).
- **Reproducible Real-World PR Suite & Reports:** Added an 18-PR GitHub migration harness and full audit reports in [benchmarks/](benchmarks/) with explicit contamination, harness-bug, and container-isolation disclosures.

## Supported Libraries

| Library | Upgrade Scope | Notes |
|---|---|---|
| **Pydantic** | `1.10 → 2.x` | `.dict()`, `.json()`, `.parse_obj()`, `.parse_raw()`, `.schema()`, `.construct()`, `.from_orm()`, `class Config → ConfigDict`, `@validator` / `@root_validator`, `each_item=True`, `Field(regex= / const=)`, `RootModel` (incl. `@property` `self.__root__`), `__fields__` |
| **HTTPX** | `0.27 → 0.28` | `app=` → `transport=ASGITransport(app=...)`, `proxies=` → `proxy=`, compact JSON test repair |
| **FastAPI** | `0.90 → 0.115+` | `@app.on_event("startup"/"shutdown") → lifespan` (module & factory functions), `Query/Path/Body/Header/Cookie(regex= → pattern=)` |
| **NumPy** | `1.23 → 2.x` | Removed aliases (`np.float_`, `np.Inf`, `np.NaN`, `np.product`, `np.unicode_`, `np.string_`, `np.row_stack`, etc.), builtin scalar aliases, `np.cast[dtype](x)`, `arr.ptp()`, `np.NINF`/`PINF` |
| **Pandas** | `1.5 → 2.x` | `.iteritems() → .items()`; detects `.append()` for manual review |
| **SQLAlchemy** | `1.4 → 2.0` | `declarative_base()` (`ext.declarative` & `orm`) → `DeclarativeBase`, simple `session.query(Model).all()/.first()` → `session.scalars(select(Model))...` |
| **LangChain** | `0.1 → 0.3` | `ChatOpenAI` import move to `langchain_openai`; detects legacy `.run()` for review |

## Architecture

```mermaid
flowchart LR
    Repo["Target Python Repo"] --> AST["AST Parser & RepoGraph"]
    Docs["PyPI / Releases / Docs<br/>(blood-browser or httpx)"] --> Guard["Label + Prompt-Injection<br/>Guard"]
    Guard --> Store["Versioned Store<br/>(SQLite FTS5 / BloodDB)"]
    AST --> Rules["Scoped LibCST<br/>Detector & Planner"]
    Store --> RAG["Version-Aware Hybrid RAG<br/>(BM25F + int8 Vectors + Gate)"]
    Rules --> Patch["LibCST Codemods<br/>(+ optional free LLM fallback)"]
    RAG --> Patch
    Patch --> Sec["AST + Regex CWE Gate<br/>& Secret Redaction"]
    Sec --> Sbx["Isolated Sandbox<br/>(Docker --network none)"]
    Sbx --> Review["Human Approval<br/>(CLI / Web UI / MCP)"]
```

- Core design & module details: [ARCHITECTURE.md](ARCHITECTURE.md)
- Sourced literature, arXiv papers & threat models: [research/README.md](research/README.md)

## Quick Start

Requires **Python 3.11+** (tested on Windows 11, Python 3.11.15). Optional WSL2 adapters (`blood-browser-0.1.10`, `BloodDB v0.9.0`, `llama.blood`) degrade gracefully when absent.

```powershell
# 1. Install with uv (editable + dev tools)
uv venv --python 3.11 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"

# Optional: fast local retrieval embeddings (Model2Vec + bm25s, zero PyTorch)
uv pip install --python .venv\Scripts\python.exe -e ".[fast]"

# 2. Verify lint & test suite (no API keys required)
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m pytest -q

# 3. Check local stack & gateway health
.venv\Scripts\driftguard.exe health
```

For containerized deployment, a non-root [Dockerfile](Dockerfile) is included.

## Usage

All CLI subcommands implemented in [src/driftguard/cli.py](src/driftguard/cli.py):

```powershell
# Crawl a public doc page (uses WSL2 blood-browser or SSRF-guarded httpx fallback)
.venv\Scripts\driftguard.exe crawl https://www.python-httpx.org/

# Run migration analysis + patch proposal on a local repo or fixture
.venv\Scripts\driftguard.exe migrate --help

# Check dependency conflicts in requirements.txt / pyproject.toml
.venv\Scripts\driftguard.exe resolve pyproject.toml

# Griffe-style AST signature diff between two Python files
.venv\Scripts\driftguard.exe api-diff old_module.py new_module.py

# Run DriftBench retrieval ablations + end-to-end fixture suite
.venv\Scripts\driftguard.exe bench

# Start FastAPI backend + interactive dashboard at http://127.0.0.1:8000
.venv\Scripts\driftguard.exe serve

# Run zero-dependency JSON-RPC 2.0 stdio MCP server for editor/agent integration
.venv\Scripts\driftguard.exe mcp
```

**Environment flags** (all optional — zero keys needed for deterministic mode):

| Variable | Default | Purpose |
|---|---|---|
| `DRIFTGUARD_OPENROUTER_MODEL` | `openrouter/free` | Hosted fallback model (forced free unless paid opted in) |
| `DRIFTGUARD_ALLOW_PAID_MODELS` | `0` | Must be explicitly set to `1` to allow non-free models |
| `DRIFTGUARD_LLAMA_BLOOD_URL` | `http://127.0.0.1:8080/v1` | Optional local OpenAI-compatible `llama.blood` endpoint |
| `DRIFTGUARD_DOCKER_SANDBOX` | `0` | Set `1` to require Docker `--network none` isolation (no host fallback) |

## Benchmarks

> **Evaluation discipline:** Controlled fixture suites, RAG ablations, and real-world PR evaluations are reported separately below. **Do not conflate static AST/diff checks with runtime `pytest` verification.**

### 1. Real-World GitHub PR Benchmark — 18 Merged PRs (Static Analysis Only)

Full details: [benchmarks/real_world_report.md](benchmarks/real_world_report.md) · [benchmarks/failure_analysis.md](benchmarks/failure_analysis.md) · [benchmarks/performance_comparison.md](benchmarks/performance_comparison.md) · [benchmarks/repository_manifest.json](benchmarks/repository_manifest.json) · [benchmarks/real_world_results.json](benchmarks/real_world_results.json).

- **Corpus:** 18 verified merged public GitHub PRs (`pydantic: 4`, `fastapi: 4`, `numpy: 4`, `httpx: 2`, `pandas: 2`, `sqlalchemy: 2`; `httpx` stopped at `2/4` under unauthenticated search limits).
- **Important disclosures:**
  - **External `pytest` suites did NOT run:** Docker Desktop's Linux engine was stopped (`blocked_docker_daemon_stopped`). `0/18` "incorrect edits" checks **AST validity and untouched context files only** — not runtime correctness.
  - **The `frozen` split (`0.737` F1) is contaminated:** `paruff/Media-Refinery#34` (`frozen`) used `from sqlalchemy.orm import declarative_base`, which Cycle 1 added to `api_rules.py` (`TP=0 → 1`, pushing F1 from `0.667 → 0.737`). Treat the 18-PR numbers as **development evidence**, not proof of unseen generalization.

| Metric | Baseline (18 PRs) | Cycle 1 (18 PRs) | Notes |
|---|---:|---:|---|
| `matched_clean` | 10/18 (55.6%) | **11/18 (61.1%)** | `fastapi` 4/4, `httpx` 2/2, `sqlalchemy` 2/2, `numpy` 3/4 |
| Detection Precision / Recall / F1 | `1.000 / 0.630 / 0.773` | **`1.000 / 0.704 / 0.826`** | Contaminated `frozen` split noted above |
| Legacy Lines Migrated | `57/83` (68.7%) | **`58/83` (69.9%)** | Remaining gaps include shims, comments, & `np.bool = ...` stores |
| Target Tokens Matched | `18/28` (64.3%) | **`20/28` (71.4%)** | `dev`: `11/11`, `frozen` *(contaminated)*: `9/17` |
| AST Valid / Static Warning-Free | `100% / 94.4%` | **`100% / 94.4%`** | Static Ruff checks only (no runtime tests) |
| API Calls / Tokens / Cost | `0 / 0 / $0.00` | **`0 / 0 / $0.00`** | 100% deterministic local pass |

**Corrected Specialist Tool Comparison (Same 18 Real PRs, Same Throttled Host):**

| Family | Specialist Tool | DriftGuard | Specialist | Takeaway |
|---|---|---:|---:|---|
| **Pydantic (4 PRs)** | `bump-pydantic==0.8.0` (`cwd=work`, `.`, 120 s timeout) | `24/42` lines (`3/11` tokens), `24.3 s` | `24/42` lines (`3/11` tokens), `235.3 s` | **Exact accuracy tie**; DriftGuard ~9.7× faster *(fixes earlier harness-bug report of `0/42`)* |
| **NumPy (4 PRs)** | `ruff NPY001,NPY201 --fix --unsafe-fixes` | `17/20` lines (`3/3` tokens), `56.9 s` | **`18/20` lines** (`3/3` tokens), **`6.2 s`** | **Ruff is 9.1× faster** and +1 line |

*(Latency note: during the isolated rerun, both DriftGuard and independent Rust binary `ruff` slowed 2.1–3.5× vs. earlier runs due to host CPU load/throttling — compare timings only within the same run state.)*

### 2. Controlled Codemod Regression Suites (Dev Scores — Not Production Accuracy)

| Suite | Result | Report |
|---|---|---|
| **52-fixture `compare_codemods.py`** (vs. `np 1.23.5/pyd 1.10.24` → `2.4.6/2.14.4`) | **`43/43` clean, `9/9` controls untouched** (specialists: `38/43`, `24/43` clean) | [compare_codemods.md](benchmarks/compare_codemods.md) |
| **99-fixture `limits_cycle.py`** | **`99/99` match, `97/99` clean**; 52-file median `1,965 ms → 761 ms` (`-61.3%`) via plan reuse | [limits_cycle.md](benchmarks/limits_cycle.md) |
| **24-probe `frozen_holdout.py`** *(now a dev score after `roots_property` fix)* | **`15/24` match, `13/24` clean** (up from `14/24` / `12/24`) | [frozen_holdout.md](benchmarks/frozen_holdout.md) |

### 3. Version-Aware Hybrid RAG — `13,260` Clean Real Chunks (`27` Ecosystems, `145` Queries)

Data: [benchmarks/v7_adaptive_fusion_loop2.json](benchmarks/v7_adaptive_fusion_loop2.json) · [benchmarks/v8_sensitivity_and_rerank.json](benchmarks/v8_sensitivity_and_rerank.json) · [benchmarks/v6_scale_ablation.json](benchmarks/v6_scale_ablation.json).

- **Default (`Model2Vec potion-retrieval-32M` + `int8` + `BM25F` + `adaptive_cov_z_gate`):** `orig_25` **`0.880 R@5 / 0.781 MRR`**, `hard_12` **`0.750 / 0.544`**, `blind_kw_60` **`0.983 / 0.927`**, `blind_masked_60` **`0.967 / 0.860`** → 4-slice mean **`0.8950 R@5 / 0.7781 MRR`** at **`13.3 ms P95`** and **`0.000`** stale lineage.
- **With optional Stage-2 ONNX rerank (`k=10`, `alpha=0.50`):** 4-slice mean **`0.9033 R@5 / 0.8026 MRR`** (`blind_kw_60 = 1.000 / 0.987`, `blind_masked_60 = 0.983 / 0.908`, `0.000` stale lineage).
- **`int8` vector quantization:** **3.96× smaller** than float32; content-hash FTS5 incremental re-ingest **36.4 ms** on 2,346 chunks.
- **Local `BloodDB v0.9.0` (`10k × 768-d`, WSL2):** `32.80 ms p95` exact cosine (incl. CLI spawn) vs. `574.71 ms` SQLite pure-Python scan ([benchmarks/scale_10k_768d.json](benchmarks/scale_10k_768d.json)).

## Security & Isolation

Full audit: [benchmarks/security_report.md](benchmarks/security_report.md) · historical report: [security_best_practices_report.md](security_best_practices_report.md).

- **Secret redaction:** Both `shared_prefix` and `task_suffix` pass through `redact_secrets()` before external calls (`llama.blood` and OpenRouter). Verified via mocked regression tests in [tests/test_phase2_security_and_fixes.py](tests/test_phase2_security_and_fixes.py).
- **Prompt-injection defense:** External docs are scanned for `BIPIA`/`SecAlign`-style patterns and wrapped in `<untrusted_doc>` delimiters.
- **Pre-execution patch gate:** AST + regex checks flag newly introduced `eval`/`exec`/`os.system`/`shell=True`/`verify=False`/`pickle`/`yaml.load` calls and dunder traversals.
- **Outbound SSRF guard:** Validates resolved IPs per redirect hop with bounded body caps.
- **Automated scan results (2027-01-01):**
  - `gitleaks detect --no-git`: **0 leaks** (1.49 MB)
  - `ruff check --select S src`: **All checks passed**
  - `bandit -r src` (6,549 LOC): **0 High, 0 Medium, 11 Low** (explicit argv `subprocess` calls)
  - `pip-audit`: **1 finding** — `pillow 13.0.0` (`CVE-2026-137940`, no fix version yet; transitive only via optional `fastembed` `neural` extra)

> Keep the web dashboard bound to `127.0.0.1` for local use until the remaining multi-user hardening items in [benchmarks/security_report.md](benchmarks/security_report.md) are resolved.

## Known Limitations

- **Unseen generalization unproven on real repos:** Both `frozen_holdout.json` (`15/24`) and the 18-PR `frozen` split (`0.737` F1) have been touched by targeted fixes. Fresh, uninspected holdout PRs are required next.
- **Containerized `pytest` validation pending:** External repo test execution was blocked while Docker Desktop's engine was stopped.
- **Unsupported real-world Pydantic patterns:** Dynamic `create_model(...)`, `BaseConfig` inheritance, runtime `hasattr` shims, and behavior differences (`datetime` `Z` vs `+00:00`, `Decimal` JSON formatting) are skipped or flagged for review.
- **NumPy performance:** LibCST scope analysis is ~9× slower than Ruff on large multi-file NumPy repos; delegating pure NumPy alias rewrites to Ruff is a better production split.
- **Multi-user server hardening backlog:** XML-escaping `<untrusted_doc>` attributes & blocking `detect_new_imports()` in `workflow.py`, redacting `/api/health` paths & bounding params in `api/app.py`, and JSON-RPC payload bounds in `mcp_server.py`.

## Project Layout

```text
Elips/
├── src/driftguard/
│   ├── analysis/       # AST parser, RepoGraph, API rules, LibCST codemods, scoped.py
│   ├── agents/         # MigrationWorkflow FSM & Docker/temp pytest sandbox
│   ├── gateway/        # Prefix-ordered InferenceGateway (redaction + free-only default)
│   ├── ingestion/      # PyPI/GitHub metadata, blood-browser adapter, corpus label guard
│   ├── rag/            # SQLite FTS5 / BloodDB store, int8 vectors, BM25F + adaptive gate
│   ├── api/            # FastAPI backend + dark-mode static dashboard
│   ├── cli.py          # `driftguard` CLI entrypoint
│   └── mcp_server.py   # Zero-dependency JSON-RPC 2.0 stdio MCP server
├── benchmarks/         # Real-world 18-PR suite, RAG ablations, specialist comparisons & reports
├── research/           # Sourced papers, benchmarks & OWASP agentic risk archive
├── scripts/            # Corpus builders, PR miners & reproducible evaluation runners
├── tests/              # 133 unit, security & regression tests
├── ARCHITECTURE.md
└── Dockerfile
```

## Contributing & Verification

Before opening a pull request:

```powershell
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m ruff check --select S src
.venv\Scripts\python.exe -m pytest -q
gitleaks detect --source . --no-banner --redact --no-git
```

Always keep evaluation splits strictly separated from development fixtures and never commit `.env`, API tokens, `.driftguard/`, or local archive bundles (`.gitignore` excludes them).

## Maintainers & License

- **Maintainer:** [@Vilasith-c](https://github.com/Vilasith-c) · [github.com/Vilasith-c/Elips](https://github.com/Vilasith-c/Elips)
- **License:** MIT
