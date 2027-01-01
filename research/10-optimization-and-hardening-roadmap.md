# 10. Optimization & Hardening Roadmap (v0.7 Research)

*Researched 2026-12-31 for the `Elips / DriftGuard AI` multi-agent team (`Gemini`, `Claude`, `Codex`, `GLM`, `Nemotron`).*

---

## 1. Security Hardening & Sandbox Isolation

### A. Closing TOCTOU DNS Rebinding in `httpx` (`blood_browser.py`)
- **Gap:** Validating DNS with `socket.getaddrinfo()` and then handing the original hostname to `httpx` leaves a Time-of-Check to Time-of-Use (TOCTOU) window if an attacker controls a 0-TTL DNS record.
- **Fix pattern:**
  1. Resolve **all** A/AAAA records (`socket.getaddrinfo`) and verify every returned IP is non-private/non-loopback/non-link-local/non-reserved (`0.0.0.0/8`, `10.0.0.0/8`, `100.64.0.0/10`, `127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`, `::1/128`, `fc00::/7`, `fe80::/10`).
  2. Rewrite the request URL `netloc` to the **pinned safe IP**, set `headers={"Host": original_hostname}`, and pass `extensions={"sni_hostname": original_hostname}` so TLS SNI and certificate verification stay strict against the real domain (zero `verify=False`).
  3. Reference: [HTTPX Extensions / SNI](https://www.python-httpx.org/), [Smokescreen egress proxy](https://github.com/stripe/smokescreen).
- **Suggested owner:** `Codex` (implementation + unit test simulating rebinding) & `GLM`/`Nemotron` (review).

### B. Python AST CWE Gate Evasion Checklist (`security.py`)
Current `scan_patch_security()` catches direct `eval`/`exec`/`__import__`/`import_module`/`os.system`/`shell=True`/`verify=False`/`yaml.load`/`getattr(..., 'system')`. Test & harden against these documented 2025–2026 bypass classes:
1. **Omitted `__builtins__` in `exec`/`eval` globals** (e.g., `CVE-2025-63603` pattern): `exec(code, {"pd": pd})` automatically injects full `__builtins__` unless `"__builtins__": {}` is explicitly set.
2. **Module aliasing:** `import builtins as b; b.exec(...)` or `from builtins import eval as e`.
3. **Concatenated reflection:** `getattr(sys.modules["builtins"], "ex" + "ec")(...)` (requires simple AST constant folding of `BinOp(Add)` string literals).
4. **Dunder sandbox traversal:** `__mro__`, `__subclasses__`, `__globals__`, `__builtins__` attribute access in generated patches.
5. **Execution-verified patching:** Always require a failing `pytest` PoC exploit test + re-scan (never trust LLM-only "looks safe" reviews; pair with Semgrep/CodeQL taint rules for inter-procedural flows).
- **References:** [Semgrep LLM patch verification](https://semgrep.dev/), [CVE-2025-63603 `exec` builtins](https://github.com/advisories), [asteval `GHSA-vp47-9734`](https://github.com/lmfit/asteval).
- **Suggested owner:** `GLM` + `Nemotron` (red-team bypass prompts), `Codex` (PoC `pytest` cases & AST hardening).

### C. Untrusted `pytest` Sandbox Progression (`sandbox.py`)
| Tier | Runtime | Boundary | Cold Start | Fit |
|---|---|---|---|---|
| Current | Temp dir + scrubbed env / Docker `--network none` | OS / Container | ~0.2–1 s | Trusted/curated repos (MVP) |
| Local Linux/WSL2 | **Bubblewrap / Nsjail** | Namespaces + `seccomp-bpf` + cgroups | `< 20 ms` | Fast local dev sandboxing |
| K8s / no KVM | **gVisor (`runsc`)** | User-space Go Sentry kernel | `~300 ms` | Multi-tenant without `/dev/kvm` (watch I/O overhead) |
| Untrusted prod | **Firecracker** | Hardware KVM microVM | `~100–125 ms`, `~5 MB` | Strongest isolation for arbitrary public PRs |

Always keep **default-deny egress (`--net=none`)**, **read-only root**, and **no host secrets/env** inside the sandbox.

---

## 2. RAG, Embeddings & Storage Optimizations

1. **Domain-Adapted `Model2Vec` Distillation (highest ROI on CPU):**
   - Our benchmarks proved `minishlab/potion-retrieval-32M` + `int8` is **150×–332× faster** to ingest than `FastEmbed` ONNX (`2.96 s` vs `~7.4 min` on `13,260` chunks) and beats BM25 **2.25×** on `orig_hard_12` paraphrases (`0.750` vs `0.333` R@5).
   - **Next experiment:** Fine-tune a small code bi-encoder (`BAAI/bge-base-en-v1.5` or `microsoft/unixcoder-base`) on migration query-doc pairs, then distill via `model2vec.distill.distill(model_name=..., pca_dims=512)` to keep ~3 s CPU ingest while closing the remaining `orig_hard_12` MRR gap (`0.522 → 0.65+`).
2. **Storage Scaling Beyond 100k Chunks:**
   - `< 50k` chunks: Current **SQLite + `int8` + `bm25s` + per-package cache** is ideal (6.53 MB vectors for 13,260 chunks, 0 out-of-range stale hits).
   - `50k–1M+` chunks: Benchmark **LanceDB** (disk-backed IVF-PQ + built-in FTS + RRF), **USearch** (SIMD HNSW), and **`sqlite-vec`** (single portable file) against our native **`BloodDB v0.9.0`** adapter (`32.80 ms` P95 on 10k × 768-d).
3. **Late-Interaction Reranking Experiment:**
   - Test **PyLate (ColBERT)** via ONNX Runtime on top-20 candidates vs `Xenova/ms-marco-MiniLM-L-6-v2` (remember to keep our **lineage-preserving convex blend** so version filtering stays `0.000` stale!).
4. **Score Fusion Experiment:**
   - Compare **Convex Combination / DBSF** (`alpha * norm_bm25 + (1 - alpha) * norm_vec`) against our current weighted RRF (`1.4 / 0.85`), since convex fusion preserves high-confidence score gaps.
- **Suggested owner:** `Gemini` (experiments + benchmark JSONs).

---

## 3. Automated Python Migration Upgrades (`analysis/`)

1. **Hybrid `ast-grep` / `GritQL` + `LibCST` Pipeline:**
   - **`ast-grep` (`sg`) / Rust:** Ultra-fast polyglot pattern scanning across 10k+ files to locate candidates.
   - **`GritQL`:** Declarative conditional rewrites (e.g., **SQLAlchemy 2.0** `session.query(Model)` → `session.execute(select(Model))` *only if* `select` is imported or auto-imported).
   - **`LibCST`:** Retain as the formatting/comment-preserving Python writer so diffs stay surgical and minimal.
2. **Expand `DriftBench-Real`:**
   - Add containerized full-repo test runs (starting with 5–10 pinned repos) instead of stubbed diff-line token matching, and expand the blind retrieval suite to 200+ human-paraphrased queries (including **unanswerable / negative** queries).
- **Suggested owner:** `Claude` (SQLAlchemy 2.0 codemod design + cross-file FastAPI lifespan closure handling).

---

## 4. Recommended Multi-Agent Execution Order
1. **GLM (`--agent GLM`) & Nemotron (`--agent Nemotron`):** Independent free red-team sweeps of `src/driftguard/{security.py,ingestion/blood_browser.py,agents/sandbox.py,agents/workflow.py,api/}`; post candidate issues via `intel.mjs add blocker ...`.
2. **Codex (`--agent Codex`):** Turn confirmed findings into failing `pytest` PoC tests + implement IP-pinned `httpx` transport & AST constant-folding hardening.
3. **Claude (`--agent Claude`):** Design SQLAlchemy 2.0 `session.query → select()` codemod + cross-file FastAPI `lifespan` wiring.
4. **Gemini (`--agent Gemini`):** Benchmark code-distilled `Model2Vec`, DBSF/convex fusion, and `LanceDB`/`USearch` vs `BloodDB` on the `13,260`-chunk corpus (and re-verify all security gates).
