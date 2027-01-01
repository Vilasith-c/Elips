import importlib.util
from pathlib import Path

import networkx as nx
import numpy as np

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod
from driftguard.analysis.repo_graph import topological_migration_order
from driftguard.config import DriftGuardConfig
from driftguard.ingestion.blood_browser import _HTMLToMarkdown
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.mcp_server import handle_jsonrpc
from driftguard.rag.embeddings import (
    HashedCodeEmbedder,
    cosine_similarity,
    dequantize_int8,
    quantize_int8,
)
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def test_int8_quantization_4x_smaller_high_fidelity() -> None:
    emb = HashedCodeEmbedder(384)
    v = emb.embed("AsyncClient app shortcut removed in httpx 0.28 use ASGITransport")
    blob = quantize_int8(v)
    assert len(blob) == 4 + 384  # vs 4 * 384 = 1536 bytes (~3.96x smaller!)
    v_back = dequantize_int8(blob, 384)
    assert cosine_similarity(v, v_back) > 0.999


def test_content_hash_cache_skips_reembedding(tmp_path: Path) -> None:
    calls = 0

    class CountingEmbedder(HashedCodeEmbedder):
        def embed_batch(self, texts: list[str]) -> np.ndarray:
            nonlocal calls
            calls += len(texts)
            return super().embed_batch(texts)

    corpus = build_seed_corpus()
    store = SQLiteBranchingStore(tmp_path / "cache.sqlite", embedder=CountingEmbedder(384), use_int8=True)
    store.put_chunks(corpus, branch="main")
    first_calls = calls
    assert first_calls > 0
    # Second ingest of identical corpus must hit content_hash cache 100% (0 embed calls!)
    store.put_chunks(corpus, branch="main")
    assert calls == first_calls
    hits, total = store.last_cache_stats(corpus)
    assert hits == total
    store.close()


def test_structural_fastapi_lifespan_codemod_executes_cleanly(tmp_path: Path) -> None:
    src = '''from fastapi import FastAPI

app = FastAPI()

@app.on_event("startup")
async def on_start():
    app.state.ready = True

@app.on_event("shutdown")
async def on_stop():
    app.state.ready = False

@app.get("/ping")
def ping():
    return {"ready": app.state.ready}
'''
    migrated, applied, ok = apply_codemod(src, "fastapi")
    assert ok is True
    assert "FASTAPI-ON-EVENT" in applied
    assert "from contextlib import asynccontextmanager" in migrated
    assert "async def lifespan(app: FastAPI):" in migrated
    assert "yield" in migrated
    assert "lifespan=lifespan" in migrated
    assert "@app.on_event" not in migrated

    # Actually execute migrated FastAPI app via file import + TestClient!
    mod_path = tmp_path / "migrated_app.py"
    mod_path.write_text(migrated, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("migrated_app", mod_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from fastapi.testclient import TestClient

    with TestClient(mod.app) as client:
        r = client.get("/ping")
        assert r.status_code == 200
        assert r.json() == {"ready": True}


def test_pydantic_pre_validator_numpy2_and_sqlalchemy_rules(tmp_path: Path) -> None:
    pyd = """from pydantic import BaseModel, validator
class Item(BaseModel):
    name: str
    class Config:
        orm_mode = True
    @validator('name', pre=True)
    def clean(cls, v):
        return v.strip()
s = Item.schema()
c = Item.construct(name='x')
"""
    mig, applied, ok = apply_codemod(pyd, "pydantic")
    assert ok is True
    assert "ConfigDict" in mig
    assert "from pydantic import BaseModel, field_validator, ConfigDict" in mig
    assert "model_config = ConfigDict(from_attributes=True)" in mig
    assert "field_validator" in mig and "mode='before'" in mig
    assert "@classmethod" in mig
    assert "model_json_schema()" in mig and "model_construct(" in mig

    np_src = "import numpy as np\nx = np.float(1.0)\ny = np.int(2)\nz = np.float64(3.0)\n"
    np_file = tmp_path / "num.py"
    np_file.write_text(np_src, encoding="utf-8")
    rules = {f.rule_id for f in detect_breaking_changes([parse_python_file(np_file, tmp_path)], "numpy")}
    assert "NUMPY-2-DEPRECATED-ALIAS" in rules
    np_mig, np_app, np_ok = apply_codemod(np_src, "numpy")
    assert np_ok and "NUMPY-2-DEPRECATED-ALIAS" in np_app
    assert "x = float(1.0)" in np_mig and "y = int(2)" in np_mig
    assert "np.float64(3.0)" in np_mig  # MUST NOT rewrite valid explicit dtype!

    sa_file = tmp_path / "db.py"
    sa_file.write_text("from sqlalchemy.ext.declarative import declarative_base\nBase = declarative_base()\n", encoding="utf-8")
    sa_rules = {f.rule_id for f in detect_breaking_changes([parse_python_file(sa_file, tmp_path)], "sqlalchemy")}
    assert "SA-20-DECLARATIVE-BASE" in sa_rules


def test_topological_order_mcp_server_and_html_fallback(tmp_path: Path) -> None:
    g = nx.DiGraph()
    g.add_edge("service.py", "base.py")  # service imports base -> base MUST come first
    g.add_edge("api.py", "service.py")
    assert topological_migration_order(g, ["api.py", "service.py", "base.py"]) == ["base.py", "service.py", "api.py"]

    cfg = DriftGuardConfig(project_root=tmp_path)
    cfg.__post_init__()
    store = SQLiteBranchingStore(cfg.store_path)
    store.put_chunks(build_seed_corpus(), branch="main")
    ret = VersionAwareHybridRetriever(store, rrf_k=60)

    init_r = handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, cfg, ret)
    assert init_r is not None and init_r["result"]["serverInfo"]["name"] == "driftguard-ai"
    list_r = handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, cfg, ret)
    assert list_r is not None and len(list_r["result"]["tools"]) == 4
    call_r = handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "driftguard_search_docs", "arguments": {"query": "AsyncClient app=", "package": "httpx", "target_version": "0.28.0"}},
        },
        cfg,
        ret,
    )
    assert call_r is not None and call_r["result"]["isError"] is False
    assert "httpx-0.28-app-removed" in call_r["result"]["content"][0]["text"]
    store.close()

    parser = _HTMLToMarkdown()
    parser.feed("<html><head><script>evil()</script></head><body><h1>Title</h1><p>Hello world</p></body></html>")
    md = parser.markdown()
    assert "# Title" in md and "Hello world" in md and "evil" not in md


def test_loop2_security_gates_and_ssrf_redirect_guard(tmp_path: Path) -> None:
    from unittest.mock import MagicMock, patch

    from driftguard.ingestion.blood_browser import fetch_http_markdown_fallback
    from driftguard.security import redact_secrets, scan_patch_security

    # 1. Per-hop SSRF redirect blocking (302 -> cloud metadata IP MUST be blocked)
    mock_resp = MagicMock()
    mock_resp.status_code = 302
    mock_resp.headers = {"location": "http://169.254.169.254/latest/meta-data/"}
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = None

    with (
        patch("driftguard.ingestion.blood_browser.validate_outbound_url", side_effect=[(True, ""), (False, "Blocked private/reserved IP address: 169.254.169.254")]),
        patch("httpx.Client.stream", return_value=mock_resp),
    ):
        res = fetch_http_markdown_fallback("https://example.com/redirect")
    assert res.backend == "httpx-html-fallback-blocked"
    assert res.error is not None and "169.254.169.254" in res.error

    # 2. Expanded AI secret patterns (synthetic tokens built dynamically to avoid scanner false positives)
    anth = "sk-ant-" + ("a" * 28)
    hf = "hf_" + ("b" * 28)
    or_tok = "sk-or-v1-" + ("c" * 24)
    red = redact_secrets(f"a={anth} b={hf} c={or_tok}")
    assert red.redacted_count == 3
    assert set(red.matched_types) == {"ANTHROPIC_KEY", "HF_TOKEN", "OPENROUTER_KEY"}

    # 3. Expanded AST CWE checks (multi-line shell=True, verify=False, yaml.load without SafeLoader, getattr sink)
    bad = (
        "import subprocess, httpx, yaml, os\n"
        "subprocess.run(\n  ['ls'],\n  shell=True,\n)\n"
        "httpx.get('https://x.test',\n  verify=False,\n)\n"
        "yaml.load('a: 1')\n"
        "getattr(os, 'system')('id')\n"
    )
    hits = {h.rule_id for h in scan_patch_security("", bad)}
    assert {"CWE-78_SHELL_TRUE", "CWE-295_TLS_DISABLED", "CWE-502_YAML", "CWE-78_OS_SYSTEM"}.issubset(hits)

    # 4. Safe yaml.load with SafeLoader MUST NOT be flagged
    safe = "import yaml\nyaml.load('a: 1', Loader=yaml.SafeLoader)\n"
    assert not scan_patch_security("", safe)

    # 5. Fast O(1) flagged doc count matches chunk payloads
    store = SQLiteBranchingStore(tmp_path / "flags.sqlite", use_int8=True)
    corpus = build_seed_corpus()
    corpus[0].prompt_injection_flagged = True
    store.put_chunks(corpus, branch="main")
    assert store.count_flagged_docs(branch="main") >= 1
    store.close()

