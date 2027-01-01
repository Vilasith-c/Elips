"""Minimal-storage versioned branching RAG store: SQLite WAL + FTS5 + int8 vectors + hash cache."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Protocol

import numpy as np

from driftguard.models import DocChunk, utc_now_iso
from driftguard.rag.embeddings import Embedder, HashedCodeEmbedder, dequantize_int8, quantize_int8


class VersionedRAGStore(Protocol):
    backend_name: str

    def put_chunks(self, chunks: list[DocChunk], branch: str = "main") -> int: ...
    def count_chunks(self, branch: str = "main", as_of_date: str | None = None, package: str | None = None) -> int: ...
    def list_chunks(self, branch: str = "main", as_of_date: str | None = None, package: str | None = None) -> list[DocChunk]: ...
    def get_embedding(self, chunk_id: str, branch: str = "main") -> np.ndarray: ...
    def get_embedding_matrix(self, chunk_ids: list[str], branch: str = "main") -> np.ndarray: ...
    def create_branch(self, name: str, from_branch: str = "main") -> None: ...
    def snapshot(self, tag: str, branch: str = "main") -> str: ...
    def list_branches(self) -> list[str]: ...
    def list_snapshots(self) -> list[dict[str, str]]: ...


class SQLiteBranchingStore:
    """Zero-daemon embedded store with CoW branches, snapshots, FTS5, hash dedup & int8 vectors (4x smaller)."""

    backend_name = "sqlite-fts5-int8-branching"

    def __init__(
        self,
        db_path: Path,
        embedder: Embedder | None = None,
        *,
        use_int8: bool = True,
    ) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedder: Embedder = embedder or HashedCodeEmbedder()
        self.use_int8 = use_int8
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY,
                content_hash TEXT NOT NULL,
                package TEXT NOT NULL,
                version TEXT NOT NULL,
                published_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                embedding BLOB NOT NULL,
                embedder_name TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chunks_hash_emb ON chunks(content_hash, embedder_name);
            CREATE INDEX IF NOT EXISTS idx_chunks_pkg_pub ON chunks(package, published_at);
            CREATE TABLE IF NOT EXISTS branches (
                branch_name TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                parent_branch TEXT
            );
            CREATE TABLE IF NOT EXISTS branch_refs (
                branch_name TEXT NOT NULL,
                chunk_id TEXT NOT NULL,
                PRIMARY KEY (branch_name, chunk_id)
            );
            CREATE TABLE IF NOT EXISTS snapshots (
                tag TEXT PRIMARY KEY,
                branch_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                chunk_ids_json TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                chunk_id UNINDEXED,
                package,
                version,
                title,
                affected_api,
                content
            );
            """
        )
        cur.execute(
            "INSERT OR IGNORE INTO branches (branch_name, created_at, parent_branch) VALUES (?, ?, NULL)",
            ("main", utc_now_iso()),
        )
        self._conn.commit()

    def _pack_vec(self, vec: np.ndarray) -> bytes:
        v = np.asarray(vec, dtype=np.float32)
        return quantize_int8(v) if self.use_int8 else v.tobytes()

    def _unpack_vec(self, blob: bytes) -> np.ndarray:
        return dequantize_int8(blob, self.embedder.dim)

    def put_chunks(self, chunks: list[DocChunk], branch: str = "main") -> int:
        if not chunks:
            return 0
        self._conn.execute(
            "INSERT OR IGNORE INTO branches (branch_name, created_at, parent_branch) VALUES (?, ?, 'main')",
            (branch, utc_now_iso()),
        )

        # Content-hash deduplication cache + existing-row skip (fixes O(N^2) FTS5 DELETE scan on re-ingest!)
        expected_blob_len = (4 + self.embedder.dim) if self.use_int8 else (4 * self.embedder.dim)
        existing_rows = self._conn.execute(
            "SELECT chunk_id, content_hash, embedder_name, length(embedding), embedding FROM chunks"
        ).fetchall()
        cached_blobs: dict[str, bytes] = {}
        exact_present: dict[str, tuple[str, str, int]] = {}
        for r in existing_rows:
            cid, chash, ename, blen, eblob = str(r[0]), str(r[1]), str(r[2]), int(r[3]), bytes(r[4])
            exact_present[cid] = (chash, ename, blen)
            if ename == self.embedder.name and blen == expected_blob_len and chash:
                cached_blobs[chash] = eblob

        # Also check which (branch, chunk_id) links already exist
        branch_links = {
            str(r[0])
            for r in self._conn.execute(
                "SELECT chunk_id FROM branch_refs WHERE branch_name = ?", (branch,)
            ).fetchall()
        }

        to_embed: list[tuple[int, str]] = []
        batch_hash_to_idx: dict[str, int] = {}
        dup_from_idx: dict[int, int] = {}
        blobs: list[bytes | None] = [None] * len(chunks)
        unchanged_indices: set[int] = set()

        for i, ch in enumerate(chunks):
            prev = exact_present.get(ch.chunk_id)
            if prev == (ch.content_hash, self.embedder.name, expected_blob_len):
                unchanged_indices.add(i)
                continue
            hit = cached_blobs.get(ch.content_hash) if ch.content_hash else None
            if hit is not None:
                blobs[i] = hit
            elif ch.content_hash and ch.content_hash in batch_hash_to_idx:
                dup_from_idx[i] = batch_hash_to_idx[ch.content_hash]
            else:
                if ch.content_hash:
                    batch_hash_to_idx[ch.content_hash] = i
                embed_text = f"{ch.package} {ch.version} {ch.title} {' '.join(ch.affected_api)} {ch.content}"
                to_embed.append((i, embed_text))

        if to_embed:
            vecs = self.embedder.embed_batch([t for _, t in to_embed])
            for (orig_idx, _), vec in zip(to_embed, vecs, strict=True):
                packed = self._pack_vec(vec)
                blobs[orig_idx] = packed
                h = chunks[orig_idx].content_hash
                if h:
                    cached_blobs[h] = packed
        for dst_idx, src_idx in dup_from_idx.items():
            blobs[dst_idx] = blobs[src_idx]

        count = 0
        new_branch_links: list[tuple[str, str]] = []
        for i, (ch, blob) in enumerate(zip(chunks, blobs, strict=True)):
            if i in unchanged_indices:
                if ch.chunk_id not in branch_links:
                    new_branch_links.append((branch, ch.chunk_id))
                    branch_links.add(ch.chunk_id)
                count += 1
                continue
            if blob is None:
                raise RuntimeError(f"Missing embedding blob for chunk {ch.chunk_id}")
            already_in_db = ch.chunk_id in exact_present
            self._conn.execute(
                """
                INSERT OR REPLACE INTO chunks
                (chunk_id, content_hash, package, version, published_at, payload_json, embedding, embedder_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ch.chunk_id,
                    ch.content_hash,
                    ch.package.lower(),
                    ch.version,
                    ch.published_at,
                    ch.model_dump_json(),
                    blob,
                    self.embedder.name,
                ),
            )
            if ch.chunk_id not in branch_links:
                new_branch_links.append((branch, ch.chunk_id))
                branch_links.add(ch.chunk_id)
            if already_in_db:
                self._conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (ch.chunk_id,))
            self._conn.execute(
                "INSERT INTO chunks_fts (chunk_id, package, version, title, affected_api, content) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ch.chunk_id,
                    ch.package.lower(),
                    ch.version,
                    ch.title,
                    " ".join(ch.affected_api + ch.replacement_api),
                    ch.content,
                ),
            )
            count += 1
        if new_branch_links:
            self._conn.executemany(
                "INSERT OR IGNORE INTO branch_refs (branch_name, chunk_id) VALUES (?, ?)",
                new_branch_links,
            )
        self._conn.commit()
        return count

    def last_cache_stats(self, chunks: list[DocChunk]) -> tuple[int, int]:
        """Return (hits, total) for content_hash + embedder_name cache readiness."""
        expected_len = (4 + self.embedder.dim) if self.use_int8 else (4 * self.embedder.dim)
        rows = self._conn.execute(
            "SELECT DISTINCT content_hash FROM chunks WHERE embedder_name = ? AND length(embedding) = ?",
            (self.embedder.name, expected_len),
        ).fetchall()
        have = {str(r[0]) for r in rows}
        hits = sum(1 for ch in chunks if ch.content_hash in have)
        return hits, len(chunks)

    def count_chunks(
        self,
        branch: str = "main",
        as_of_date: str | None = None,
        package: str | None = None,
    ) -> int:
        sql = """
            SELECT COUNT(*) FROM chunks c
            JOIN branch_refs r ON r.chunk_id = c.chunk_id
            WHERE r.branch_name = ?
        """
        params: list[str] = [branch]
        if package:
            sql += " AND c.package = ?"
            params.append(package.lower())
        if as_of_date:
            sql += " AND c.published_at <= ?"
            params.append(as_of_date)
        row = self._conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    def list_chunks(
        self,
        branch: str = "main",
        as_of_date: str | None = None,
        package: str | None = None,
    ) -> list[DocChunk]:
        sql = """
            SELECT c.payload_json FROM chunks c
            JOIN branch_refs r ON r.chunk_id = c.chunk_id
            WHERE r.branch_name = ?
        """
        params: list[str] = [branch]
        if package:
            sql += " AND c.package = ?"
            params.append(package.lower())
        if as_of_date:
            sql += " AND c.published_at <= ?"
            params.append(as_of_date)
        rows = self._conn.execute(sql, params).fetchall()
        return [DocChunk.model_validate_json(row["payload_json"]) for row in rows]

    def get_embedding(self, chunk_id: str, branch: str = "main") -> np.ndarray:
        row = self._conn.execute(
            """
            SELECT c.embedding FROM chunks c
            JOIN branch_refs r ON r.chunk_id = c.chunk_id
            WHERE r.branch_name = ? AND c.chunk_id = ?
            """,
            (branch, chunk_id),
        ).fetchone()
        if not row:
            return np.zeros(self.embedder.dim, dtype=np.float32)
        return self._unpack_vec(bytes(row["embedding"]))

    def count_flagged_docs(
        self,
        branch: str = "main",
        as_of_date: str | None = None,
        package: str | None = None,
    ) -> int:
        sql = """
            SELECT COUNT(*) FROM chunks c
            JOIN branch_refs r ON r.chunk_id = c.chunk_id
            WHERE r.branch_name = ? AND c.payload_json LIKE '%"prompt_injection_flagged":true%'
        """
        params: list[str] = [branch]
        if package:
            sql += " AND c.package = ?"
            params.append(package.lower())
        if as_of_date:
            sql += " AND c.published_at <= ?"
            params.append(as_of_date)
        row = self._conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    def get_embedding_matrix(
        self,
        chunk_ids: list[str],
        branch: str = "main",
        *,
        package: str | None = None,
    ) -> np.ndarray:
        """Load & dequantize branch embeddings (package-filtered & vectorized int8!) into (N, D) float32."""
        if not chunk_ids:
            return np.zeros((0, self.embedder.dim), dtype=np.float32)
        dim = self.embedder.dim
        sql = """
            SELECT c.chunk_id, c.embedding FROM chunks c
            JOIN branch_refs r ON r.chunk_id = c.chunk_id
            WHERE r.branch_name = ?
        """
        params: list[str] = [branch]
        if package:
            sql += " AND c.package = ?"
            params.append(package.lower())
        rows = self._conn.execute(sql, params).fetchall()
        raw_map: dict[str, bytes] = {str(r["chunk_id"]): bytes(r["embedding"]) for r in rows}
        int8_len = 4 + dim
        # Vectorized fast path when every requested chunk is packed as int8
        blobs = [raw_map.get(cid) for cid in chunk_ids]
        if all(b is not None and len(b) == int8_len for b in blobs):
            packed = np.frombuffer(b"".join(blobs), dtype=np.uint8).reshape(len(chunk_ids), int8_len)  # type: ignore[arg-type]
            scales = np.ascontiguousarray(packed[:, :4]).view(np.float32).reshape(-1, 1)
            qvals = np.ascontiguousarray(packed[:, 4:]).view(np.int8).astype(np.float32)
            return qvals * scales
        zero = np.zeros(dim, dtype=np.float32)
        return np.vstack(
            [self._unpack_vec(b) if b is not None else zero for b in blobs]
        ).astype(np.float32, copy=False)

    def create_branch(self, name: str, from_branch: str = "main") -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO branches (branch_name, created_at, parent_branch) VALUES (?, ?, ?)",
            (name, utc_now_iso(), from_branch),
        )
        self._conn.execute("DELETE FROM branch_refs WHERE branch_name = ?", (name,))
        self._conn.execute(
            "INSERT INTO branch_refs (branch_name, chunk_id) SELECT ?, chunk_id FROM branch_refs WHERE branch_name = ?",
            (name, from_branch),
        )
        self._conn.commit()

    def snapshot(self, tag: str, branch: str = "main") -> str:
        rows = self._conn.execute(
            "SELECT chunk_id FROM branch_refs WHERE branch_name = ? ORDER BY chunk_id",
            (branch,),
        ).fetchall()
        ids = [r["chunk_id"] for r in rows]
        self._conn.execute(
            "INSERT OR REPLACE INTO snapshots (tag, branch_name, created_at, chunk_ids_json) VALUES (?, ?, ?, ?)",
            (tag, branch, utc_now_iso(), json.dumps(ids)),
        )
        self._conn.commit()
        return tag

    def list_branches(self) -> list[str]:
        rows = self._conn.execute("SELECT branch_name FROM branches ORDER BY branch_name").fetchall()
        return [str(r["branch_name"]) for r in rows]

    def list_snapshots(self) -> list[dict[str, str]]:
        rows = self._conn.execute(
            "SELECT tag, branch_name, created_at, chunk_ids_json FROM snapshots ORDER BY created_at DESC"
        ).fetchall()
        return [
            {
                "tag": str(r["tag"]),
                "branch": str(r["branch_name"]),
                "created_at": str(r["created_at"]),
                "chunk_count": str(len(json.loads(r["chunk_ids_json"]))),
            }
            for r in rows
        ]

    def diff_branches(self, left: str, right: str) -> dict[str, list[str]]:
        l_ids = {
            str(r["chunk_id"])
            for r in self._conn.execute("SELECT chunk_id FROM branch_refs WHERE branch_name = ?", (left,)).fetchall()
        }
        r_ids = {
            str(r["chunk_id"])
            for r in self._conn.execute("SELECT chunk_id FROM branch_refs WHERE branch_name = ?", (right,)).fetchall()
        }
        return {
            "only_in_left": sorted(l_ids - r_ids),
            "only_in_right": sorted(r_ids - l_ids),
            "shared": sorted(l_ids & r_ids),
        }

    def close(self) -> None:
        self._conn.close()
