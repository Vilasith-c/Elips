from pathlib import Path

from fastapi.testclient import TestClient

from driftguard.analysis.api_diff import diff_python_api
from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod
from driftguard.analysis.resolver import parse_requirements_text, resolve_conflicts_from_metadata
from driftguard.api.app import create_app
from driftguard.config import DriftGuardConfig


def test_dependency_conflict_resolver_detects_real_conflict() -> None:
    pins = parse_requirements_text("google-genai==1.0.0\nwebsockets==12.0.0\n")
    requires_map = {"google-genai": ["websockets>=13.0.0", "httpx>=0.27"]}
    rep = resolve_conflicts_from_metadata(pins, requires_map)
    assert rep.compatible is False
    assert len(rep.conflicts) == 1
    assert rep.conflicts[0].dependency == "websockets"
    assert ">=13.0.0" in rep.conflicts[0].required_spec


def test_griffe_style_api_diff_detects_breaking_changes() -> None:
    old_src = """
class AsyncClient:
    def __init__(self, app=None, base_url=""):
        pass

def fetch(url, timeout=5.0):
    return url
"""
    new_src = """
class AsyncClient:
    def __init__(self, transport=None, base_url=""):
        pass

async def fetch(url, timeout):
    return url
"""
    diffs = diff_python_api(old_src, new_src)
    changes = {(d["symbol"], d["change"]) for d in diffs}
    assert ("AsyncClient.__init__", "removed_param") in changes
    assert ("fetch", "async_changed") in changes
    assert ("fetch", "default_removed") in changes


def test_fastapi_and_pandas_rules_and_codemods(tmp_path: Path) -> None:
    fa = tmp_path / "api.py"
    fa.write_text(
        "from fastapi import FastAPI, Query\napp = FastAPI()\n@app.on_event('startup')\nasync def s(): pass\n"
        "def q(x: str = Query('', regex='^a+$')): return x\n",
        encoding="utf-8",
    )
    pf = parse_python_file(fa, tmp_path)
    rules = {f.rule_id for f in detect_breaking_changes([pf], "fastapi")}
    assert {"FASTAPI-ON-EVENT", "FASTAPI-PARAM-REGEX"}.issubset(rules)
    migrated, applied, ok = apply_codemod(fa.read_text(encoding="utf-8"), "fastapi")
    assert ok and "FASTAPI-PARAM-REGEX" in applied and "pattern='^a+$'" in migrated

    pd_file = tmp_path / "etl.py"
    pd_file.write_text(
        "import pandas as pd\ndef run(df):\n    df = df.append({'a': 1})\n    return list(df.iteritems())\n",
        encoding="utf-8",
    )
    pf_pd = parse_python_file(pd_file, tmp_path)
    rules_pd = {f.rule_id for f in detect_breaking_changes([pf_pd], "pandas")}
    assert {"PANDAS-2-APPEND", "PANDAS-2-ITERITEMS"}.issubset(rules_pd)
    mig_pd, applied_pd, ok_pd = apply_codemod(pd_file.read_text(encoding="utf-8"), "pandas")
    assert ok_pd and "PANDAS-2-ITERITEMS" in applied_pd and ".items()" in mig_pd


def test_hardened_api_headers_and_new_endpoints(tmp_path: Path) -> None:
    cfg = DriftGuardConfig(project_root=tmp_path)
    cfg.__post_init__()
    app = create_app(cfg)
    client = TestClient(app)

    r_h = client.get("/api/health")
    assert r_h.status_code == 200
    assert r_h.headers["X-Content-Type-Options"] == "nosniff"
    assert r_h.headers["X-Frame-Options"] == "DENY"

    # Custom repo_path must be rejected when DRIFTGUARD_ALLOWED_REPO_ROOT is unset
    r_mig = client.post("/api/migrate", json={"repo_path": str(tmp_path)})
    assert r_mig.status_code == 403

    r_res = client.post(
        "/api/resolve",
        json={
            "requirements_text": "google-genai==1.0.0\nwebsockets==12.0.0",
            "requires_map": {"google-genai": ["websockets>=13.0.0"]},
        },
    )
    assert r_res.status_code == 200
    assert r_res.json()["compatible"] is False

    r_diff = client.post(
        "/api/api-diff",
        json={"old_source": "def f(a, b=1): pass", "new_source": "def f(a): pass"},
    )
    assert r_diff.status_code == 200
    assert r_diff.json()["count"] == 1

    r_pr = client.post("/api/export-pr", json={"fixture": "httpx", "run_tests": False})
    assert r_pr.status_code == 200
    assert "DriftGuard AI Migration" in r_pr.json()["markdown"]
    assert "ASGITransport" in r_pr.json()["patch"]
    app.state.store.close()
