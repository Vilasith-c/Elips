"""Regression checks using fixed local samples only."""

import sys
import types
import warnings

import pytest

from driftguard.agents.sandbox import run_pytest_sandbox
from driftguard.agents.workflow import _apply_targeted_repair, _extract_python_code_block
from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import scan_repository
from driftguard.analysis.codemods import apply_codemod
from driftguard.config import DriftGuardConfig


def migrate(source, tmp_path, package="pydantic"):
    (tmp_path / "example.py").write_text(source, encoding="utf8")
    hits = detect_breaking_changes(scan_repository(tmp_path), package)
    code, rules, ok = apply_codemod(source, package)
    assert ok and rules
    assert set(rules) == {h.rule_id for h in hits}
    assert apply_codemod(code, package) == (code, [], True)
    return code


def execute(code, monkeypatch):
    module = types.ModuleType("local_fixture")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(compile(code, "local_fixture", "exec", dont_inherit=True), vars(module))
    return module


def test_mixed_file(tmp_path, monkeypatch):
    source = """from pydantic import BaseModel as Base
class Event(Base):
    n: int
class Response:
    def json(self):
        return 42
def dump(e: Event):
    return e.dict()
e=Event.parse_obj({'n':'4'})
result=Response().json(), dump(e), e.dict(), Event(n=5).dict()
"""
    code = migrate(source, tmp_path)
    assert "Response().json()" in code
    assert execute(code, monkeypatch).result == (42, {"n": 4}, {"n": 4}, {"n": 5})


@pytest.mark.parametrize(
    "source,package",
    [
        ("import numpy as n\ndef f(n):\n    return n.float_\n", "numpy"),
        ("import numpy as n\nfloat = str\nx=n.float(2)\n", "numpy"),
        ("import numpy as np\nnp.float_ = str\n", "numpy"),
        (
            "from pydantic import BaseModel\nclass M(BaseModel): pass\ndef f(M):\n    return M.parse_obj({})\n",
            "pydantic",
        ),
        (
            "from pydantic import BaseModel\nclass M(BaseModel): pass\nx=M()\nx=other\nx.json()\n",
            "pydantic",
        ),
        (
            "from pydantic import BaseModel\nclass Other:\n    class Config:\n        orm_mode = True\n",
            "pydantic",
        ),
        (
            "from pydantic import BaseModel\nclass M(BaseModel):\n    def json(self): return 1\nM().json()\n",
            "pydantic",
        ),
    ],
)
def test_ambiguous_or_unrelated(source, package):
    assert apply_codemod(source, package) == (source, [], True)
    assert _apply_targeted_repair("x.py", source, package, "AssertionError")[0] == source


def test_numpy_import_and_scope(tmp_path, monkeypatch):
    source = """import numpy as lib
from numpy import product as prod
def f(lib):
    return lib.float_
result=int(prod([2,3])), float(lib.float_(3)), f(type('X',(),{'float_':5}))
"""
    assert execute(migrate(source, tmp_path, "numpy"), monkeypatch).result == (6, 3.0, 5)


def test_model_runtime(tmp_path, monkeypatch):
    source = """from __future__ import annotations
from pydantic import BaseModel, Field, validator
from typing import Optional
class Model(BaseModel):
    tag: str = Field(regex='ab|cd')
    code: int = Field(3, const=True)
    items: list[int]
    note: Optional[str]
    @validator('items', each_item=True)
    def normalize(cls, v):
        if v < 0:
            raise ValueError("negative")
        return v + 1
"""
    model = execute(migrate(source, tmp_path), monkeypatch).Model
    assert model(tag="cdx", code="3", items=[1, "2"]).model_dump() == dict(
        tag="cdx", code=3, items=[2, 3], note=None
    )
    for change in (dict(tag="xcd"), dict(code=4), dict(items=[-1])):
        with pytest.raises(ValueError):
            model(**(dict(tag="ab", items=[0]) | change))


def test_root(tmp_path, monkeypatch):
    code = migrate(
        "from pydantic import BaseModel\nclass R(BaseModel):\n    __root__: list[int]\nr=R(__root__=['1'])\nresult=r.__root__\n",
        tmp_path,
    )
    assert execute(code, monkeypatch).result == [1]


@pytest.mark.parametrize(
    "source",
    [
        "from pydantic import BaseModel, validator\nclass M(BaseModel):\n    x: dict[str,int]\n    @validator('x', each_item=True)\n    def f(cls,v): return v\n",
        "from pydantic import BaseModel, Field\nLiteral = str\nclass M(BaseModel):\n    x: int = Field(3, const=True)\n",
        "from pydantic import BaseModel\nclass M(BaseModel): pass\nM.parse_raw(payload, content_type='application/json')\n",
    ],
)
def test_manual_review(tmp_path, source):
    (tmp_path / "test.py").write_text(source, encoding="utf8")
    hits = detect_breaking_changes(scan_repository(tmp_path), "pydantic")
    assert hits and all(not h.auto_fixable for h in hits)
    assert apply_codemod(source, "pydantic") == (source, [], True)


def test_docker_is_required_when_selected(monkeypatch, tmp_path):
    monkeypatch.setattr("driftguard.agents.sandbox.shutil.which", lambda name: None)
    monkeypatch.setattr(
        "driftguard.agents.sandbox.subprocess.run", lambda *a, **kw: pytest.fail("host execution")
    )
    result = run_pytest_sandbox(
        tmp_path, DriftGuardConfig(project_root=tmp_path, use_docker_sandbox=True)
    )
    assert result.exit_code == 125 and result.errors == 1


def test_uncompilable_candidate():
    assert _extract_python_code_block("```python\nreturn 1\n```") is None


@pytest.mark.parametrize(
    "statement",
    [
        "from app.models import Event as E",
        "from .models import Event as E",
        "import app.models as m",
    ],
)
def test_project_model_binding(tmp_path, statement):
    from driftguard.analysis.scoped import model_imports

    app = tmp_path / "app"
    app.mkdir()
    (app / "models.py").write_text(
        "from pydantic import BaseModel\nclass Event(BaseModel):\n    x:int\nraise RuntimeError('never execute')\n",
        encoding="utf8",
    )
    name = "m.Event" if statement.startswith("import") else "E"
    source = f"{statement}\nvalue={name}(x=1).dict()\nother=Unknown().dict()\n"
    (app / "client.py").write_text(source, encoding="utf8")
    parsed = scan_repository(tmp_path)
    findings = detect_breaking_changes(parsed, "pydantic")
    assert [(f.file_path, f.rule_id) for f in findings] == [("app/client.py", "PYD-V2-DICT")]
    code, rules, ok = apply_codemod(
        source, "pydantic", imported=model_imports(parsed)["app/client.py"]
    )
    assert ok and rules and "model_dump()" in code and "Unknown().dict()" in code
