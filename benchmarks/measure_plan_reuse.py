"""Diagnostic only. Compare two public calls with one shared plan on the fixed 52 inputs."""

import ast
import json
import statistics
from pathlib import Path
from time import perf_counter

from compare_codemods import CASES
from time_original_suite import ROOT, fingerprint

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import ParsedFile, _SymbolVisitor
from driftguard.analysis.codemods import apply_codemod
from driftguard.analysis.scoped import scoped_plan


def main():
    inputs = []
    for group, items in CASES.items():
        pkg = "pydantic" if group.startswith(("methods", "models", "pydantic")) else "numpy"
        for key, source in items.items():
            name = group + "_" + key + ".py"
            lines = source.splitlines()
            visitor = _SymbolVisitor(name, lines)
            visitor.visit(ast.parse(source))
            parsed = ParsedFile(
                name,
                source,
                lines,
                imports=visitor.imports,
                definitions=visitor.definitions,
                usages=visitor.usages,
            )
            inputs.append((parsed, pkg))

    def public(file, pkg):
        hits = detect_breaking_changes([file], pkg)
        code, rules, valid = apply_codemod(file.source, pkg)
        return code, rules, valid, sorted({(f.rule_id, f.line) for f in hits})

    def shared(file, pkg):
        code, events, review = scoped_plan(file.source, pkg)
        compile(code, "<migration>", "exec", dont_inherit=True)
        return code, sorted({r for r, _ in events}), True, sorted(set(events + review))

    def timed(fn):
        start = perf_counter()
        results = [fn(file, pkg) for file, pkg in inputs]
        elapsed = 1000 * (perf_counter() - start)
        return results, elapsed

    expected, _ = timed(public)
    assert timed(shared)[0] == expected
    runs = {"public": [], "shared": []}
    for i in range(4):
        for fn in (public, shared) if i % 2 == 0 else (shared, public):
            results, ms = timed(fn)
            assert results == expected
            runs[fn.__name__].append(ms)
    report = dict(
        source=fingerprint(ROOT / "src"),
        cases=len(inputs),
        runs_ms=runs,
        median_ms={k: statistics.median(v) for k, v in runs.items()},
    )
    print(report)
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
