"""Fixed local migration examples and parity checks for run-local planning."""

import json
import sys
import types

import pytest

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import scan_repository
from driftguard.analysis.codemods import apply_codemod

MODEL = "from pydantic import BaseModel\nclass M(BaseModel):\n    x: int\n"


def execute(code, monkeypatch):
    m = types.ModuleType("cycle_fixture")
    monkeypatch.setitem(sys.modules, m.__name__, m)
    exec(compile(code, "cycle_fixture", "exec", dont_inherit=True), vars(m))
    return m.result


def check_plan(source, package, tmp_path):
    path = tmp_path / "example.py"
    path.write_text(source, encoding="utf8")
    plans = {}
    parsed = scan_repository(tmp_path)
    hits = detect_breaking_changes(parsed, package, prepared=plans)
    direct = apply_codemod(source, package)
    assert hits and {h.rule_id for h in hits} == set(direct[1])
    assert direct == apply_codemod(source, package, prepared=plans[path.name])
    changed, rules, valid = direct
    assert valid and changed != source and rules
    assert apply_codemod(changed, package) == (changed, [], True)
    return changed


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("M(x=1).json()", json.dumps({"x": 1})),
        ("M(x=1).json(indent=4)", json.dumps({"x": 1}, indent=4)),
        ("M(x=1).json(exclude={'x'})", "{}"),
        ("make().dict()", {"x": 7}),
        ("dump(make())", {"x": 7}),
    ],
)
def test_serialization(expression, expected, monkeypatch, tmp_path):
    source = (
        MODEL
        + "def make():\n    x=7\n    return M(x=x)\ndef dump(obj:'M'):\n    return obj.dict()\nresult="
        + expression
        + "\n"
    )
    code = check_plan(source, "pydantic", tmp_path)
    assert execute(code, monkeypatch) == expected


@pytest.mark.parametrize(
    "source,expected",
    [
        (
            "from typing import Optional as O\n"
            + MODEL.replace("x: int", "x: 'O[int]'")
            + "result=M().x\n",
            None,
        ),
        (
            MODEL.replace("x: int", "__root__: list[int]")
            + "    def total(self): return sum(self.__root__)\nresult=M(__root__=['1',2]).total()\n",
            3,
        ),
        (
            "from pydantic import Field\n"
            + MODEL.replace("x: int", "x: int = Field(default=4,const=True)")
            + "result=M(x='4').x\n",
            4,
        ),
        (
            "from typing import Optional\nfrom pydantic import BaseModel\nclass M(BaseModel): x: Optional[int]\nresult=M().x\n",
            None,
        ),
    ],
)
def test_model_forms(source, expected, tmp_path, monkeypatch):
    assert execute(check_plan(source, "pydantic", tmp_path), monkeypatch) == expected


@pytest.mark.parametrize(
    "source,expected",
    [
        ("import numpy as n\na=n.arange(8)\nresult=int(a.ptp())\n", 7),
        ("from numpy import cast as convert\nresult=convert['int32']([1.7]).tolist()\n", [1]),
        ("from numpy import float as F, product as prod\nresult=F(prod([2,4]))\n", 8.0),
        ("import numpy as n\nresult=n.cast[n.int32]([1.9]).tolist()\n", [1]),
        ("import numpy as n\nresult=bool(n.NINF<0 and n.PINF>0)\n", True),
        ("from numpy import *\nresult=float(float_(2))\n", 2.0),
    ],
)
def test_numpy_forms(source, expected, tmp_path, monkeypatch):
    assert execute(check_plan(source, "numpy", tmp_path), monkeypatch) == expected


def test_inherited_custom_method_cross_file(tmp_path):
    (tmp_path / "models.py").write_text(
        MODEL + "    def json(self): return 'custom'\nclass A(M): pass\n", encoding="utf8"
    )
    (tmp_path / "client.py").write_text(
        "from models import A\nclass B(A): pass\nresult=B(x=2).json()\ndata=B(x=2).dict()\n",
        encoding="utf8",
    )
    plans = {}
    hits = detect_breaking_changes(scan_repository(tmp_path), "pydantic", prepared=plans)
    assert [h.rule_id for h in hits] == ["PYD-V2-DICT"]
    src = (tmp_path / "client.py").read_text(encoding="utf8")
    plan = plans["client.py"]
    code = apply_codemod(src, "pydantic", prepared=plan)[0]
    assert "B(x=2).json()" in code and "B(x=2).model_dump()" in code
    assert apply_codemod("x=1\n", "pydantic", prepared=plan) == ("x=1\n", [], True)


@pytest.mark.parametrize(
    "source,pkg",
    [
        (
            MODEL
            + "    def json(self): return 'custom'\nclass A(M): pass\nclass B(A): pass\nB(x=2).json()\n",
            "pydantic",
        ),
        (
            MODEL
            + "class Other:\n    def json(self): return 1\ndef make(): return Other()\nmake().json()\n",
            "pydantic",
        ),
        (MODEL + "dumps=str\nresult=M(x=3).json()\n", "pydantic"),
        ("import numpy as n\ndef f(n): return n.cast[0](3)\n", "numpy"),
        (
            "import numpy as n\nclass Other:\n    def ptp(self): return 9\nresult=Other().ptp()\n",
            "numpy",
        ),
        ("from numpy import *\ndef f(float_): return float_(2)\n", "numpy"),
    ],
)
def test_do_not_rewrite(source, pkg):
    assert apply_codemod(source, pkg) == (source, [], True)


def test_ambiguous_dispatch_boundary(monkeypatch):
    """A single static rename cannot serve both runtime receivers."""
    source = (
        MODEL
        + """
class Other:
    def dict(self):
        return 12

def export(item):
    return item.dict()

result = export(M(x=1)), export(Other())
"""
    )
    assert apply_codemod(source, "pydantic") == (source, [], True)
    with pytest.warns(DeprecationWarning):
        assert execute(source, monkeypatch) == ({"x": 1}, 12)
    with pytest.raises(AttributeError):
        execute(source.replace("item.dict()", "item.model_dump()"), monkeypatch)


def test_json_formatting_options(tmp_path, monkeypatch):
    source = MODEL.replace("x: int", "x: str") + (
        "result=M(x='caf\\u00e9').json(ensure_ascii=False, sort_keys=True, separators=(',', ':'))\n"
    )
    assert execute(check_plan(source, "pydantic", tmp_path), monkeypatch) == json.dumps(
        {"x": "caf\u00e9"}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def test_shadowed_constructor_result():
    source = (
        MODEL
        + """
    @classmethod
    def parse_obj(cls, data):
        return Other()
class Other:
    def json(self): return 5
result = M.parse_obj({}).json()
"""
    )
    assert apply_codemod(source, "pydantic") == (source, [], True)
