"""DriftBench reproducible historical migration fixtures (real runnable pytest repos!)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True, frozen=True)
class RetrievalEvalCase:
    case_id: str
    query: str
    package: str
    current_version: str
    target_version: str
    as_of_date: str | None
    api_seeds: list[str]
    relevant_chunk_ids: set[str]


RETRIEVAL_BENCH_CASES: list[RetrievalEvalCase] = [
    RetrievalEvalCase(
        case_id="httpx-app-removal",
        query="AsyncClient app=app TypeError unexpected keyword argument testing FastAPI",
        package="httpx",
        current_version="0.27.0",
        target_version="0.28.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["AsyncClient", "app="],
        relevant_chunk_ids={"httpx-0.28-app-removed"},
    ),
    RetrievalEvalCase(
        case_id="httpx-proxies-removal",
        query="httpx Client proxies dictionary removed how to configure proxy URL",
        package="httpx",
        current_version="0.27.0",
        target_version="0.28.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["Client", "proxies="],
        relevant_chunk_ids={"httpx-0.28-proxies-removed"},
    ),
    RetrievalEvalCase(
        case_id="httpx-compact-json",
        query="JSON request body serialization whitespace separators changed in 0.28",
        package="httpx",
        current_version="0.27.0",
        target_version="0.28.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["json="],
        relevant_chunk_ids={"httpx-0.28-json-compact"},
    ),
    RetrievalEvalCase(
        case_id="httpx-params-replace",
        query="query parameters params={} replaces existing URL query string",
        package="httpx",
        current_version="0.27.0",
        target_version="0.28.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["params="],
        relevant_chunk_ids={"httpx-0.28-params-replace"},
    ),
    RetrievalEvalCase(
        case_id="pydantic-parse-dict",
        query="migrate parse_obj and dict() json() methods on BaseModel",
        package="pydantic",
        current_version="1.10.0",
        target_version="2.0.0",
        as_of_date="2023-08-01T00:00:00Z",
        api_seeds=["parse_obj", "dict", "json"],
        relevant_chunk_ids={"pydantic-2.0-model-methods"},
    ),
    RetrievalEvalCase(
        case_id="pydantic-validators",
        query="validator decorator replaced by field_validator and model_validator",
        package="pydantic",
        current_version="1.10.0",
        target_version="2.0.0",
        as_of_date="2023-08-01T00:00:00Z",
        api_seeds=["validator"],
        relevant_chunk_ids={"pydantic-2.0-validators"},
    ),
    RetrievalEvalCase(
        case_id="pydantic-config-regex",
        query="class Config orm_mode and Field regex removed",
        package="pydantic",
        current_version="1.10.0",
        target_version="2.0.0",
        as_of_date="2023-08-01T00:00:00Z",
        api_seeds=["Config", "regex="],
        relevant_chunk_ids={"pydantic-2.0-config-regex"},
    ),
    RetrievalEvalCase(
        case_id="fastapi-lifespan",
        query="replace deprecated app.on_event startup shutdown with lifespan",
        package="fastapi",
        current_version="0.90.0",
        target_version="0.115.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["on_event"],
        relevant_chunk_ids={"fastapi-0.115-lifespan"},
    ),
    RetrievalEvalCase(
        case_id="fastapi-query-pattern",
        query="FastAPI Query regex parameter replaced by pattern",
        package="fastapi",
        current_version="0.95.0",
        target_version="0.115.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["Query", "regex="],
        relevant_chunk_ids={"fastapi-0.115-pattern"},
    ),
    RetrievalEvalCase(
        case_id="pandas-append-removed",
        query="DataFrame append removed in pandas 2.0 use pd.concat",
        package="pandas",
        current_version="1.5.0",
        target_version="2.0.0",
        as_of_date="2023-06-01T00:00:00Z",
        api_seeds=["append"],
        relevant_chunk_ids={"pandas-2.0-append-removed"},
    ),
    RetrievalEvalCase(
        case_id="pandas-iteritems-removed",
        query="DataFrame iteritems removed in pandas 2.0 migrate to items",
        package="pandas",
        current_version="1.5.0",
        target_version="2.0.0",
        as_of_date="2023-06-01T00:00:00Z",
        api_seeds=["iteritems"],
        relevant_chunk_ids={"pandas-2.0-iteritems-removed"},
    ),
    RetrievalEvalCase(
        case_id="langchain-chatopenai-import",
        query="ChatOpenAI moved from langchain.chat_models to langchain_openai",
        package="langchain",
        current_version="0.1.0",
        target_version="0.3.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["ChatOpenAI", "langchain.chat_models"],
        relevant_chunk_ids={"langchain-0.3-openai-decoupled"},
    ),
    RetrievalEvalCase(
        case_id="langchain-invoke-pydantic-v2",
        query="replace legacy chain.run with LCEL invoke and native Pydantic V2",
        package="langchain",
        current_version="0.1.0",
        target_version="0.3.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["run", "invoke"],
        relevant_chunk_ids={"langchain-0.3-invoke-pydantic-v2"},
    ),
]


def materialize_httpx_fixture(dest: Path) -> Path:
    """Create a real multi-file HTTPX 0.27 app with failing tests on HTTPX 0.28+."""
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "app.py").write_text(
        '''"""Minimal ASGI echo application."""
import json


async def asgi_app(scope, receive, send):
    assert scope["type"] == "http"
    body = b""
    while True:
        msg = await receive()
        body += msg.get("body", b"")
        if not msg.get("more_body", False):
            break
    payload = json.dumps({"path": scope["path"], "body": body.decode("utf-8")}, separators=(",", ":")).encode()
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": payload})
''',
        encoding="utf-8",
    )
    (dest / "client_factory.py").write_text(
        '''"""Shared HTTPX client builder — comments must survive LibCST codemod!"""
import httpx
from app import asgi_app


def make_test_client() -> httpx.AsyncClient:
    # Old HTTPX 0.27 shortcut removed in 0.28.0
    return httpx.AsyncClient(app=asgi_app, base_url="http://test")


def make_proxied_client(proxy_url: str) -> httpx.Client:
    # Legacy proxies= removed in 0.28.0
    return httpx.Client(proxies=proxy_url, timeout=5.0)
''',
        encoding="utf-8",
    )
    (dest / "service.py").write_text(
        '''"""Service wrapper depending transitively on client_factory."""
from client_factory import make_test_client


async def fetch_health() -> dict:
    async with make_test_client() as client:
        resp = await client.post("/health", json={"ok": True})
        return resp.json()
''',
        encoding="utf-8",
    )
    (dest / "test_service.py").write_text(
        '''"""Pytest suite validating HTTPX 0.28 compatibility & compact JSON body."""
import asyncio
import httpx
from service import fetch_health
from client_factory import make_proxied_client


def test_health_endpoint():
    data = asyncio.run(fetch_health())
    assert data["path"] == "/health"
    assert '"ok":true' in data["body"]


def test_proxied_client_builds():
    client = make_proxied_client("http://127.0.0.1:9999")
    assert isinstance(client, httpx.Client)
    client.close()


def test_compact_json_request_body():
    req = httpx.Request("POST", "http://test/items", json={"ok": True})
    assert req.content == b'{"ok": true}'
''',
        encoding="utf-8",
    )
    return dest


def materialize_pydantic_fixture(dest: Path) -> Path:
    """Create a real Pydantic V1 fixture that fails under Pydantic V2 until migrated."""
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "schemas.py").write_text(
        '''"""User schema written for Pydantic V1."""
from pydantic import BaseModel, Field


class UserRecord(BaseModel):
    username: str = Field(..., regex=r"^[a-z0-9_]+$")
    email: str


def load_user(payload: dict) -> UserRecord:
    # Removed in Pydantic V2
    return UserRecord.parse_obj(payload)


def dump_user(user: UserRecord) -> dict:
    return user.dict()


def field_names() -> list[str]:
    return list(UserRecord.__fields__.keys())
''',
        encoding="utf-8",
    )
    (dest / "service.py").write_text(
        '''"""Domain helper depending transitively on schemas."""
from schemas import dump_user, load_user


def roundtrip_user(payload: dict) -> dict:
    u = load_user(payload)
    return dump_user(u)
''',
        encoding="utf-8",
    )
    (dest / "test_schemas.py").write_text(
        '''"""Pytest suite verifying Pydantic V2 compatibility."""
from schemas import field_names
from service import roundtrip_user


def test_roundtrip_user():
    out = roundtrip_user({"username": "alice_1", "email": "a@example.com"})
    assert out == {"username": "alice_1", "email": "a@example.com"}


def test_field_names():
    assert "username" in field_names()
    assert "email" in field_names()
''',
        encoding="utf-8",
    )
    return dest


def materialize_fastapi_fixture(dest: Path) -> Path:
    """Create a real runnable FastAPI fixture using deprecated regex= (tested on FastAPI 0.170+)."""
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "routes.py").write_text(
        '''"""Minimal FastAPI app using legacy Query(regex=...)."""
from fastapi import FastAPI, Query

app = FastAPI()


@app.get("/items")
def read_items(code: str = Query(..., regex=r"^[A-Z]{3}$")):
    return {"code": code}
''',
        encoding="utf-8",
    )
    (dest / "test_routes.py").write_text(
        '''"""Pytest suite asserting pattern migration works with FastAPI 0.115+/0.170+."""
from pathlib import Path
from fastapi.testclient import TestClient
from routes import app


def test_items_route_works():
    client = TestClient(app)
    r = client.get("/items", params={"code": "ABC"})
    assert r.status_code == 200
    assert r.json() == {"code": "ABC"}


def test_no_legacy_regex_kwarg():
    import ast
    from pathlib import Path
    tree = ast.parse(Path("routes.py").read_text(encoding="utf-8"))
    kw_names = [
        kw.arg for node in ast.walk(tree) if isinstance(node, ast.Call) for kw in node.keywords
    ]
    assert "regex" not in kw_names
    assert "pattern" in kw_names
''',
        encoding="utf-8",
    )
    return dest
