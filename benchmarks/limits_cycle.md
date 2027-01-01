# Elips migration cycle 2

The current implementation matched 99 of 99 selected reference values, up from 74. A run-local migration plan reduced the median time for the 52-file detection and rewrite workload by 61.3%. These figures measure specific examples, some used during development. They do not establish performance or correctness for arbitrary repositories.

## Frozen inputs

The baseline is the working tree immediately before this cycle, including the first round of scope-aware fixes. Its source fingerprint starts with `dcd6f506`, matching the after build of the [previous study](migration_limits.json). The new fingerprint starts with `76c9eba2`. Both are recorded in [raw results](limits_cycle.json). All 16 pre-existing test and benchmark Python files were compared byte for byte using SHA-256. No existing tests were edited. The [25 regression tests](../tests/test_limits_cycle.py) are additions.

### Values on target runtimes

| Group | Before | After |
|---|---:|---:|
| Original migration examples | 43/43 | 43/43 |
| Prior boundary probes | 9/20 | 20/20 |
| Additional probes | 3/14 | 14/14 |
| Controls with expected behavior and unchanged source | 19/22 | 22/22 |
| Total matching outputs | 74/99 | 99/99 |
| Output matches without warnings | 69/99 | 97/99 |

Python 3.11 ran the fixtures against Pydantic 1.10.24 and NumPy 1.23.5, then ran the transformed code with Pydantic 2.14.4 and NumPy 2.4.6. Each case checks one JSON-serializable observation. The comparison includes exact string equality where the result is JSON text. These are direct codemod checks. Detection and end-to-end migration are separate. The new build changed 75 examples. Among the 20 prior probes, the required nullable field already worked and a dictionary validator was deliberately left for review.

### Iterations and research

1. Propagate method overrides across known model ancestry and direct imports. Avoid guessing through unknown mixins. Resolve quoted parameter types and simple factory results statically. Keep root model methods and docstrings. The [Pydantic migration guide](https://docs.pydantic.dev/2.12/migration/) describes the switch to RootModel and compact JSON output. The new serializer uses JSON-mode model_dump plus standard dumps for supported arguments.
2. The [NumPy 2 migration guide](https://numpy.org/doc/2.0/numpy_2_0_migration_guide.html) and [release notes](https://numpy.org/doc/2.0/release/2.0.0-notes.html) informed the cast, matrix, infinity and ptp transformations. Limit array method rewriting to recognized constructors and simple bindings. Avoid executing project modules for type inference.
3. Probing 21 further examples exposed failures on mixed imports and directly imported cast, and a warning on multi-statement factories. Added support for these patterns. The probe set is now a regression suite, not an unseen evaluation.
4. Resolve qualified names on demand, keep the source snapshot within the workflow run, and reuse the detection plan during rewriting. The harness checks identical findings, code, rule IDs and validity with and without plan reuse. No global source cache is needed.

## Timing

Four measured batches per configuration across two worker processes, after warm-up, alternating the version order. Each batch detects changes on 52 individually parsed files and invokes rewriting for all 52, including controls. Disk I/O, initial parsing, executing the generated programs and startup are outside these timings. Each column reports its own median, so component medians need not sum to the combined median.

| Configuration | Detection | Rewrite | Combined | Observed combined range |
|---|---:|---:|---:|---:|
| Previous build | 967 ms | 992 ms | 1,965 ms | 1,870–1,999 ms |
| Current, independent calls | 745 ms | 740 ms | 1,492 ms | 1,478–1,505 ms |
| Current, workflow plan reuse | 735 ms | 27 ms | 761 ms | 730–797 ms |

Independent calls improved by 24.1%. Reusing the plan cuts another 49.0% relative to independent calls on this build. Roughly 97% of remaining median time is in detection. Removing rewrite time entirely at unchanged detection cost would save about 27 ms. This conditional bound does not preclude faster detection. The original scope-blind build previously took 77 ms and had much worse accuracy. This cycle compares against the later scope-aware implementation.

## Where the proof stops

* **Observed value ceiling.** 99 matches exhaust the 99 available points. This says nothing about inputs outside those checks. No warnings were suppressed in the value comparison.
* **Warnings.** The existing dictionary each_item test requires manual review. The legacy validator still emits a deprecation warning. Replacing mat with asmatrix preserves matrix semantics and NumPy emits a pending deprecation warning. Converting matrices to arrays can change multiplication behavior.
* **Ambiguous dispatch.** The added test `test_ambiguous_dispatch_boundary` invokes the very same item.dict() expression with a model and an unrelated class. Leaving the expression alone preserves both values with one warning. Changing only the method name to model_dump raises AttributeError on the unrelated object. No single choice between these spellings can preserve both results and avoid the warning. Runtime dispatch, a different API, or further evidence could solve that wider problem.
* **Other limits.** Dynamic factories, indirect re-exports, runtime monkey patches, custom JSON encoders, and complex array subclasses need further evidence. Passing probes does not establish a global optimum.

## Original suite timings

Both final comparisons used identical copies of the original 97 tests with pytest's configured pythonpath overridden to load the selected source tree. Each timing includes starting pytest. All 97 tests passed in every run. The 25 new tests were run separately and passed in 2.75 s of pytest time.

| Order | Previous build | Final build |
|---|---:|---:|
| Final then previous | 57.66 s | 71.22 s |
| Previous then final, reporting slowest tests | 59.36 s | 61.17 s |
| Median of both comparisons | 58.51 s | 66.19 s |

The full suite was slower by 13.1% at the median of two runs. In the profiled pair, the DriftBench/endpoint test took 25.81 s before and 28.98 s after, Pydantic end-to-end took 8.04 s and 6.38 s, and HTTPX end-to-end took 8.94 s and 9.16 s. These integration timings vary and do not isolate a cause. An earlier development run took 57.65 s before and 75.19 s partway through implementation. It overlapped other work and is excluded from the final comparison.

## Reproduction

Use the [reference dependencies](compare_codemods.md#reproduction) and keep the pre-cycle snapshot under `.driftguard/pre_limits_cycle` in this workspace. It contains the prior uncommitted source, tests, pyproject and hashes. The snapshot is ignored by Git. A clean checkout alone cannot reproduce this exact baseline.

```powershell
.venv/Scripts/python.exe benchmarks/limits_cycle.py
.venv/Scripts/python.exe -m pytest tests/test_limits_cycle.py
```

[Benchmark code](limits_cycle.py) · [Per-case results and timing samples](limits_cycle.json) · [Additional tests](../tests/test_limits_cycle.py)

