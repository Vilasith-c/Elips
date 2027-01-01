# Module 06 — Benchmarks, Evaluation Harnesses & Migration Time Machine

## Why This Module Is the Portfolio Differentiator
Most portfolio AI projects show cherry-picked screenshots. Building a **reproducible historical migration benchmark (`DriftBench`) + ablation suite (A→F)** proves production AI engineering rigor.

---

## Closest Academic Benchmarks & Migration Studies

### 6.1 `PyMigBench` & Empirical Python Library Migration Study
- **Repo:** https://github.com/ualberta-smr/PyMigBench
- **Papers:**
  - *PyMigBench: A Benchmark for Python Library Migration* (MSR)
  - *Characterizing Python Library Migrations* (FSE)
  - *An Empirical Study of Python Library Migration Using Large Language Models* ([`arXiv:2504.13272`](https://arxiv.org/abs/2504.13272), Apr 2025)
- **Relevance:** Real GitHub-mined Python library migration commits (e.g., `retrying → tenacity`) + LLM evaluation across Llama/GPT families.

### 6.2 `MigrateLib` (End-to-End Python Library Migration)
- **arXiv:** [`arXiv:2510.08810`](https://arxiv.org/abs/2510.08810) (Oct 2025) · **Repo:** https://github.com/sanadlab/MigrateLib
- **Key idea:** Combines **static analysis + LLMs + dynamic unit-test execution** end-to-end (plus `MigMate` VS Code HITL extension). Closely validates DriftGuard's architecture!

### 6.3 `MigrationBench` & `Poly-MigrationBench` (Amazon Science)
- **arXiv:** [`arXiv:2505.09569`](https://arxiv.org/abs/2505.09569) (May 2025) · **Repo:** https://github.com/amazon-science/MigrationBench
- **Key ideas:**
  - Repository-level migration benchmark (originally Java 8 → 17/21, extended via **Poly-MigrationBench** to **Python 3.13**, Node.js, .NET).
  - **SD-Feedback** (syntactic + semantic feedback loop) validates functional equivalence beyond mere compilation.
- **SQLAlchemy async migration:** *Automatic Library Migration Using LLMs: First Results* ([`arXiv:2408.16151`](https://arxiv.org/abs/2408.16151), ESEM) — tests Zero-Shot / One-Shot / CoT on Python API upgrades.

---

## Preventing Data Contamination & Gaming

### `LiveCodeBench` — *Holistic & Contamination-Free Evaluation*
- **arXiv:** [`arXiv:2403.07974`](https://arxiv.org/abs/2403.07974) (Jain et al., 2024)
- **Critical lesson for DriftGuard's Migration Time Machine:**
  - Frontier LLMs have already trained on older public PRs (like HTTPX 0.27→0.28 and Pydantic V1→V2).
  - **Mandatory safeguards to disclose honestly in benchmarks:**
    1. **Freeze documentation by `published_at <= pr_timestamp`** (use `BloodDB` snapshot or `as_of_date` filter).
    2. **Hold out ground-truth developer patch** completely from retrieval.
    3. **Include synthetic/private mutation cases** & freshly released package versions post-model-cutoff.
    4. **Report test-execution pass rate** as primary ground truth—LLM-as-judge is strictly secondary.

---

## RAG Evaluation Frameworks & Metrics

### 6.4 `Ragas`
- **arXiv:** [`arXiv:2309.15217`](https://arxiv.org/abs/2309.15217) (Es et al., 2023)
- Reference-free evaluation metrics: **Faithfulness** (claims verified against context), **Answer Relevance**, **Context Precision/Recall**.

### 6.5 `ARES`
- **arXiv:** [`arXiv:2311.09476`](https://arxiv.org/abs/2311.09476) (Saad-Falcon et al., 2023)
- Uses **Prediction-Powered Inference (PPI)** with lightweight fine-tuned judges + small human-labeled validation set to produce **statistically calibrated confidence intervals**—fixes naive LLM-as-judge bias.

### 6.6 `DeepEval`
- Unit-test-style RAG/agent evaluation tightly integrated with `pytest` CI gates (`FaithfulnessMetric`, regression checks).

---

## DriftBench Ablation Matrix (Implemented in Our Harness)

| Run | Architecture | What It Isolates |
|---|---|---|
| **A** | No-RAG Baseline (repo snippet only) | Parametric LLM memory alone (exposes version confusion!) |
| **B** | Dense-only Vector RAG | Pure semantic similarity (still vulnerable to exact API misses) |
| **C** | Lexical BM25 Only | Exact API matching without semantic recall |
| **D** | Hybrid (BM25 + Dense) + **RRF (k=60)** | Value of rank fusion |
| **E** | **Version-Aware Hybrid RAG + Lineage Filtering + Rerank** | Impact of `VersionRAG` temporal/version isolation + graph expansion |
| **F** | Full DriftGuard Pipeline (**Deterministic AST/LibCST + VersionRAG + Validation + Bounded Retry**) | End-to-end gain vs cost, latency, and patch pass rate |

**Core metrics tracked per run:**
- Retrieval: `Recall@5`, `Precision@5`, `MRR`, `NDCG@10`
- Localization: `Affected-File Recall`, `Breaking-Change F1`
- Generation & Execution: `Citation Groundedness`, `AST Validity`, `Test Pass Rate (before/after codemod/after repair)`, `Latency (ms)`, `Prefix-Cache Reuse %`, `Estimated Token Cost ($)`
