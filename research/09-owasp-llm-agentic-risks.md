# Module 09 — OWASP LLM/Agentic Risks, Slopsquatting & RAG/Code Poisoning Audit

> Verified threat-model research mapped directly to DriftGuard AI's implemented mitigations.

## Authoritative Sources & Papers
1. **OWASP Top 10 for LLM Applications (2025):**
   - `LLM03:2025` — **Supply Chain Vulnerabilities** (third-party packages, models, registries)
   - `LLM06:2025` — **Excessive Agency** (over-privileged autonomous tool/shell access)
   - `LLM08:2025` — **Vector and Embedding Weaknesses** (RAG poisoning, tenant leaks, embedding inversion)
2. **OWASP Top 10 for Agentic Applications (2025–2026):**
   - `ASI06` — **Memory & Context Poisoning** (persistent vector/RAG poisoning across agent sessions)
   - `MCP03` — **Tool Poisoning** (malicious tool descriptions / registry entries)
3. **Slopsquatting / LLM Package Hallucination:**
   - Coined by Seth Larson (PSF); empirical studies at USENIX Security & arXiv show coding LLMs hallucinate non-existent PyPI/npm package names that attackers register to deliver RCE when agents auto-install.
4. **RAG & Code Poisoning:**
   - *PoisonedRAG* (USENIX Security) — a handful of adversarial documents hijack RAG outputs.
   - *CodePoisonRAG* (arXiv, 2025–2026) — injects task-matched CWE vulnerabilities into GitHub backlogs/docs/comments to trick coding agents into merging insecure patches.

---

## Threat → DriftGuard AI Defense Matrix (Verified)

| Threat | OWASP / Paper | Implemented Control in DriftGuard AI | File & Status |
|---|---|---|---|
| **Slopsquatting / hallucinated imports** | `LLM03:2025`, USENIX | `detect_new_imports()` flags every non-stdlib import newly introduced by a patch and escalates for PyPI verification before merge | `security.py`, `workflow.py` — **Implemented & Tested** |
| **RAG / Code Poisoning (hidden CWE sinks)** | `LLM08:2025`, `ASI06`, `CodePoisonRAG` | `scan_patch_security()` scans migrated diffs for newly added `eval`, `exec`, `pickle.load(s)`, `yaml.load` (no `SafeLoader`), `os.system`, `shell=True`, `verify=False` — **auto-blocks `human_approval`** | `security.py`, `workflow.py` — **Implemented & Tested** |
| **Indirect Prompt Injection** | `BIPIA`, `SecAlign` | Regex scanner + role-tag stripping + `<untrusted_doc>` provenance delimiters on all ingested & crawled docs | `security.py`, `blood_browser.py` — **Implemented & Tested** |
| **Excessive Agency & RCE** | `LLM06:2025` | No free-form shell agent; `repo_path` blocked over HTTP unless `DRIFTGUARD_ALLOWED_REPO_ROOT` is set; Docker sandbox `--network none --cap-drop ALL --tmpfs /var/cache/pytest` + symlink escape guard | `api/app.py`, `agents/sandbox.py` — **Implemented & Tested** |
| **SSRF via Doc Crawler** | OWASP SSRF | `validate_outbound_url()` blocks non-http(s), loopback, RFC1918 private, link-local (`169.254.169.254`), multicast, reserved IPs & bad DNS | `security.py`, `blood_browser.py` — **Implemented & Tested** |
| **Shell Injection in WSL2 Adapters** | `CWE-78` | Zero `bash -lc` interpolation; `shutil.which("wsl")` + `printenv HOME` + direct argv | `blood_browser.py`, `blooddb_adapter.py` — **Implemented & Tested** |
| **Secret Leakage to LLMs / Logs / Git** | Gitleaks | `redact_secrets()` pre-inference & in OTel tracer + dynamic test fixtures + `.gitleaks.toml` (**0 leaks**) | `security.py`, `telemetry.py`, `.gitleaks.toml` — **Verified `GITLEAKS=0`** |
| **Web Headers / Host Header Attacks** | FastAPI Spec | `TrustedHostMiddleware`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, configurable docs disable | `api/app.py`, `config.py` — **Implemented & Tested** |
| **Supply Chain CVEs** | `LLM03:2025` | `pip-audit` (**0 known CVEs**) + `.github/workflows/ci.yml` enforcing Gitleaks, Ruff (`S`), Bandit, `pip-audit`, pytest, and DriftBench | `.github/workflows/ci.yml` — **Verified `pip-audit=0`** |

## Remaining Honest Residual Risks (Out of Scope for Localhost MVP)
- **Authentication / multi-tenancy:** Required before deploying beyond `127.0.0.1` (`Depends()` auth + tenant-isolated vector stores).
- **Dashboard strict CSP (`JS-CSP-002`):** Inline `<script>`/`onclick` handlers remain in `_DASHBOARD_HTML`; migrate to external static JS + `addEventListener` before public hosting.
- **Arbitrary untrusted repo execution:** On Linux cloud hosts, use **Firecracker MicroVMs / E2B** or **gVisor** rather than host `restricted_subprocess`.
- **Blood stack pre-alpha TLS:** Keep `blood-browser-0.1.10` strictly on public documentation URLs (never authenticated internal portals).
