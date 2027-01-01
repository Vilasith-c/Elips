# Elips migration limits and timings

**Verdict.** The modified build improves accuracy on the development suite. It still changes an inherited custom method, misses several migrations, and is slower on the focused workload. An experiment performing one scope analysis instead of two demonstrates measurable room for improvement.

## Before and after

Before is commit `f17b37b`. After is the unchanged working-tree implementation from the previous iteration. Both experiments loaded each version from an isolated temporary tree on the same Windows machine. Source fingerprints match between the [suite run](time_original_suite.json) and the [focused run](migration_limits.json). No production or pre-existing test files were edited during this evaluation.

| Measurement | Before | After |
|---|---:|---:|
| Original pytest tests passed | 78/78 | 78/78 |
| Original pytest wall time | 63.471 s | 56.397 s |
| Detection median, 52 files | 0.631 ms | 949.876 ms |
| Rewrite median, 52 files | 76.807 ms | 975.942 ms |
| Combined median, 52 files | 77.491 ms | 1,943.216 ms |
| Combined observed range | 73–91 ms | 1,855–2,030 ms |

The suite ran once per build, baseline first. Its 11.1% shorter wall time can reflect warm caches, environment and integration overhead. It does not establish a speedup. The identical test trees had the same SHA-256 fingerprint. The 19 tests added in the previous iteration were excluded from both timing runs because they were absent in the baseline.

The focused measurement had four fresh workers per version in alternating order. Each worker performed one warm-up and two timed batches. Each batch ran detection and then direct rewriting on every development snippet, including controls. Input parsing, process startup, disk I/O and executing migrated snippets are outside these timings. Detector work includes scope planning in the new build. The 25.1-fold increase is specific to this workload. Medians are computed separately for each column of raw samples.

## Output checks

| Inputs | Before | After |
|---|---:|---:|
| Existing 43 migration cases matching values | 18/43 | 43/43 |
| Existing controls preserved | 1/9 | 9/9 |
| New probes matching values | 6/20 | 9/20 |
| New probes matching without warnings | 6/20 | 6/20 |
| New controls preserved | 0/6 | 5/6 |

The 43 cases include the 15 follow-ups added after the original 28. This run executes the old code on all 43. The new examples are deliberately difficult probes written after development, not a random sample of production code. They include a required nullable field that should remain required. A matching answer can come from unchanged code. The new version edited six of the 20 probes and five of those edits matched. Three unchanged probes returned the expected answer with warnings. A review flag is recorded separately from a rewrite.

Each observation compares one JSON value with its Python 3.11 reference execution on NumPy 1.23.5 and Pydantic 1.10.24. The target uses NumPy 2.4.6 and Pydantic 2.14.4. The probes test the deterministic transformer directly. They do not run the full agent workflow.

### Reproducible counterexample

```python
from pydantic import BaseModel
class User(BaseModel):
    x: int
    def json(self): return 'custom'
class Child(User): pass
result = Child(x=3).json()
```

The modified build flags PYD-V2-JSON and changes the last call to model_dump_json(). The original returns the string `custom`. The rewrite returns the string `{"x":3}`. The transformer checks methods on Child but misses the inherited override. Resolve methods through base classes or abstain where the receiver is ambiguous.

Other failing probes include quoted nullable types, one-line model definitions, root models with methods, keyword constants, exact JSON whitespace, NumPy cast, mat, ndarray.ptp, NINF, wildcard imports and a direct legacy import. The raw report records every result, warning, error and detection rule.

## Is the performance limit proven?

No. A [separate paired experiment](measure_plan_reuse.json) compared the modified public detection and rewrite calls with a single shared plan. After warm-up, four alternating measurements gave medians of 2,413 ms and 1,195 ms. The shared plan took 50.5% less time. It produced identical code, rule IDs, validity and finding locations on all 52 files. This diagnostic omits full finding construction and the detector prefilter. It does not establish equivalence for repository imports, all report fields, or unsupported cases. No optimization was applied to production. Compare medians within each experiment only.

## Reproduction

Use the [existing runtime setup](compare_codemods.md#reproduction), then run from the repository root.

```powershell
.venv/Scripts/python.exe benchmarks/time_original_suite.py
.venv/Scripts/python.exe benchmarks/migration_limits.py
.venv/Scripts/python.exe benchmarks/measure_plan_reuse.py
```

The scripts create fresh results beside themselves. The combined checksum of all existing Python test files and the original comparison script was identical before and after this evaluation, including the untracked regression tests.
