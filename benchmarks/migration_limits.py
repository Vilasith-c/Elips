"""Compare frozen and working-tree Elips on fixed local snippets only."""

import importlib.metadata
import json
import platform
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from time_original_suite import BASE, fingerprint, prepare

MODEL = "from pydantic import BaseModel\nclass User(BaseModel):\n    x: int\n"
# No snippets from external sources are executed. Freeze these before each experiment.
PROBES = {
    "pydantic": {
        "factory": MODEL + "def create():\n    return User(x=2)\nresult=create().dict()\n",
        "forward_annotation": MODEL
        + "def dump(x: 'User'):\n    return x.dict()\nresult=dump(User(x=2))\n",
        "inherited": MODEL + "class Child(User):\n    pass\nresult=Child(x=2).dict()\n",
        "keyword_input": MODEL + "result=User.parse_obj(obj={'x':2}).x\n",
        "nullable_string": "from typing import Optional\n"
        + MODEL.replace("x: int", "x: 'Optional[int]'")
        + "result=User().x\n",
        "required_nullable": "from typing import Optional\n"
        + MODEL.replace("x: int", "x: Optional[int] = ...")
        + "try:\n    User()\n    result=False\nexcept ValueError:\n    result=True\n",
        "root_with_method": MODEL.replace("x: int", "__root__: int")
        + "    def doubled(self):\n        return self.__root__ * 2\nresult=User(__root__=2).doubled()\n",
        "aliased_validator": "from pydantic import validator as check\n"
        + MODEL
        + "    @check('x')\n    def inc(cls,v): return v+1\nresult=User(x=3).x\n",
        "dict_each_item": "from pydantic import validator\n"
        + MODEL.replace("x: int", "x: dict[str,int]")
        + "    @validator('x',each_item=True)\n    def inc(cls,v): return v+1\nresult=User(x={'a':3}).x\n",
        "constant_keyword": "from pydantic import Field\n"
        + MODEL.replace("x: int", "x: int = Field(default=7, const=True)")
        + "result=User().x\n",
        "compact_model": "from typing import Optional\nfrom pydantic import BaseModel\nclass User(BaseModel): x: Optional[int]\nresult=User().x\n",
        "json_spacing": MODEL + "result=User(x=2).json()\n",
    },
    "numpy": {
        "cast": "import numpy as n\nresult=n.cast['int32']([2.4]).tolist()\n",
        "matrix": "import numpy as n\nresult=n.mat([[1,2]]).tolist()\n",
        "ptp": "import numpy as n\nresult=int(n.array([1,4]).ptp())\n",
        "negative_infinity": "import numpy as n\nresult=bool(n.isneginf(n.NINF))\n",
        "alternate_alias": "import numpy as numeric\nresult=int(numeric.int(3))\n",
        "nested_import": "def f():\n    from numpy import alltrue as every\n    return bool(every([1,0]))\nresult=f()\n",
        "star": "from numpy import *\nresult=float(float_(2))\n",
        "direct_legacy": "from numpy import float as F\nresult=F(2)\n",
    },
}
CONTROLS = {
    "pydantic": {
        "custom_method": MODEL + "    def json(self): return 'custom'\nresult=User(x=3).json()\n",
        "inherited_override": MODEL
        + "    def json(self): return 'custom'\nclass Child(User): pass\nresult=Child(x=3).json()\n",
        "reassigned": MODEL
        + "class Other:\n    def dict(self): return 9\nu=User(x=1)\nu=Other()\nresult=u.dict()\n",
        "local_config": MODEL
        + "class Other:\n    class Config:\n        orm_mode=True\nresult=Other.Config.orm_mode\n",
    },
    "numpy": {
        "parameter": "import numpy as np\ndef f(np): return np.int\nresult=f(type('T',(),{'int':9}))\n",
        "local_class": "class np:\n    float=42\nresult=np.float\n",
    },
}


def worker(tree, folder, quality):
    sys.path.insert(0, str(tree / "src"))
    import compare_codemods as bench

    import driftguard
    from driftguard.analysis.api_rules import detect_breaking_changes
    from driftguard.analysis.ast_parser import parse_python_file
    from driftguard.analysis.codemods import apply_codemod

    assert Path(driftguard.__file__).resolve().is_relative_to(tree / "src")
    fixed = {
        group + "_" + key: (
            "pydantic" if group.startswith(("methods", "models", "pydantic")) else "numpy",
            source,
        )
        for group, items in bench.CASES.items()
        for key, source in items.items()
    }
    extra = {
        kind + "_" + pkg + "_" + key: (pkg, source)
        for kind, group in [("probe", PROBES), ("control", CONTROLS)]
        for pkg, items in group.items()
        for key, source in items.items()
    }
    inputs = fixed | extra if quality else fixed
    parsed = {}
    for key, (_, src) in inputs.items():
        path = folder / (key + ".py")
        path.write_text(src, encoding="utf8")
        parsed[key] = parse_python_file(path, folder)

    def run():
        start = perf_counter_ns()
        hits = {
            k: [f.rule_id for f in detect_breaking_changes([parsed[k]], pkg)]
            for k, (pkg, _) in inputs.items()
        }
        split = perf_counter_ns()
        migrated = {k: apply_codemod(src, pkg)[0] for k, (pkg, src) in inputs.items()}
        end = perf_counter_ns()
        return (
            dict(
                detect=(split - start) / 1e6, rewrite=(end - split) / 1e6, both=(end - start) / 1e6
            ),
            hits,
            migrated,
        )

    if not quality:
        run()
        print(json.dumps([run()[0] for _ in range(2)]))
        return
    _, hits, migrated = run()
    original = {k: v for k, (_, v) in inputs.items()}
    old_np, old_py, ref = bench.evaluate(original, Path(tempfile.gettempdir()) / "elips-v1")
    assert (old_np, old_py) == ("1.23.5", "1.10.24")
    errors = {k: r for k, r in ref.items() if "error" in r}
    if errors:
        raise ValueError(errors)
    new_np, new_py, target = bench.evaluate(migrated)
    out = {}
    for k, r in target.items():
        match = "value" in r and json.dumps(r["value"]) == json.dumps(ref[k]["value"])
        out[k] = dict(
            expected=ref[k]["value"],
            actual=r,
            matched=match,
            clean=match and not r["warnings"],
            changed=migrated[k] != original[k],
            detected=hits[k],
        )
    print(json.dumps(dict(target=[new_np, new_py], cases=out)))


def main():
    report = dict(
        base=BASE,
        python=platform.python_version(),
        libcst=importlib.metadata.version("libcst"),
        rounds=[],
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        trees = prepare(root)

        def invoke(tree, mode):
            raw = subprocess.check_output(
                [sys.executable, __file__, str(tree), str(root), mode], text=True
            )
            return json.loads(raw)

        for tree in trees:
            report[tree.name] = dict(source=fingerprint(tree / "src"), runs=[])
        for i in range(4):
            for tree in trees if i % 2 == 0 else trees[::-1]:
                report["rounds"].append(tree.name)
                report[tree.name]["runs"].extend(invoke(tree, "time"))
        for tree in trees:
            data = report[tree.name]
            data["median_ms"] = {
                phase: statistics.median(r[phase] for r in data["runs"])
                for phase in ("detect", "rewrite", "both")
            }
            data.update(invoke(tree, "quality"))
            print(tree.name, data["median_ms"])
            for prefix in ("probe_", "control_"):
                cases = [r for k, r in data["cases"].items() if k.startswith(prefix)]
                print(
                    prefix,
                    len(cases),
                    sum(r["matched"] for r in cases),
                    sum(r["clean"] for r in cases),
                )
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        worker(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] == "quality")
