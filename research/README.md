# DriftGuard AI — Research Archive & Module Knowledge Base

> Saved locally in `Elips/research/` on 2026-12-31. Every paper, arXiv ID, GitHub repo, API endpoint, and benchmark below was gathered via live web search and direct `blood-browser` inspection of primary repositories.

## Target Machine Profile (Verified Locally)

| Component | Detected Spec | Engineering Implication |
|---|---|---|
| **GPU** | NVIDIA GeForce RTX 4050 Laptop (6,141 MiB VRAM, Driver 581.57, Ada `sm_89`) | Great for `Q4_0`/`Q4_K` 3B models & local embeddings; `llama.blood` targets `sm_80`/`sm_89`/`sm_90`. |
| **CPU** | AMD Ryzen 7 7735HS (8 Cores / 16 Logical) | Strong for parallel AST parsing, BM25, `pytest`, and Blood builds. |
| **RAM** | 15.3 GB total (~2.0 GB free at check time) | **Critical constraint:** avoid heavy Chromium, Docker stacks, or simultaneous large models. Favor Blood native tools (`blood-browser` ~29 MB RAM, `BloodDB` single file, `llama.blood`). |
| **Disk (C:)** | 36.5 GB free | Keep dependencies lean; use `uv` and small GGUF models. |
| **Windows Tools** | Python 3.11.0, `uv`, Node.js, Cargo, MinGW `gcc`, Git, Docker Desktop | Fast Python orchestration on Windows or WSL2. |
| **WSL2 Ubuntu** | `blood 0.0.28`, `blood-browser-0.1.10` (27.6 MB), `uv`, `python3.11`, RTX 4050 CUDA visible | **Huge win:** Blood toolchain + `blood-browser-0.1.10` are already pre-installed in WSL2 Ubuntu! |

## Archive Map

| File | Scope | Key References |
|---|---|---|
| [01-blood-stack.md](01-blood-stack.md) | `anomalyco/blood`, `blood-browser`, `BloodDB v0.9.0`, `llama.blood`, `blood-gateway`, `bsqlite` | Primary GitHub repos, exact commits, benchmarks, Windows/WSL2 limits |
| [02-ast-libcst-code-analysis.md](02-ast-libcst-code-analysis.md) | Python `ast`, `LibCST`, `Griffe`, `Tree-sitter`, `bump-pydantic`, `RepoGraph`, Aider repo map | `arXiv:2410.14684`, `pydantic/bump-pydantic`, `Meta/LibCST`, `mkdocstrings/griffe` |
| [03-dependency-resolution-ecosystem.md](03-dependency-resolution-ecosystem.md) | `PubGrub`, `uv`, PyPI JSON API (PEP 503/691), GitHub Releases API, HTTPX 0.28 & Pydantic V2 breaking changes | `astral-sh/uv`, PEP 691, PyPI breaking changes, `encode/httpx` 0.28.0 |
| [04-version-aware-hybrid-rag.md](04-version-aware-hybrid-rag.md) | RRF (Cormack 2009), BM25 + dense (`bge`, `UniXcoder`), cross-encoder (`ms-marco-MiniLM`), `VersionRAG`, `TG-RAG`, `T-GRAG`, `STAR-RAG`, `BloodDB` vs `pgvector` | `arXiv:2510.08109`, `arXiv:2510.13590`, `arXiv:2508.01680`, `arXiv:2510.16715` |
| [05-multi-agent-orchestration-and-migration.md](05-multi-agent-orchestration-and-migration.md) | `SWE-agent`, `AutoCodeRover`, `Agentless`, `RepairAgent`, `SGLang RadixAttention`, LangGraph HITL & checkpointing, `llama.blood` shared-prefix decode | `arXiv:2405.15793`, `arXiv:2404.05427`, `arXiv:2407.01489`, `arXiv:2403.17134`, `arXiv:2312.07104` |
| [06-benchmarks-eval-and-time-machine.md](06-benchmarks-eval-and-time-machine.md) | `PyMigBench`, `MigrateLib`, `MigrationBench`, `Poly-MigrationBench`, `LiveCodeBench`, `Ragas`, `ARES`, `DeepEval` | `arXiv:2504.13272`, `arXiv:2510.08810`, `arXiv:2505.09569`, `arXiv:2408.16151`, `arXiv:2403.07974`, `arXiv:2309.15217`, `arXiv:2311.09476` |
| [07-sandboxing-security-and-llmops.md](07-sandboxing-security-and-llmops.md) | Firecracker/E2B, gVisor, `BIPIA`, `SecAlign`, `Meta-SecAlign`, Gitleaks, Presidio, Langfuse + OpenTelemetry GenAI semantic conventions | `arXiv:2312.14197`, `arXiv:2410.05451`, `arXiv:2507.02735`, OTel `gen_ai.*` |
| [08-module-relations-and-synthesis.md](08-module-relations-and-synthesis.md) | Cross-module dependency graph, data contracts, latency budget, key design decisions & DriftBench ablation plan | End-to-end architecture synthesis |
| [09-owasp-llm-agentic-risks.md](09-owasp-llm-agentic-risks.md) | OWASP LLM Top 10 (2025) & Agentic risks, slopsquatting, `PoisonedRAG`/`CodePoisonRAG`, CWE gates | Threat modeling & security controls |
| [10-optimization-and-hardening-roadmap.md](10-optimization-and-hardening-roadmap.md) | v0.7 roadmap: IP-pinned `httpx` SSRF fix, AST bypasses (`CVE-2025-63603`), gVisor/Firecracker/Bubblewrap, code-distilled `Model2Vec`, `LanceDB`/`USearch`, `GritQL`+`LibCST`, multi-agent split | Verified 2026-12-31 optimization & security research |

## Reading Order for Fast Onboarding
1. Start with `08-module-relations-and-synthesis.md` for the big picture.
2. Read `01-blood-stack.md` + `04-version-aware-hybrid-rag.md` to understand the speed & version-lineage advantages.
3. Read `02-ast-libcst-code-analysis.md` + `05-multi-agent-orchestration-and-migration.md` for why deterministic-first (`Agentless` + `AutoCodeRover` + `LibCST`) beats naive agent loops.
4. Read `06-benchmarks-eval-and-time-machine.md` + `07-sandboxing-security-and-llmops.md` for rigorous eval and safety.
