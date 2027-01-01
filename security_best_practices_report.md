# DriftGuard AI — Security Best Practices & Multi-Scanner Audit Report

> **Audit date:** 2026-12-31  
> **Scope:** `src/driftguard/` (Python 3.11, FastAPI, Starlette, Pydantic v2, inline HTML/JS dashboard, WSL2 subprocess adapters, `pytest` sandbox) + `tests/` + `.venv` dependencies.  
> **Posture note:** DriftGuard AI is currently a **local developer tool** bound to `127.0.0.1:8000` by default. Severities reflect exposure if ever deployed beyond localhost.

## Executive Summary

We searched for and benchmarked open-source security scanners suited to Python + FastAPI + LLM/RAG/Agent apps, then ran **four live automated scans** (`gitleaks`, `pip-audit`, `bandit`, `ruff --select S`) plus a **manual FastAPI & Web Frontend security spec audit**.

- **Supply chain (`pip-audit`):** **0 known CVEs** across installed dependencies.
- **Secrets (`gitleaks`):** **0 real secrets leaked**; 2 synthetic test literals flagged in `tests/test_security_telemetry.py` (`lines 11, 37`).
- **Automated SAST (`bandit` / `ruff S`):** **0 High, 0 Medium**, 12–15 Low (`B404`/`B603`/`B607` subprocess usage).
- **Manual architectural audit:** Found **2 High**, **2 Medium**, and **2 Low** issues relevant before exposing DriftGuard beyond localhost or running untrusted repositories/URLs.

---

## 1. Recommended Open-Source Security Scanning Repos (Python + FastAPI + LLM/RAG/Agents)

| Layer | Repository | Purpose | Status in This Audit |
|---|---|---|---|
| **Secrets** | [`gitleaks/gitleaks`](https://github.com/gitleaks/gitleaks) | Hardcoded API keys, tokens, credentials in Git history & PRs | **Executed locally** (pre-installed) |
| **Supply Chain** | [`pypa/pip-audit`](https://github.com/pypa/pip-audit) | Python dependency CVE audit against PyPI/OSV advisories | **Executed locally** (`uvx`) |
| **Supply Chain** | [`google/osv-scanner`](https://github.com/google/osv-scanner) | Multi-ecosystem lockfile CVE scanner (OSV DB) | Recommended for CI (especially once Blood deps exist) |
| **Python SAST** | [`PyCQA/bandit`](https://github.com/PyCQA/bandit) & Ruff `S` rules | Python AST checks (injection, subprocess, pickle, TLS, crypto) | **Executed locally** (`uvx bandit` + `ruff --select S`) |
| **Multi-lang SAST** | [`semgrep/semgrep`](https://github.com/semgrep/semgrep) / Opengrep | Custom AST rules for FastAPI OWASP Top 10 & route authz | Recommended for CI |
| **LLM / RAG Red-Team** | [`promptfoo/promptfoo`](https://github.com/promptfoo/promptfoo) | App-level RAG/agent red-teaming, PII leak & injection regression in CI | Recommended once live LLM gateway is active |
| **LLM Endpoint Scan** | [`NVIDIA/garak`](https://github.com/NVIDIA/garak) | Model/endpoint vulnerability probing (`llama.blood` / OpenRouter) | Recommended for model gating |
| **Multi-Turn Red-Team** | [`Azure/PyRIT`](https://github.com/Azure/PyRIT) | Automated multi-turn adversarial agent testing | Optional advanced red-teaming |
| **Agent Guardrails** | [`facebookresearch/PurpleLlama`](https://github.com/facebookresearch/PurpleLlama) | LlamaFirewall (`PromptGuard`, `AlignmentCheck`, `CodeShield`) | Recommended defense-in-depth |

---

## 2. Automated Scan Summary

| Scanner | Command | Exit | Result |
|---|---|---|---|
| **Gitleaks** | `gitleaks detect --source . --no-banner -v --redact` | `1` | 2 warnings — both synthetic fake strings in `tests/test_security_telemetry.py` (`github-pat` line 11, `generic-api-key` line 37) |
| **pip-audit** | `uvx pip-audit --path .venv\Lib\site-packages` | `0` | `No known vulnerabilities found` |
| **Bandit** | `uvx bandit -r src -f txt` | `1` | 3,265 LOC scanned — **0 High, 0 Medium, 15 Low** (all `B404`/`B603`/`B607` subprocess) |
| **Ruff (`S`)** | `ruff check --select S src` | `1` | **12 findings** — all `S603`/`S607` subprocess calls |

---

## 3. Prioritized Findings

### High Severity

#### Finding 1 — Unrestricted `repo_path` + Host Subprocess `pytest` Execution (RCE Surface if Exposed)
- **Rule ID:** `FASTAPI-INJECT-002` / `FASTAPI-FILES-001`
- **Location:** `src/driftguard/api/app.py:99-109` (`POST /api/migrate`), `src/driftguard/agents/sandbox.py:88-100` (`run_pytest_sandbox`)
- **Impact:** Any client able to reach `POST /api/migrate` can supply an arbitrary local filesystem path and trigger `pytest` directly on the host machine when `DRIFTGUARD_DOCKER_SANDBOX=0` (the default).
- **Evidence:**
  ```python
  if req.repo_path:
      rpath = Path(req.repo_path)
      if not rpath.exists():
          raise HTTPException(status_code=400, detail=f"repo_path not found: {rpath}")
      ...
      rep = workflow.run(rpath, pkg, cur, tgt, ...)
  ```
- **Fix:** Allowlist allowed base directory (or disable `repo_path` when not in local CLI mode), enforce Docker `--network none` / gVisor / Firecracker for untrusted repositories, and gate API routes with auth before binding beyond `127.0.0.1`.
- **Mitigation:** Keep Uvicorn bound strictly to `127.0.0.1` (current default).

#### Finding 2 — Unvalidated Outbound URL (SSRF Surface) in `POST /api/crawl`
- **Rule ID:** `FASTAPI-SSRF-001` (outbound fetching)
- **Location:** `src/driftguard/api/app.py:122-125`, `src/driftguard/ingestion/blood_browser.py:84-119`
- **Impact:** A caller can submit internal/loopback/cloud-metadata URLs (e.g. `http://127.0.0.1:8080/...`, `http://169.254.169.254/...`, RFC1918 private IPs) to the pre-alpha, unaudited `blood-browser` binary.
- **Evidence:**
  ```python
  if not url.startswith(("https://", "http://")):
      return CrawlResult(...)
  ```
- **Fix:** Parse URL with `urllib.parse.urlparse`, reject private/loopback/link-local/multicast IPs (via `ipaddress` after DNS check), and optionally enforce an allowlist of documentation hosts (`pypi.org`, `api.github.com`, `github.com`, `www.python-httpx.org`, `docs.pydantic.dev`).

---

### Medium Severity

#### Finding 3 — Shell Interpolation of Configured Binary Paths in WSL2 Adapters
- **Rule ID:** `FASTAPI-INJECT-002` / `B603` / `S603`
- **Location:** `src/driftguard/ingestion/blood_browser.py:47-50`, `src/driftguard/rag/blooddb_adapter.py:38-41`
- **Evidence:**
  ```python
  f"realpath {self.config.blood_browser_bin} 2>/dev/null || echo {self.config.blood_browser_bin}"
  ```
  ```python
  f"test -x {self.config.blooddb_bin} && {self.config.blooddb_bin} --version"
  ```
- **Impact:** Low immediate risk (values come from env vars, not HTTP requests), but malformed/injected env values execute inside WSL2 bash.
- **Fix:** Resolve `$HOME` via `["wsl", "-d", distro, "--", "printenv", "HOME"]` (zero shell), expand cleanly in Python, and pass the resolved path directly as an argv element to `wsl --`.

#### Finding 4 — Missing Web Security Headers, TrustedHost, Inline JS CSP & Read-Only Docker `pytest` Mount
- **Rule ID:** `FASTAPI-HEADERS-001`, `FASTAPI-HOST-001`, `FASTAPI-OPENAPI-001`, `JS-CSP-002`
- **Location:** `src/driftguard/api/app.py:52,155-315`, `src/driftguard/agents/sandbox.py:79`
- **Evidence:**
  - No middleware adding `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, or CSP.
  - Inline `<script>` and `onclick="..."` handlers in `_DASHBOARD_HTML` prevent strict `script-src 'self'` CSP (note: dynamic strings are escaped via `esc()`, reducing XSS risk).
  - `/docs`, `/redoc`, and `/openapi.json` are enabled by default (fine for local dev; protect or disable in prod).
  - `sandbox.py:79` mounts `/app:ro` in Docker mode without a writable `--tmpfs /tmp` or `-o cache_dir=/tmp/pytest_cache`, which can cause valid migrated tests to fail when `pytest` tries to write cache files.
- **Fix:** Add a lightweight security headers middleware + `TrustedHostMiddleware` (configurable allowlist), move dashboard JS to `addEventListener` / safe DOM builders (`textContent`), and add `--tmpfs /tmp` + `-o cache_dir=/tmp/pytest_cache` to the Docker sandbox command.

---

### Low Severity

#### Finding 5 — Synthetic Secret Literals Triggering Gitleaks
- **Rule ID:** `GITLEAKS` (`github-pat`, `generic-api-key`)
- **Location:** `tests/test_security_telemetry.py:11,37`
- **Impact:** Causes CI secret scanners (Gitleaks / GitHub Secret Scanning) to fail on false-positive unit test fixtures.
- **Fix:** Construct dummy tokens dynamically at runtime (e.g., `"ghp_" + "1" * 36`, `"sk-" + "a" * 24`) instead of storing contiguous key-like literals.

#### Finding 6 — Partial Executable Path (`"wsl"`) & Symlink Copy Behavior in Sandbox
- **Rule ID:** `B607` / `S607` & Sandbox Hardening
- **Location:** `src/driftguard/ingestion/blood_browser.py:42,73,109`, `src/driftguard/rag/blooddb_adapter.py:33,63,73`, `src/driftguard/agents/sandbox.py:50`
- **Fix:** Resolve `wsl_exe = shutil.which("wsl")` once and pass the absolute path to `subprocess.run`. Also set `symlinks=True` (or explicitly reject symlinks escaping `repo_path`) in `shutil.copytree` inside `sandbox.py:50` so a malicious repo symlink cannot copy host files (e.g. `~/.ssh`) into the temp workspace.

---

## 4. Recommended CI Security Pipeline (GitHub Actions)

1. `gitleaks` (secrets gate on every PR)
2. `ruff check --select E,F,I,UP,B,S src` + `bandit -r src -ll` (SAST)
3. `pip-audit` or `osv-scanner` (dependency CVEs)
4. `pytest` + `driftguard bench` (functional + CI eval gate)
5. `promptfoo` / `garak` (staging gate once live LLM inference is enabled)
