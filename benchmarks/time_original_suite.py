"""Measure the identical original pytest suite in two isolated source trees."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

BASE = "f17b37b7ebcf723aa9043343ce5b5e32e45897a3"
ROOT = Path(__file__).resolve().parents[1]


def fingerprint(folder):
    digest = hashlib.sha256()
    for p in sorted(folder.rglob("*.py")):
        digest.update(p.relative_to(folder).as_posix().encode())
        digest.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def prepare(directory):
    archive = subprocess.check_output(
        ["git", "archive", "--format=zip", BASE, "src", "tests", "pyproject.toml"], cwd=ROOT
    )
    before = directory / "before"
    after = directory / "after"
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        z.extractall(before)
    shutil.copytree(before / "tests", after / "tests")
    shutil.copyfile(before / "pyproject.toml", after / "pyproject.toml")
    shutil.copytree(ROOT / "src", after / "src", ignore=shutil.ignore_patterns("__pycache__"))
    for p in (before / "tests").glob("*.py"):
        if p.read_bytes().replace(b"\r\n", b"\n") != (ROOT / "tests" / p.name).read_bytes().replace(
            b"\r\n", b"\n"
        ):
            raise ValueError(p.name)
    return before, after


def main():
    results = {"base": BASE}
    with tempfile.TemporaryDirectory() as tmp:
        for tree in prepare(Path(tmp)):
            env = dict(os.environ, PYTHONPATH=str(tree / "src"))
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import driftguard,pathlib; assert pathlib.Path(driftguard.__file__).resolve().is_relative_to(pathlib.Path('src').resolve())",
                ],
                cwd=tree,
                env=env,
                check=True,
            )
            start = time.perf_counter()
            run = subprocess.run(
                [sys.executable, "-m", "pytest", "--tb=short", "--disable-warnings"],
                cwd=tree,
                env=env,
                text=True,
                capture_output=True,
            )
            elapsed = time.perf_counter() - start
            print(tree.name, elapsed, run.stdout[-600:], flush=True)
            if run.returncode:
                raise RuntimeError(run.stderr[-500:])
            results[tree.name] = dict(
                seconds=round(elapsed, 3),
                pytest=run.stdout.strip().splitlines()[-1],
                source=fingerprint(tree / "src"),
                tests=fingerprint(tree / "tests"),
            )
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(results, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
