# DriftGuard AI (Elips) — Failure Analysis

> Covers **(A)** the 9 remaining mismatches in [frozen_holdout.json](frozen_holdout.json) (after fixing `roots_property` in Phase 2), and **(B)** every non-clean or missed case in the 18-PR real-world GitHub benchmark ([real_world_results.json](real_world_results.json)).  
> **Discipline note:** Phase 5 fixes were derived **only** from `dev` split failures. `frozen` PRs were inspected **post-hoc** purely for this report.

---

## A. Synthetic Frozen Holdout — 1 Fixed + 9 Remaining Mismatches

In [frozen_holdout.md](frozen_holdout.md), the earlier build matched `14/24` outputs (`12/24` warning-free).

### Fixed in Phase 2
- **`roots_property` (FIXED):** `@property def value(self): return self.__root__`. Root cause: `PydanticPlan.receiver()` required `not fn.decorators`, blocking `@property` / `@cached_property`. Allowing unambiguous builtin `property` and `functools.cached_property` single-decorator methods resolved `self.__root__ → self.root` cleanly (verified with regression test + shadowed-decorator negative test in [test_phase2_security_and_fixes.py](../tests/test_phase2_security_and_fixes.py)).

### Remaining 9 Mismatches (Investigated, NOT Tuned Against Holdout)

| Case | Category | Root Cause | Safe Automated Fix? |
|---|---|---|---|
| `roots_classmethod` | RootModel | `cls(__root__=n)` inside `@classmethod` is not recognized because `cls` is a class param, not `self` or a direct class-name binding. | Yes (generalizable): track first param of single-`@classmethod` method inside `self.models` for `cls(...)` calls. |
| `roots_root_dict` | RootModel | `RootModel.model_dump()` returns `6` instead of Pydantic v1's `{"__root__": 6}`. | No (breaking shape contract) — should emit `PYD-V2-REVIEW` / custom wrapper rather than silently changing return shape. |
| `inheritance_new_method_collision` | Pydantic collision | `Row` defines its own `def model_dump(self): ...`; calling `.dict()` fails inside Pydantic v2's shim (`TypeError`). | No — renaming user-defined `model_dump` breaks callers. Correctly flagged `PYD-V2-REVIEW`. |
| `serialization_datetime` | Serialization | V1 emits `+00:00`, V2 `model_dump(mode="json")` emits `Z`. | No — requires runtime field-type knowledge or custom serializer. |
| `serialization_decimal` | Serialization | V1 emits JSON number `2.5`, V2 emits JSON string `"2.50"`. | No — changing global serializer alters precision semantics. |
| `numpy_namespace_scalar` | NumPy 2 | `np.issctype(rep)` removed in NumPy 2.0 (not covered in `NUMPY` rename table). | Conditional — `issubclass(rep, np.generic)` only works for types, not `dtype`/instances/strings. |
| `numpy_namespace_find_common` | NumPy 2 | `np.find_common_type(array_types, scalar_types)` removed. | Conditional — simple when `scalar_types == []` (`np.result_type(*array_types)`), complex otherwise. |
| `numpy_array_reshaped` | NumPy 2 | `a = np.arange(6).reshape(2, 3); a.ptp(...)` — `NumPyPlan.leave_Call` checks direct constructors (`np.arange`), not chained array methods like `.reshape()`. | Yes (generalizable): unwrap chained shape/view calls (`.reshape`, `.copy`, `.astype`, `.transpose`, `.ravel`, `.flatten`). |
| `numpy_array_itemset` | NumPy 2 | `a.itemset(0, 4)` removed in NumPy 2.0. | Conditional — 2-arg flat-index form maps to `a.flat[idx] = val` (or `a[idx] = val` for 1-D), needs careful dimension safety. |

*(Plus 2 warning-only `resolution_*` cases: `resolution_branch` and `resolution_defined_later` both returned the exact expected value with `PydanticDeprecatedSince20` because branching factories and forward-declared classes are conservatively skipped.)*

---

## B. Real-World 18-PR GitHub Benchmark Failures & Gaps

### `dev` Split (Analyzed During Phase 5)

| PR | Family | Status | Category | Root Cause |
|---|---|---|---|---|
| `Sanskar1724/MarginGraph#26` | `fastapi` | Baseline `partial_or_review` → **Cycle 1 `matched_clean`** | Fixed in Cycle 1 | `@app.on_event("startup")` inside `def create_app():` factory; fixed via shared `_rewrite_on_event_block()`. |
| `paiml/practical-mlops-book#12` | `pandas` | Baseline `TP=1/FN=2` → **Cycle 1 `TP=2/FN=1`** | Partially fixed + PR filter noise | `checks.py` fixed (`iterrows` context without `import pandas`). Remaining `main.py` line is a **comment** (`# for column, field in row.iteritems():`) — skipping comments is correct. |
| `nhatlong1/se373-mirror#26` | `pydantic` | `missed` (0/2 lines) | Conservative skip | Defensive runtime shim: `m.model_dump() if hasattr(m, "model_dump") else (m.dict() if hasattr(m, "dict") else str(m))`. Unsafe to rewrite statically without knowing receiver type. |
| `gymhub-org/gymhub-backend#6` | `pydantic` | `partial_or_review` (24/25 lines) | PR filter false positive | All 24 real Pydantic lines migrated (vs. `bump-pydantic`: 0/25). The 1 unmatched file (`tests/test_weight.py`) calls HTTP `list_resp.json()`, **not** Pydantic. |
| `RUCAIBox/RecBole#2240` | `numpy` | `partial_or_review` (11/14 lines) | Intentional safety skip | Monkey-patch compatibility assignments (`np.bool = np.bool_`, `np.int = np.int_`) are `STORE` targets, not `LOAD` uses. Rewriting them to `bool = ...` would shadow Python builtins. Triggers 5 Ruff `NPY001` warnings. |

### `frozen` Split (Post-Hoc Analysis ONLY — Zero Tuning!)

| PR | Family | Status | Category | Root Cause |
|---|---|---|---|---|
| `paruff/Media-Refinery#34` | `sqlalchemy` | Baseline `TP=0/FN=1` → **Cycle 1 `TP=1/FN=0` (`matched_clean`)** | Fixed indirectly by Cycle 1 parity | `api_rules.py` lacked `sqlalchemy.orm.declarative_base` match substring; codemod already worked. |
| `versyka-proof/pydantic-sqlalchemy#1` | `pydantic` | `missed` (0/11 lines) | Real unsupported pattern | Uses `class OrmConfig(BaseConfig): orm_mode = True` + dynamically synthesized models via `create_model(...)` (`sqlalchemy_to_pydantic()`). `bump-pydantic 0.8.0` also scored `0/11`. |
| `CMSgov/bluebutton-web-server#1820` | `pydantic` | `missed` (0/4 lines) | Real unsupported / helper pattern | Uses Pydantic validation patterns outside static `BaseModel` subclass scope. `bump-pydantic 0.8.0` also scored `0/4`. |
| `mcfadd/Job_Shop_Schedule_Problem#16` | `pandas` | `partial_or_review` (1/4 lines) | PR filter false positive | `setup.py` had Python `list.append()` lines matched by the benchmark regex filter, **not** `DataFrame.append()`. |

---

## C. Taxonomy of Failure Modes

1. **Benchmark regex false positives (3 files):** HTTP `resp.json()`, Python `list.append()` in `setup.py`, and commented-out `# row.iteritems()`. DriftGuard **rightly refused to edit** all three (`0.0%` incorrect edits).
2. **Intentional safety abstentions (2 PRs):** Dynamic `hasattr` shims (`se373-mirror#26`) and `np.bool = ...` monkey-patches (`RecBole#2240`).
3. **Genuine unsupported patterns (2 `frozen` Pydantic PRs):** `BaseConfig` inheritance + `create_model(...)` dynamic synthesis (`pydantic-sqlalchemy#1`) and indirect helper usage (`bluebutton-web-server#1820`).
4. **Infrastructure blocker (all 18 PRs):** Containerized `pytest` runtime validation is blocked until Docker Desktop's Linux engine daemon is running.
