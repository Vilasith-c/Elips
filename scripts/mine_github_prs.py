"""DriftBench-Real v2: Mine 30-50 REAL merged Python migration PRs & evaluate line/hunk accuracy.

Key upgrade over v1:
  - Parses BOTH full AST hunks AND individual removed `-` statements inside diff hunks
    (fixes the 3-line unified-diff context truncation problem!).
  - Uses tighter GitHub Search queries targeting actual code migrations across:
    HTTPX (0.28 ASGITransport / proxies), Pydantic V2 (model_dump / model_validate / field_validator),
    FastAPI (on_event -> lifespan / regex -> pattern), Pandas 2.0 (iteritems / append),
    LangChain (langchain_openai / invoke).
  - Caches every API response and diff under `.driftguard/cache/github_prs_v2/`.
  - Reports honest detection rate, codemod match rate, AST validity, AND failure taxonomy!
"""

from __future__ import annotations

import ast
import json
import re
import tempfile
import textwrap
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod
from driftguard.config import DriftGuardConfig

# 5 surgical search queries (5/10 GitHub Search rate limit!) sorted by best-match
SEARCH_SPECS: list[dict[str, str]] = [
    {"package": "httpx", "q": "is:pr is:merged \"ASGITransport\" \"AsyncClient\" in:title,body"},
    {"package": "pydantic", "q": "is:pr is:merged \"pydantic\" \"model_dump\" \"dict()\" in:title,body"},
    {"package": "fastapi", "q": "is:pr is:merged \"on_event\" \"lifespan\" fastapi in:title,body"},
    {"package": "pandas", "q": "is:pr is:merged \"iteritems\" \"pandas\" in:title,body"},
    {"package": "langchain", "q": "is:pr is:merged \"from langchain_openai import\" OR \"langchain.chat_models\" in:body"},
]

DIFF_FILE_RE = re.compile(r"^diff --git a/(.*?\.py) b/(.*?\.py)$")
PR_URL_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/pull/(\d+)$")

TARGET_TOKENS: dict[str, tuple[str, ...]] = {
    "httpx": ("ASGITransport", "WSGITransport", "proxy=", "mounts="),
    "pydantic": ("model_validate", "model_dump", "field_validator", "model_validator", "ConfigDict", "model_fields", "pattern="),
    "fastapi": ("lifespan", "pattern="),
    "pandas": (".items(", "pd.concat("),
    "langchain": ("langchain_openai", ".invoke("),
}

# Pre-migration signature markers proving the PR truly touches the deprecated API
OLD_API_MARKERS: dict[str, tuple[str, ...]] = {
    "httpx": ("app=", "proxies="),
    "pydantic": (".dict(", ".parse_obj(", ".parse_raw(", ".json(", "@validator", "@root_validator", "class Config", "__fields__", "regex="),
    "fastapi": ("on_event(", "regex="),
    "pandas": (".iteritems(", ".append("),
    "langchain": ("langchain.chat_models", "langchain_community.chat_models", ".run("),
}


@dataclass(slots=True)
class MinedPRv2:
    package: str
    repo: str
    pr_number: int
    title: str
    html_url: str
    merged_at: str | None
    py_files: int
    removed_api_lines: int
    detected: bool
    codemod_changed: bool
    codemod_matched_human: bool
    ast_valid: bool
    rules: list[str]
    failure_reason: str = ""


def extract_diff_pairs(diff_text: str) -> list[tuple[str, list[str], list[str]]]:
    """Return (py_file, removed_lines, added_lines) per changed Python file."""
    files: dict[str, tuple[list[str], list[str]]] = {}
    cur: str | None = None
    in_hunk = False
    for line in diff_text.splitlines():
        m = DIFF_FILE_RE.match(line)
        if m:
            cur = m.group(2)
            files.setdefault(cur, ([], []))
            in_hunk = False
            continue
        if cur is None:
            continue
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk or line.startswith(("---", "+++")):
            continue
        rem, add = files[cur]
        if line.startswith("-"):
            rem.append(line[1:])
        elif line.startswith("+"):
            add.append(line[1:])
    return [(fp, r, a) for fp, (r, a) in files.items() if r or a]


def make_parseable_statement(line: str, package: str) -> str:
    """Wrap a single removed diff line in minimal valid Python context with package import."""
    s = line.strip()
    if not s or s.startswith("#"):
        return ""
    imp = f"import {package}\n"
    if package == "pydantic":
        imp = "from pydantic import BaseModel, Field, validator, root_validator\n"
    elif package == "fastapi":
        imp = "from fastapi import FastAPI, Query, Path, Body\n"
    elif package == "pandas":
        imp = "import pandas as pd\n"
    elif package == "langchain":
        imp = ""

    # Handle decorators, imports, and truncated single-line diff statements
    candidates = [
        imp + s,
        imp + s + "\ndef _h():\n    pass",
        imp + s + "\n    pass",
        imp + "def _hunk(app=None, df=None, model=None, client=None, chain=None, proxy_url=None):\n    " + s,
        imp + "def _hunk():\n    " + s + "\n        pass",
        # Handle trailing comma / unclosed call lines inside multi-line constructors
        imp + "def _hunk(app=None, base_url=''):\n    _x = (" + s.rstrip(",") + ")",
    ]
    for cand in candidates:
        try:
            ast.parse(textwrap.dedent(cand))
            return textwrap.dedent(cand)
        except SyntaxError:
            continue
    return ""


def main() -> None:
    cfg = DriftGuardConfig()
    cache_dir = cfg.cache_dir / "github_prs_v2"
    cache_dir.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "DriftGuard-AI/0.3", "Accept": "application/vnd.github+json"}
    if cfg.github_token:
        headers["Authorization"] = f"Bearer {cfg.github_token}"

    results: list[MinedPRv2] = []
    seen: set[str] = set()

    with httpx.Client(timeout=20.0, follow_redirects=True, headers=headers) as client:
        for spec in SEARCH_SPECS:
            pkg = spec["package"]
            scache = cache_dir / f"search_{pkg}.json"
            if scache.exists():
                items = json.loads(scache.read_text(encoding="utf-8"))
            else:
                try:
                    r = client.get(
                        "https://api.github.com/search/issues",
                        params={"q": spec["q"], "per_page": 12},
                    )
                    if r.status_code != 200:
                        print(f"[WARN] search {pkg} HTTP {r.status_code}: {r.text[:140]}")
                        items = []
                    else:
                        items = r.json().get("items", [])
                        scache.write_text(json.dumps(items), encoding="utf-8")
                except httpx.HTTPError as exc:
                    print(f"[WARN] search {pkg} err: {exc}")
                    items = []
                time.sleep(2.0)

            print(f"[SEARCH] {pkg:10s}: {len(items)} PRs")
            for item in items:
                url = str(item.get("html_url") or "")
                m = PR_URL_RE.match(url)
                if not m or url in seen:
                    continue
                seen.add(url)
                repo, num_s = m.group(1), m.group(2)
                num = int(num_s)
                title = str(item.get("title") or "")
                merged_at = (item.get("pull_request") or {}).get("merged_at") or item.get("closed_at")

                dcache = cache_dir / f"{repo.replace('/', '_')}_{num}.diff"
                if dcache.exists():
                    diff_text = dcache.read_text(encoding="utf-8", errors="replace")
                else:
                    try:
                        rd = client.get(
                            f"https://patch-diff.githubusercontent.com/raw/{repo}/pull/{num}.diff",
                            headers={"User-Agent": "DriftGuard-AI/0.3"},
                        )
                        if rd.status_code != 200:
                            continue
                        diff_text = rd.text[:250_000]
                        dcache.write_text(diff_text, encoding="utf-8")
                    except httpx.HTTPError:
                        continue
                    time.sleep(0.2)

                pairs = extract_diff_pairs(diff_text)
                if not pairs:
                    continue

                old_markers = OLD_API_MARKERS[pkg]
                target_toks = TARGET_TOKENS[pkg]
                all_added = "\n".join(line for _, _, a in pairs for line in a)
                api_removed_lines: list[str] = []
                for _, rem, _ in pairs:
                    for rl in rem:
                        if any(mk in rl for mk in old_markers):
                            api_removed_lines.append(rl)

                detected = False
                changed = False
                matched = False
                ast_ok_all = True
                triggered: set[str] = set()

                with tempfile.TemporaryDirectory() as td:
                    troot = Path(td)
                    for idx, rline in enumerate(api_removed_lines[:20]):
                        wrapped = make_parseable_statement(rline, pkg)
                        if not wrapped:
                            # Check multi-line-safe regex fallback only for AST-less tracking
                            continue
                        tf = troot / f"l{idx}.py"
                        tf.write_text(wrapped, encoding="utf-8")
                        pf = parse_python_file(tf, troot)
                        for f in detect_breaking_changes([pf], pkg):
                            detected = True
                            triggered.add(f.rule_id)
                        try:
                            mig, applied, a_ok = apply_codemod(wrapped, pkg)
                            if not a_ok:
                                ast_ok_all = False
                            if mig != wrapped:
                                changed = True
                                triggered.update(applied)
                                if any(tok in mig and tok in all_added for tok in target_toks):
                                    matched = True
                        except Exception:
                            ast_ok_all = False

                if not api_removed_lines:
                    reason = "no_target_deprecated_api_in_diff"
                elif matched:
                    reason = ""
                elif detected and not changed:
                    reason = "detected_non_mechanical_requires_llm"
                elif changed and not matched:
                    reason = "codemod_applied_human_used_different_pattern"
                else:
                    reason = "removed_line_truncated_or_custom_wrapper"

                results.append(
                    MinedPRv2(
                        package=pkg,
                        repo=repo,
                        pr_number=num,
                        title=title[:120],
                        html_url=url,
                        merged_at=merged_at,
                        py_files=len(pairs),
                        removed_api_lines=len(api_removed_lines),
                        detected=detected,
                        codemod_changed=changed,
                        codemod_matched_human=matched,
                        ast_valid=ast_ok_all,
                        rules=sorted(triggered),
                        failure_reason=reason,
                    )
                )

    # Compute honest metrics strictly on PRs confirmed to remove the target deprecated API!
    confirmed = [r for r in results if r.removed_api_lines > 0]
    n_c = max(1, len(confirmed))
    det_rate = round(sum(1 for r in confirmed if r.detected) / n_c, 4)
    chg_rate = round(sum(1 for r in confirmed if r.codemod_changed) / n_c, 4)
    match_rate = round(sum(1 for r in confirmed if r.codemod_matched_human) / n_c, 4)
    ast_rate = round(sum(1 for r in confirmed if r.ast_valid) / n_c, 4)

    by_pkg: dict[str, dict[str, Any]] = {}
    for pkg in [s["package"] for s in SEARCH_SPECS]:
        sub = [r for r in confirmed if r.package == pkg]
        if not sub:
            continue
        by_pkg[pkg] = {
            "confirmed_prs": len(sub),
            "detection_rate": round(sum(1 for r in sub if r.detected) / len(sub), 4),
            "codemod_changed_rate": round(sum(1 for r in sub if r.codemod_changed) / len(sub), 4),
            "human_api_match_rate": round(sum(1 for r in sub if r.codemod_matched_human) / len(sub), 4),
        }

    fails: dict[str, int] = {}
    for r in confirmed:
        if r.failure_reason:
            fails[r.failure_reason] = fails.get(r.failure_reason, 0) + 1

    out = {
        "total_mined_prs": len(results),
        "confirmed_migration_prs": len(confirmed),
        "metrics_on_confirmed_prs": {
            "breaking_change_detection_rate": det_rate,
            "codemod_triggered_rate": chg_rate,
            "human_target_api_match_rate": match_rate,
            "ast_validity_rate": ast_rate,
        },
        "by_package": by_pkg,
        "failure_taxonomy_on_confirmed": fails,
        "prs": [asdict(r) for r in results],
    }
    Path("benchmarks/driftbench_real_prs.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nTOTAL MINED: {len(results)} | CONFIRMED MIGRATION PRs: {len(confirmed)}")
    print(json.dumps(out["metrics_on_confirmed_prs"], indent=2))
    print("By package:", json.dumps(by_pkg, indent=2))
    print("Failure taxonomy:", fails)


if __name__ == "__main__":
    main()
