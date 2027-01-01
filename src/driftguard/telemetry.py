"""Lightweight OpenTelemetry gen_ai.* JSONL tracer (Langfuse OTLP compatible)."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from driftguard.models import TraceSpan
from driftguard.security import redact_secrets


def new_id(length: int = 16) -> str:
    return uuid.uuid4().hex[:length]


class OTelTracer:
    """Records structured gen_ai.* trace spans to JSONL with zero daemon overhead."""

    def __init__(self, trace_file: Path, otlp_endpoint: str | None = None) -> None:
        self.trace_file = trace_file
        self.otlp_endpoint = otlp_endpoint
        self.trace_file.parent.mkdir(parents=True, exist_ok=True)
        self._spans: list[TraceSpan] = []

    def emit(self, span: TraceSpan) -> None:
        # Ensure string attributes never leak secrets into logs
        safe_attrs: dict[str, Any] = {}
        for k, v in span.attributes.items():
            if isinstance(v, str):
                safe_attrs[k] = redact_secrets(v).text
            else:
                safe_attrs[k] = v
        span.attributes = safe_attrs
        self._spans.append(span)
        with self.trace_file.open("a", encoding="utf-8") as fh:
            fh.write(span.model_dump_json() + "\n")

    @contextmanager
    def span(
        self,
        name: str,
        trace_id: str,
        parent_span_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Generator[TraceSpan, None, None]:
        t0 = time.perf_counter()
        s = TraceSpan(
            trace_id=trace_id,
            span_id=new_id(16),
            parent_span_id=parent_span_id,
            name=name,
            attributes=dict(attributes or {}),
        )
        try:
            yield s
        except Exception as exc:
            s.status = "error"
            s.attributes["error.type"] = type(exc).__name__
            s.attributes["error.message"] = str(exc)
            raise
        finally:
            s.duration_ms = round((time.perf_counter() - t0) * 1000, 3)
            self.emit(s)

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self.trace_file.exists():
            return []
        lines = self.trace_file.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return list(reversed(out))
