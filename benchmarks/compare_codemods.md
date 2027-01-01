# Elips migration comparison

Elips matched all 43 migration outputs on the target runtime without warnings and left nine controls unchanged. The earlier build at f17b37b matched 15 of the original 28 outputs and preserved one control. The new rules were tuned on these cases. Use these figures for regression testing only.

[Original results](compare_codemods_before.json) | [Latest results and rewrites](compare_codemods.json) | [Benchmark](compare_codemods.py) | [Regression tests](../tests/test_scoped_migrations.py)

## Results

Each cell counts matching JSON values. The controls measure preserved behavior. Before and after use identical inputs for the first 37 snippets. The follow-up rows add 15 probes. The specialist column uses bump-pydantic 0.8.0 for Pydantic and Ruff 0.17.8 for NumPy.

| Case family | Before | After | Specialist |
|---|---:|---:|---:|
| Pydantic methods | 7/7 | 7/7 | 6/7 |
| Pydantic models | 3/8 | 8/8 | 7/8 |
| Legacy NumPy aliases | 5/5 | 5/5 | 4/5 |
| NumPy 2 removals | 0/8 | 8/8 | 8/8 |
| **Original migrations** | **15/28** | **28/28** | **25/28** |
| **Controls** | **1/9** | **9/9** | **9/9** |
| Additional Pydantic probes | No baseline | 10/10 | 8/10 |
| Additional NumPy probes | No baseline | 5/5 | 5/5 |
| **All migrations** | | **43/43** | **38/43** |
| **All migrations without warnings** | | **43/43** | **24/43** |

* Detection rose from 12/28 to 28/28 on the original cases. All 15 added cases were flagged. Control detections fell from one to zero. A file counts as detected when at least one rule fires. All 52 Elips outputs were unchanged on a second pass.
* Ruff NPY001 and NPY201 alone left two obsolete imports, giving 3/5 on the new NumPy probes. The table uses the stronger run with F401 cleanup, which scored 5/5 and also removed an unused import in one control. The legacy alias difference is np.bool identity with Python bool under NumPy 1.23.5. This assumption does not hold for every source version.
* bump-pydantic left method calls intact. Several calls still work with deprecation warnings, so runtime success and completed migration are separate metrics. The previous [real PR analysis](driftbench_real_prs.json) measured API matches and syntax. The results are not directly comparable.
* The comparison is specific to chosen versions, fixtures and tool settings. It does not estimate production accuracy, latency under load, or migration success on entire repositories.

## Research and iterations

The [Pydantic migration guide](https://pydantic.dev/docs/validation/latest/get-started/migration/) and [validator documentation](https://docs.pydantic.dev/latest/concepts/validators/) informed the rules for optional defaults, RootModel, model configuration and item validation. [NumPy's migration guide](https://numpy.org/doc/stable/numpy_2_0_migration_guide.html) recommends Ruff NPY201. We used [NPY001](https://docs.astral.sh/ruff/rules/numpy-deprecated-type-alias/) for earlier aliases. [bump-pydantic](https://github.com/pydantic/bump-pydantic) targets model definitions. [PyMigBench](https://ualberta-smr.github.io/PyMigBench/) studies migrations across libraries, so these within-library upgrades use a separate suite.

1. Replaced broad name matching with LibCST import and binding analysis. One mixed file now migrates a model call while leaving Other().json() intact. Ambiguous and shadowed names are skipped. Simple direct model imports can be resolved across files without running user code.
2. Corrected a runner error that omitted fixture modules from sys.modules. Replaying the saved original, Elips and specialist programs reproduced every baseline value, warning and error. Simple list validators now use Annotated and AfterValidator. Complex cases are flagged for review.
3. The added cases initially matched 13/15. A constant rejected a coercible integer string, and a pattern accepted an interior match. The scalar adapter and grouped start anchor corrected both. Negative checks now cover invalid constants, patterns and list items.
4. Added an AST filter before full metadata processing. A local timing probe on 34 Elips source files went from 6.52 to 3.49 seconds for Pydantic and 1.94 to 0.03 seconds for NumPy. Both scans found zero candidates. These single observations compare two development iterations on this machine. They exclude the initial repository scan.

## Security and remaining limits

* The scanner skips symlink files and paths resolving outside the repository. Generated Python blocks must compile. The scoped migration paths skip broad regex repairs and automatic whole-file LLM fallback. Unsupported findings require manual review.
* Selecting Docker now prevents host fallback when the executable is absent. The Docker command requests no new privileges. The default local pytest mode still executes repository code with host permissions. Only use local mode for trusted projects. The unavailable-Docker branch was tested with a mock. Docker Desktop's Linux engine was unavailable, so a live container was not validated. The configured image also needs pytest and project dependencies installed.
* Dynamic dispatch, re-exports, nested packages with complex relative imports, model factories and custom inheritance remain incomplete. Missing findings can still occur. Nullable defaults assume a v1 source and can change an intentionally required field in mixed-version code. Complex root models, custom validators, regex dialect differences and NumPy dtype semantics need manual review.
* The 52 cases check selected observations. Validation error details, every accepted input, serialized byte formatting and whole-repository integration remain outside this score. The next useful evaluation is a frozen set of independently selected real migrations with upstream tests in isolated environments. The other five migration packages remain outside this comparison.

## Verification

All 97 repository tests passed, including 19 new regression cases. Ruff passed for src, tests and the comparison harness. Git whitespace checks passed.

## Reproduction

Python 3.11.15, Windows, editable Elips environment with NumPy 2.4.6, Pydantic 2.14.4 and Ruff 0.17.8. Use fresh temporary dependency directories. From the project root run

```powershell
uv pip install --python .venv/Scripts/python.exe --target "$env:TEMP/elips-v1" numpy==1.23.5 pydantic==1.10.24
uv pip install --python .venv/Scripts/python.exe --target "$env:TEMP/elips-bp08" bump-pydantic==0.8.0 click==8.1.8 typer==0.12.5 libcst==1.10.0
.venv/Scripts/python.exe benchmarks/compare_codemods.py
```

The harness runs only locally defined snippets. It executes the original versions, the unmodified target baseline, Elips and the specialist transformations. It checks agreement with the JSON reference, warnings, detection, changed controls and repeat application. A failed Elips check exits with an error. Run the regression suite with `.venv/Scripts/python.exe -m pytest`.
