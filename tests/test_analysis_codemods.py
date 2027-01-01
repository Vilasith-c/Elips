from pathlib import Path

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import scan_repository
from driftguard.analysis.codemods import apply_codemod
from driftguard.analysis.repo_graph import build_dependency_graph, compute_blast_radius
from driftguard.bench.fixtures import materialize_httpx_fixture, materialize_pydantic_fixture


def test_httpx_detection_graph_and_libcst_preserves_comments(tmp_path: Path) -> None:
    repo = materialize_httpx_fixture(tmp_path / "httpx_app")
    parsed = scan_repository(repo)
    findings = detect_breaking_changes(parsed, "httpx")
    rules = {f.rule_id for f in findings}
    assert "HTTPX-028-APP" in rules
    assert "HTTPX-028-PROXIES" in rules

    g = build_dependency_graph(parsed)
    transitive, tests, _, _ = compute_blast_radius(g, ["client_factory.py"])
    assert "service.py" in transitive
    assert "test_service.py" in tests

    src = (repo / "client_factory.py").read_text(encoding="utf-8")
    new_src, applied, ast_ok = apply_codemod(src, "httpx")
    assert ast_ok is True
    assert "HTTPX-028-APP" in applied
    assert "HTTPX-028-PROXIES" in applied
    assert "httpx.ASGITransport(app=asgi_app)" in new_src
    assert "proxy=proxy_url" in new_src
    # LibCST MUST preserve inline comments
    assert "# Old HTTPX 0.27 shortcut removed in 0.28.0" in new_src


def test_pydantic_detection_and_codemod(tmp_path: Path) -> None:
    repo = materialize_pydantic_fixture(tmp_path / "pyd_app")
    parsed = scan_repository(repo)
    findings = detect_breaking_changes(parsed, "pydantic")
    rules = {f.rule_id for f in findings}
    assert {"PYD-V2-PARSE-OBJ", "PYD-V2-DICT", "PYD-V2-FIELD-REGEX", "PYD-V2-FIELDS-ATTR"}.issubset(rules)

    src = (repo / "schemas.py").read_text(encoding="utf-8")
    new_src, applied, ast_ok = apply_codemod(src, "pydantic")
    assert ast_ok is True
    assert "model_validate(payload)" in new_src
    assert "model_dump()" in new_src
    assert "pattern=" in new_src
    assert "model_fields" in new_src
