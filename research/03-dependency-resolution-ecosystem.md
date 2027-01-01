# Module 03 — Dependency Resolution & Python Ecosystem APIs

## Why Deterministic Resolution Matters
Never ask an LLM whether `google-genai` and `websockets 12.0` conflict. Package constraint satisfaction is an exact CSP/SAT-like problem; LLMs should only **explain** conflicts and propose code migrations when upgrading resolves them.

---

## Algorithms & Tools

### 3.1 `PubGrub` & Astral's `uv`
- **Repository:** https://github.com/astral-sh/uv (already installed locally as `uv.exe` and in WSL2!)
- **Algorithm:** `PubGrub` (originally designed by Natalie Weizenbaum for Dart Pub; adapted in Rust for `uv`, and in Python ecosystems like Poetry/pipgrip).
- **Strengths over naive backtracking (`pip` legacy):**
  - Incremental & lazy metadata fetching (faster resolution over large graphs).
  - Tracks **incompatibilities** explicitly, enabling **human-readable conflict derivation trees** (*why* A requires B which conflicts with C)—perfect structured input for DriftGuard's Impact & Report agents!
  - Enforces `requires-python` compatibility checks across the whole tree and produces deterministic `uv.lock` files.

### 3.2 PyPI APIs & Historical Breaking Change Gotcha
- **PEP 503 (HTML Simple API)** and **PEP 691 (JSON Simple API)**: standardized endpoints for resolver metadata.
- **Legacy JSON API:**
  - `GET https://pypi.org/pypi/{package}/json`
  - `GET https://pypi.org/pypi/{package}/{version}/json`
- **Important real-world breaking change:** PyPI **removed the massive `releases` dict** from version-specific endpoints (`/pypi/<pkg>/<ver>/json`) to curb CDN memory spikes & 503 errors. Always fetch `requires_dist`, `requires_python`, `upload_time_iso_8601`, and `yanked` cleanly, with fallback to PEP 691!
- **Temporal freezing insight:** PyPI's `upload_time_iso_8601` lets DriftGuard's **Migration Time Machine** exclude versions released *after* a historical PR date—preventing future leakage!

### 3.3 GitHub Releases & REST API
- `GET https://api.github.com/repos/{owner}/{repo}/releases`
- Fields needed: `tag_name`, `published_at` (for temporal freezing!), `body` (Markdown changelog), `html_url` (exact source citation).
- Rate limits: 60 req/hr unauthenticated, 5,000 req/hr with `GITHUB_TOKEN`. Always cache by `(repo, tag, published_at, sha256(body))`.

---

## Verified Real-World Migration Case Studies (MVP Targets)

### Case 1: `HTTPX 0.27.0 → 0.28.0` (released Nov 28, 2024)
Source: `encode/httpx` GitHub Releases
1. **Removed `app=` shortcut** on `AsyncClient`/`Client` (deprecated in 0.27.0):
   - Old: `httpx.AsyncClient(app=app, base_url="http://test")`
   - New: `httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")` (or `WSGITransport` for WSGI).
2. **Removed `proxies=` argument** → must migrate to `proxy=` (single) or `mounts={"https://": httpx.HTTPTransport(proxy=...)}`.
3. **Compact JSON request body serialization** (no extra spaces after `,`/`:`) — breaks rigid string-equality assertions in tests!
4. **`params={}` strict replacement** — updates/replaces query strings rather than merging with existing URL query params.

### Case 2: `Pydantic V1 → V2` (`1.10.x → 2.x`)
1. `BaseModel.parse_obj(data)` → `BaseModel.model_validate(data)`
2. `BaseModel.parse_raw(s)` → `BaseModel.model_validate_json(s)`
3. `model.dict(...)` → `model.model_dump(...)`
4. `model.json(...)` → `model.model_dump_json(...)`
5. `@validator("field")` → `@field_validator("field")` (plus `@classmethod` / `mode="before"|"after"`)
6. `@root_validator` → `@model_validator(mode="before"|"after")`
7. `class Config:` → `model_config = ConfigDict(...)`
8. `model.__fields__` → `model.model_fields`
9. `Field(..., regex=...)` → `Field(..., pattern=...)`

---

## Relations to Other Modules
- `upload_time_iso_8601` and `published_at` enforce **strict temporal cutoffs** in **Module 04 (VersionRAG)** and **Module 06 (Migration Time Machine)**.
- `PubGrub`/`requires_dist` constraint graphs detect transitive conflicts before **Module 05 (Migration Agent)** writes patches.
- `html_url` + release tag + doc hash populate **Module 04 citations** and **Module 07 content-hash caching**.
