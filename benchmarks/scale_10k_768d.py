"""Apples-to-apples 10,000 x 768-d scale benchmark: native BloodDB v0.9.0 vs SQLite + NumPy.

Designed to compare directly against official BloodDB Apple M4 benchmark:
  - Official M4: 14.08 ms p95 exact cosine search over 10,000 x 768-d vectors
  - Official M4: ~4.5 KiB snapshot delta overhead
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from driftguard.config import DriftGuardConfig

WSL_BENCH_SCRIPT = r"""
import json, math, os, sqlite3, subprocess, tempfile, time
import struct

NUM_DOCS = 10000
DIM = 768
NUM_QUERIES = 25
PACKAGES = ["httpx", "pydantic", "fastapi", "pandas", "langchain"]
VERSIONS = ["0.27.0", "0.28.0", "1.10.0", "2.0.0", "0.115.0", "0.3.0"]

def make_vec(seed: int):
    # Deterministic pseudo-random unit vector (fast, zero numpy dep required in WSL python)
    vals = []
    x = (seed * 1103515245 + 12345) & 0x7FFFFFFF
    for _ in range(DIM):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        vals.append(((x / 0x7FFFFFFF) * 2.0) - 1.0)
    norm = math.sqrt(sum(v * v for v in vals)) or 1.0
    return [v / norm for v in vals]

def pct(arr, p):
    s = sorted(arr)
    idx = min(len(s) - 1, max(0, int(math.ceil((p / 100.0) * len(s))) - 1))
    return round(s[idx], 3)

# Pre-generate vectors once as raw f32 + compact JSON lines in /tmp
with tempfile.TemporaryDirectory(prefix="dg_scale10k_") as td:
    raw_vecs = [make_vec(i) for i in range(NUM_DOCS)]
    query_vecs = [make_vec(900000 + i) for i in range(NUM_QUERIES)]

    # --- 1) SQLite + Python dot-product brute-force baseline ---
    sql_db = os.path.join(td, "sql_10k.sqlite")
    conn = sqlite3.connect(sql_db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE docs (id TEXT PRIMARY KEY, package TEXT, version TEXT, text TEXT, vec BLOB)")
    conn.execute("CREATE TABLE snapshots (tag TEXT PRIMARY KEY, doc_count INT)")
    rows = []
    pack_fmt = f"<{DIM}f"
    for i in range(NUM_DOCS):
        pkg = PACKAGES[i % len(PACKAGES)]
        ver = VERSIONS[i % len(VERSIONS)]
        txt = f"{pkg} {ver} migration note item {i} breaking change deprecated api async client model validate"
        rows.append((f"doc-{i:05d}", pkg, ver, txt, struct.pack(pack_fmt, *raw_vecs[i])))
    t0 = time.perf_counter()
    conn.executemany("INSERT INTO docs VALUES (?, ?, ?, ?, ?)", rows)
    conn.commit()
    sql_ingest_ms = (time.perf_counter() - t0) * 1000
    sql_sz = os.path.getsize(sql_db)
    t0 = time.perf_counter()
    conn.execute("INSERT INTO snapshots VALUES ('s1', ?)", (NUM_DOCS,))
    conn.commit()
    sql_snap_ms = (time.perf_counter() - t0) * 1000

    # Exact cosine search (load vectors once in memory for fair hot search vs BloodDB)
    mem_vecs = [(r[0], struct.unpack(pack_fmt, r[4])) for r in rows]
    sql_q_lats = []
    for qv in query_vecs:
        t0 = time.perf_counter()
        scores = [(did, sum(a * b for a, b in zip(qv, dv))) for did, dv in mem_vecs]
        scores.sort(key=lambda x: x[1], reverse=True)
        _ = scores[:10]
        sql_q_lats.append((time.perf_counter() - t0) * 1000)

    sql_pt_lats = []
    for i in range(0, NUM_DOCS, 400):
        t0 = time.perf_counter()
        conn.execute("SELECT text FROM docs WHERE id = ?", (f"doc-{i:05d}",)).fetchone()
        sql_pt_lats.append((time.perf_counter() - t0) * 1000)
    conn.close()

    # --- 2) Native BloodDB v0.9.0 (.bdb) ---
    b = os.path.expanduser("~/.local/bin/blooddb")
    bdb = os.path.join(td, "blood_10k.bdb")
    subprocess.run([b, "init", bdb, "--memory"], check=True, capture_output=True)

    # Batch in chunks of 500 docs (1,000 ops/batch) to keep RAM super tight
    CHUNK = 500
    t0 = time.perf_counter()
    for start in range(0, NUM_DOCS, CHUNK):
        end = min(NUM_DOCS, start + CHUNK)
        lines = []
        for i in range(start, end):
            pkg = PACKAGES[i % len(PACKAGES)]
            ver = VERSIONS[i % len(VERSIONS)]
            doc_id = f"doc-{i:05d}"
            txt = f"{pkg} {ver} migration note item {i} breaking change deprecated api async client model validate"
            lines.append(json.dumps({"op": "put", "id": doc_id, "doc": {"package": pkg, "version": ver, "text": txt}}))
            lines.append(json.dumps({"op": "vector", "id": doc_id, "vector": [round(v, 5) for v in raw_vecs[i]]}))
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        p = subprocess.run([b, "batch", bdb, "--atomic"], input=payload, capture_output=True)
        if p.returncode != 0:
            raise RuntimeError(f"batch {start}-{end} failed: {p.stderr.decode()[:300]}")
    bdb_ingest_ms = (time.perf_counter() - t0) * 1000
    bdb_sz_before = os.path.getsize(bdb)

    t0 = time.perf_counter()
    p_s = subprocess.run([b, "snapshot", bdb, "create", "s1"], capture_output=True, text=True)
    if p_s.returncode != 0:
        raise RuntimeError(f"snapshot failed: {p_s.stderr}")
    bdb_snap_ms = (time.perf_counter() - t0) * 1000
    bdb_sz_after = os.path.getsize(bdb)

    # Exact vector search using packed f32le stdin (zero JSON parsing tax on query!)
    bdb_vec_lats = []
    for qv in query_vecs:
        qbytes = struct.pack(pack_fmt, *qv)
        t0 = time.perf_counter()
        p = subprocess.run([b, "vector", bdb, "search", "--f32le", "--limit", "10"], input=qbytes, capture_output=True)
        if p.returncode != 0:
            # Fallback to JSON array stdin
            qjson = json.dumps([round(v, 5) for v in qv], separators=(",", ":")).encode("utf-8")
            t0 = time.perf_counter()
            p = subprocess.run([b, "vector", bdb, "search", "--stdin", "--limit", "10"], input=qjson, capture_output=True)
            if p.returncode != 0:
                raise RuntimeError(f"vector search failed: {p.stderr.decode()[:300]}")
        bdb_vec_lats.append((time.perf_counter() - t0) * 1000)

    # Point get latency
    bdb_pt_lats = []
    for i in range(0, NUM_DOCS, 400):
        t0 = time.perf_counter()
        p = subprocess.run([b, "get", bdb, f"doc-{i:05d}"], capture_output=True)
        if p.returncode != 0:
            raise RuntimeError(f"get failed: {p.stderr.decode()[:200]}")
        bdb_pt_lats.append((time.perf_counter() - t0) * 1000)

    # Also measure filtered hybrid search with --where
    qjson0 = json.dumps([round(v, 5) for v in query_vecs[0]], separators=(",", ":"))
    hyb_lats = []
    for _ in range(10):
        t0 = time.perf_counter()
        p = subprocess.run(
            [b, "search", bdb, "--text", "async client breaking change", "--vector", qjson0, "--where", 'package="httpx"', "--limit", "5"],
            capture_output=True,
        )
        if p.returncode != 0:
            raise RuntimeError(f"hybrid search failed: {p.stderr.decode()[:200]}")
        hyb_lats.append((time.perf_counter() - t0) * 1000)

    # Compare vs NumPy C-accelerated dot product if numpy exists in WSL
    np_p50 = None
    np_p95 = None
    try:
        import numpy as np
        mat = np.asarray(raw_vecs, dtype=np.float32)
        np_lats = []
        for qv in query_vecs:
            qa = np.asarray(qv, dtype=np.float32)
            t0 = time.perf_counter()
            scores = mat @ qa
            _ = np.argpartition(scores, -10)[-10:]
            np_lats.append((time.perf_counter() - t0) * 1000)
        np_p50 = pct(np_lats, 50)
        np_p95 = pct(np_lats, 95)
    except ImportError:
        pass

    print(json.dumps({
        "dataset": {"docs": NUM_DOCS, "dim": DIM, "queries": NUM_QUERIES, "platform": "WSL2 Ubuntu / Ryzen 7 7735HS"},
        "official_blooddb_m4_reference": {
            "vector_search_10k_768d_p95_ms": 14.08,
            "point_get_1gib_p95_ms": 2.01,
            "snapshot_delta_bytes": 4608,
        },
        "blooddb_0_9_0_wsl2": {
            "ingest_ms": round(bdb_ingest_ms, 2),
            "db_size_mb": round(bdb_sz_before / (1024 * 1024), 2),
            "snapshot_ms": round(bdb_snap_ms, 2),
            "snapshot_delta_bytes": max(0, bdb_sz_after - bdb_sz_before),
            "vector_search_p50_ms": pct(bdb_vec_lats, 50),
            "vector_search_p95_ms": pct(bdb_vec_lats, 95),
            "vector_search_p99_ms": pct(bdb_vec_lats, 99),
            "point_get_p50_ms": pct(bdb_pt_lats, 50),
            "point_get_p95_ms": pct(bdb_pt_lats, 95),
            "hybrid_filtered_p50_ms": pct(hyb_lats, 50),
            "hybrid_filtered_p95_ms": pct(hyb_lats, 95),
        },
        "sqlite_pure_python_wsl2": {
            "ingest_ms": round(sql_ingest_ms, 2),
            "db_size_mb": round(sql_sz / (1024 * 1024), 2),
            "snapshot_ms": round(sql_snap_ms, 2),
            "vector_search_p50_ms": pct(sql_q_lats, 50),
            "vector_search_p95_ms": pct(sql_q_lats, 95),
            "point_get_p50_ms": pct(sql_pt_lats, 50),
            "point_get_p95_ms": pct(sql_pt_lats, 95),
        },
        "numpy_in_memory_wsl2": {
            "vector_search_p50_ms": np_p50,
            "vector_search_p95_ms": np_p95,
        },
    }, indent=2))
"""


def main() -> None:
    cfg = DriftGuardConfig()
    proc = subprocess.run(  # noqa: S603
        ["wsl", "-d", cfg.wsl_distro, "--", "python3", "-c", WSL_BENCH_SCRIPT],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"Benchmark failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    out_path = Path("benchmarks/scale_10k_768d.json")
    out_path.write_text(proc.stdout, encoding="utf-8")
    print(proc.stdout)


if __name__ == "__main__":
    main()
