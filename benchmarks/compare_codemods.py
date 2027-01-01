"""Run only the self-contained fixtures below, never downloaded code."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import parse_python_file
from driftguard.analysis.codemods import apply_codemod

MODEL = "from pydantic import BaseModel\nclass M(BaseModel):\n    x: int\n"
CASES = {
    "methods": {
        key: MODEL + "result = " + expr + "\n"
        for key, expr in {
            "dict": "M(x=2).dict()",
            "json": "json.loads(M(x=2).json())",
            "json_indent": "json.loads(M(x=2).json(indent=2))",
            "parse_obj": "M.parse_obj({'x':'2'}).x",
            "parse_raw": """M.parse_raw('{"x":2}').x""",
            "schema": "M.schema()['properties']['x']['type']",
            "construct": "M.construct(x='2').x",
        }.items()
    },
    "models": {
        "optional": "from typing import Optional\n"
        + MODEL.replace("x: int", "x: Optional[int]")
        + "result = M().x\n",
        "any": "from typing import Any\n" + MODEL.replace("x: int", "x: Any") + "result = M().x\n",
        "root": MODEL.replace("x: int", "__root__: int") + "result = M(__root__=3).__root__\n",
        "orm": MODEL
        + "    class Config:\n        orm_mode = True\nresult = M.from_orm(type('Row', (), {'x':2})()).x\n",
        "field_regex": "from pydantic import Field\n"
        + MODEL.replace("x: int", "x: str = Field(regex='^a')")
        + "result = M(x='ab').x\n",
        "field_const": "from pydantic import Field\n"
        + MODEL.replace("x: int", "x: int = Field(3, const=True)")
        + "result = M().x\n",
        "validator": "from pydantic import validator\n"
        + MODEL
        + "    @validator('x', pre=True)\n    def inc(cls, v):\n        return int(v)+1\nresult = M(x='2').x\n",
        "each_item": "from pydantic import validator\n"
        + MODEL.replace("x: int", "x: list[int]")
        + "    @validator('x', each_item=True)\n    def inc(cls, v):\n        return v+1\nresult = M(x=[2]).x\n",
    },
    "pydantic_controls": {
        name: MODEL
        + f"class Other:\n    def {name}(self):\n        return 42\nresult = Other().{name}()\n"
        for name in ("json", "dict", "schema", "construct", "parse_obj", "parse_raw")
    },
    "aliases": {
        name: f"import numpy as np\nresult = np.{name} is {name}\n"
        for name in ("int", "float", "complex", "object", "bool")
    },
    "numpy2": {
        name: f"import numpy as np\nresult = {expr}\n"
        for name, expr in {
            "float_": "float(np.float_(2))",
            "complex_": "float(np.complex_(2).real)",
            "Inf": "bool(np.isinf(np.Inf))",
            "NaN": "bool(np.isnan(np.NaN))",
            "round_": "float(np.round_(1.7))",
            "product": "int(np.product([2,3]))",
            "unicode_": "str(np.unicode_('x'))",
            "alternate": "float(np.float_(4))",
        }.items()
    },
    "numpy_controls": {
        "shadow": "import numpy as np\ndef f(np):\n    return np.int\nresult = f(type('Obj', (), {'int':42}))\n",
        "dtype": "import numpy as np\nresult = int(np.int64(2))\n",
        "local": "class numpy:\n    float = 42\nresult = numpy.float\n",
    },
}
CASES["numpy2"]["alternate"] = CASES["numpy2"]["alternate"].replace("np", "npx")
for key in ("json", "json_indent"):
    CASES["methods"][key] = "import json\n" + CASES["methods"][key]

# Follow-up probes kept separate from the original 37.
CASES["pydantic_extra"] = {
    "mixed": CASES["pydantic_controls"]["json"] + "m = M.parse_obj({'x':1})\n",
    "bound": MODEL + "m = M(x=1)\nresult = m.dict()\n",
    "typed": MODEL + "def f(m: M):\n    return m.dict()\nresult = f(M(x=2))\n",
    "alias": MODEL.replace("import BaseModel", "import BaseModel as B").replace(
        "(BaseModel)", "(B)"
    )
    + "result = M(x=2).dict()\n",
    "union": MODEL.replace("x: int", "x: int | None") + "result = M().x\n",
    "constant_coercion": CASES["models"]["field_const"].replace("M()", "M(x='3')"),
    "reject_constant": CASES["models"]["field_const"].split("result =")[0]
    + "try:\n    M(x=4)\n    result = False\nexcept ValueError:\n    result = True\n",
    "item_many": CASES["models"]["each_item"].replace("[2]", "['1', 2, 4]"),
    "reject_item": CASES["models"]["each_item"].split("result =")[0]
    + "try:\n    M(x=['bad'])\n    result = False\nexcept ValueError:\n    result = True\n",
    "reject_regex": CASES["models"]["field_regex"].split("result =")[0].replace("'^a'", "'a'")
    + "try:\n    M(x='ba')\n    result = False\nexcept ValueError:\n    result = True\n",
}
CASES["numpy_extra"] = {
    "direct": "from numpy import product\nresult = int(product([3,4]))\n",
    "named": "from numpy import float_ as F\nresult = float(F(2))\n",
    "bytes": "import numpy as lib\nresult = lib.string_('foo').decode()\n",
    "cumulative": "import numpy as lib\nresult = lib.cumproduct([1,2,3]).tolist()\n",
    "all": "import numpy as lib\nresult = bool(lib.alltrue([1,1]))\n",
}

RUN = """
import json, warnings, sys, types, numpy, pydantic
out = {}
for key, code in json.load(sys.stdin).items():
    module = types.ModuleType(key)
    sys.modules[key] = module
    scope = vars(module)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        try:
            exec(compile(code,key,'exec',dont_inherit=True),scope)
            out[key] = dict(value=scope['result'])
            json.dumps(out[key])
        except Exception as exc:
            detail = str(exc).partition(chr(10))[0]
            if isinstance(exc, ImportError):
                detail = detail.partition(" (")[0]
            out[key] = dict(error=type(exc).__name__ + ': ' + detail)
        out[key]['warnings'] = [w.category.__name__ for w in caught]
print(json.dumps([numpy.__version__,pydantic.__version__,out]))
"""


def evaluate(sources, path=""):
    proc = subprocess.run(
        [sys.executable, "-c", RUN],
        input=json.dumps(sources),
        text=True,
        env=dict(os.environ, PYTHONPATH=str(path)),
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def compare():
    tmp = Path(tempfile.gettempdir())
    files = {group + "_" + k: v for group, items in CASES.items() for k, v in items.items()}
    packages = {
        k: "pydantic" if k.startswith(("methods", "models", "pydantic")) else "numpy" for k in files
    }
    old_np, old_py, reference = evaluate(files, tmp / "elips-v1")
    new_np, new_py, baseline = evaluate(files)
    if (old_np, old_py) != ("1.23.5", "1.10.24") or not all(
        "value" in r for r in reference.values()
    ):
        raise RuntimeError(reference)
    elips = {k: apply_codemod(src, packages[k])[0] for k, src in files.items()}
    ruff = Path(sys.executable).with_name("ruff.exe" if os.name == "nt" else "ruff")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        paths = {k: root / packages[k] / (k + ".py") for k in files}
        for k, p in paths.items():
            p.parent.mkdir(exist_ok=True)
            p.write_text(files[k], encoding="utf8")
        detected = {
            k: [
                f.rule_id
                for f in detect_breaking_changes([parse_python_file(p, root)], packages[k])
            ]
            for k, p in paths.items()
        }
        subprocess.run(
            [sys.executable, "-m", "bump_pydantic", "pydantic"],
            cwd=root,
            env=dict(os.environ, PYTHONPATH=str(tmp / "elips-bp08")),
            check=True,
        )
        subprocess.run(
            [ruff, "check", "--isolated", "--select", "NPY001,NPY201", "--fix-only", "numpy"],
            cwd=root,
            check=True,
        )
        specialist = {k: p.read_text(encoding="utf8") for k, p in paths.items()}
        subprocess.run(
            [ruff, "check", "--isolated", "--select", "F401", "--fix-only", "numpy"],
            cwd=root,
            check=True,
        )
        cleanup = {k: p.read_text(encoding="utf8") for k, p in paths.items()}
    report = dict(old=[old_np, old_py], target=[new_np, new_py], summary={}, cases={})
    for tool, sources in [
        ("unchanged", files),
        ("elips", elips),
        ("specialist", specialist),
        ("ruff_cleanup", cleanup),
    ]:
        results = baseline if tool == "unchanged" else evaluate(sources)[2]
        for group, items in CASES.items():
            if tool == "ruff_cleanup" and not group.startswith(("numpy", "aliases")):
                continue
            counts = dict(total=len(items), changed=0, equivalent=0, clean=0)
            for key in items:
                k = group + "_" + key
                row = report["cases"].setdefault(
                    k, dict(expected=reference[k]["value"], detected=detected[k])
                )
                r = results[k]
                same = "value" in r and json.dumps(r["value"]) == json.dumps(row["expected"])
                counts["equivalent"] += int(same)
                counts["clean"] += int(same and not r["warnings"])
                if sources[k] != files[k]:
                    counts["changed"] += 1
                    r["rewrite"] = sources[k]
                row[tool] = r
            report["summary"].setdefault(group, {})[tool] = counts
    print(report["summary"])
    for group, counts in report["summary"].items():
        control = group.endswith("controls")
        stats = counts["elips"]
        if stats["clean"] != stats["total"] or stats["changed"] != (
            0 if control else stats["total"]
        ):
            raise RuntimeError(f"Migration regression in {group}: {stats}")
        for key in CASES[group]:
            k = group + "_" + key
            if bool(detected[k]) == control or apply_codemod(elips[k], packages[k])[0] != elips[k]:
                raise RuntimeError(f"Detection or idempotency regression in {k}")
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    compare()
