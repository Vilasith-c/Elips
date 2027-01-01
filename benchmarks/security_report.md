# DriftGuard AI (Elips) — Security Assessment Report

> **Date:** 2027-01-01  
> **Scope:** Current local working tree (`src/driftguard/`, `tests/`, `scripts/`, `.gitignore`, `.venv`)  
> **Live LLM calls:** Disabled during baseline and verification (`DRIFTGUARD_ALLOW_PAID_MODELS=0`)

---

## 1. Automated Security Scan Results (Baseline vs. Final)

| Scanner | Baseline (Phase 1) | Final (Post-Phase 5) | Exit |
|---|---|---|---|
| **Gitleaks** (`--no-git --redact`) | 1.14 MB scanned — **0 leaks found** | 1.49 MB scanned in 973 ms — **0 leaks found** | `0` |
| **Ruff (`--select S src`)** | **All checks passed** | **All checks passed** | `0` |
| **Bandit** (`src`, 6,549 LOC) | **0 High, 0 Medium, 11 Low** (`B404`: 3, `B603`: 8) | **0 High, 0 Medium, 11 Low** (`B404`: 3, `B603`: 8) | `1` (Low only) |
| **pip-audit** (`.venv\Lib\site-packages`) | **1 finding:** `pillow 13.0.0` (`CVE-2026-137940`, no fix version) | Unchanged (dependencies not modified) | `1` |

*Notes:*
- `pillow 13.0.0` is pulled in transitively by optional `fastembed` (`neural` extra), **not** core DriftGuard or `.[fast]`. No patched version was available on PyPI at audit time.
- All 11 Bandit Low findings are explicit `subprocess` imports/calls in `agents/sandbox.py`, `ingestion/blood_browser.py`, and `rag/blooddb_adapter.py` (using argv lists, no `shell=True`, resolved executables, and scrubbed env in `sandbox.py`).

---

## 2. Security Fixes Applied & Verified in Phase 2

1. **HIGH — Unredacted prompt egress in [router.py](../src/driftguard/gateway/router.py) (FIXED):**
   - *Before:* `complete()` ran `redact_secrets()` on a concatenated `raw_prompt` for token estimation/telemetry only, then posted **raw** `shared_prefix` and `task_suffix` to `llama.blood` and OpenRouter.
   - *After:* `complete()` now runs `redact_secrets()` separately on **both** `shared_prefix` and `task_suffix`, sends only `safe_prefix` / `safe_suffix` to both backends, sums `total_redacted`, and computes `in_toks` from redacted lengths.
   - *Regression tests:* [test_phase2_security_and_fixes.py](../tests/test_phase2_security_and_fixes.py) verifies via mocked `httpx.Client` that dynamically constructed fake GitHub and OpenAI tokens cannot leave through **either** prompt component on **either** `openrouter` or `llama_blood` (and cost stays `$0.00`).
2. **Free-only OpenRouter safeguard preserved ([test_free_models.py](../tests/test_free_models.py)):**
   - `allow_paid_models=False` remains default; non-free models are coerced to `openrouter/free` with `estimated_cost_usd=0.0`.
3. **Ingestion label poisoning guard ([corpus.py](../src/driftguard/ingestion/corpus.py), [expand_scale_corpus.py](../scripts/expand_scale_corpus.py)):**
   - Added `validate_doc_package_label()` to reject package/URL mismatches (e.g., `alembic` tagged onto `docs.sqlalchemy.org/en/20/changelog/changelog_20.html`). Verified `.driftguard/scale_corpus/chunks.jsonl` currently holds `13,260` chunks with **`0` mislabeled entries** (`benchmarks/scale_corpus_stats.json` reflects an older pre-cleanup snapshot of `13,876` rows).
4. **`.gitignore` hardening ([.gitignore](../.gitignore)):**
   - Added/restored exclusions for archives (`*.zip`, `*.tar.gz`, `*.tgz`, `*.7z`), SQLite journals (`*.sqlite-shm`, `*.sqlite-wal`, `*.db-shm`, `*.db-wal`), `kaggle.json`, and local multi-agent config directories (`.agents/`, `.claude/`, `.codex/`, `.roo/`, `.roomodes`, `.board/`, `AGENTS.md`, `CLAUDE.md`, `scripts/run_coagents.py`). Confirmed via `git check-ignore -v` on `Elips-2027-01-01.zip`, `.env`, `.venv/.env`, `kaggle.json`, and `.driftguard/knowledge.sqlite-wal`.

---

## 3. Container Isolation Status & External Code Policy

- **Docker Desktop CLI:** Installed (`docker_cli=True`).
- **Docker Engine Daemon:** **Stopped** (`//./pipe/dockerDesktopLinuxEngine` unavailable).
- **Policy enforced:** Zero untrusted external repository code was executed on the host. `sandbox.py` already refuses host fallback when `use_docker_sandbox=True` and Docker is absent, and configures `--network none --security-opt no-new-privileges --cap-drop ALL --pids-limit 64 --memory 512m`.

---

## 4. Remaining Known Security Backlog (Not In Scope of This Pass)

These items from earlier audits remain open before exposing DriftGuard as a multi-user network service (acceptable while bound to `127.0.0.1` local CLI/dev use):
- `workflow.py`: XML-escape provenance attributes inside `<untrusted_doc>` and enforce blocking gate on `detect_new_imports()` before sandbox execution.
- `api/app.py`: Redact internal binary paths/URLs from unauthenticated `/api/health`, bound `top_k`/`limit` parameters, and sanitize Markdown link characters in `/api/export-pr`.
- `mcp_server.py`: Validate JSON-RPC payload type, cap stdin line size, bound `top_k`, and avoid returning raw `str(exc)`.
- `pillow 13.0.0` (`CVE-2026-137940`): Monitor PyPI for patched version or avoid installing the optional `neural` (`fastembed`) extra.
