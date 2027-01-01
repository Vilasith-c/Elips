from pathlib import Path

from fastapi.testclient import TestClient

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod
from driftguard.api.app import create_app
from driftguard.bench.fixtures import materialize_fastapi_fixture
from driftguard.config import DriftGuardConfig
from driftguard.security import scan_patch_security


def test_strict_csp_external_js_and_constant_time_bearer_auth(tmp_path: Path) -> None:
    # 1) Unauthenticated local mode serves strict CSP with zero unsafe-inline on / and /api/*
    cfg = DriftGuardConfig(project_root=tmp_path)
    cfg.__post_init__()
    app = create_app(cfg)
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "script-src 'self'" in r_home.headers["Content-Security-Policy"]
    assert "unsafe-inline" not in r_home.headers["Content-Security-Policy"]
    assert "onclick=" not in r_home.text
    assert "/static/app.js" in r_home.text

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "innerHTML" not in r_js.text

    r_css = client.get("/static/style.css")
    assert r_css.status_code == 200
    app.state.store.close()

    # 2) Token-protected mode enforces Authorization: Bearer <token> via hmac.compare_digest
    cfg_auth = DriftGuardConfig(project_root=tmp_path / "auth")
    cfg_auth.api_token = "tok-" + "secure-" + "test-value-9876"
    app_auth = create_app(cfg_auth)
    c_auth = TestClient(app_auth)

    # /api/health stays public and reports auth_enabled=True
    r_h = c_auth.get("/api/health")
    assert r_h.status_code == 200
    assert r_h.json()["auth_enabled"] is True

    # Missing token -> 401; wrong token -> 403; valid token -> 200
    assert c_auth.get("/api/search", params={"q": "httpx"}).status_code == 401
    assert c_auth.get("/api/search", params={"q": "httpx"}, headers={"Authorization": "Bearer wrong"}).status_code == 403
    ok = c_auth.get(
        "/api/search",
        params={"q": "AsyncClient", "package": "httpx", "target_version": "0.28.0"},
        headers={"Authorization": f"Bearer {cfg_auth.api_token}"},
    )
    assert ok.status_code == 200
    assert ok.json()["results"][0]["chunk_id"] == "httpx-0.28-app-removed"
    app_auth.state.store.close()


def test_pydantic_configdict_and_langchain_codemods(tmp_path: Path) -> None:
    pyd_src = """from pydantic import BaseModel, root_validator

class User(BaseModel):
    name: str
    class Config:
        orm_mode = True
        allow_population_by_field_name = True
"""
    migrated, applied, ok = apply_codemod(pyd_src, "pydantic")
    assert ok is True
    assert "PYD-V2-CONFIG-DICT" in applied
    assert "PYD-V2-ROOT-VALIDATOR" in applied
    assert "model_config = ConfigDict(from_attributes=True" in migrated
    assert "populate_by_name=True" in migrated

    lc_file = tmp_path / "chain.py"
    lc_src = "from langchain.chat_models import ChatOpenAI\ndef ask(c):\n    return c.run('hi')\n"
    lc_file.write_text(lc_src, encoding="utf-8")
    pf = parse_python_file(lc_file, tmp_path)
    rules = {f.rule_id for f in detect_breaking_changes([pf], "langchain")}
    assert {"LC-03-CHATOPENAI-IMPORT", "LC-03-CHAIN-RUN"}.issubset(rules)

    lc_mig, lc_applied, lc_ok = apply_codemod(lc_src, "langchain")
    assert lc_ok is True
    assert "LC-03-CHATOPENAI-IMPORT" in lc_applied
    assert "from langchain_openai import ChatOpenAI" in lc_mig


def test_ast_cwe_gate_catches_obfuscated_sinks_and_fastapi_fixture(tmp_path: Path) -> None:
    orig = "def f(x):\n    return x\n"
    obf = "import importlib\ndef f(x):\n    m = __import__('os')\n    return importlib.import_module('pickle').loads(x)\n"
    hits = {h.rule_id for h in scan_patch_security(orig, obf)}
    assert "CWE-94_DYNAMIC_IMPORT" in hits
    assert "CWE-502_PICKLE" in hits

    fa_repo = materialize_fastapi_fixture(tmp_path / "fa_app")
    assert (fa_repo / "routes.py").exists()
    assert (fa_repo / "test_routes.py").exists()


def test_blooddb_adapter_live_roundtrip_if_installed() -> None:
    import uuid

    from driftguard.ingestion.corpus import build_seed_corpus
    from driftguard.rag.blooddb_adapter import BloodDBAdapter
    from driftguard.rag.embeddings import HashedCodeEmbedder

    cfg = DriftGuardConfig()
    unique_db = f"/tmp/dg_pytest_{uuid.uuid4().hex[:8]}.bdb"  # noqa: S108
    adapter = BloodDBAdapter(cfg, db_path_wsl=unique_db)
    st = adapter.status()
    if not st.available:
        return
    assert "0.9.0" in st.version_output
    corpus = build_seed_corpus()[:5]
    emb = HashedCodeEmbedder(dim=64)
    vecs = {c.chunk_id: [round(float(x), 4) for x in emb.embed(c.title + " " + c.content)] for c in corpus}
    assert adapter.init_db(memory=True) is True
    res = adapter.ingest_chunks(corpus, vectors=vecs)
    assert res["ok"] is True, res
    assert adapter.snapshot("snap-test") is True
    s = adapter.hybrid_search_explain(
        "AsyncClient app=app",
        limit=2,
        where=['package="httpx"', 'version="0.28.0"'],
        vector=vecs["httpx-0.28-app-removed"],
    )
    assert s["available"] is True
    assert "httpx-0.28-app-removed" in s.get("raw", "")
