"""Phase 4 real-world GitHub PR benchmark harness (static + AST + diff + specialist tools).

Security contract:
- NEVER executes downloaded external repository code on the host.
- NEVER exposes human `after_dir`, `diff_path`, or `added_lines_by_file` to DriftGuard.
- Uses ONLY local deterministic computation (0 live LLM calls, $0.00 cost).
- Records container runtime tests honestly as `blocked_docker_daemon_stopped`.
"""

from __future__ import annotations

import argparse
import ast
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import scan_repository
from driftguard.analysis.codemods import apply_codemod, make_unified_diff

MANIFEST_PATH = Path("benchmarks/repository_manifest.json")
RESULTS_PATH = Path("benchmarks/real_world_results.json")

LEGACY_PATTERNS: dict[str, re.Pattern[str]] = {
    "pydantic": re.compile(
        r"(?:\.dict\s*\(|\.json\s*\(|\.parse_obj\s*\(|\.parse_raw\s*\(|\.from_orm\s*\(|"
        r"class\s+Config\s*:|orm_mode\s*=|@validator\s*\(|@root_validator\s*\(|__root__\s*:)"
    ),
    "httpx": re.compile(
        r"(?:AsyncClient\s*\([^)]*\bapp\s*=|Client\s*\([^)]*\bapp\s*=|\bproxies\s*=)"
    ),
    "fastapi": re.compile(
        r"(?:@[\w.]+\.on_event\s*\(\s*['\"](?:startup|shutdown)['\"]|\b(?:Query|Path|Body|Header|Cookie)\s*\([^)]*\bregex\s*=)"
    ),
    "numpy": re.compile(
        r"\bnp\.(?:float_|complex_|Inf|Infinity|infty|NaN|NAN|round_|product|cumproduct|"
        r"unicode_|string_|alltrue|sometrue|row_stack|NINF|PINF|int|float|bool|object|complex)\b"
    ),
    "pandas": re.compile(r"\.(?:iteritems|append)\s*\("),
    "sqlalchemy": re.compile(
        r"(?:declarative_base\s*\(\s*\)|\.query\s*\([^)]+\)\.(?:all|first)\s*\(\s*\))"
    ),
}

TARGET_API_TOKENS: dict[str, list[str]] = {
    "pydantic": [
        "model_dump", "model_dump_json", "model_validate", "model_validate_json",
        "model_config", "ConfigDict", "from_attributes", "field_validator",
        "model_validator", "RootModel", "pattern=", "model_fields",
    ],
    "httpx": ["ASGITransport", "WSGITransport", "transport=", "proxy=", "mounts="],
    "fastapi": ["lifespan", "asynccontextmanager", "pattern="],
    "numpy": [
        "float64", "complex128", "inf", "nan", "round", "prod", "cumprod",
        "str_", "bytes_", "all", "any", "vstack", "asmatrix", "builtins",
        "np.int", "int(", "float(", "bool(", "object", "complex",
    ],
    "pandas": ["items(", "concat("],
    "sqlalchemy": ["DeclarativeBase", "select(", ".scalars("],
}


def _process_rss_kb() -> float:
    """Fast zero-overhead current process RSS in KB (Windows ctypes / POSIX fallback)."""
    if sys.platform == "win32":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        handle = k32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return round(pmc.PeakWorkingSetSize / 1024.0, 1)
    try:
        import resource
        return round(float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss), 1)
    except Exception:
        return 0.0


def _check_ast_valid(code: str) -> bool:
    try:
        compile(code, "<bench>", "exec", dont_inherit=True)
        return True
    except (SyntaxError, ValueError, RecursionError):
        return False


def _static_warning_check(files: dict[str, str], family: str) -> tuple[bool, list[str]]:
    """Run Ruff static syntax/deprecated-API check without executing repo code."""
    rules = "E9,NPY001,NPY201" if family == "numpy" else "E9"
    with tempfile.TemporaryDirectory(prefix="dg_ruff_") as tmp:
        root = Path(tmp)
        for rel, content in files.items():
            out = root / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(content, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "ruff", "check", "--select", rules, "--output-format", "json", str(root)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        try:
            items = json.loads(proc.stdout) if proc.stdout.strip() else []
        except json.JSONDecodeError:
            return proc.returncode == 0, [proc.stdout[:200]]
        codes = sorted({f"{it.get('code')}:{it.get('message', '')[:60]}" for it in items})
        return len(items) == 0, codes


def _extract_human_target_tokens(added_lines: list[str], family: str) -> set[str]:
    joined = "\n".join(added_lines)
    return {tok for tok in TARGET_API_TOKENS.get(family, []) if tok in joined}


def _extract_expected_matches(code: str, family: str, expected_tokens: set[str]) -> set[str]:
    return {tok for tok in expected_tokens if tok in code}


def _run_bump_pydantic(before_dir: Path, files: list[str]) -> dict[str, Any]:
    bp_dir = Path(os.environ.get("TEMP", tempfile.gettempdir())) / "elips-bp08"
    if not bp_dir.exists():
        return {"available": False, "reason": "bump-pydantic_not_installed_in_temp"}
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="dg_bp_") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(before_dir, work)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(bp_dir) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        stderr_snip = ""
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "bump_pydantic", "."],
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            exit_code = proc.returncode
            stderr_snip = (proc.stderr or "")[-400:]
        except subprocess.TimeoutExpired:
            return {
                "available": True,
                "tool": "bump-pydantic==0.8.0",
                "exit_code": 124,
                "tool_error": True,
                "wall_ms": 30000.0,
                "changed_files": [],
                "ast_valid": True,
                "timeout": True,
                "outputs": {rel: (before_dir / rel).read_text(encoding="utf-8", errors="replace") for rel in files},
            }
        outputs: dict[str, str] = {}
        changed: list[str] = []
        ast_ok = True
        for rel in files:
            orig = (before_dir / rel).read_text(encoding="utf-8", errors="replace")
            cur = (work / rel).read_text(encoding="utf-8", errors="replace") if (work / rel).exists() else orig
            outputs[rel] = cur
            if cur != orig:
                changed.append(rel)
            if not _check_ast_valid(cur):
                ast_ok = False
        return {
            "available": True,
            "tool": "bump-pydantic==0.8.0",
            "exit_code": exit_code,
            "tool_error": exit_code != 0,
            "stderr_tail": stderr_snip if exit_code != 0 else "",
            "wall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "changed_files": changed,
            "ast_valid": ast_ok,
            "outputs": outputs,
        }


def _run_ruff_numpy(before_dir: Path, files: list[str]) -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="dg_npy_") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(before_dir, work)
        proc = subprocess.run(
            [
                sys.executable, "-m", "ruff", "check",
                "--select", "NPY001,NPY201",
                "--fix", "--unsafe-fixes",
                str(work),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        outputs: dict[str, str] = {}
        changed: list[str] = []
        ast_ok = True
        for rel in files:
            orig = (before_dir / rel).read_text(encoding="utf-8", errors="replace")
            cur = (work / rel).read_text(encoding="utf-8", errors="replace") if (work / rel).exists() else orig
            outputs[rel] = cur
            if cur != orig:
                changed.append(rel)
            if not _check_ast_valid(cur):
                ast_ok = False
        return {
            "available": True,
            "tool": "ruff (NPY001,NPY201 --fix --unsafe-fixes)",
            "exit_code": proc.returncode,
            "wall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "changed_files": changed,
            "ast_valid": ast_ok,
            "outputs": outputs,
        }


def evaluate_entry(entry: dict[str, Any]) -> dict[str, Any]:
    family = entry["family"]
    before_dir = Path(entry["before_dir"])
    target_files: list[str] = entry["target_files"]
    context_files: list[str] = entry.get("context_files", [])
    all_eval_files = target_files + context_files

    # Copy ONLY pre-migration files into isolated temp dir (never expose human after_dir/diff!)
    with tempfile.TemporaryDirectory(prefix="dg_eval_") as tmp:
        work = Path(tmp) / "before"
        shutil.copytree(before_dir, work)

        t_wall0 = time.perf_counter()
        t_cpu0 = time.process_time()

        parsed = scan_repository(work)
        plans: dict[str, Any] = {}
        findings = detect_breaking_changes(parsed, family, prepared=plans)

        outputs: dict[str, str] = {}
        changed_files: list[str] = []
        rules_by_file: dict[str, list[str]] = {}
        diffs: dict[str, str] = {}
        ast_ok = True

        for pf in parsed:
            rel = pf.file_path.replace("\\", "/")
            orig = pf.source
            code, rules, ok = apply_codemod(
                orig, family, prepared=plans.get(pf.file_path)
            )
            outputs[rel] = code
            rules_by_file[rel] = rules
            if not ok or not _check_ast_valid(code):
                ast_ok = False
            if code != orig:
                changed_files.append(rel)
                diffs[rel] = make_unified_diff(rel, orig, code)[:1500]

        wall_ms = round((time.perf_counter() - t_wall0) * 1000, 3)
        cpu_ms = round((time.process_time() - t_cpu0) * 1000, 3)
        peak_rss_kb = _process_rss_kb()

    cpu_util = round(min(100.0, (cpu_ms / wall_ms) * 100.0), 1) if wall_ms > 0 else 0.0

    # --- Post-hoc comparison against ground-truth human PR ---
    detected_files = sorted({f.file_path.replace("\\", "/") for f in findings})
    review_only_files = sorted(
        {
            f.file_path.replace("\\", "/")
            for f in findings
            if f.rule_id.endswith("REVIEW")
        }
    )
    target_set = set(target_files)
    context_set = set(context_files)
    det_set = set(detected_files)

    tp = len(det_set & target_set)
    fp = len(det_set & context_set)
    fn = len(target_set - det_set)

    # Check per-target-file legacy API removal & human replacement match
    pat = LEGACY_PATTERNS[family]
    file_details: dict[str, dict[str, Any]] = {}
    legacy_lines_total = 0
    legacy_lines_removed = 0
    human_tokens_total = 0
    human_tokens_matched = 0

    for rel in target_files:
        orig_src = (before_dir / rel).read_text(encoding="utf-8", errors="replace")
        mig_src = outputs.get(rel, orig_src)
        removed_human = entry["removed_lines_by_file"].get(rel, [])
        added_human = entry["added_lines_by_file"].get(rel, [])

        legacy_removed = [ln for ln in removed_human if pat.search(ln)]
        still_present = [ln for ln in legacy_removed if ln.strip() and ln.strip() in mig_src]
        removed_count = max(0, len(legacy_removed) - len(still_present))

        legacy_lines_total += len(legacy_removed)
        legacy_lines_removed += removed_count

        exp_toks = _extract_human_target_tokens(added_human, family)
        got_toks = _extract_expected_matches(mig_src, family, exp_toks)
        # Don't credit tokens that were already in the original file
        pre_toks = _extract_expected_matches(orig_src, family, exp_toks)
        new_exp = exp_toks - pre_toks
        new_got = got_toks - pre_toks

        human_tokens_total += len(new_exp)
        human_tokens_matched += len(new_got)

        file_details[rel] = {
            "detected": rel in det_set,
            "changed": rel in changed_files,
            "review_flagged": rel in review_only_files,
            "rules": rules_by_file.get(rel, []),
            "legacy_lines_in_pr": len(legacy_removed),
            "legacy_lines_changed": removed_count,
            "human_target_tokens_expected": sorted(new_exp),
            "human_target_tokens_matched": sorted(new_got),
            "changed_lines_count": sum(
                1 for ln in diffs.get(rel, "").splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
            ),
        }

    wrong_control_edits = sorted(set(changed_files) & context_set)
    # Static warning check on modified target outputs
    target_outputs = {rel: outputs.get(rel, "") for rel in all_eval_files if rel in outputs}
    warning_free, static_warnings = _static_warning_check(target_outputs, family)

    # Check if PR actually removed legacy lines matching AST-parseable syntax
    any_legacy_changed = legacy_lines_removed > 0
    all_legacy_changed = legacy_lines_total > 0 and legacy_lines_removed == legacy_lines_total
    tok_match_ok = (human_tokens_total == 0 and any_legacy_changed) or (
        human_tokens_total > 0 and human_tokens_matched == human_tokens_total
    )

    if not ast_ok or wrong_control_edits:
        status = "incorrect_edit"
    elif all_legacy_changed and tok_match_ok and warning_free:
        status = "matched_clean"
    elif any_legacy_changed or (det_set & target_set):
        status = "partial_or_review"
    else:
        status = "missed"

    # --- Specialist tool comparison ---
    specialist: dict[str, Any] = {"available": False, "reason": "no_local_specialist_cli"}
    if family == "pydantic":
        sp_res = _run_bump_pydantic(before_dir, all_eval_files)
        if sp_res.get("available"):
            sp_out = sp_res.pop("outputs")
            sp_rem = 0
            sp_tok = 0
            for rel in target_files:
                orig_src = (before_dir / rel).read_text(encoding="utf-8", errors="replace")
                cur_src = sp_out.get(rel, orig_src)
                leg = [ln for ln in entry["removed_lines_by_file"].get(rel, []) if pat.search(ln)]
                sp_rem += sum(1 for ln in leg if ln.strip() and ln.strip() not in cur_src)
                exp = _extract_human_target_tokens(entry["added_lines_by_file"].get(rel, []), family) - _extract_expected_matches(orig_src, family, _extract_human_target_tokens(entry["added_lines_by_file"].get(rel, []), family))
                sp_tok += len(_extract_expected_matches(cur_src, family, exp))
            sp_warn_free, sp_warns = _static_warning_check(sp_out, family)
            sp_res.update(
                {
                    "legacy_lines_changed": sp_rem,
                    "human_target_tokens_matched": sp_tok,
                    "wrong_control_edits": sorted(set(sp_res["changed_files"]) & context_set),
                    "warning_free_static": sp_warn_free,
                    "static_warnings": sp_warns,
                }
            )
        specialist = sp_res
    elif family == "numpy":
        sp_res = _run_ruff_numpy(before_dir, all_eval_files)
        sp_out = sp_res.pop("outputs")
        sp_rem = 0
        sp_tok = 0
        for rel in target_files:
            orig_src = (before_dir / rel).read_text(encoding="utf-8", errors="replace")
            cur_src = sp_out.get(rel, orig_src)
            leg = [ln for ln in entry["removed_lines_by_file"].get(rel, []) if pat.search(ln)]
            sp_rem += sum(1 for ln in leg if ln.strip() and ln.strip() not in cur_src)
            exp = _extract_human_target_tokens(entry["added_lines_by_file"].get(rel, []), family) - _extract_expected_matches(orig_src, family, _extract_human_target_tokens(entry["added_lines_by_file"].get(rel, []), family))
            sp_tok += len(_extract_expected_matches(cur_src, family, exp))
        sp_warn_free, sp_warns = _static_warning_check(sp_out, family)
        sp_res.update(
            {
                "legacy_lines_changed": sp_rem,
                "human_target_tokens_matched": sp_tok,
                "wrong_control_edits": sorted(set(sp_res["changed_files"]) & context_set),
                "warning_free_static": sp_warn_free,
                "static_warnings": sp_warns,
            }
        )
        specialist = sp_res

    return {
        "id": entry["id"],
        "family": family,
        "split": entry["split"],
        "repo": entry["repo"],
        "pr_number": entry["pr_number"],
        "html_url": entry["html_url"],
        "status": status,
        "container_runtime_status": "blocked_docker_daemon_stopped",
        "ast_valid": ast_ok,
        "warning_free_static": warning_free,
        "static_warnings": static_warnings,
        "tp_files": tp,
        "fp_files": fp,
        "fn_files": fn,
        "legacy_lines_total": legacy_lines_total,
        "legacy_lines_removed": legacy_lines_removed,
        "human_tokens_total": human_tokens_total,
        "human_tokens_matched": human_tokens_matched,
        "changed_files": changed_files,
        "wrong_control_edits": wrong_control_edits,
        "wall_ms": wall_ms,
        "cpu_ms": cpu_ms,
        "cpu_util_pct": cpu_util,
        "peak_python_mem_kb": peak_rss_kb,
        "api_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "actual_cost_usd": 0.0,
        "file_details": file_details,
        "diffs": diffs,
        "specialist": specialist,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {}
    tp = sum(r["tp_files"] for r in rows)
    fp = sum(r["fp_files"] for r in rows)
    fn = sum(r["fn_files"] for r in rows)
    prec = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
    f1 = round((2 * prec * rec) / (prec + rec), 4) if (prec + rec) else 0.0
    leg_tot = sum(r["legacy_lines_total"] for r in rows)
    leg_rem = sum(r["legacy_lines_removed"] for r in rows)
    tok_tot = sum(r["human_tokens_total"] for r in rows)
    tok_mat = sum(r["human_tokens_matched"] for r in rows)
    statuses: dict[str, int] = {}
    for r in rows:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    return {
        "prs": len(rows),
        "status_counts": statuses,
        "detection_precision": prec,
        "detection_recall": rec,
        "detection_f1": f1,
        "legacy_line_migration_rate": round(leg_rem / leg_tot, 4) if leg_tot else 0.0,
        "legacy_lines_removed": f"{leg_rem}/{leg_tot}",
        "human_target_token_match_rate": round(tok_mat / tok_tot, 4) if tok_tot else 0.0,
        "human_tokens_matched": f"{tok_mat}/{tok_tot}",
        "ast_valid_rate": round(sum(1 for r in rows if r["ast_valid"]) / len(rows), 4),
        "incorrect_modification_rate": round(
            sum(1 for r in rows if r["status"] == "incorrect_edit") / len(rows), 4
        ),
        "warning_free_static_rate": round(
            sum(1 for r in rows if r["warning_free_static"]) / len(rows), 4
        ),
        "total_wall_ms": round(sum(r["wall_ms"] for r in rows), 2),
        "median_wall_ms": round(sorted(r["wall_ms"] for r in rows)[len(rows) // 2], 2),
        "max_peak_mem_kb": round(max(r["peak_python_mem_kb"] for r in rows), 1),
        "avg_cpu_util_pct": round(sum(r["cpu_util_pct"] for r in rows) / len(rows), 1),
        "total_api_calls": sum(r["api_calls"] for r in rows),
        "total_tokens": sum(r["input_tokens"] + r["output_tokens"] for r in rows),
        "total_cost_usd": round(sum(r["actual_cost_usd"] for r in rows), 4),
        "container_pytest_recovery_rate": "blocked_docker_daemon_stopped",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(MANIFEST_PATH))
    ap.add_argument("--out", default=str(RESULTS_PATH))
    ap.add_argument("--split", choices=["all", "dev", "frozen"], default="all")
    args = ap.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    entries = manifest["repositories"]
    if args.split != "all":
        entries = [e for e in entries if e["split"] == args.split]

    rows = []
    for idx, e in enumerate(entries, 1):
        print(f"[{idx:2d}/{len(entries)}] Evaluating [{e['split']:6s}] {e['family']:10s} {e['repo']}#{e['pr_number']} ...", flush=True)
        res = evaluate_entry(e)
        print(f"       -> {res['status']:18s} | TP={res['tp_files']} FP={res['fp_files']} FN={res['fn_files']} | leg={res['legacy_lines_removed']}/{res['legacy_lines_total']} tok={res['human_tokens_matched']}/{res['human_tokens_total']} | {res['wall_ms']:.1f} ms", flush=True)
        rows.append(res)
    by_split = {
        sp: summarize([r for r in rows if r["split"] == sp])
        for sp in ("dev", "frozen")
        if any(r["split"] == sp for r in rows)
    }
    by_family = {
        fam: summarize([r for r in rows if r["family"] == fam])
        for fam in sorted({r["family"] for r in rows})
    }

    payload = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "manifest_path": args.manifest,
        "split_evaluated": args.split,
        "container_runtime_note": (
            "Docker Desktop Linux engine daemon is stopped on this host; "
            "external repository pytest runs are NOT executed on the host and "
            "are recorded honestly as blocked_docker_daemon_stopped."
        ),
        "overall": summarize(rows),
        "by_split": by_split,
        "by_family": by_family,
        "results": rows,
    }
    out_path = Path(args.out)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps({"overall": payload["overall"], "by_split": by_split, "by_family": by_family}, indent=2))
    print(f"\nSaved {len(rows)} real-world PR results to {out_path}")


if __name__ == "__main__":
    main()
