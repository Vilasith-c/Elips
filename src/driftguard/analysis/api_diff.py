"""Griffe-style AST public API signature diff engine (detects undocumented breaking changes)."""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class ParamSpec:
    name: str
    has_default: bool
    kind: str  # pos | kwonly | vararg | varkw


@dataclass(slots=True)
class FuncSignature:
    qualname: str
    params: list[ParamSpec]
    is_async: bool


@dataclass(slots=True)
class APIDiffItem:
    symbol: str
    change: str  # removed_symbol | removed_param | added_required_param | async_changed | default_removed
    severity: str  # high | medium
    detail: str


def _extract_params(args: ast.arguments) -> list[ParamSpec]:
    out: list[ParamSpec] = []
    pos_all = list(args.posonlyargs) + list(args.args)
    default_offset = len(pos_all) - len(args.defaults)
    for i, a in enumerate(pos_all):
        if i == 0 and a.arg in {"self", "cls"}:
            continue
        out.append(ParamSpec(name=a.arg, has_default=i >= default_offset, kind="pos"))
    if args.vararg:
        out.append(ParamSpec(name=args.vararg.arg, has_default=True, kind="vararg"))
    for i, a in enumerate(args.kwonlyargs):
        has_def = args.kw_defaults[i] is not None
        out.append(ParamSpec(name=a.arg, has_default=has_def, kind="kwonly"))
    if args.kwarg:
        out.append(ParamSpec(name=args.kwarg.arg, has_default=True, kind="varkw"))
    return out


def extract_public_api(source: str) -> dict[str, FuncSignature]:
    """Extract public top-level functions and class methods from Python source."""
    tree = ast.parse(source)
    api: dict[str, FuncSignature] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                api[node.name] = FuncSignature(
                    qualname=node.name,
                    params=_extract_params(node.args),
                    is_async=isinstance(node, ast.AsyncFunctionDef),
                )
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            api[node.name] = FuncSignature(qualname=node.name, params=[], is_async=False)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if item.name == "__init__" or not item.name.startswith("_"):
                        qn = f"{node.name}.{item.name}"
                        api[qn] = FuncSignature(
                            qualname=qn,
                            params=_extract_params(item.args),
                            is_async=isinstance(item, ast.AsyncFunctionDef),
                        )
    return api


def diff_python_api(old_source: str, new_source: str) -> list[dict[str, Any]]:
    """Compare two versions of a Python module and report breaking API changes."""
    old_api = extract_public_api(old_source)
    new_api = extract_public_api(new_source)
    diffs: list[APIDiffItem] = []

    for sym, old_sig in sorted(old_api.items()):
        if sym not in new_api:
            diffs.append(
                APIDiffItem(
                    symbol=sym,
                    change="removed_symbol",
                    severity="high",
                    detail=f"Public symbol '{sym}' was removed.",
                )
            )
            continue
        new_sig = new_api[sym]
        if old_sig.is_async != new_sig.is_async:
            diffs.append(
                APIDiffItem(
                    symbol=sym,
                    change="async_changed",
                    severity="high",
                    detail=f"'{sym}' changed async={old_sig.is_async} -> async={new_sig.is_async}.",
                )
            )

        old_params = {p.name: p for p in old_sig.params}
        new_params = {p.name: p for p in new_sig.params}
        has_varkw_new = any(p.kind == "varkw" for p in new_sig.params)

        for pname, op in old_params.items():
            if pname not in new_params:
                if not has_varkw_new:
                    diffs.append(
                        APIDiffItem(
                            symbol=sym,
                            change="removed_param",
                            severity="high",
                            detail=f"Parameter '{pname}' was removed from '{sym}'.",
                        )
                    )
            else:
                np_spec = new_params[pname]
                if op.has_default and not np_spec.has_default:
                    diffs.append(
                        APIDiffItem(
                            symbol=sym,
                            change="default_removed",
                            severity="high",
                            detail=f"Parameter '{pname}' in '{sym}' became required (default removed).",
                        )
                    )

        for pname, np_spec in new_params.items():
            if pname not in old_params and not np_spec.has_default and np_spec.kind in {"pos", "kwonly"}:
                diffs.append(
                    APIDiffItem(
                        symbol=sym,
                        change="added_required_param",
                        severity="high",
                        detail=f"Required parameter '{pname}' was added to '{sym}'.",
                    )
                )

    return [asdict(d) for d in diffs]
