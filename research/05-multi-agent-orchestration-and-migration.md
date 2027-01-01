# Module 05 — Multi-Agent Orchestration, Program Repair & Prefix Caching

## Core Research Question
> *Do complex autonomous multi-agent loops actually beat structured, deterministic-first pipelines on code migration—and how do we keep them fast and cheap?*

---

## Foundational Agent & APR Papers (2024–2026)

### 5.1 `Agentless` — *Demystifying LLM-based Software Engineering Agents*
- **arXiv:** [`arXiv:2407.01489`](https://arxiv.org/abs/2407.01489) (Xia et al., 2024) · **Repo:** https://github.com/OpenAutoCoder/Agentless
- **Key finding:** A **simple, hierarchical 3-phase pipeline** (*Localization → Repair → Patch Validation*) matched or beat complex open-ended agent loops on SWE-bench Lite at a **fraction of the cost and latency**.
- **DriftGuard takeaway:** **Do NOT give agents unconstrained bash loops.** Use a bounded, deterministic-first workflow:
  1. Deterministic Research + VersionRAG retrieval
  2. Deterministic AST/RepoGraph impact localization
  3. Deterministic LibCST codemod pass → LLM patch generation for residuals only
  4. Ephemeral `pytest` validation → bounded Review/Repair (max 2–3 retries) → Human Approval.

### 5.2 `AutoCodeRover` — *Autonomous Program Improvement*
- **arXiv:** [`arXiv:2404.05427`](https://arxiv.org/abs/2404.05427) (Zhang et al., 2024)
- **Key idea:** Structure-aware code search over **AST classes/methods** combined with spectrum-based fault localization outperforms flat grep/file dumps.
- **DriftGuard takeaway:** Give the Impact & Review agents AST/symbol-level tools rather than raw file dumping.

### 5.3 `SWE-agent` — *Agent-Computer Interfaces (ACI)*
- **arXiv:** [`arXiv:2405.15793`](https://arxiv.org/abs/2405.15793) (Yang et al., NeurIPS 2024)
- **Key idea:** Tool output design matters enormously—custom syntax-checked edit commands, bounded viewport windows, and explicit diff feedback dramatically raise edit success rates.
- **DriftGuard takeaway:** Validate every LLM-generated patch with `ast.parse()` / `LibCST` syntax checks and unified diff verification *before* running `pytest`.

### 5.4 `RepairAgent` — *Autonomous FSM-Based Program Repair*
- **arXiv:** [`arXiv:2403.17134`](https://arxiv.org/abs/2403.17134) (Bouzenia et al., 2024)
- **Key idea:** Models repair as a **Finite State Machine (FSM)** restricting which tools are legal in each state (gather fault info → gather repair ingredients → generate fix → validate).
- **DriftGuard takeaway:** Directly maps to **LangGraph** conditional edges & state transitions with explicit retry ceilings and escalation to human review when evidence is insufficient.

### 5.5 Follow-Up Research (2025–2026)
- *AutoCodeSherpa* (symbolic/property-based patch filtering) and *Beyond Linear Exploration: Tree-Guided Code Retrieval for APR* (2025/2026).
- *Understanding Automated Program Repair Agents Through the Lens of Traceability* (May 2026) — compares SWE-agent, AutoCodeRover, Agentless, and RepairAgent on multi-file edits.

---

## Latency Breakthrough: Shared-Prefix KV Caching (`SGLang` ↔ `llama.blood`)

### `SGLang` — *Efficient Execution of Structured Language Model Programs*
- **arXiv:** [`arXiv:2312.07104`](https://arxiv.org/abs/2312.07104) (Zheng et al., 2023/2024)
- **Key idea:** **RadixAttention** automatically caches and shares KV-cache prefixes across multi-turn agent calls, branching searches, and structured JSON generation in a radix tree.
- **How `llama.blood` (Module 01) brings this to a single laptop GPU:**
  - Same core insight implemented in bare-metal CUDA kernels: pack up to **8 agents per GPU thread group** reading the shared repo+docs KV prefix **once** per decode step.
  - **Prompt design rule for DriftGuard AI:** Always put **static shared context FIRST** (`system rules → repo map → retrieved versioned migration docs`) and put **agent-specific task/patch/test-failure suffix LAST**. Changing one word at the top invalidates the entire KV prefix cache!

---

## LangGraph Checkpointing & Human-in-the-Loop (HITL)
- Persist workflow state at every node transition (especially before applying patches or after max retries).
- `interrupt` / pause before `apply_patch` so a developer inspects: diff + cited doc excerpts + test results + unresolved uncertainty.
- Keep checkpoints lightweight (JSON state + branch ID in `BloodDB`/SQLite; Postgres checkpointer in prod).

---

## Relations to Other Modules
- Consumes exact affected symbols from **Module 02** & conflict graph from **Module 03**.
- Queries **Module 04 (VersionRAG)** with `(pkg, current_ver, target_ver, as_of_date)`.
- Routes inference through **Module 01 (`llama.blood` / `blood-gateway`)** with prefix-ordered prompts for maximum KV-cache hits.
- Sends candidate patches to **Module 07 (Sandboxed `pytest`)** and emits structured traces for **Module 06/07 (Evals & Langfuse/OTel)**.
