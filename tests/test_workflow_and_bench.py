from pathlib import Path

from fastapi.testclient import TestClient

from driftguard.agents.workflow import MigrationWorkflow
from driftguard.api.app import create_app
from driftguard.bench.fixtures import materialize_httpx_fixture, materialize_pydantic_fixture
from driftguard.bench.runner import run_full_driftbench
from driftguard.config import DriftGuardConfig
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore
from driftguard.telemetry import OTelTracer


def _build_env(tmp_path: Path):
    cfg = DriftGuardConfig(project_root=tmp_path)
    cfg.__post_init__()
    store = SQLiteBranchingStore(cfg.store_path)
    store.put_chunks(build_seed_corpus(), branch="main")
    retriever = VersionAwareHybridRetriever(store, rrf_k=cfg.rrf_k)
    tracer = OTelTracer(cfg.trace_file)
    return cfg, store, retriever, tracer


def test_httpx_e2e_triggers_repair_loop_and_passes(tmp_path: Path) -> None:
    cfg, store, retriever, tracer = _build_env(tmp_path)
    repo = materialize_httpx_fixture(tmp_path / "httpx_app")
    wf = MigrationWorkflow(cfg, retriever, tracer)
    rep = wf.run(repo, "httpx", "0.27.0", "0.28.0", as_of_date="2024-12-01T00:00:00Z", run_tests=True)

    assert rep.tests_before is not None and rep.tests_before.failed > 0
    assert rep.tests_after_initial is not None and rep.tests_after_initial.failed == 1
    assert rep.tests_after_final is not None and rep.tests_after_final.exit_code == 0
    assert rep.attempts >= 2
    assert rep.prefix_cache_hits >= 1
    assert rep.state == "human_approval"
    store.close()


def test_pydantic_e2e_passes(tmp_path: Path) -> None:
    cfg, store, retriever, tracer = _build_env(tmp_path)
    repo = materialize_pydantic_fixture(tmp_path / "pyd_app")
    wf = MigrationWorkflow(cfg, retriever, tracer)
    rep = wf.run(repo, "pydantic", "1.10.0", "2.0.0", as_of_date="2023-08-01T00:00:00Z", run_tests=True)

    assert rep.tests_before is not None and rep.tests_before.exit_code != 0
    assert rep.tests_after_final is not None and rep.tests_after_final.exit_code == 0
    assert rep.state == "human_approval"
    store.close()


def test_driftbench_ci_gate_and_fastapi_endpoints(tmp_path: Path) -> None:
    cfg, store, retriever, tracer = _build_env(tmp_path)
    bench = run_full_driftbench(cfg, retriever, tracer)
    assert bench["ci_eval_gate_passed"] is True
    store.close()

    app = create_app(cfg)
    client = TestClient(app)
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["docs_indexed"] >= 10

    r_search = client.get("/api/search", params={"q": "AsyncClient app=", "package": "httpx", "target_version": "0.28.0"})
    assert r_search.status_code == 200
    assert r_search.json()["results"][0]["chunk_id"] == "httpx-0.28-app-removed"

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "DriftGuard AI" in r_ui.text
    app.state.store.close()
