"""Core Pydantic v2 data models shared across every DriftGuard module."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


ChangeType = Literal["breaking_change", "deprecation", "behavior_change", "migration_guide", "release_note"]
Severity = Literal["high", "medium", "low"]
WorkflowState = Literal[
    "pending",
    "researched",
    "impact_analyzed",
    "migrated",
    "validated",
    "reviewing",
    "human_approval",
    "manual_review",
]


class DocChunk(BaseModel):
    """Metadata-aware document chunk implementing VersionRAG lineage fields."""

    chunk_id: str
    package: str
    version: str
    semver_tuple: tuple[int, int, int] = (0, 0, 0)
    document_type: str = "release_notes"
    change_type: ChangeType = "migration_guide"
    affected_api: list[str] = Field(default_factory=list)
    replacement_api: list[str] = Field(default_factory=list)
    source_url: str = ""
    published_at: str = "1970-01-01T00:00:00Z"
    superseded_by: str | None = None
    title: str = ""
    content: str
    content_hash: str = ""
    prompt_injection_flagged: bool = False
    injection_matches: list[str] = Field(default_factory=list)


class RetrievalExplain(BaseModel):
    """Transparent rank-contribution breakdown (inspired by BloodDB --explain)."""

    chunk_id: str
    package: str
    version: str
    title: str
    source_url: str
    bm25_score: float = 0.0
    bm25_rank: int | None = None
    vector_score: float = 0.0
    vector_rank: int | None = None
    graph_boost: float = 0.0
    graph_rank: int | None = None
    rerank_score: float | None = None
    rrf_score: float = 0.0
    version_match: bool = True
    affected_api: list[str] = Field(default_factory=list)
    excerpt: str = ""


class SymbolUsage(BaseModel):
    """A single AST-verified usage site of a dependency symbol."""

    file_path: str
    line: int
    col: int = 0
    symbol: str
    kind: Literal["import", "call", "keyword_arg", "decorator", "base_class", "attribute", "method_call"]
    snippet: str = ""
    enclosing_function: str | None = None
    enclosing_class: str | None = None


class BreakingChangeFinding(BaseModel):
    """Matched breaking change backed by deterministic rule + VersionRAG evidence."""

    rule_id: str
    package: str
    from_version: str
    to_version: str
    severity: Severity
    title: str
    description: str
    file_path: str
    line: int
    old_api: str
    new_api: str
    auto_fixable: bool = False
    evidence_urls: list[str] = Field(default_factory=list)
    evidence_chunk_ids: list[str] = Field(default_factory=list)


class ImpactReport(BaseModel):
    """Repository-level blast radius from AST + NetworkX RepoGraph."""

    files_analyzed: int
    affected_files: list[str]
    transitive_dependents: list[str]
    impacted_tests: list[str]
    usages: list[SymbolUsage]
    findings: list[BreakingChangeFinding]
    repo_map: str = ""
    graph_nodes: list[dict[str, Any]] = Field(default_factory=list)
    graph_edges: list[dict[str, Any]] = Field(default_factory=list)


class FilePatch(BaseModel):
    """Unified diff for a single file plus syntax validation status."""

    file_path: str
    original_code: str
    migrated_code: str
    unified_diff: str
    method: Literal["libcst_codemod", "llm_patch", "review_repair"]
    ast_valid: bool = True
    applied_rules: list[str] = Field(default_factory=list)


class TestRunResult(BaseModel):
    """Structured outcome from sandboxed pytest validation."""

    passed: int = 0
    failed: int = 0
    errors: int = 0
    total: int = 0
    exit_code: int = 0
    duration_ms: float = 0.0
    stdout: str = ""
    stderr: str = ""
    sandbox_backend: str = "restricted_subprocess"


class TraceSpan(BaseModel):
    """OpenTelemetry gen_ai.*-compatible span (Langfuse OTLP ready)."""

    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    timestamp: str = Field(default_factory=utc_now_iso)
    duration_ms: float = 0.0
    status: Literal["ok", "error", "warning"] = "ok"
    attributes: dict[str, Any] = Field(default_factory=dict)


class MigrationReport(BaseModel):
    """End-to-end human-approval migration artifact."""

    run_id: str
    package: str
    current_version: str
    target_version: str
    as_of_date: str | None = None
    state: WorkflowState
    risk_level: Severity = "medium"
    recommendation: str = "Ready for human review"
    evidence: list[RetrievalExplain] = Field(default_factory=list)
    impact: ImpactReport
    patches: list[FilePatch] = Field(default_factory=list)
    tests_before: TestRunResult | None = None
    tests_after_initial: TestRunResult | None = None
    tests_after_final: TestRunResult | None = None
    attempts: int = 0
    unresolved_notes: list[str] = Field(default_factory=list)
    redacted_secret_count: int = 0
    injection_flagged_docs: int = 0
    total_duration_ms: float = 0.0
    estimated_cost_usd: float = 0.0
    prefix_cache_hits: int = 0
    trace_id: str = ""
