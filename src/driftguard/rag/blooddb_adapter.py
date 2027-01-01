"""Native BloodDB v0.9.0 (.bdb) WSL2 CLI adapter using exact verified CLI syntax."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk


@dataclass(slots=True)
class BloodDBStatus:
    available: bool
    binary: str
    version_output: str = ""
    note: str = ""


class BloodDBAdapter:
    """Interfaces with native BloodDB v0.9.0 inside WSL2 Ubuntu (zero shell interpolation)."""

    def __init__(self, config: DriftGuardConfig, db_path_wsl: str = "~/.driftguard/drift.bdb") -> None:
        self.config = config
        self.db_path_wsl = db_path_wsl
        self._wsl_exe: str | None = shutil.which("wsl")
        self._resolved_bin: str | None = None

    def _resolve_bin(self) -> str | None:
        if self._resolved_bin is not None:
            return self._resolved_bin
        if not self._wsl_exe:
            return None
        raw = self.config.blooddb_bin
        if raw.startswith("$HOME/"):
            p = subprocess.run(  # noqa: S603
                [self._wsl_exe, "-d", self.config.wsl_distro, "--", "printenv", "HOME"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            home = p.stdout.strip()
            if home.startswith("/"):
                self._resolved_bin = f"{home}/{raw[6:]}"
                return self._resolved_bin
            return None
        if raw.startswith("/"):
            self._resolved_bin = raw
            return raw
        return None

    def _run(self, *args: str, stdin_text: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess[str]:
        resolved = self._resolve_bin()
        if not self._wsl_exe or not resolved:
            raise RuntimeError("BloodDB binary unavailable in WSL2")
        return subprocess.run(  # noqa: S603
            [self._wsl_exe, "-d", self.config.wsl_distro, "--", resolved, *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def status(self) -> BloodDBStatus:
        resolved = self._resolve_bin()
        if not self._wsl_exe or not resolved:
            return BloodDBStatus(False, self.config.blooddb_bin, note="WSL2 or BloodDB path unavailable")
        check = subprocess.run(  # noqa: S603
            [self._wsl_exe, "-d", self.config.wsl_distro, "--", "test", "-x", resolved],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if check.returncode != 0:
            return BloodDBStatus(
                False,
                self.config.blooddb_bin,
                note="BloodDB binary not yet built in WSL2; build 0xkernveil/BloodDB with blood 0.0.28.",
            )
        proc = subprocess.run(  # noqa: S603
            [self._wsl_exe, "-d", self.config.wsl_distro, "--", resolved, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return BloodDBStatus(proc.returncode == 0, resolved, version_output=proc.stdout.strip())

    def init_db(self, db_path: str | None = None, *, memory: bool = False) -> bool:
        target = db_path or self.db_path_wsl
        args = ["init", target]
        if memory:
            args.append("--memory")
        proc = self._run(*args)
        return proc.returncode == 0

    def ingest_chunks(
        self,
        chunks: list[DocChunk],
        vectors: dict[str, list[float]] | None = None,
        db_path: str | None = None,
    ) -> dict[str, Any]:
        """Atomically batch-ingest DocChunks + optional f32 embeddings + lineage edges into .bdb."""
        target = db_path or self.db_path_wsl
        ops: list[str] = []
        valid_ids = {ch.chunk_id for ch in chunks}
        for ch in chunks:
            doc_val = {
                "title": ch.title,
                "package": ch.package,
                "version": ch.version,
                "change_type": ch.change_type,
                "affected_api": ch.affected_api,
                "replacement_api": ch.replacement_api,
                "source_url": ch.source_url,
                "published_at": ch.published_at,
                "text": ch.content,
            }
            ops.append(json.dumps({"op": "put", "id": ch.chunk_id, "doc": doc_val}))
            if vectors and ch.chunk_id in vectors:
                ops.append(json.dumps({"op": "vector", "id": ch.chunk_id, "vector": vectors[ch.chunk_id]}))
            if ch.superseded_by:
                target_id = f"{ch.package}:{ch.superseded_by}"
                if target_id in valid_ids:
                    ops.append(
                        json.dumps(
                            {
                                "op": "edge",
                                "from": ch.chunk_id,
                                "relation": "superseded_by",
                                "to": target_id,
                            }
                        )
                    )
        payload = "\n".join(ops) + "\n"
        proc = self._run("batch", target, "--atomic", stdin_text=payload)
        return {"ok": proc.returncode == 0, "ops": len(ops), "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()}

    def snapshot(self, name: str, db_path: str | None = None) -> bool:
        target = db_path or self.db_path_wsl
        return self._run("snapshot", target, "create", name).returncode == 0

    def create_branch(self, name: str, from_branch: str = "main", db_path: str | None = None) -> bool:
        target = db_path or self.db_path_wsl
        return self._run("branch", target, "create", name, "--from", from_branch).returncode == 0

    def hybrid_search_explain(
        self,
        query: str,
        *,
        limit: int = 5,
        where: list[str] | None = None,
        vector: list[float] | None = None,
        branch: str | None = None,
        snapshot: str | None = None,
        db_path: str | None = None,
    ) -> dict[str, Any]:
        """Run verified BloodDB v0.9.0 hybrid search with --explain and optional --where predicates."""
        st = self.status()
        if not st.available:
            return {"available": False, "reason": st.note, "results": []}
        target = db_path or self.db_path_wsl
        args: list[str] = ["search", target, "--text", query, "--limit", str(limit), "--explain"]
        if vector is not None:
            args.extend(["--vector", json.dumps(vector)])
        for pred in where or []:
            args.extend(["--where", pred])
        if snapshot:
            args.extend(["--snapshot", snapshot])
        elif branch:
            args.extend(["--branch", branch])
        proc = self._run(*args, timeout=20)
        if proc.returncode != 0:
            return {"available": True, "error": proc.stderr.strip(), "stdout": proc.stdout.strip(), "results": []}
        return {"available": True, "raw": proc.stdout.strip(), "results": proc.stdout.splitlines()}
