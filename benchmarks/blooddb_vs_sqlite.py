"""Head-to-head real local benchmark: native BloodDB v0.9.0 (.bdb) vs SQLite FTS5 Branching Store."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path

from driftguard.config import DriftGuardConfig
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.rag.embeddings import HashedCodeEmbedder
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def run_benchmark() -> dict:
    cfg = DriftGuardConfig()
    corpus = build_seed_corpus()
    embedder = HashedCodeEmbedder(dim=384)
    vectors = {
        ch.chunk_id: [round(float(x), 5) for x in embedder.embed(f"{ch.package} {ch.version} {ch.title} {ch.content}")]
        for ch in corpus
    }

    # --- 1) SQLite FTS5 Branching Store ---
    with tempfile.TemporaryDirectory(prefix="dg_bench_sql_") as tmp:
        sql_path = Path(tmp) / "store.sqlite"
        store = SQLiteBranchingStore(sql_path, embedder=embedder)
        t0 = time.perf_counter()
        store.put_chunks(corpus, branch="main")
        sql_ingest_ms = (time.perf_counter() - t0) * 1000
        size_before = sql_path.stat().st_size
        t0 = time.perf_counter()
        store.snapshot("v1", branch="main")
        sql_snap_ms = (time.perf_counter() - t0) * 1000
        size_after = sql_path.stat().st_size

        ret = VersionAwareHybridRetriever(store, rrf_k=60)
        q_lat = []
        for _ in range(5):
            t0 = time.perf_counter()
            ret.retrieve(
                "AsyncClient app=app TypeError",
                package="httpx",
                current_version="0.27.0",
                target_version="0.28.0",
                api_seeds=["AsyncClient", "app="],
            )
            q_lat.append((time.perf_counter() - t0) * 1000)
        store.close()
        sqlite_res = {
            "docs": len(corpus),
            "ingest_ms": round(sql_ingest_ms, 2),
            "snapshot_ms": round(sql_snap_ms, 2),
            "file_bytes": size_before,
            "snapshot_delta_bytes": max(0, size_after - size_before),
            "search_median_ms": round(sorted(q_lat)[len(q_lat) // 2], 3),
        }

    # --- 2) Native BloodDB v0.9.0 (.bdb) inside WSL2 ---
    # Use a single python script inside WSL2 to avoid cross-OS spawn overhead when timing!
    docs_json = json.dumps(
        [
            {
                "id": ch.chunk_id,
                "doc": {
                    "title": ch.title,
                    "package": ch.package,
                    "version": ch.version,
                    "text": ch.content,
                },
                "vec": vectors[ch.chunk_id],
            }
            for ch in corpus
        ]
    )
    wsl_script = r"""
import json, os, subprocess, tempfile, time
docs = json.loads(os.environ["DOCS_JSON"])
b = os.path.expanduser("~/.local/bin/blooddb")
with tempfile.TemporaryDirectory(prefix="bdb_bench_") as td:
    db = os.path.join(td, "drift.bdb")
    subprocess.run([b, "init", db, "--memory"], check=True, capture_output=True)
    batch_lines = []
    for item in docs:
        batch_lines.append(json.dumps({"op": "put", "id": item["id"], "doc": item["doc"]}))
        batch_lines.append(json.dumps({"op": "vector", "id": item["id"], "vector": item["vec"]}))
    payload = ("\n".join(batch_lines) + "\n").encode("utf-8")
    t0 = time.perf_counter()
    p_b = subprocess.run([b, "batch", db, "--atomic"], input=payload, capture_output=True)
    if p_b.returncode != 0:
        raise RuntimeError(f"batch failed: {p_b.stderr.decode()} {p_b.stdout.decode()}")
    ingest_ms = (time.perf_counter() - t0) * 1000
    sz_before = os.path.getsize(db)
    t0 = time.perf_counter()
    p_s = subprocess.run([b, "snapshot", db, "create", "v1"], capture_output=True, text=True)
    if p_s.returncode != 0:
        raise RuntimeError(f"snapshot failed: {p_s.stderr} {p_s.stdout}")
    snap_ms = (time.perf_counter() - t0) * 1000
    sz_after = os.path.getsize(db)
    qvec = json.dumps(docs[2]["vec"], separators=(",", ":"))
    lats = []
    sample = ""
    for _ in range(5):
        t0 = time.perf_counter()
        p = subprocess.run([b, "search", db, "--text", "AsyncClient app=app TypeError", "--vector", qvec, "--where", 'package="httpx"', "--where", 'version="0.28.0"', "--explain", "--limit", "3"], capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"search failed: {p.stderr} {p.stdout}")
        lats.append((time.perf_counter() - t0) * 1000)
        sample = p.stdout.strip()
    print(json.dumps({
        "docs": len(docs),
        "ingest_ms": round(ingest_ms, 2),
        "snapshot_ms": round(snap_ms, 2),
        "file_bytes": sz_before,
        "snapshot_delta_bytes": max(0, sz_after - sz_before),
        "search_median_ms": round(sorted(lats)[len(lats) // 2], 3),
        "sample_explain": sample[:800],
    }))
"""
    import os

    env = dict(os.environ)
    env["DOCS_JSON"] = docs_json
    env["WSLENV"] = "DOCS_JSON/u"
    proc = subprocess.run(  # noqa: S603
        ["wsl", "-d", cfg.wsl_distro, "--", "python3", "-c", wsl_script],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        bdb_res = json.loads(proc.stdout.strip())
    else:
        bdb_res = {"error": (proc.stderr or proc.stdout).strip()[:800]}

    return {"sqlite_fts5_branching": sqlite_res, "blooddb_0_9_0_native": bdb_res}


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
