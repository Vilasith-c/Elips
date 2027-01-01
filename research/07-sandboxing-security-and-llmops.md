# Module 07 — Sandboxing, Prompt-Injection Defense, Secret Redaction & LLMOps

## Threat Model for Dependency Migration Tools
DriftGuard processes **three untrusted surfaces**:
1. External release notes, changelogs, docs, and GitHub issues → **Indirect Prompt Injection (IPI)**.
2. User repository source code & `.env`/config files → **Secret exfiltration** to hosted LLMs.
3. Generated patches + repository `pytest` suites → **Arbitrary code execution (ACE)**.

---

## 7.1 Execution Sandboxing Tiers

| Backend | Isolation Boundary | Performance / Local Fit | Best Use |
|---|---|---|---|
| **Restricted subprocess (MVP / curated fixtures only)** | OS user, temp dir, scrubbed env (`env={PATH,...}`), strict timeout, memory limit | Instant, zero RAM overhead on 15 GB laptop | Curated/trusted `DriftBench` fixtures & local dev |
| **Docker (`--network none`, `--read-only`, `--cap-drop ALL`, `--pids-limit`, mem/CPU caps)** | Linux namespaces + cgroups + seccomp | Good on WSL2/Linux; moderate RAM | Semi-trusted repos in local/CI |
| **`gVisor` (`runsc` / `systrap`)** | User-space application kernel (`Sentry`) intercepting syscalls | ~20–30% I/O overhead; no KVM needed | Cloud containers running untrusted tests |
| **`Firecracker` MicroVMs / `E2B`** | Hardware-virtualized KVM microVM with dedicated guest kernel | Fastest secure cloud boundary (~ms snapshot boot), needs KVM | Production SaaS arbitrary user repos |

**Rule:** Never execute arbitrary uploaded repo tests directly on host without network-off container/microVM isolation.

---

## 7.2 Indirect Prompt Injection Research

### `BIPIA` — *Benchmarking & Defending Against Indirect Prompt Injection*
- **arXiv:** [`arXiv:2312.14197`](https://arxiv.org/abs/2312.14197) (Yi et al., Microsoft, Dec 2023) · **Repo:** https://github.com/microsoft/BIPIA
- Demonstrates standard instruction-tuned LLMs routinely follow hidden directives inside external retrieved text (docs/webpages/emails).

### `SecAlign` & `Meta-SecAlign` — Preference-Optimized Defenses
- **`SecAlign`:** [`arXiv:2410.05451`](https://arxiv.org/abs/2410.05451) (Chen et al., Oct 2024)
- **`Meta-SecAlign`:** [`arXiv:2507.02735`](https://arxiv.org/abs/2507.02735) (July 2025)
- Trains LLMs via preference optimization (DPO variants) so untrusted data segments cannot override system/user instructions.

**Practical defense-in-depth in DriftGuard AI:**
1. **Structural data-plane separation:** Wrap retrieved docs/changelogs in explicit untrusted delimiters with provenance tags (`<untrusted_doc source="..." version="...">`).
2. **Regex/heuristic sanitizer:** Detect & flag imperative override patterns (*"ignore previous instructions"*, *"exfiltrate"*, *"curl "*, *"os.system"*, *"subprocess"*) inside ingested chunks before LLM prompts.
3. **Declarative tool-policy enforcement:** Migration Agent outputs **structured diffs only** (no free-form shell execution!). Human approval gates patch application.

---

## 7.3 Secret Detection & Redaction Before External Inference
- Production tools: **Gitleaks** (regex + entropy rules for git secrets), **Microsoft Presidio** (PII/entity redaction SDK).
- DriftGuard pre-flight gate: Scan every code snippet before leaving localhost (to OpenRouter or trace logs) for AWS keys (`AKIA...`), GitHub tokens (`ghp_...`, `github_pat_...`), OpenAI/Anthropic/Google keys (`sk-...`, `AIza...`), bearer JWTs, private key blocks (`-----BEGIN ... PRIVATE KEY-----`), DB URLs with passwords, and high-entropy assignments—replacing matches with `[REDACTED:<TYPE>]`.

---

## 7.4 Observability & LLMOps

### `Langfuse` + **OpenTelemetry GenAI Semantic Conventions (`gen_ai.*`)**
- **Standard:** OpenTelemetry `gen_ai.*` attributes (`gen_ai.system`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons`).
- **Langfuse OTLP endpoint:** `/api/public/otel` ingests standard OTel spans directly—zero vendor lock-in!
- **Lightweight local implementation in DriftGuard AI:** Emit **OTel `gen_ai.*`-compatible JSONL trace spans** locally (works with zero Docker RAM overhead!) and provide a clean toggle to export to Langfuse/OTLP collector when running full stack.
- **CI/CD Eval Gate:** Block merges/releases when `Recall@5`, `Breaking-Change F1`, `Citation Groundedness`, or `Test Pass Rate` regress beyond threshold vs baseline run.
