"""Isolated pytest validation sandbox (scrubbed env, temp copy, optional Docker --network none)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from driftguard.config import DriftGuardConfig
from driftguard.models import TestRunResult

PASS_RE = re.compile(r"(\d+)\s+passed")
FAIL_RE = re.compile(r"(\d+)\s+failed")
ERR_RE = re.compile(r"(\d+)\s+errors?")


def _parse_pytest_counts(output: str) -> tuple[int, int, int]:
    p_m = PASS_RE.search(output)
    f_m = FAIL_RE.search(output)
    e_m = ERR_RE.search(output)
    return (
        int(p_m.group(1)) if p_m else 0,
        int(f_m.group(1)) if f_m else 0,
        int(e_m.group(1)) if e_m else 0,
    )


def _scrubbed_env() -> dict[str, str]:
    keep = ("PATH", "PATHEXT", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def run_pytest_sandbox(
    repo_path: Path,
    config: DriftGuardConfig,
    file_overrides: dict[str, str] | None = None,
) -> TestRunResult:
    """Copy repo to an ephemeral temp directory, apply candidate patches, and run pytest safely."""
    docker_exe = shutil.which("docker") if config.use_docker_sandbox else None
    if config.use_docker_sandbox and not docker_exe:
        return TestRunResult(errors=1, total=1, exit_code=125, sandbox_backend="docker-unavailable",
                             stderr="Docker isolation requested but Docker is unavailable. Tests skipped.")
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="driftguard_sbx_") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(
            repo_path,
            work,
            symlinks=True,  # Do not dereference symlinks pointing outside repo_path
            ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache", ".driftguard"),
        )
        # Reject any symlink that resolves outside the copied workspace
        work_resolved = work.resolve()
        for entry in work.rglob("*"):
            if entry.is_symlink():
                target_res = entry.resolve(strict=False)
                if work_resolved not in target_res.parents and target_res != work_resolved:
                    entry.unlink()
        if file_overrides:
            for rel, code in file_overrides.items():
                target = (work / rel).resolve()
                # Path-traversal guard
                if work.resolve() not in target.parents and target != work.resolve():
                    raise ValueError(f"Unsafe override path: {rel}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(code, encoding="utf-8")

        if docker_exe:
            backend = "docker-isolated"
            cmd = [
                docker_exe,
                "run",
                "--rm",
                "--network",
                "none",
                "--security-opt",
                "no-new-privileges",
                "--cap-drop",
                "ALL",
                "--pids-limit",
                "64",
                "--memory",
                "512m",
                "--tmpfs",
                "/var/cache/pytest:rw,noexec,nosuid,size=128m",
                "-v",
                f"{work}:/app:ro",
                "-w",
                "/app",
                config.docker_image,
                "pytest",
                "-q",
                "--tb=short",
                "-o",
                "cache_dir=/var/cache/pytest",
            ]
        else:
            backend = "restricted_subprocess"
            cmd = [sys.executable, "-m", "pytest", "-q", "--tb=short"]

        try:
            proc = subprocess.run(  # noqa: S603
                cmd,
                cwd=str(work),
                env=_scrubbed_env(),
                capture_output=True,
                text=True,
                timeout=config.sandbox_timeout_sec,
                check=False,
            )
            elapsed = round((time.perf_counter() - t0) * 1000, 2)
            combined = f"{proc.stdout}\n{proc.stderr}"
            passed, failed, errors = _parse_pytest_counts(combined)
            return TestRunResult(
                passed=passed,
                failed=failed,
                errors=errors,
                total=passed + failed + errors,
                exit_code=proc.returncode,
                duration_ms=elapsed,
                stdout=proc.stdout[-4000:],
                stderr=proc.stderr[-2000:],
                sandbox_backend=backend,
            )
        except subprocess.TimeoutExpired:
            return TestRunResult(
                errors=1,
                total=1,
                exit_code=124,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                stderr=f"Sandbox timed out after {config.sandbox_timeout_sec}s",
                sandbox_backend=backend,
            )
