# Frozen migration evaluation

The previous 99/99 was a ceiling on the development fixtures. The same modified build matched 14 of 24 fresh outputs, with 12 warning-free matches. One isolated counterexample shows an achievable improvement. No production file or earlier test was changed.

| Four probes per family | Previous | Modified |
|---|---:|---:|
| Inheritance and method collisions | 1 | 3 |
| Factory and annotation resolution | 3 | 4 |
| Root models | 0 | 1 |
| JSON serialization | 1 | 2 |
| NumPy namespace | 0 | 2 |
| NumPy array operations | 1 | 2 |
| **Matching observations** | **6/24** | **14/24** |
| **Warning-free matches** | **3/24** | **12/24** |

Seven unmodified programs still matched on the target libraries. All seven also matched after migration. The modified build preserved every success of the previous build. These are purposefully difficult, hand-written cases, not a random sample. They measure detector-selected deterministic edits. Unselected files run unchanged. A manual-review flag does not count as a successful migration by itself. The test compares one JSON observation per program, including exact serialized strings.

## Timings

Six measured batches per configuration on the same 24 files, in two fresh Python workers per build with a warm-up batch. Version order was previous, modified, modified, previous. Each worker alternated the modified paths and asserted equal findings and output source. Timings in milliseconds exclude initial parsing, process start, I/O and fixture execution. Each median is calculated independently.

| Mode | Detect | Rewrite | Total median | Total range |
|---|---:|---:|---:|---:|
| Previous build | 360.31 | 215.71 | 573.28 | 553–591 |
| Modified, separate calls | 353.39 | 241.23 | 598.15 | 565–737 |
| Modified, shared plan | 343.74 | 1.41 | 345.36 | 339–406 |

Shared planning took 39.8% less time than the previous build. Independent calls took 4.3% more at the median, with overlapping ranges. These measurements concern the migration stage only. The [prior full-suite timings](limits_cycle.md) use a different workload.

## Counterexample and remaining errors

The modified code for roots_property inherits RootModel[int] and constructs Row(root=8) but leaves self.__root__ inside a property. The generated property raises AttributeError. Replacing that one reference with self.root in a separate in-memory copy returned 8 without warnings, matching v1. This proves at least one more point is attainable on these fixtures with a targeted edit. It does not establish that every attribute with that spelling is safe to rename.

The other nine mismatches are a model_dump name collision flagged for review, a root classmethod constructor, the lost __root__ dictionary wrapper, UTC timestamp formatting, decimal numbers becoming strings, missing issctype and find_common_type, ptp following reshape, and itemset. A branching factory and a forward annotation defined before its class still use deprecated calls.

## Reproduction

Use the [previous workspace snapshot](limits_cycle.md#reproduction) and [runtime setup](compare_codemods.md#reproduction). Run `.venv/Scripts/python.exe benchmarks/frozen_holdout.py` from the project root. The [runner](frozen_holdout.py) checks both source fingerprints against the prior measurements, verifies the 18 pre-existing test and benchmark scripts and runs local examples on NumPy 1.23.5 / Pydantic 1.10.24 and NumPy 2.4.6 / Pydantic 2.14.4. The [raw results](frozen_holdout.json) contain all samples, expected values, actual outputs, warnings and detector rules.
