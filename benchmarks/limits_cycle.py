"""Compare the pre-cycle snapshot and current source with unchanged and fresh cases."""

import contextlib
import hashlib
import io
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from migration_limits import MODEL, worker
from time_original_suite import ROOT, fingerprint

BEFORE = ROOT / ".driftguard/pre_limits_cycle"
EXTRA = {
    "pydantic": {
        "annotated_factory": MODEL
        + "def make() -> User:\n    x=2\n    return User(x=x)\nresult=make().dict()\n",
        "assigned_factory": MODEL + "def make(): return User(x=2)\nu=make()\nresult=u.dict()\n",
        "unicode": MODEL.replace("x: int", "x: str") + "result=User(x='caf\\u00e9').json()\n",
        "pretty": MODEL + "result=User(x=2).json(indent=4,by_alias=True)\n",
        "string_union": MODEL.replace("x: int", "x: 'int | None'") + "result=User().x\n",
        "root_list": MODEL.replace("x: int", "__root__: list[int]")
        + "    def total(self): return sum(self.__root__)\nresult=User(__root__=['1',2]).total()\n",
        "root_doc": MODEL.replace("x: int", "'User identifier'\n    __root__: int")
        + "result=User.parse_obj(5).__root__\n",
        "forward_alias": "from typing import Optional as Maybe\n"
        + MODEL.replace("x: int", "x: 'Maybe[int]'")
        + "result=User().x\n",
    },
    "numpy": {
        "mixed": "from numpy import int as I, float_ as F\nresult=I(F(3))\n",
        "assigned_array": "import numpy as n\na=n.arange(6)\nresult=int(a.ptp())\n",
        "axis": "import numpy as n\nresult=n.asarray([[1,3],[0,4]]).ptp(axis=1).tolist()\n",
        "pos_infinity": "import numpy as n\nresult=bool(n.isposinf(n.PINF))\n",
        "cast_type": "import numpy as n\nresult=n.cast[n.int16]([1.2,2.3]).tolist()\n",
        "import_cast": "from numpy import cast as convert\nresult=convert['int32']([1.4]).tolist()\n",
    },
}
NEGATIVE = {
    "pydantic": {
        "three_levels": MODEL
        + "    def dict(self): return 7\nclass A(User): pass\nclass B(A): pass\nresult=B(x=4).dict()\n",
        "unknown_mixin": MODEL
        + "class Custom:\n    def json(self): return 5\nclass A(Custom,User): pass\nresult=A(x=4).json()\n",
        "different_factory": MODEL
        + "class Other:\n    def dict(self): return 9\ndef make(): return Other()\nresult=make().dict()\n",
        "shadowed_parameter": MODEL
        + "class Other:\n    def dict(self): return 9\ndef make(User): return User().dict()\nresult=make(Other)\n",
    },
    "numpy": {
        "foreign_array": "import numpy as np\nclass Other:\n    def ptp(self): return 11\nresult=Other().ptp()\n",
        "star_local": "from numpy import *\ndef f(float_): return float_(3)\nresult=f(lambda x:x+3)\n",
        "shadow_cast": "import numpy as n\ndef f(n): return n.cast[0](3)\nresult=f(type('T',(),{'cast':[lambda x:x+2]}))\n",
    },
}


def child(tree, mode):
    sys.path.insert(0, str(tree / "src"))
    import compare_codemods as b

    import driftguard

    assert Path(driftguard.__file__).resolve().is_relative_to(tree / "src")
    if mode == "quality":
        # Run the existing worker exactly as written.
        with (
            tempfile.TemporaryDirectory() as folder,
            contextlib.redirect_stdout(io.StringIO()) as stream,
        ):
            worker(tree, Path(folder), True)
        result = json.loads(stream.getvalue())
        inputs = {
            kind + "_" + pkg + "_" + key: (pkg, source)
            for kind, group in [("extra", EXTRA), ("negative", NEGATIVE)]
            for pkg, items in group.items()
            for key, source in items.items()
        }
        original = {k: s for k, (_, s) in inputs.items()}
        migrated = {k: b.apply_codemod(s, pkg)[0] for k, (pkg, s) in inputs.items()}
        before = b.evaluate(original, Path(tempfile.gettempdir()) / "elips-v1")[2]
        after = b.evaluate(migrated)[2]
        for k, r in after.items():
            assert "value" in before[k], (k, before[k])
            same = "value" in r and json.dumps(r["value"]) == json.dumps(before[k]["value"])
            result["cases"][k] = dict(
                expected=before[k]["value"],
                actual=r,
                matched=same,
                clean=same and not r["warnings"],
                changed=migrated[k] != original[k],
            )
        print(json.dumps(result))
        return
    with tempfile.TemporaryDirectory() as folder:
        items = []
        for group, cases in b.CASES.items():
            pkg = "pydantic" if group.startswith(("methods", "models", "pydantic")) else "numpy"
            for name, src in cases.items():
                path = Path(folder) / (group + "_" + name + ".py")
                path.write_text(src, encoding="utf8")
                items.append((b.parse_python_file(path, Path(folder)), pkg))

        def run(shared):
            plans = {}
            t = perf_counter()
            detections = [
                b.detect_breaking_changes([pf], pkg, **({"prepared": plans} if shared else {}))
                for pf, pkg in items
            ]
            split = perf_counter()
            outputs = [
                b.apply_codemod(
                    pf.source, pkg, **({"prepared": plans.get(pf.file_path)} if shared else {})
                )
                for pf, pkg in items
            ]
            end = perf_counter()
            return dict(
                detect=(split - t) * 1000, rewrite=(end - split) * 1000, both=(end - t) * 1000
            ), (detections, outputs)

        expected = run(False)[1]
        records = []
        for i in range(2):
            modes = [False, True] if tree != BEFORE else [False]
            for share in modes[:: 1 if i == 0 else -1]:
                times, res = run(share)
                assert res == expected
                records.append(dict(shared=share, **times))
        print(json.dumps(records))


def check_tests():
    hashes = json.loads((BEFORE / "hashes.json").read_text())
    assert all(
        hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == value
        for name, value in hashes.items()
    )
    return len(hashes)


def main():
    out = dict(
        existing_files=check_tests(),
        before=dict(source=fingerprint(BEFORE / "src"), samples=[]),
        after=dict(source=fingerprint(ROOT / "src"), samples=[]),
    )

    def invoke(name, mode):
        tree = BEFORE if name == "before" else ROOT
        return json.loads(
            subprocess.check_output([sys.executable, __file__, str(tree), mode], text=True)
        )

    for name in ["before", "after", "after", "before"]:
        out[name]["samples"].extend(invoke(name, "time"))
    for name in ["before", "after"]:
        data = out[name]
        data.update(invoke(name, "quality"))
        for shared in [False, True] if name == "after" else [False]:
            rows = [r for r in data["samples"] if r["shared"] == shared]
            data["shared_ms" if shared else "independent_ms"] = {
                k: statistics.median(r[k] for r in rows) for k in ("detect", "rewrite", "both")
            }
        print(name, data["independent_ms"], data.get("shared_ms"), flush=True)
        for k, v in data["cases"].items():
            if not v["clean"] or (k.startswith("negative") and v["changed"]):
                print(k, v["actual"], flush=True)
    check_tests()
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(out, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        child(Path(sys.argv[1]), sys.argv[2])
