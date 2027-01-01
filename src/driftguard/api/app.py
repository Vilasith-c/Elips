"""FastAPI backend & strict-CSP interactive dashboard for DriftGuard AI."""

from __future__ import annotations

import hmac
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from driftguard.agents.workflow import MigrationWorkflow
from driftguard.analysis.api_diff import diff_python_api
from driftguard.analysis.resolver import (
    check_requirements_with_pypi,
    resolve_conflicts_from_metadata,
)
from driftguard.bench.fixtures import (
    materialize_fastapi_fixture,
    materialize_httpx_fixture,
    materialize_pydantic_fixture,
)
from driftguard.bench.runner import run_full_driftbench
from driftguard.config import DriftGuardConfig
from driftguard.ingestion.blood_browser import BloodBrowserCrawler
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.rag.blooddb_adapter import BloodDBAdapter
from driftguard.rag.retriever import RetrievalMode, VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore
from driftguard.security import safe_resolve_under_root
from driftguard.telemetry import OTelTracer

STATIC_DIR = Path(__file__).parent / "static"


class MigrateRequest(BaseModel):
    fixture: str = "httpx"  # "httpx" | "pydantic" | "fastapi" | custom repo_path
    repo_path: str | None = None
    package: str | None = None
    current_version: str | None = None
    target_version: str | None = None
    as_of_date: str | None = None
    run_tests: bool = True


class CrawlRequest(BaseModel):
    url: str


class ResolveRequest(BaseModel):
    requirements_text: str
    is_pyproject: bool = False
    overrides: dict[str, str] | None = None
    requires_map: dict[str, list[str]] | None = None


class APIDiffRequest(BaseModel):
    old_source: str
    new_source: str


def create_app(config: DriftGuardConfig | None = None) -> FastAPI:
    cfg = config or DriftGuardConfig()
    store = SQLiteBranchingStore(cfg.store_path)
    seed = build_seed_corpus()
    if len(store.list_chunks("main")) < len(seed):
        store.put_chunks(seed, branch="main")
        store.snapshot("seed-v3", branch="main")
    retriever = VersionAwareHybridRetriever(store, rrf_k=cfg.rrf_k)
    tracer = OTelTracer(cfg.trace_file, otlp_endpoint=cfg.langfuse_otlp_endpoint)
    crawler = BloodBrowserCrawler(cfg)
    blooddb = BloodDBAdapter(cfg)
    workflow = MigrationWorkflow(cfg, retriever, tracer)

    def require_auth(authorization: str | None = Header(default=None)) -> None:
        """Constant-time Bearer token check when DRIFTGUARD_API_TOKEN is configured."""
        if not cfg.api_token:
            return
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing Bearer token",
            )
        presented = authorization[7:].strip().encode("utf-8")
        expected = cfg.api_token.encode("utf-8")
        if not hmac.compare_digest(presented, expected):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid Bearer token",
            )

    app = FastAPI(
        title="DriftGuard AI",
        version="0.3.0",
        docs_url=None if cfg.disable_docs else "/docs",
        redoc_url=None if cfg.disable_docs else "/redoc",
        openapi_url=None if cfg.disable_docs else "/openapi.json",
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg.allowed_hosts)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        resp: Response = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # Strict CSP — dashboard uses zero inline JS/CSS
        if request.url.path in {"/docs", "/redoc"}:
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data:;"
            )
        else:
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self';"
            )
        return resp

    app.state.config = cfg
    app.state.store = store
    app.state.retriever = retriever
    app.state.tracer = tracer
    app.state.crawler = crawler
    app.state.blooddb = blooddb
    app.state.workflow = workflow

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "store_backend": store.backend_name,
            "docs_indexed": len(store.list_chunks("main")),
            "branches": len(store.list_branches()),
            "snapshots": store.list_snapshots(),
            "auth_enabled": bool(cfg.api_token),
            "blood_stack": {
                "blood_browser_available": crawler.is_available(),
                "blood_browser_bin": cfg.blood_browser_bin,
                "blooddb": asdict(blooddb.status()),
                "llama_blood_online": workflow.gateway.probe_llama_blood(),
                "llama_blood_url": cfg.llama_blood_url,
            },
        }

    @app.get("/api/search", dependencies=[Depends(require_auth)])
    def search_rag(
        q: str = Query(..., min_length=1),
        package: str | None = None,
        current_version: str | None = None,
        target_version: str | None = None,
        as_of_date: str | None = None,
        mode: RetrievalMode = "version_aware_hybrid",
        top_k: int = 5,
    ) -> dict[str, Any]:
        results = retriever.retrieve(
            q,
            package=package,
            current_version=current_version,
            target_version=target_version,
            as_of_date=as_of_date,
            mode=mode,
            top_k=top_k,
        )
        return {"query": q, "mode": mode, "results": [r.model_dump() for r in results]}

    @app.post("/api/migrate", dependencies=[Depends(require_auth)])
    def migrate(req: MigrateRequest) -> dict[str, Any]:
        if req.repo_path:
            if cfg.allowed_repo_root is None:
                raise HTTPException(
                    status_code=403,
                    detail="Custom repo_path over HTTP requires DRIFTGUARD_ALLOWED_REPO_ROOT to be set.",
                )
            try:
                rpath = safe_resolve_under_root(Path(req.repo_path), cfg.allowed_repo_root)
            except ValueError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            if not rpath.exists():
                raise HTTPException(status_code=400, detail=f"repo_path not found: {rpath}")
            pkg = req.package or "httpx"
            cur = req.current_version or "0.27.0"
            tgt = req.target_version or "0.28.0"
            rep = workflow.run(rpath, pkg, cur, tgt, as_of_date=req.as_of_date, run_tests=req.run_tests)
            return rep.model_dump()

        with tempfile.TemporaryDirectory(prefix="driftguard_demo_") as tmp:
            root = Path(tmp)
            if req.fixture == "pydantic":
                rpath = materialize_pydantic_fixture(root / "pydantic_app")
                pkg, cur, tgt, as_of = "pydantic", "1.10.0", "2.0.0", "2023-08-01T00:00:00Z"
            elif req.fixture == "fastapi":
                rpath = materialize_fastapi_fixture(root / "fastapi_app")
                pkg, cur, tgt, as_of = "fastapi", "0.95.0", "0.115.0", "2024-12-01T00:00:00Z"
            else:
                rpath = materialize_httpx_fixture(root / "httpx_app")
                pkg, cur, tgt, as_of = "httpx", "0.27.0", "0.28.0", "2024-12-01T00:00:00Z"
            rep = workflow.run(rpath, pkg, cur, tgt, as_of_date=as_of, run_tests=req.run_tests)
            return rep.model_dump()

    @app.post("/api/crawl", dependencies=[Depends(require_auth)])
    def crawl(req: CrawlRequest) -> dict[str, Any]:
        res = crawler.fetch_markdown(req.url)
        return {
            "url": res.url,
            "backend": res.backend,
            "duration_ms": res.duration_ms,
            "content_hash": res.content_hash,
            "injection_flagged": res.injection_flagged,
            "injection_rules": res.injection_rules,
            "error": res.error,
            "markdown_preview": res.markdown[:2000],
        }

    @app.post("/api/resolve", dependencies=[Depends(require_auth)])
    def resolve_deps(req: ResolveRequest) -> dict[str, Any]:
        if req.requires_map is not None:
            from driftguard.analysis.resolver import parse_pyproject_text, parse_requirements_text

            pins = parse_pyproject_text(req.requirements_text) if req.is_pyproject else parse_requirements_text(req.requirements_text)
            if req.overrides:
                pins.update(req.overrides)
            return resolve_conflicts_from_metadata(pins, req.requires_map).to_dict()
        return check_requirements_with_pypi(
            req.requirements_text,
            cfg,
            overrides=req.overrides,
            is_pyproject=req.is_pyproject,
        ).to_dict()

    @app.post("/api/api-diff", dependencies=[Depends(require_auth)])
    def api_diff(req: APIDiffRequest) -> dict[str, Any]:
        try:
            diffs = diff_python_api(req.old_source, req.new_source)
        except SyntaxError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid Python syntax: {exc}") from exc
        return {"breaking_changes": diffs, "count": len(diffs)}

    @app.post("/api/export-pr", dependencies=[Depends(require_auth)])
    def export_pr(req: MigrateRequest) -> dict[str, Any]:
        """Generate a human-reviewable Markdown PR summary + unified .patch bundle."""
        data = migrate(req)
        tb = data.get("tests_before")
        tf = data.get("tests_after_final")
        lines = [
            f"## DriftGuard AI Migration: `{data['package']}` {data['current_version']} → {data['target_version']}",
            "",
            f"- **State:** `{data['state']}` ({data['recommendation']})",
            f"- **Risk:** `{data['risk_level']}` | **Files affected:** {len(data['impact']['affected_files'])}/{data['impact']['files_analyzed']}",
            f"- **Breaking changes:** {len(data['impact']['findings'])} | **Repair attempts:** {data['attempts']}",
            f"- **Tests:** {tb['passed']}/{tb['total']} → {tf['passed']}/{tf['total']}" if tb and tf else "- **Tests:** skipped",
            "",
            "### Evidence Citations",
        ]
        for ev in data.get("evidence", [])[:5]:
            lines.append(f"- [{ev['title']}]({ev['source_url']}) (`v{ev['version']}`, RRF `{ev['rrf_score']}`)")
        patch_bundle = "\n".join(p["unified_diff"] for p in data.get("patches", []))
        return {"markdown": "\n".join(lines), "patch": patch_bundle}

    @app.get("/api/bench", dependencies=[Depends(require_auth)])
    def bench() -> dict[str, Any]:
        return run_full_driftbench(cfg, retriever, tracer)

    @app.get("/api/traces", dependencies=[Depends(require_auth)])
    def traces(limit: int = 60) -> dict[str, Any]:
        return {"spans": tracer.recent(limit=limit)}

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    return app
