"""Fixed local fixtures. Run without changing either source tree or the earlier benchmarks."""

import hashlib
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from limits_cycle import BEFORE, ROOT, fingerprint

MODEL = "from pydantic import BaseModel\nclass Row(BaseModel):\n    n: int\n"
ROOT_MODEL = MODEL.replace("n: int", "__root__: int")
NP = "import numpy as lib\n"
GROUPS = {
    "inheritance": {
        "grandparent": MODEL
        + "    def schema(self): return 'custom'\nclass A(Row): pass\nclass B(A): pass\nresult=B(n=3).schema()\n",
        "override_super": MODEL
        + "class A(Row):\n    def dict(self): return {'n':self.n+1}\nclass B(A): pass\nresult=B(n=3).dict()\n",
        "ordinary": MODEL
        + "class A(Row): pass\nclass B(A): pass\nresult=B(n=3).dict(include={'n'})\n",
        "new_method_collision": MODEL
        + "    def model_dump(self): return {'n':0}\nresult=Row(n=4).dict()\n",
    },
    "resolution": {
        "factory_var": MODEL
        + "def factory():\n    row=Row(n=4)\n    return row\nresult=factory().dict()\n",
        "branch": MODEL
        + "def factory(b):\n    if b: return Row(n=1)\n    return Row(n=2)\nresult=factory(False).dict()\n",
        "defined_later": "from pydantic import BaseModel\ndef dump(x:'Row'):\n    return x.dict()\nclass Row(BaseModel):\n    n:int\nresult=dump(Row(n=2))\n",
        "forward_union": "from typing import Union\n"
        + MODEL.replace("n: int", "n: 'Union[int, None]'")
        + "result=Row().n\n",
    },
    "roots": {
        "classmethod": ROOT_MODEL
        + "    @classmethod\n    def from_int(cls,n): return cls(__root__=n)\nresult=Row.from_int(8).__root__\n",
        "root_dict": ROOT_MODEL + "result=Row(__root__=6).dict()\n",
        "property": ROOT_MODEL
        + "    @property\n    def value(self): return self.__root__\nresult=Row(__root__=8).value\n",
        "method": ROOT_MODEL
        + "    def cube(self): return self.__root__**3\nresult=Row(__root__=3).cube()\n",
    },
    "serialization": {
        "indent_zero": MODEL + "result=Row(n=4).json(indent=0)\n",
        "unicode_list": MODEL.replace("n: int", "n: list[str]")
        + "result=Row(n=['\\u03bb','a']).json(ensure_ascii=False,separators=(',',':'))\n",
        "datetime": "from datetime import datetime,timezone\n"
        + MODEL.replace("n: int", "n: datetime")
        + "result=Row(n=datetime(2024,1,1,tzinfo=timezone.utc)).json()\n",
        "decimal": "from decimal import Decimal\n"
        + MODEL.replace("n: int", "n: Decimal")
        + "result=Row(n=Decimal('2.50')).json()\n",
    },
    "numpy_namespace": {
        "cast_alias": NP + "result=lib.cast['float32']([0,1]).tolist()\n",
        "scalar": NP + "result=bool(lib.issctype(lib.float64))\n",
        "find_common": NP + "result=str(lib.find_common_type([lib.int16,lib.float32],[]))\n",
        "alias_import": "from numpy import complex as C, unicode_ as U\nresult=str(U(C(3)))\n",
    },
    "numpy_array": {
        "assigned_matrix": NP + "a=lib.array([[1,8],[9,2]])\nresult=a.ptp(axis=0).tolist()\n",
        "reshaped": NP + "a=lib.arange(6).reshape(2,3)\nresult=a.ptp(axis=1).tolist()\n",
        "itemset": NP + "a=lib.zeros(2)\na.itemset(0,4)\nresult=a.tolist()\n",
        "unrelated": NP + "class Meter:\n    def ptp(self): return 17\nresult=Meter().ptp()\n",
    },
}
FILES = {
    f"{g}_{k}": ("numpy" if g.startswith("numpy") else "pydantic", code)
    for g, items in GROUPS.items()
    for k, code in items.items()
}


def checksum():
    files = sorted(
        p
        for name in ("tests", "benchmarks")
        for p in (ROOT / name).rglob("*.py")
        if p.resolve() != Path(__file__).resolve()
    )
    return hashlib.sha256(
        b"".join(p.relative_to(ROOT).as_posix().encode() + p.read_bytes() for p in files)
    ).hexdigest()


def worker(tree):
    sys.path.insert(0, str(tree / "src"))
    import compare_codemods as bench

    import driftguard

    assert Path(driftguard.__file__).resolve().is_relative_to(tree / "src")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        parsed = {}
        for key, (_, src) in FILES.items():
            path = root / (key + ".py")
            path.write_text(src, encoding="utf8")
            parsed[key] = bench.parse_python_file(path, root)

        def batch(shared):
            plans = {}
            start = perf_counter_ns()
            found = {
                k: bench.detect_breaking_changes(
                    [parsed[k]], pkg, **({"prepared": plans} if shared else {})
                )
                for k, (pkg, _) in FILES.items()
            }
            split = perf_counter_ns()
            output = {}
            for key, (pkg, src) in FILES.items():
                if not found[key]:
                    output[key] = src
                    continue
                code, _, ok = bench.apply_codemod(
                    src, pkg, **({"prepared": plans.get(parsed[key].file_path)} if shared else {})
                )
                output[key] = code if ok else src
            stop = perf_counter_ns()
            return (
                dict(
                    detection=(split - start) / 1e6,
                    rewrite=(stop - split) / 1e6,
                    total=(stop - start) / 1e6,
                ),
                found,
                output,
            )

        _, hits, outputs = batch(False)
        runs = []
        for i in range(3):
            modes = [False] if tree == BEFORE else [True, False]
            for reuse in modes[:: 1 if i % 2 == 0 else -1]:
                sample, actual, code = batch(reuse)
                assert actual == hits and code == outputs
                runs.append(dict(shared=reuse, **sample))
        print(
            json.dumps(
                dict(
                    runs=runs,
                    hits={k: [h.rule_id for h in v] for k, v in hits.items()},
                    outputs=outputs,
                )
            )
        )


def main():
    previous = json.loads(Path(__file__).with_name("limits_cycle.json").read_text())
    digest = checksum()
    assert digest == "2d374ae3c5a0954554e8f7846c9b57aeb521f5ea563828ffead68fcb7e27881d"
    report = dict(checksum=digest, fixtures=hashlib.sha256(json.dumps(FILES).encode()).hexdigest())
    for name in ["before", "after", "after", "before"]:
        tree = BEFORE if name == "before" else ROOT
        assert fingerprint(tree / "src") == previous[name]["source"]
        data = json.loads(subprocess.check_output([sys.executable, __file__, str(tree)], text=True))
        if name in report:
            assert (
                report[name]["outputs"] == data["outputs"] and report[name]["hits"] == data["hits"]
            )
            report[name]["runs"].extend(data["runs"])
        else:
            report[name] = dict(source=previous[name]["source"], **data)
    from compare_codemods import evaluate

    originals = {k: s for k, (_, s) in FILES.items()}
    np, pyd, ref = evaluate(originals, Path(tempfile.gettempdir()) / "elips-v1")
    assert (np, pyd) == ("1.23.5", "1.10.24")
    assert all("value" in r for r in ref.values()), ref
    report["reference"] = [np, pyd]
    report["unchanged"] = dict(outputs=originals)
    for name in ("unchanged", "before", "after"):
        data = report[name]
        np, pyd, obs = evaluate(data.pop("outputs"))
        report["target"] = [np, pyd]
        for k, row in obs.items():
            row["expected"] = ref[k]["value"]
            row["match"] = "value" in row and json.dumps(row["value"]) == json.dumps(
                row["expected"]
            )
            row["clean"] = row["match"] and not row["warnings"]
        data["cases"] = obs
        data["scores"] = {
            g: {
                metric: sum(obs[g + "_" + k][metric] for k in items)
                for metric in ("match", "clean")
            }
            for g, items in GROUPS.items()
        }
        if name != "unchanged":
            for reuse in [False, True] if name == "after" else [False]:
                samples = [r for r in data["runs"] if r["shared"] == reuse]
                data["shared_ms" if reuse else "independent_ms"] = {
                    phase: statistics.median(r[phase] for r in samples)
                    for phase in ("detection", "rewrite", "total")
                }
        print(name, data["scores"], data.get("independent_ms"), data.get("shared_ms"))
    assert checksum() == digest
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    if len(sys.argv) > 1:
        worker(Path(sys.argv[1]))
    else:
        main()
