"""Phase 5 Cycle 1 regression tests (derived strictly from dev-set failures)."""

from __future__ import annotations

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod


def test_fastapi_factory_on_event_rewrites_to_lifespan() -> None:
    src = (
        "from fastapi import FastAPI\n"
        "\n"
        "def create_app() -> FastAPI:\n"
        "    app = FastAPI(title='Demo')\n"
        "\n"
        "    @app.on_event('startup')\n"
        "    def preload() -> None:\n"
        "        print('warming')\n"
        "\n"
        "    return app\n"
    )
    migrated, rules, ast_ok = apply_codemod(src, "fastapi")
    assert ast_ok is True
    assert "FASTAPI-ON-EVENT" in rules
    assert "from contextlib import asynccontextmanager" in migrated
    assert "async def lifespan(app: FastAPI):" in migrated
    assert "yield" in migrated
    assert "lifespan=lifespan" in migrated
    assert "@app.on_event" not in migrated


def test_pandas_iteritems_detected_in_iterrows_helper_without_import(tmp_path) -> None:
    code = (
        "def scan_rows(df):\n"
        "    for idx, row in df.iterrows():\n"
        "        for col, val in row.iteritems():\n"
        "            print(idx, col, val)\n"
    )
    fp = tmp_path / "checks.py"
    fp.write_text(code, encoding="utf-8")
    pf = parse_python_file(fp, tmp_path)
    findings = detect_breaking_changes([pf], "pandas")
    assert any(f.rule_id == "PANDAS-2-ITERITEMS" for f in findings)


def test_sqlalchemy_orm_declarative_base_detected(tmp_path) -> None:
    code = "from sqlalchemy.orm import declarative_base\nBase = declarative_base()\n"
    fp = tmp_path / "models.py"
    fp.write_text(code, encoding="utf-8")
    pf = parse_python_file(fp, tmp_path)
    findings = detect_breaking_changes([pf], "sqlalchemy")
    assert any(f.rule_id == "SA-20-DECLARATIVE-BASE" for f in findings)
