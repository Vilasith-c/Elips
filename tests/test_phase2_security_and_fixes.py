"""Phase 2 regression tests: gateway secret redaction (both prompt parts), roots_property, corpus label guard."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from driftguard.analysis.codemods import apply_codemod
from driftguard.config import DriftGuardConfig
from driftguard.gateway.router import InferenceGateway
from driftguard.telemetry import OTelTracer


def _fake_github_token() -> str:
    return "ghp_" + "A1b2C3" * 6


def _fake_openai_key() -> str:
    return "sk-" + "proj-" + "Z9y8X7" * 5


def _make_fake_client(content: str = "ok") -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"choices": [{"message": {"content": content}}], "model": "mock-model"}
    client = MagicMock()
    client.__enter__.return_value = client
    client.post.return_value = resp
    return client


@pytest.mark.parametrize("backend_mode", ["openrouter", "llama_blood"])
def test_gateway_redacts_secrets_in_both_prompt_components(
    tmp_path: Path, backend_mode: str
) -> None:
    cfg = DriftGuardConfig()
    cfg.allow_paid_models = False
    cfg.openrouter_api_key = "test-placeholder" if backend_mode == "openrouter" else None
    cfg.openrouter_model = "openrouter/free"

    gw = InferenceGateway(cfg, OTelTracer(tmp_path / "traces.jsonl"))
    prefix_secret = _fake_github_token()
    suffix_secret = _fake_openai_key()
    fake_client = _make_fake_client()

    with (
        patch.object(gw, "probe_llama_blood", return_value=(backend_mode == "llama_blood")),
        patch("driftguard.gateway.router.httpx.Client", return_value=fake_client),
    ):
        res = gw.complete(
            trace_id=f"t-redact-{backend_mode}",
            shared_prefix=f"repo context token={prefix_secret}",
            task_suffix=f"migrate this file key={suffix_secret}",
            prefix_hash="deadbeef",
        )

    payload = fake_client.post.call_args.kwargs["json"]
    sys_msg = payload["messages"][0]["content"]
    usr_msg = payload["messages"][1]["content"]

    assert prefix_secret not in sys_msg
    assert prefix_secret not in usr_msg
    assert suffix_secret not in sys_msg
    assert suffix_secret not in usr_msg
    assert "[REDACTED:GITHUB_TOKEN]" in sys_msg
    assert "[REDACTED:OPENAI_KEY]" in usr_msg
    assert res.redacted_secrets == 2
    assert res.estimated_cost_usd == 0.0


def test_roots_property_migrates_self_root_cleanly() -> None:
    src = (
        "from pydantic import BaseModel\n"
        "class Row(BaseModel):\n"
        "    __root__: int\n"
        "    @property\n"
        "    def value(self):\n"
        "        return self.__root__\n"
        "result = Row(__root__=8).value\n"
    )
    migrated, rules, ast_ok = apply_codemod(src, "pydantic")
    assert ast_ok is True
    assert "PYD-V2-ROOT" in rules
    assert "RootModel[int]" in migrated
    assert "return self.root" in migrated
    assert "self.__root__" not in migrated
    assert "Row(root=8).value" in migrated

    # Runtime check on installed Pydantic v2
    ns: dict = {}
    exec(compile(migrated, "<test_roots_property>", "exec", dont_inherit=True), ns)  # noqa: S102
    assert ns["result"] == 8


def test_roots_property_skips_shadowed_property_decorator() -> None:
    src = (
        "from pydantic import BaseModel\n"
        "def property(fn): return fn\n"
        "class Row(BaseModel):\n"
        "    __root__: int\n"
        "    @property\n"
        "    def value(self):\n"
        "        return self.__root__\n"
    )
    migrated, _, ast_ok = apply_codemod(src, "pydantic")
    assert ast_ok is True
    assert "return self.__root__" in migrated


def test_corpus_label_validator_blocks_alembic_sqlalchemy_mismatch() -> None:
    from driftguard.ingestion.corpus import validate_doc_package_label

    ok, reason = validate_doc_package_label(
        "alembic",
        "https://docs.sqlalchemy.org/en/20/changelog/changelog_20.html",
    )
    assert ok is False
    assert "alembic" in reason

    ok_good, _ = validate_doc_package_label(
        "alembic",
        "https://alembic.sqlalchemy.org/en/latest/changelog.html",
    )
    assert ok_good is True

    ok_canary, _ = validate_doc_package_label(
        "httpx",
        "https://example.invalid/untrusted-issue-comment",
        document_type="community_note",
    )
    assert ok_canary is True

