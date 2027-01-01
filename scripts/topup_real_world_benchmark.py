"""Top up benchmarks/repository_manifest.json from 9 -> 20 real merged public GitHub PRs.

Preserves all already-collected PRs, sleeps gently to avoid patch-diff 429s, and falls back
to GitHub REST API diff (`Accept: application/vnd.github.v3.diff`) when needed.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mine_real_world_benchmark import (
    BENCH_ROOT,
    FAMILY_PATTERNS,
    HEADERS,
    MANIFEST_PATH,
    TARGETS,
    _fetch_raw_file,
    _parse_changed_py_files,
    _repo_slug_from_url,
    _safe_id,
)

TOPUP_QUERIES: dict[str, list[str]] = {
    "pydantic": [
        'is:pr is:merged language:python "model_dump" "pydantic"',
        'is:pr is:merged language:python "ConfigDict" "orm_mode"',
    ],
    "httpx": [
        'is:pr is:merged language:python "ASGITransport" "AsyncClient"',
        'is:pr is:merged language:python "httpx" "proxies"',
    ],
    "numpy": [
        'is:pr is:merged language:python "np.float_" "float64"',
        'is:pr is:merged language:python "np.NaN" "np.nan"',
        'is:pr is:merged language:python "np.product" "np.prod"',
    ],
    "pandas": [
        'is:pr is:merged language:python "iteritems" "items" pandas',
        'is:pr is:merged language:python "df.append" "pd.concat"',
    ],
}


def _fetch_diff(client: httpx.Client, repo: str, pr_num: int, use_api_fallback: bool = True) -> tuple[str | None, int, bool]:
    """Return (diff_text, status_code, used_api_quota)."""
    url = f"https://patch-diff.githubusercontent.com/raw/{repo}/pull/{pr_num}.diff"
    try:
        r = client.get(url, timeout=20.0)
        if r.status_code == 200 and len(r.content) <= 1_000_000:
            return r.text, 200, False
        if r.status_code == 429 and use_api_fallback:
            time.sleep(1.0)
            r2 = client.get(
                f"https://api.github.com/repos/{repo}/pulls/{pr_num}",
                headers={**HEADERS, "Accept": "application/vnd.github.v3.diff"},
                timeout=20.0,
            )
            if r2.status_code == 200 and len(r2.content) <= 1_000_000:
                return r2.text, 200, True
            return None, r2.status_code, True
        return None, r.status_code, False
    except httpx.HTTPError:
        return None, 0, False


def main() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    selected: list[dict[str, Any]] = list(manifest["repositories"])
    rejected: list[dict[str, Any]] = list(manifest.get("rejected_candidates", []))
    api_calls_used = int(manifest.get("github_rest_api_calls_used", 0))
    diffs_dir = BENCH_ROOT / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)

    seen_repos = {e["repo"].lower() for e in selected}
    seen_prs = {e["html_url"] for e in selected}

    with httpx.Client(headers=HEADERS, timeout=20.0, follow_redirects=True) as client:
        rl = client.get("https://api.github.com/rate_limit", timeout=10.0).json()["resources"]
        core_left = int(rl["core"]["remaining"])
        search_left = int(rl["search"]["remaining"])
        print(f"Starting top-up: have {len(selected)}/20 PRs | core={core_left} search={search_left}")

        for family in ("pydantic", "httpx", "numpy", "pandas"):
            have = sum(1 for e in selected if e["family"] == family)
            need = TARGETS[family] - have
            if need <= 0:
                continue
            print(f"\n=== Top-up {family}: have {have}, need {need} more ===")

            cands: list[dict[str, Any]] = []
            # Re-check cached pandas PRs from driftbench_real_prs.json first
            if family == "pandas":
                prev = json.loads(Path("benchmarks/driftbench_real_prs.json").read_text(encoding="utf-8"))
                for pr in prev.get("prs", []):
                    if pr.get("package") == "pandas" and pr.get("removed_api_lines", 0) > 0:
                        cands.append(
                            {
                                "html_url": pr["html_url"],
                                "repository_url": f"https://api.github.com/repos/{pr['repo']}",
                                "number": pr["pr_number"],
                                "title": pr.get("title", ""),
                            }
                        )

            for q in TOPUP_QUERIES.get(family, []):
                if search_left <= 0:
                    break
                r = client.get(
                    "https://api.github.com/search/issues",
                    params={"q": q, "sort": "updated", "per_page": 20},
                    timeout=20.0,
                )
                search_left -= 1
                if r.status_code == 200:
                    cands.extend(r.json().get("items", []))
                else:
                    print(f"  [search warn] HTTP {r.status_code} for {q[:45]}")
                time.sleep(1.5)

            # Deduplicate candidates
            dedup: list[dict[str, Any]] = []
            local_seen = set(seen_prs)
            for it in cands:
                u = it.get("html_url", "")
                if not u or u in local_seen:
                    continue
                local_seen.add(u)
                dedup.append(it)

            pat = FAMILY_PATTERNS[family]
            for it in dedup:
                if have >= TARGETS[family] or core_left <= 2:
                    break
                repo = _repo_slug_from_url(it["repository_url"])
                if repo.lower() in seen_repos:
                    continue
                pr_num = int(it["number"])

                time.sleep(0.8)
                diff_text, d_code, used_q = _fetch_diff(client, repo, pr_num, use_api_fallback=(core_left > 8))
                if used_q:
                    core_left -= 1
                    api_calls_used += 1
                if not diff_text:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": f"topup_diff_http_{d_code}"})
                    continue

                py_files, rem_map, add_map = _parse_changed_py_files(diff_text)
                if not py_files or len(py_files) > 25:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": f"topup_py_count_{len(py_files)}"})
                    continue
                hit_files = [fp for fp in py_files if any(pat.search(line) for line in rem_map.get(fp, []))]
                if not hit_files:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": "topup_no_target_legacy_api"})
                    continue

                rp = client.get(f"https://api.github.com/repos/{repo}/pulls/{pr_num}", timeout=20.0)
                core_left -= 1
                api_calls_used += 1
                if rp.status_code != 200:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": f"topup_api_http_{rp.status_code}"})
                    continue
                pr_data = rp.json()
                if not pr_data.get("merged"):
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": "topup_not_merged"})
                    continue
                base_sha = pr_data.get("base", {}).get("sha", "")
                head_sha = pr_data.get("head", {}).get("sha", "")
                merge_sha = pr_data.get("merge_commit_sha") or head_sha
                if not base_sha or not merge_sha:
                    continue

                cid = _safe_id(family, repo, pr_num)
                before_dir = BENCH_ROOT / "repos" / cid / "before"
                after_dir = BENCH_ROOT / "repos" / cid / "after"
                saved_files: list[str] = []
                for fp in hit_files[:4]:
                    b_src = _fetch_raw_file(client, repo, base_sha, fp)
                    a_src = _fetch_raw_file(client, repo, merge_sha, fp)
                    if b_src is None or a_src is None:
                        continue
                    (before_dir / fp).parent.mkdir(parents=True, exist_ok=True)
                    (after_dir / fp).parent.mkdir(parents=True, exist_ok=True)
                    (before_dir / fp).write_text(b_src, encoding="utf-8")
                    (after_dir / fp).write_text(a_src, encoding="utf-8")
                    saved_files.append(fp)
                if not saved_files:
                    rejected.append({"family": family, "repo": repo, "pr": pr_num, "reason": "topup_raw_fetch_failed"})
                    continue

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

                split_name = "dev" if (have % 2 == 0) else "frozen"
                seen_repos.add(repo.lower())
                seen_prs.add(pr_data.get("html_url", it.get("html_url")))
                have += 1

                entry = {
                    "id": cid,
                    "family": family,
                    "split": split_name,
                    "repo": repo,
                    "pr_number": pr_num,
                    "html_url": pr_data.get("html_url", it.get("html_url")),
                    "title": pr_data.get("title", it.get("title", "")),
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
                    f"  [OK {have}/{TARGETS[family]}] [{split_name:6s}] {repo}#{pr_num} | "
                    f"base={base_sha[:7]} merge={merge_sha[:7]} | files={len(saved_files)}+{len(control_files)} | "
                    f"{entry['title'][:52]}"
                )

    manifest["generated_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    manifest["github_rest_api_calls_used"] = api_calls_used
    manifest["total_eligible_prs"] = len(selected)
    manifest["counts_by_family"] = {
        fam: sum(1 for e in selected if e["family"] == fam) for fam in TARGETS
    }
    manifest["counts_by_split"] = {
        "dev": sum(1 for e in selected if e["split"] == "dev"),
        "frozen": sum(1 for e in selected if e["split"] == "frozen"),
    }
    manifest["repositories"] = selected
    manifest["rejected_candidates"] = rejected
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\nDONE: {len(selected)} eligible PRs ({manifest['counts_by_split']}) | by_family={manifest['counts_by_family']} | core_api_total={api_calls_used}")


if __name__ == "__main__":
    main()
