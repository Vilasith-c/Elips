"""Mine 20 real, merged public GitHub dependency migration PRs across 5 families.

Stores strictly read-only source snapshots locally under `.driftguard/real_world_bench/`
(gitignored) so Phase 4/5 evaluations are offline, reproducible, and never expose human
patches to DriftGuard. NEVER executes downloaded repository code.

Quota-friendly design:
- Reuses cached search JSONs in `.driftguard/cache/github_prs_v2/` when present.
- Uses at most 4 unauthenticated Search API calls (`numpy`, `pydantic`, `sqlalchemy`, `httpx`).
- Fetches PR metadata (`base.sha`, `merge_commit_sha`, `head.sha`) from REST API.
- Fetches unified `.diff` from `patch-diff.githubusercontent.com` and raw before/after files
  from `raw.githubusercontent.com` (0 REST API quota).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

BENCH_ROOT = Path(".driftguard/real_world_bench")
CACHE_DIR = Path(".driftguard/cache/github_prs_v2")
MANIFEST_PATH = Path("benchmarks/repository_manifest.json")

HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "DriftGuard-AI-Benchmark/1.0",
}

DIFF_FILE_RE = re.compile(r"^diff --git a/(.*?) b/(.*?)$")

# High-signal regex proving a PR actually migrates a target API (used ONLY to filter eligibility).
FAMILY_PATTERNS: dict[str, re.Pattern[str]] = {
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
    "sqlalchemy": re.compile(r"(?:declarative_base\s*\(\s*\)|\.query\s*\([^)]+\)\.(?:all|first)\s*\(\s*\))"),
}

SEARCH_QUERIES: dict[str, str] = {
    "numpy": "is:pr is:merged language:python numpy 2.0 float_ OR NaN OR Inf OR product OR row_stack OR unicode_",
    "pydantic": "is:pr is:merged language:python pydantic v2 model_dump OR model_validate OR ConfigDict OR field_validator",
    "sqlalchemy": "is:pr is:merged language:python sqlalchemy 2.0 declarative_base DeclarativeBase",
    "httpx": "is:pr is:merged language:python httpx ASGITransport AsyncClient app=",
}

# Target 20 eligible PRs split 50/50 dev/frozen (2 dev + 2 frozen per family).
TARGETS: dict[str, int] = {
    "pydantic": 4,
    "httpx": 4,
    "fastapi": 4,
    "numpy": 4,
    "pandas": 2,
    "sqlalchemy": 2,
}


def _repo_slug_from_url(repo_url: str) -> str:
    # https://api.github.com/repos/owner/repo -> owner/repo
    parts = repo_url.rstrip("/").split("/")
    return f"{parts[-2]}/{parts[-1]}"


def _safe_id(family: str, repo: str, pr_number: int) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{family}_{repo}_{pr_number}")
    return slug[:80]


def _parse_changed_py_files(diff_text: str) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    """Return (changed_py_paths, removed_lines_by_file, added_lines_by_file)."""
    files: list[str] = []
    removed: dict[str, list[str]] = {}
    added: dict[str, list[str]] = {}
    cur_file: str | None = None
    is_new_or_deleted = False

    for line in diff_text.splitlines():
        m = DIFF_FILE_RE.match(line)
        if m:
            a_path, b_path = m.group(1), m.group(2)
            is_new_or_deleted = False
            if a_path == b_path and b_path.endswith(".py"):
                cur_file = b_path
                files.append(cur_file)
                removed[cur_file] = []
                added[cur_file] = []
            else:
                cur_file = None
            continue
        if cur_file is None:
            continue
        if line.startswith(("new file mode", "deleted file mode")):
            is_new_or_deleted = True
            if cur_file in files:
                files.remove(cur_file)
                removed.pop(cur_file, None)
                added.pop(cur_file, None)
            cur_file = None
            continue
        if is_new_or_deleted:
            continue
        if line.startswith("-") and not line.startswith("---"):
            removed[cur_file].append(line[1:])
        elif line.startswith("+") and not line.startswith("+++"):
            added[cur_file].append(line[1:])

    return files, removed, added


def _load_candidates(client: httpx.Client, family: str) -> list[dict[str, Any]]:
    """Collect candidate PR items from cached search JSONs or live GitHub search."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(raw_list: list[dict[str, Any]]) -> None:
        for it in raw_list:
            url = it.get("html_url", "")
            if not url or url in seen:
                continue
            seen.add(url)
            items.append(it)

    # First prioritize already-confirmed PRs from benchmarks/driftbench_real_prs.json
    prev_path = Path("benchmarks/driftbench_real_prs.json")
    if prev_path.exists():
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
        for pr in prev.get("prs", []):
            if pr.get("package") == family and pr.get("removed_api_lines", 0) > 0:
                repo = pr["repo"]
                _add(
                    [
                        {
                            "html_url": pr["html_url"],
                            "repository_url": f"https://api.github.com/repos/{repo}",
                            "number": pr["pr_number"],
                            "title": pr.get("title", ""),
                            "closed_at": pr.get("merged_at", ""),
                        }
                    ]
                )

    cache_file = CACHE_DIR / f"search_{family}.json"
    if cache_file.exists():
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            _add(raw)
        elif isinstance(raw, dict):
            _add(raw.get("items", []))

    if family in SEARCH_QUERIES and len(items) < 12:
        live_cache = BENCH_ROOT / "search_cache" / f"live_{family}.json"
        if live_cache.exists():
            _add(json.loads(live_cache.read_text(encoding="utf-8")))
        else:
            r = client.get(
                "https://api.github.com/search/issues",
                params={"q": SEARCH_QUERIES[family], "sort": "updated", "per_page": 25},
                headers=HEADERS,
                timeout=20.0,
            )
            if r.status_code == 200:
                found = r.json().get("items", [])
                live_cache.parent.mkdir(parents=True, exist_ok=True)
                live_cache.write_text(json.dumps(found, indent=2), encoding="utf-8")
                _add(found)
            else:
                print(f"[search:{family}] HTTP {r.status_code}: {r.text[:160]}")
            time.sleep(1.2)
    return items


def _fetch_raw_file(client: httpx.Client, repo: str, sha: str, path: str) -> str | None:
    url = f"https://raw.githubusercontent.com/{repo}/{sha}/{path}"
    try:
        r = client.get(url, timeout=20.0, follow_redirects=True)
        if r.status_code != 200:
            return None
        if len(r.content) > 500_000:
            return None
        return r.text
    except httpx.HTTPError:
        return None


def main() -> None:
    BENCH_ROOT.mkdir(parents=True, exist_ok=True)
    diffs_dir = BENCH_ROOT / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)

    selected: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    api_calls_used = 0
    max_api_calls = 36

    with httpx.Client(headers=HEADERS, timeout=20.0, follow_redirects=True) as client:
        for family, target_n in TARGETS.items():
            cands = _load_candidates(client, family)
            got = 0
            seen_repos: set[str] = set()
            pat = FAMILY_PATTERNS[family]
            print(f"\n=== Family: {family} (target={target_n}, candidates={len(cands)}) ===")

            for it in cands:
                if got >= target_n:
                    break
                if api_calls_used >= max_api_calls:
                    rejected.append(
                        {"family": family, "url": it.get("html_url"), "reason": "api_budget_exhausted"}
                    )
                    break

                repo = _repo_slug_from_url(it["repository_url"])
                if repo.lower() in seen_repos:
                    continue
                pr_num = int(it["number"])
                title = it.get("title", "")

                # Step 1: Fetch unified diff first (0 REST API quota!) to check eligibility cheaply
                diff_url = f"https://patch-diff.githubusercontent.com/raw/{repo}/pull/{pr_num}.diff"
                try:
                    rd = client.get(diff_url, timeout=20.0)
                except httpx.HTTPError as exc:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": f"diff_err:{exc}"})
                    continue
                if rd.status_code != 200 or len(rd.content) > 1_000_000:
                    rejected.append(
                        {"family": family, "repo": repo, "pr": pr_num, "reason": f"diff_http_{rd.status_code}_or_large"}
                    )
                    continue
                diff_text = rd.text
                py_files, rem_map, add_map = _parse_changed_py_files(diff_text)
                if not py_files or len(py_files) > 12:
                    rejected.append(
                        {"family": family, "repo": repo, "pr": pr_num, "reason": f"py_file_count_{len(py_files)}"}
                    )
                    continue

                # Focus on files where removed lines actually contain a target legacy API pattern
                hit_files = [
                    fp for fp in py_files if any(pat.search(line) for line in rem_map.get(fp, []))
                ]
                if not hit_files:
                    rejected.append(
                        {"family": family, "repo": repo, "pr": pr_num, "reason": "no_target_legacy_api_in_removed_lines"}
                    )
                    continue

                # Step 2: Fetch exact base/merge/head commit SHAs from GitHub REST API (1 quota call)
                pr_api = f"https://api.github.com/repos/{repo}/pulls/{pr_num}"
                try:
                    rp = client.get(pr_api, timeout=20.0)
                    api_calls_used += 1
                except httpx.HTTPError as exc:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": f"api_err:{exc}"})
                    continue
                if rp.status_code != 200:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": f"api_http_{rp.status_code}"})
                    continue
                pr_data = rp.json()
                if not pr_data.get("merged"):
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": "not_merged"})
                    continue
                base_sha = pr_data.get("base", {}).get("sha", "")
                head_sha = pr_data.get("head", {}).get("sha", "")
                merge_sha = pr_data.get("merge_commit_sha") or head_sha
                if not base_sha or not merge_sha:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": "missing_shas"})
                    continue

                # Step 3: Download full pre-migration & post-migration files (0 REST quota!)
                cid = _safe_id(family, repo, pr_num)
                files_to_fetch = hit_files[:4]
                before_dir = BENCH_ROOT / "repos" / cid / "before"
                after_dir = BENCH_ROOT / "repos" / cid / "after"
                saved_files: list[str] = []
                for fp in files_to_fetch:
                    b_src = _fetch_raw_file(client, repo, base_sha, fp)
                    a_src = _fetch_raw_file(client, repo, merge_sha, fp)
                    if b_src is None or a_src is None:
                        continue
                    b_out = before_dir / fp
                    a_out = after_dir / fp
                    b_out.parent.mkdir(parents=True, exist_ok=True)
                    a_out.parent.mkdir(parents=True, exist_ok=True)
                    b_out.write_text(b_src, encoding="utf-8")
                    a_out.write_text(a_src, encoding="utf-8")
                    saved_files.append(fp)

                if not saved_files:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": "raw_fetch_failed"})
                    continue

                # Also fetch up to 2 untouched .py files from the same PR (as regression controls if present)
                control_files: list[str] = []
                for fp in py_files:
                    if fp in saved_files or len(control_files) >= 2:
                        continue
                    b_src = _fetch_raw_file(client, repo, base_sha, fp)
                    a_src = _fetch_raw_file(client, repo, merge_sha, fp)
                    if b_src is None or a_src is None:
                        continue
                    (before_dir / fp).parent.mkdir(parents=True, exist_ok=True)
                    (after_dir / fp).parent.mkdir(parents=True, exist_ok=True)
                    (before_dir / fp).write_text(b_src, encoding="utf-8")
                    (after_dir / fp).write_text(a_src, encoding="utf-8")
                    control_files.append(fp)

                diff_path = diffs_dir / f"{cid}.diff"
                diff_path.write_text(diff_text, encoding="utf-8")

                # Stratified deterministic split: even index -> dev, odd index -> frozen unseen eval
                split_name = "dev" if (got % 2 == 0) else "frozen"
                seen_repos.add(repo.lower())
                got += 1

                entry = {
                    "id": cid,
                    "family": family,
                    "split": split_name,
                    "repo": repo,
                    "pr_number": pr_num,
                    "html_url": pr_data.get("html_url", it.get("html_url")),
                    "title": pr_data.get("title", title),
                    "merged_at": pr_data.get("merged_at", ""),
                    "base_sha": base_sha,
                    "head_sha": head_sha,
                    "merge_commit_sha": merge_sha,
                    "target_files": saved_files,
                    "context_files": control_files,
                    "all_pr_py_files": py_files,
                    "removed_lines_by_file": {fp: rem_map.get(fp, []) for fp in saved_files},
                    "added_lines_by_file": {fp: add_map.get(fp, []) for fp in saved_files},
                    "diff_path": diff_path.as_posix(),
                    "before_dir": before_dir.as_posix(),
                    "after_dir": after_dir.as_posix(),
                    "container_runtime_status": "blocked_docker_daemon_stopped",
                }
                selected.append(entry)
                print(
                    f"  [OK {got}/{target_n}] [{split_name:6s}] {repo}#{pr_num} | "
                    f"base={base_sha[:7]} merge={merge_sha[:7]} | files={len(saved_files)}+{len(control_files)} | "
                    f"{entry['title'][:55]}"
                )

    manifest = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "selection_policy": (
            "Public merged GitHub PRs whose diff removes at least one target legacy API pattern. "
            "Stratified 50/50 split into dev and frozen unseen evaluation sets by discovery order. "
            "No human patches are exposed to DriftGuard."
        ),
        "container_isolation_status": (
            "Docker Desktop CLI is installed, but dockerDesktopLinuxEngine daemon is stopped. "
            "Per security policy, external repository pytest suites are NOT executed on the host "
            "and are marked infrastructure_blocked_docker_stopped."
        ),
        "github_rest_api_calls_used": api_calls_used,
        "total_eligible_prs": len(selected),
        "counts_by_family": {
            fam: sum(1 for e in selected if e["family"] == fam) for fam in TARGETS
        },
        "counts_by_split": {
            "dev": sum(1 for e in selected if e["split"] == "dev"),
            "frozen": sum(1 for e in selected if e["split"] == "frozen"),
        },
        "repositories": selected,
        "rejected_candidates": rejected,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\nSaved {len(selected)} eligible PRs ({manifest['counts_by_split']}) to {MANIFEST_PATH}")
    print(f"Counts by family: {manifest['counts_by_family']} | REST API calls used: {api_calls_used}")
    print(f"Rejected candidates logged: {len(rejected)}")


if __name__ == "__main__":
    main()
