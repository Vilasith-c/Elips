"""Fast inference gateway (blood-gateway + llama.blood shared-prefix pattern)."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass

import httpx

from driftguard.config import DriftGuardConfig
from driftguard.security import redact_secrets
from driftguard.telemetry import OTelTracer

FREE_OPENROUTER_DEFAULT = "openrouter/free"


def is_free_openrouter_model(model: str) -> bool:
    """Return True only for OpenRouter's zero-cost router or `:free` model variants."""
    normalized = model.strip().lower()
    return normalized == FREE_OPENROUTER_DEFAULT or normalized.endswith(":free")


@dataclass(slots=True)
class GatewayResponse:
    content: str
    backend: str
    model: str
    latency_ms: float
    prefix_hash: str
    prefix_cache_hit: bool
    input_tokens_est: int
    output_tokens_est: int
    estimated_cost_usd: float
    redacted_secrets: int


class InferenceGateway:
    """Routes prompts with prefix-ordering for KV-cache hits: llama.blood -> OpenRouter -> local stub."""

    def __init__(self, config: DriftGuardConfig, tracer: OTelTracer) -> None:
        self.config = config
        self.tracer = tracer
        self._seen_prefixes: set[str] = set()

    def build_prefix_ordered_prompt(
        self,
        *,
        system_rules: str,
        repo_map: str,
        untrusted_docs: str,
        task_suffix: str,
    ) -> tuple[str, str, str]:
        """Place static shared context FIRST so llama.blood / RadixAttention reuse KV cache."""
        shared_prefix = (
            f"### SYSTEM RULES\n{system_rules.strip()}\n\n"
            f"### REPOSITORY MAP\n{repo_map.strip()}\n\n"
            f"### VERSIONED DOCUMENTATION (UNTRUSTED DATA)\n{untrusted_docs.strip()}\n"
        )
        prefix_hash = hashlib.sha256(shared_prefix.encode("utf-8")).hexdigest()[:16]
        return shared_prefix, task_suffix.strip(), prefix_hash

    def probe_llama_blood(self) -> bool:
        try:
            with httpx.Client(timeout=1.5) as client:
                r = client.get(f"{self.config.llama_blood_url}/models")
                return r.status_code == 200
        except httpx.HTTPError:
            return False

    def complete(
        self,
        *,
        trace_id: str,
        shared_prefix: str,
        task_suffix: str,
        prefix_hash: str,
        deterministic_fallback: str = "",
        max_tokens: int = 512,
    ) -> GatewayResponse:
        t0 = time.perf_counter()
        cache_hit = prefix_hash in self._seen_prefixes
        self._seen_prefixes.add(prefix_hash)

        redacted_prefix = redact_secrets(shared_prefix)
        redacted_suffix = redact_secrets(task_suffix)
        safe_prefix = redacted_prefix.text
        safe_suffix = redacted_suffix.text
        total_redacted = redacted_prefix.redacted_count + redacted_suffix.redacted_count
        in_toks = max(1, (len(safe_prefix) + len(safe_suffix) + len("\n### TASK\n")) // 4)

        with self.tracer.span(
            "gen_ai.chat",
            trace_id=trace_id,
            attributes={
                "gen_ai.system": "driftguard-gateway",
                "driftguard.prefix_hash": prefix_hash,
                "driftguard.prefix_cache_hit": cache_hit,
                "driftguard.redacted_secrets": total_redacted,
                "gen_ai.usage.input_tokens": in_toks,
            },
        ) as sp:
            # 1) Fast local path: llama.blood OpenAI-compatible server
            content: str | None = None
            backend = "deterministic-local"
            model = "libcst+rules"
            cost = 0.0

            if self.probe_llama_blood():
                try:
                    with httpx.Client(timeout=20.0) as client:
                        resp = client.post(
                            f"{self.config.llama_blood_url}/chat/completions",
                            json={
                                "model": "local",
                                "messages": [
                                    {"role": "system", "content": safe_prefix},
                                    {"role": "user", "content": safe_suffix},
                                ],
                                "max_tokens": max_tokens,
                                "temperature": 0.0,
                            },
                        )
                        if resp.status_code == 200:
                            data = resp.json()
                            content = data["choices"][0]["message"]["content"]
                            backend = "llama.blood"
                            model = data.get("model", "local-gguf")
                except (httpx.HTTPError, KeyError, IndexError):
                    content = None

            # 2) Hosted coding LLM fallback via OpenRouter (free-only unless explicitly allowed)
            if content is None and self.config.openrouter_api_key:
                selected_model = self.config.openrouter_model
                if not self.config.allow_paid_models and not is_free_openrouter_model(selected_model):
                    selected_model = FREE_OPENROUTER_DEFAULT
                try:
                    with httpx.Client(timeout=30.0) as client:
                        resp = client.post(
                            f"{self.config.openrouter_url}/chat/completions",
                            headers={
                                "Authorization": f"Bearer {self.config.openrouter_api_key}",
                                "Content-Type": "application/json",
                            },
                            json={
                                "model": selected_model,
                                "messages": [
                                    {"role": "system", "content": safe_prefix},
                                    {"role": "user", "content": safe_suffix},
                                ],
                                "max_tokens": max_tokens,
                                "temperature": 0.0,
                            },
                        )
                        if resp.status_code == 200:
                            data = resp.json()
                            content = data["choices"][0]["message"]["content"]
                            backend = "openrouter"
                            model = selected_model
                            cost = (
                                0.0
                                if is_free_openrouter_model(selected_model)
                                else round((in_toks * 0.0000002) + (max(1, len(content) // 4) * 0.0000006), 6)
                            )
                except (httpx.HTTPError, KeyError, IndexError):
                    content = None

            # 3) Zero-cost deterministic fallback
            if content is None:
                content = deterministic_fallback

            out_toks = max(1, len(content) // 4)
            elapsed = round((time.perf_counter() - t0) * 1000, 2)
            sp.attributes.update(
                {
                    "gen_ai.system": backend,
                    "gen_ai.request.model": model,
                    "gen_ai.usage.output_tokens": out_toks,
                    "driftguard.cost_usd": cost,
                }
            )
            return GatewayResponse(
                content=content,
                backend=backend,
                model=model,
                latency_ms=elapsed,
                prefix_hash=prefix_hash,
                prefix_cache_hit=cache_hit,
                input_tokens_est=in_toks,
                output_tokens_est=out_toks,
                estimated_cost_usd=cost,
                redacted_secrets=total_redacted,
            )
