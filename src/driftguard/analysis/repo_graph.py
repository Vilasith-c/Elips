"""NetworkX repository dependency & ego-graph builder (RepoGraph pattern, arXiv:2410.14684)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import networkx as nx

from driftguard.analysis.ast_parser import ParsedFile


def _module_to_file_index(parsed_files: list[ParsedFile]) -> dict[str, str]:
    idx: dict[str, str] = {}
    for pf in parsed_files:
        stem = pf.file_path[:-3] if pf.file_path.endswith(".py") else pf.file_path
        dotted = stem.replace("/", ".")
        idx[dotted] = pf.file_path
        idx[Path(pf.file_path).stem] = pf.file_path
        if dotted.startswith("src."):
            idx[dotted[4:]] = pf.file_path
        if dotted.endswith(".__init__"):
            idx[dotted[:-9]] = pf.file_path
    return idx


def build_dependency_graph(parsed_files: list[ParsedFile]) -> nx.DiGraph:
    """Build directed graph: file -> imported internal file & file -> external package."""
    g = nx.DiGraph()
    mod_idx = _module_to_file_index(parsed_files)

    for pf in parsed_files:
        is_test = Path(pf.file_path).name.startswith("test_") or "/tests/" in f"/{pf.file_path}"
        g.add_node(pf.file_path, kind="test" if is_test else "file", definitions=len(pf.definitions))

    for pf in parsed_files:
        for imp in pf.imports:
            normalized = imp.lstrip(".")
            matched_file = mod_idx.get(normalized) or mod_idx.get(normalized.split(".")[0])
            if matched_file and matched_file != pf.file_path:
                # importer depends on matched_file
                g.add_edge(pf.file_path, matched_file, relation="imports")
            elif imp and not imp.startswith("."):
                root_pkg = imp.split(".")[0].lower()
                pkg_node = f"pkg:{root_pkg}"
                if pkg_node not in g:
                    g.add_node(pkg_node, kind="package")
                g.add_edge(pf.file_path, pkg_node, relation="uses_package")
    return g


def compute_blast_radius(
    graph: nx.DiGraph, direct_files: list[str]
) -> tuple[list[str], list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Trace reverse dependencies (who imports affected files) + impacted tests."""
    rev = graph.reverse(copy=False)
    visited: set[str] = set(direct_files)
    transitive: set[str] = set()
    impacted_tests: set[str] = set()

    for f in direct_files:
        if f not in rev:
            continue
        for node in nx.descendants(rev, f):
            if node.startswith("pkg:"):
                continue
            if node not in visited:
                transitive.add(node)
                visited.add(node)
            if graph.nodes.get(node, {}).get("kind") == "test":
                impacted_tests.add(node)
        if graph.nodes.get(f, {}).get("kind") == "test":
            impacted_tests.add(f)

    nodes_out: list[dict[str, Any]] = []
    for n, data in graph.nodes(data=True):
        nodes_out.append(
            {
                "id": n,
                "kind": data.get("kind", "file"),
                "direct": n in direct_files,
                "transitive": n in transitive,
                "impacted_test": n in impacted_tests,
            }
        )
    edges_out: list[dict[str, Any]] = [
        {"source": u, "target": v, "relation": d.get("relation", "depends")}
        for u, v, d in graph.edges(data=True)
    ]
    return sorted(transitive), sorted(impacted_tests), nodes_out, edges_out


def topological_migration_order(graph: nx.DiGraph, target_files: list[str]) -> list[str]:
    """Order files upstream-first (LLMigrate pattern) so base modules migrate before callers."""
    file_set = set(target_files)
    sub = graph.subgraph([n for n in graph.nodes if n in file_set]).copy()
    # Edge direction is importer -> imported; reverse so imported (upstream) comes FIRST
    rev = sub.reverse(copy=False)
    try:
        ordered = list(nx.topological_sort(rev))
    except nx.NetworkXUnfeasible:
        ordered = sorted(file_set)
    # Include any files missing from graph
    missing = sorted(file_set - set(ordered))
    return ordered + missing
