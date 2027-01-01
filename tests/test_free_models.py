from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from driftguard.config import DriftGuardConfig
from driftguard.gateway.router import (
    FREE_OPENROUTER_DEFAULT,
    InferenceGateway,
    is_free_openrouter_model,
)
from driftguard.telemetry import OTelTracer


def test_default_openrouter_model_is_free() -> None:
    cfg = DriftGuardConfig()
    assert cfg.openrouter_model == FREE_OPENROUTER_DEFAULT
    assert cfg.allow_paid_models is False


def test_is_free_openrouter_model() -> None:
    assert is_free_openrouter_model("openrouter/free") is True
    assert is_free_openrouter_model("nvidia/nemotron-3-ultra-550b-a55b:free") is True
    assert is_free_openrouter_model("qwen/qwen-2.5-coder-32b-instruct") is False
    assert is_free_openrouter_model("openai/gpt-4o") is False


def test_gateway_forces_free_model_when_paid_disallowed(tmp_path: Path) -> None:
    cfg = DriftGuardConfig()
    cfg.openrouter_api_key = "test-placeholder-key"
    cfg.openrouter_model = "qwen/qwen-2.5-coder-32b-instruct"  # paid model
    cfg.allow_paid_models = False

    gw = InferenceGateway(cfg, OTelTracer(tmp_path / "traces.jsonl"))

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"choices": [{"message": {"content": "ok"}}]}

    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.post.return_value = fake_resp

    with (
        patch.object(gw, "probe_llama_blood", return_value=False),
        patch("driftguard.gateway.router.httpx.Client", return_value=fake_client),
    ):
        res = gw.complete(
            trace_id="t-free",
            shared_prefix="prefix",
            task_suffix="suffix",
            prefix_hash="abc123",
        )

    sent_payload = fake_client.post.call_args.kwargs["json"]
    assert sent_payload["model"] == FREE_OPENROUTER_DEFAULT
    assert res.model == FREE_OPENROUTER_DEFAULT
    assert res.backend == "openrouter"
    assert res.estimated_cost_usd == 0.0
