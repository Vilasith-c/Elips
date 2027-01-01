"""DriftGuard AI CLI (`crawl`, `bench`, `migrate`, `serve`, `health`)."""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

import uvicorn

from driftguard.agents.workflow import MigrationWorkflow
from driftguard.analysis.api_diff import diff_python_api
from driftguard.analysis.resolver import check_requirements_with_pypi
from driftguard.api.app import create_app
from driftguard.bench.fixtures import materialize_httpx_fixture, materialize_pydantic_fixture
from driftguard.bench.runner import run_full_driftbench
from driftguard.config import DriftGuardConfig
from driftguard.ingestion.blood_browser import BloodBrowserCrawler
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.rag.blooddb_adapter import BloodDBAdapter
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore
from driftguard.telemetry import OTelTracer


def _init_stack(cfg: DriftGuardConfig) -> tuple[SQLiteBranchingStore, VersionAwareHybridRetriever, OTelTracer]:
    store = SQLiteBranchingStore(cfg.store_path)
    seed = build_seed_corpus()
    if len(store.list_chunks("main")) < len(seed):
        store.put_chunks(seed, branch="main")
        store.snapshot("seed-v2", branch="main")
    return store, VersionAwareHybridRetriever(store, rrf_k=cfg.rrf_k), OTelTracer(cfg.trace_file)


def main() -> None:
    parser = argparse.ArgumentParser(prog="driftguard", description="DriftGuard AI (Hybrid Python + Blood stack)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check Blood stack, store, and gateway health")

    p_crawl = sub.add_parser("crawl", help="Crawl a public doc URL with blood-browser-0.1.10 (WSL2)")
    p_crawl.add_argument("url")

    p_mig = sub.add_parser("migrate", help="Run migration pipeline on a fixture or local repo")
    p_mig.add_argument("--fixture", choices=["httpx", "pydantic"], default="httpx")
    p_mig.add_argument("--repo", default=None)
    p_mig.add_argument("--package", default="httpx")
    p_mig.add_argument("--from-ver", default="0.27.0")
    p_mig.add_argument("--to-ver", default="0.28.0")
    p_mig.add_argument("--skip-tests", action="store_true")

    sub.add_parser("bench", help="Run DriftBench ablations and Migration Time Machine")

    p_res = sub.add_parser("resolve", help="Check dependency conflicts in requirements.txt or pyproject.toml")
    p_res.add_argument("manifest")

    p_diff = sub.add_parser("api-diff", help="Griffe-style AST signature diff between two Python files")
    p_diff.add_argument("old_file")
    p_diff.add_argument("new_file")

    sub.add_parser("mcp", help="Run zero-dependency JSON-RPC 2.0 stdio MCP server")

    p_srv = sub.add_parser("serve", help="Start FastAPI server and interactive dashboard")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)

    args = parser.parse_args()
    cfg = DriftGuardConfig()

    if args.cmd == "health":
        store, _, _ = _init_stack(cfg)
        crawler = BloodBrowserCrawler(cfg)
        bdb = BloodDBAdapter(cfg)
        print(
            json.dumps(
                {
                    "docs_indexed": len(store.list_chunks("main")),
                    "branches": store.list_branches(),
                    "snapshots": store.list_snapshots(),
                    "blood_browser_available": crawler.is_available(),
                    "blooddb": asdict(bdb.status()),
                },
                indent=2,
            )
        )
        return

    if args.cmd == "crawl":
        crawler = BloodBrowserCrawler(cfg)
        res = crawler.fetch_markdown(args.url)
        print(
            json.dumps(
                {
                    "url": res.url,
                    "backend": res.backend,
                    "duration_ms": res.duration_ms,
                    "chars": len(res.markdown),
                    "injection_flagged": res.injection_flagged,
                    "error": res.error,
                },
                indent=2,
            )
        )
        return

    if args.cmd == "migrate":
        _, retriever, tracer = _init_stack(cfg)
        wf = MigrationWorkflow(cfg, retriever, tracer)
        if args.repo:
            rep = wf.run(Path(args.repo), args.package, args.from_ver, args.to_ver, run_tests=not args.skip_tests)
        else:
            with tempfile.TemporaryDirectory(prefix="dg_cli_") as tmp:
                if args.fixture == "pydantic":
                    repo = materialize_pydantic_fixture(Path(tmp) / "pydantic_app")
                    rep = wf.run(repo, "pydantic", "1.10.0", "2.0.0", as_of_date="2023-08-01T00:00:00Z", run_tests=not args.skip_tests)
                else:
                    repo = materialize_httpx_fixture(Path(tmp) / "httpx_app")
                    rep = wf.run(repo, "httpx", "0.27.0", "0.28.0", as_of_date="2024-12-01T00:00:00Z", run_tests=not args.skip_tests)
        print(json.dumps(rep.model_dump(exclude={"patches": {"__all__": {"original_code", "migrated_code"}}}), indent=2))
        return

    if args.cmd == "bench":
        _, retriever, tracer = _init_stack(cfg)
        out = run_full_driftbench(cfg, retriever, tracer)
        print(json.dumps(out, indent=2))
        if not out["ci_eval_gate_passed"]:
            raise SystemExit(1)
        return

    if args.cmd == "resolve":
        mpath = Path(args.manifest)
        text = mpath.read_text(encoding="utf-8")
        rep = check_requirements_with_pypi(text, cfg, is_pyproject=mpath.name.endswith(".toml"))
        print(json.dumps(rep.to_dict(), indent=2))
        if not rep.compatible:
            raise SystemExit(1)
        return

    if args.cmd == "api-diff":
        old_src = Path(args.old_file).read_text(encoding="utf-8")
        new_src = Path(args.new_file).read_text(encoding="utf-8")
        diffs = diff_python_api(old_src, new_src)
        print(json.dumps({"count": len(diffs), "breaking_changes": diffs}, indent=2))
        return

    if args.cmd == "mcp":
        from driftguard.mcp_server import run_stdio_server

        run_stdio_server(cfg)
        return

    if args.cmd == "serve":
        uvicorn.run(create_app(cfg), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
