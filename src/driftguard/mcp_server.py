"""Zero-dependency JSON-RPC 2.0 stdio MCP Server for DriftGuard AI (`driftguard mcp`).

Allows Claude Code, Cursor, Codex, and Antigravity to call DriftGuard tools natively:
  - driftguard_search_docs
  - driftguard_check_conflicts
  - driftguard_api_diff
  - driftguard_scan_patch_security
"""

from __future__ import annotations

import json
import sys
from typing import Any

from driftguard.analysis.api_diff import diff_python_api
from driftguard.analysis.resolver import (
    check_requirements_with_pypi,
    parse_pyproject_text,
    parse_requirements_text,
    resolve_conflicts_from_metadata,
)
from driftguard.config import DriftGuardConfig
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore
from driftguard.security import detect_new_imports, scan_patch_security

TOOLS: list[dict[str, Any]] = [
    {
        "name": "driftguard_search_docs",
        "description": "Search version-aware migration documentation using VersionRAG + BM25S + RRF.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "package": {"type": "string"},
                "target_version": {"type": "string"},
                "top_k": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "driftguard_check_conflicts",
        "description": "Check Python requirements.txt or pyproject.toml for dependency version conflicts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "requirements_text": {"type": "string"},
                "is_pyproject": {"type": "boolean", "default": False},
                "requires_map": {"type": "object"},
            },
            "required": ["requirements_text"],
        },
    },
    {
        "name": "driftguard_api_diff",
        "description": "Compare public API signatures of two Python module versions (Griffe-style AST diff).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_source": {"type": "string"},
                "new_source": {"type": "string"},
            },
            "required": ["old_source", "new_source"],
        },
    },
    {
        "name": "driftguard_scan_patch_security",
        "description": "Scan a proposed code patch for newly introduced CWE sinks (CodePoisonRAG) and slopsquatting imports.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "original_code": {"type": "string"},
                "migrated_code": {"type": "string"},
            },
            "required": ["original_code", "migrated_code"],
        },
    },
]


def _handle_tool_call(name: str, args: dict[str, Any], cfg: DriftGuardConfig, retriever: VersionAwareHybridRetriever) -> dict[str, Any]:
    if name == "driftguard_search_docs":
        res = retriever.retrieve(
            str(args.get("query", "")),
            package=args.get("package"),
            target_version=args.get("target_version"),
            top_k=int(args.get("top_k", 5)),
        )
        return {"results": [r.model_dump() for r in res]}
    if name == "driftguard_check_conflicts":
        txt = str(args.get("requirements_text", ""))
        is_toml = bool(args.get("is_pyproject", False))
        rmap = args.get("requires_map")
        if isinstance(rmap, dict):
            pins = parse_pyproject_text(txt) if is_toml else parse_requirements_text(txt)
            return resolve_conflicts_from_metadata(pins, rmap).to_dict()
        return check_requirements_with_pypi(txt, cfg, is_pyproject=is_toml).to_dict()
    if name == "driftguard_api_diff":
        diffs = diff_python_api(str(args.get("old_source", "")), str(args.get("new_source", "")))
        return {"count": len(diffs), "breaking_changes": diffs}
    if name == "driftguard_scan_patch_security":
        orig = str(args.get("original_code", ""))
        mig = str(args.get("migrated_code", ""))
        cwes = [{"rule_id": h.rule_id, "detail": h.detail, "line": h.line} for h in scan_patch_security(orig, mig)]
        new_imps = detect_new_imports(orig, mig)
        return {"cwe_findings": cwes, "new_external_imports": new_imps, "safe": not cwes}
    raise ValueError(f"Unknown tool: {name}")


def handle_jsonrpc(msg: dict[str, Any], cfg: DriftGuardConfig, retriever: VersionAwareHybridRetriever) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message (unit-testable without stdio pipes)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "driftguard-ai", "version": "0.4.0"},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            payload = _handle_tool_call(str(params.get("name", "")), dict(params.get("arguments") or {}), cfg, retriever)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def run_stdio_server(cfg: DriftGuardConfig | None = None) -> None:
    conf = cfg or DriftGuardConfig()
    store = SQLiteBranchingStore(conf.store_path)
    seed = build_seed_corpus()
    if store.count_chunks("main") < len(seed):
        store.put_chunks(seed, branch="main")
    retriever = VersionAwareHybridRetriever(store, rrf_k=conf.rrf_k)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            resp = handle_jsonrpc(msg, conf, retriever)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    finally:
        store.close()
