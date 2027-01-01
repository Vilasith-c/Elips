from pathlib import Path

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod


def test_sqlalchemy2_declarative_base_and_simple_queries(tmp_path: Path) -> None:
    src = '''"""Database models module."""
from __future__ import annotations

from sqlalchemy import Column, Integer
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()  # legacy base


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)


def list_users(session):
    return session.query(User).all()


def get_first_user(session):
    return session.query(User).first()
'''
    db_file = tmp_path / "db.py"
    db_file.write_text(src, encoding="utf-8")
    pf = parse_python_file(db_file, tmp_path)
    findings = detect_breaking_changes([pf], "sqlalchemy")
    rule_ids = {f.rule_id for f in findings}
    assert {"SA-20-DECLARATIVE-BASE", "SA-20-SESSION-QUERY"}.issubset(rule_ids)
    assert all(f.auto_fixable for f in findings if f.rule_id in {"SA-20-DECLARATIVE-BASE", "SA-20-SESSION-QUERY"})

    migrated, rules, ast_ok = apply_codemod(src, "sqlalchemy")
    assert ast_ok is True
    assert "SA-20-DECLARATIVE-BASE" in rules
    assert "SA-20-SESSION-QUERY" in rules
    assert "from sqlalchemy.orm import DeclarativeBase" in migrated
    assert "from sqlalchemy.ext.declarative import declarative_base" not in migrated
    assert "class Base(DeclarativeBase):" in migrated
    assert "# legacy base" in migrated
    assert "from sqlalchemy import select" in migrated
    assert "session.scalars(select(User)).all()" in migrated
    assert "session.scalars(select(User)).first()" in migrated
    # Module docstring and __future__ import MUST stay before injected imports
    lines = migrated.splitlines()
    assert lines[0] == '"""Database models module."""'
    assert lines[1] == "from __future__ import annotations"
    assert lines.index("from sqlalchemy import select") > 1

    # Idempotency check
    migrated_twice, rules_twice, ast_ok_twice = apply_codemod(migrated, "sqlalchemy")
    assert ast_ok_twice is True
    assert rules_twice == []
    assert migrated_twice == migrated


def test_sqlalchemy2_leaves_complex_chains_and_multi_args_untouched() -> None:
    src = """from sqlalchemy import select

def complex_queries(session, User, Order):
    joined = session.query(User).join(Order).filter(User.id == 1).all()
    filtered = session.query(User).filter(User.active == True).first()
    multi = session.query(User, Order).all()
    existing = session.scalars(select(User)).all()
    return joined, filtered, multi, existing
"""
    migrated, rules, ast_ok = apply_codemod(src, "sqlalchemy")
    assert ast_ok is True
    assert rules == []
    assert migrated == src
    # Ensure select import was not duplicated either
    assert migrated.count("from sqlalchemy import select") == 1


def test_sqlalchemy2_existing_select_and_multi_import_declarative_base() -> None:
    src = """from sqlalchemy import select
from sqlalchemy.ext.declarative import declarative_base, declared_attr

Base = declarative_base()
BaseWithMeta = declarative_base(metadata=None)


def fetch(session, models):
    return session.query(models.User).all()
"""
    migrated, rules, ast_ok = apply_codemod(src, "sqlalchemy")
    assert ast_ok is True
    assert "SA-20-DECLARATIVE-BASE" in rules
    assert "SA-20-SESSION-QUERY" in rules
    assert migrated.count("from sqlalchemy import select") == 1
    assert "from sqlalchemy.orm import DeclarativeBase" in migrated
    assert "from sqlalchemy.ext.declarative import declared_attr" in migrated
    assert "class Base(DeclarativeBase):" in migrated
    # Call with kwargs must be left untouched for human/LLM review
    assert "BaseWithMeta = declarative_base(metadata=None)" in migrated
    assert "session.scalars(select(models.User)).all()" in migrated


def test_sqlalchemy2_detection_avoids_unrelated_query_method(tmp_path: Path) -> None:
    src = """def fetch(client):
    return client.query("SELECT 1").all()
"""
    other = tmp_path / "other.py"
    other.write_text(src, encoding="utf-8")
    pf = parse_python_file(other, tmp_path)
    assert detect_breaking_changes([pf], "sqlalchemy") == []
