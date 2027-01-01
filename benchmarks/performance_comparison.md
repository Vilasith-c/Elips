# DriftGuard AI (Elips) — Performance & Specialist Tool Comparison

> **Data source:** [real_world_results.json](real_world_results.json) (Cycle 1, 18 real GitHub PRs)  
> **Hardware:** Windows 11, Python 3.11.15, 16 GB RAM, RTX 4050 Laptop (unused — 100% CPU deterministic)

---

## 1. DriftGuard vs. Installed Specialist Tools (Real GitHub PRs)

Only locally installed, zero-cost specialist CLIs were run (`bump-pydantic==0.8.0` for Pydantic, `ruff 0.17.8` with `NPY001,NPY201 --fix --unsafe-fixes` for NumPy). No specialist CLI comparisons were fabricated for `httpx`, `fastapi`, `pandas`, or `sqlalchemy`.

### Pydantic v1 → v2 (`bump-pydantic==0.8.0`, corrected `cwd=work` + `"."`, 120 s timeout)

> **Correction (2027-01-01):** An earlier run reported `bump-pydantic: 0/42` due to a **harness bug**: passing an absolute path instead of `cwd=work` + `"."` caused `bump-pydantic` to crash with `ValueError` (`relative_to(".")`), and a subsequent run timed out at 30 s under host CPU throttling. After fixing invocation and allowing 90–120 s, `bump-pydantic` **tied DriftGuard exactly on accuracy (`24/42` lines, `3/11` tokens)**.

| Split | Repository PR | DG Lines | `bump-pydantic` Lines | DG Tokens | `bump-pydantic` Tokens | DG ms (isolated) | `bump-pydantic` ms | Outcome |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `dev` | `nhatlong1/se373-mirror#26` | 0/2 | 0/2 | 0/0 | 0/0 | 6,123.3 | 60,849.1 | **Tie** (safe skip) |
| `dev` | `gymhub-org/gymhub-backend#6` | 24/25 | 24/25 | 3/3 | 3/3 | **2,987.9** | 63,479.0 | **Tie on accuracy** (DG 21× faster) |
| `frozen` *(contaminated)* | `versyka-proof/pydantic-sqlalchemy#1` | 0/11 | 0/11 | 0/6 | 0/6 | **1,537.3** | 25,492.3 | **Tie on accuracy** (DG 16.6× faster) |
| `frozen` *(contaminated)* | `CMSgov/bluebutton-web-server#1820` | 0/4 | 0/4 | 0/2 | 0/2 | **13,652.6** | 85,469.6 | **Tie on accuracy** (DG 6.3× faster) |
| **Total** | **4 PRs** | **24/42 (57.1%)** | **24/42 (57.1%)** | **3/11 (27.3%)** | **3/11 (27.3%)** | **24,301.1** | **235,290.0** | **Exact tie on accuracy; DG 9.7× faster** |

### NumPy 1.x → 2.x (`ruff NPY001,NPY201 --fix --unsafe-fixes`)

*(Timings from the isolated rerun under the same throttled host CPU state; Ruff was also 2.1–3.5× slower than in the earlier run `504–666 ms → 1,121–2,280 ms`.)*

| Split | Repository PR | DG Lines | Ruff Lines | DG Tokens | Ruff Tokens | DG ms (isolated) | Ruff ms (isolated) | Winner |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `dev` | `RUCAIBox/RecBole#2240` | 11/14 | **12/14** | 0/0 | 0/0 | 26,016.7 | **1,646.7** | **Ruff** (+1 line, 15.8× faster) |
| `dev` | `Farama-Foundation/Metaworld#583` | 3/3 | 3/3 | 1/1 | 1/1 | **1,027.3** | 1,181.6 | Tie on accuracy |
| `frozen` *(contaminated split)* | `pangeo-data/climpred#984` | 2/2 | 2/2 | 1/1 | 1/1 | 6,990.7 | **1,120.8** | Tie on accuracy (Ruff 6.2× faster) |
| `frozen` *(contaminated split)* | `leopants/carla_garage#3` | 1/1 | 1/1 | 1/1 | 1/1 | 22,877.0 | **2,279.7** | Tie on accuracy (Ruff 10.0× faster) |
| **Total** | **4 PRs** | **17/20 (85.0%)** | **18/20 (90.0%)** | **3/3 (100%)** | **3/3 (100%)** | **56,911.7** | **6,228.8** | **Ruff (9.1× faster)** |

### Takeaway
- **Pydantic:** Corrected run shows **DriftGuard and `bump-pydantic 0.8.0` tied identically on accuracy (`24/42` lines, `3/11` tokens)** on these 4 PRs, with DriftGuard running ~9.7× faster under the same host conditions.
- **NumPy:** Rust-based **Ruff is 9.1× faster** (`6.2 s` vs `56.9 s` isolated) and matched `18/20` vs `17/20` lines.

---

## 2. Resource Usage & Host Throttling Note

| Run | Total Wall Time | Median / PR | Peak RSS | Avg CPU Util | Ruff `RecBole` ms |
|---|---:|---:|---:|---:|---:|
| Baseline (unthrottled) | 47.51 s | 767.9 ms | *(0.0 bug)* | 89.1% | 711.6 ms |
| Cycle 1 (parallel jobs) | 58.35 s | 811.6 ms | 81,484 KB | 89.7% | — |
| Cycle 1 (isolated rerun) | **99.89 s** | **1,537.3 ms** | **80,664 KB** | **79.8%** | **1,646.7 ms (2.3× slower)** |

**Empirical conclusion on slowdown:** Because an unrelated Rust binary (`ruff`) slowed **2.1–3.5×** on the exact same files during the isolated rerun (`504–666 ms → 1,121–2,280 ms`), the wall-time jump reflects **host CPU load/throttling**, not a Cycle 1 code regression. Benchmark latency comparisons should only be made within the same host power/load state.

---

## 3. Historical Context (Controlled Suites — Not Directly Comparable to Real PRs)

- [compare_codemods.md](compare_codemods.md) (52 synthetic Pydantic/NumPy fixtures): Elips `43/43` warning-free vs. specialists `38/43` (`24/43` warning-free).
- [limits_cycle.md](limits_cycle.md) (99 dev/regression fixtures): `74/99 → 99/99` (`97/99` warning-free); 52-file median `1,965 ms → 761 ms` (`-61.3%`) via run-local `PreparedMigration` reuse.
- [frozen_holdout.md](frozen_holdout.md) (24 synthetic holdout probes): `6/24 → 14/24` (`3/24 → 12/24` warning-free); shared plan `573.28 ms → 345.36 ms` (`-39.8%`); `roots_property` now fixed in Phase 2 (`15/24` attainable on next run).
