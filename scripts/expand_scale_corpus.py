"""Phase 2 corpus expansion: grow `.driftguard/scale_corpus/chunks.jsonl` from ~6.9k to 18k-25k+ REAL chunks!"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_scale_corpus import chunk_markdown, fetch_doc_safe

from driftguard.config import DriftGuardConfig
from driftguard.ingestion.corpus import validate_doc_package_label
from driftguard.models import DocChunk

EXTRA_SOURCES: list[dict[str, str]] = [
    # --- Python core What's New (massive real breaking changes & deprecations!) ---
    {"package": "python", "version": "3.13.0", "published_at": "2024-10-07T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.python.org/3/whatsnew/3.13.html"},
    {"package": "python", "version": "3.12.0", "published_at": "2023-10-02T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.python.org/3/whatsnew/3.12.html"},
    {"package": "python", "version": "3.11.0", "published_at": "2022-10-24T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.python.org/3/whatsnew/3.11.html"},
    {"package": "python", "version": "3.10.0", "published_at": "2021-10-04T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.python.org/3/whatsnew/3.10.html"},
    {"package": "python", "version": "3.9.0", "published_at": "2020-10-05T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.python.org/3/whatsnew/3.9.html"},
    # --- Scikit-learn whatsnew series ---
    {"package": "scikit-learn", "version": "1.5.0", "published_at": "2024-05-21T00:00:00Z", "doc_type": "release_notes", "url": "https://scikit-learn.org/stable/whats_new/v1.5.html"},
    {"package": "scikit-learn", "version": "1.4.0", "published_at": "2024-01-19T00:00:00Z", "doc_type": "release_notes", "url": "https://scikit-learn.org/stable/whats_new/v1.4.html"},
    {"package": "scikit-learn", "version": "1.3.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "release_notes", "url": "https://scikit-learn.org/stable/whats_new/v1.3.html"},
    {"package": "scikit-learn", "version": "1.2.0", "published_at": "2022-12-08T00:00:00Z", "doc_type": "release_notes", "url": "https://scikit-learn.org/stable/whats_new/v1.2.html"},
    {"package": "scikit-learn", "version": "1.1.0", "published_at": "2022-05-11T00:00:00Z", "doc_type": "release_notes", "url": "https://scikit-learn.org/stable/whats_new/v1.1.html"},
    {"package": "scikit-learn", "version": "1.0.0", "published_at": "2021-09-24T00:00:00Z", "doc_type": "release_notes", "url": "https://scikit-learn.org/stable/whats_new/v1.0.html"},
    # --- NumPy historical releases ---
    {"package": "numpy", "version": "1.22.0", "published_at": "2021-12-31T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.22.0-notes.html"},
    {"package": "numpy", "version": "1.21.0", "published_at": "2021-06-22T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.21.0-notes.html"},
    {"package": "numpy", "version": "1.20.0", "published_at": "2021-01-31T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.20.0-notes.html"},
    {"package": "numpy", "version": "1.19.0", "published_at": "2020-06-20T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.19.0-notes.html"},
    {"package": "numpy", "version": "1.18.0", "published_at": "2019-12-22T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.18.0-notes.html"},
    {"package": "numpy", "version": "1.17.0", "published_at": "2019-07-26T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.17.0-notes.html"},
    # --- Pandas historical releases + core user guides (distractors!) ---
    {"package": "pandas", "version": "0.25.0", "published_at": "2019-07-18T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v0.25.0.html"},
    {"package": "pandas", "version": "0.24.0", "published_at": "2019-01-25T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v0.24.0.html"},
    {"package": "pandas", "version": "0.23.0", "published_at": "2018-05-15T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v0.23.0.html"},
    {"package": "pandas", "version": "2.2.0", "published_at": "2024-01-20T00:00:00Z", "doc_type": "official_docs", "url": "https://pandas.pydata.org/docs/user_guide/indexing.html"},
    {"package": "pandas", "version": "2.2.0", "published_at": "2024-01-20T00:00:00Z", "doc_type": "official_docs", "url": "https://pandas.pydata.org/docs/user_guide/merging.html"},
    {"package": "pandas", "version": "2.2.0", "published_at": "2024-01-20T00:00:00Z", "doc_type": "official_docs", "url": "https://pandas.pydata.org/docs/user_guide/groupby.html"},
    {"package": "pandas", "version": "2.2.0", "published_at": "2024-01-20T00:00:00Z", "doc_type": "official_docs", "url": "https://pandas.pydata.org/docs/user_guide/io.html"},
    # --- Django extra releases ---
    {"package": "django", "version": "5.1.0", "published_at": "2024-08-07T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.1/releases/5.1/"},
    {"package": "django", "version": "3.2.0", "published_at": "2021-04-06T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/3.2/"},
    {"package": "django", "version": "3.1.0", "published_at": "2020-08-04T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/3.1/"},
    {"package": "django", "version": "3.0.0", "published_at": "2019-12-02T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/3.0/"},
    {"package": "django", "version": "2.2.0", "published_at": "2019-04-01T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/2.2/"},
    # --- SQLAlchemy historical changelogs ---
    {"package": "sqlalchemy", "version": "1.3.0", "published_at": "2019-03-04T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.sqlalchemy.org/en/20/changelog/changelog_13.html"},
    {"package": "sqlalchemy", "version": "1.2.0", "published_at": "2017-12-27T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.sqlalchemy.org/en/20/changelog/changelog_12.html"},
    # --- Huge raw GitHub changelogs (ultra fast, zero HTML noise!) ---
    {"package": "mypy", "version": "1.13.0", "published_at": "2024-10-23T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/python/mypy/master/CHANGELOG.md"},
    {"package": "black", "version": "24.10.0", "published_at": "2024-10-08T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/psf/black/main/CHANGES.md"},
    {"package": "poetry", "version": "1.8.0", "published_at": "2024-02-23T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/python-poetry/poetry/main/CHANGELOG.md"},
    {"package": "uv", "version": "0.5.0", "published_at": "2024-11-08T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/astral-sh/uv/main/CHANGELOG.md"},
    {"package": "click", "version": "8.1.7", "published_at": "2023-08-17T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/pallets/click/main/CHANGES.rst"},
    {"package": "flask", "version": "3.1.0", "published_at": "2024-11-13T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/pallets/flask/main/CHANGES.rst"},
    {"package": "werkzeug", "version": "3.1.0", "published_at": "2024-10-25T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/pallets/werkzeug/main/CHANGES.rst"},
    {"package": "celery", "version": "5.4.0", "published_at": "2024-04-14T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/celery/celery/main/Changelog.rst"},
    {"package": "alembic", "version": "1.14.0", "published_at": "2024-11-04T00:00:00Z", "doc_type": "release_notes", "url": "https://alembic.sqlalchemy.org/en/latest/changelog.html"},
    {"package": "aiohttp", "version": "3.10.0", "published_at": "2024-07-24T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/aio-libs/aiohttp/master/CHANGES.rst"},
    {"package": "marshmallow", "version": "3.23.0", "published_at": "2024-10-16T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/marshmallow-code/marshmallow/dev/CHANGELOG.rst"},
    {"package": "typer", "version": "0.13.0", "published_at": "2024-11-04T00:00:00Z", "doc_type": "release_notes", "url": "https://typer.tiangolo.com/release-notes/"},
    {"package": "sqlmodel", "version": "0.0.22", "published_at": "2024-09-03T00:00:00Z", "doc_type": "release_notes", "url": "https://sqlmodel.tiangolo.com/release-notes/"},
    {"package": "starlette", "version": "0.41.0", "published_at": "2024-10-16T00:00:00Z", "doc_type": "release_notes", "url": "https://www.starlette.io/release-notes/"},
    {"package": "scipy", "version": "1.14.0", "published_at": "2024-06-24T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.scipy.org/doc/scipy/release/1.14.0-notes.html"},
    {"package": "scipy", "version": "1.13.0", "published_at": "2024-04-02T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.scipy.org/doc/scipy/release/1.13.0-notes.html"},
    {"package": "scipy", "version": "1.12.0", "published_at": "2024-01-20T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.scipy.org/doc/scipy/release/1.12.0-notes.html"},
    {"package": "scipy", "version": "1.11.0", "published_at": "2023-06-25T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.scipy.org/doc/scipy/release/1.11.0-notes.html"},
    {"package": "pytest", "version": "8.0.0", "published_at": "2024-01-27T00:00:00Z", "doc_type": "migration_guide", "url": "https://docs.pytest.org/en/stable/deprecations.html"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/response-model/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/handling-errors/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/sql-databases/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/advanced/middleware/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/advanced/custom-response/"},
]


def source_matches_package(package: str, url: str) -> tuple[bool, str]:
    """Reject obvious package/URL mismatches (e.g. alembic ingesting sqlalchemy changelog)."""
    return validate_doc_package_label(package, url)


def main() -> None:
    cfg = DriftGuardConfig()
    scale_jsonl = cfg.data_dir / "scale_corpus" / "chunks.jsonl"
    all_chunks: list[DocChunk] = []
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    dropped_mislabeled = 0

    for line in scale_jsonl.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ch = DocChunk.model_validate_json(line)
        ok_label, _ = source_matches_package(ch.package, ch.source_url)
        if not ok_label and ch.document_type != "community_note":
            dropped_mislabeled += 1
            continue
        seen_ids.add(ch.chunk_id)
        if ch.content_hash:
            seen_hashes.add(ch.content_hash)
        all_chunks.append(ch)
    prev_n = len(all_chunks)
    print(f"Loaded {prev_n} chunks from {scale_jsonl} (dropped {dropped_mislabeled} mislabeled)")

    t0 = time.perf_counter()
    page_stats: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(fetch_doc_safe, src["url"], 25.0, 5_000_000): src for src in EXTRA_SOURCES}
        for fut in as_completed(futs):
            src = futs[fut]
            ok_src, src_err = source_matches_package(src["package"], src["url"])
            if not ok_src:
                page_stats.append(
                    {
                        "url": src["url"],
                        "package": src["package"],
                        "backend": "rejected-label",
                        "duration_ms": 0.0,
                        "chars": 0,
                        "chunks_added": 0,
                        "error": src_err,
                    }
                )
                print(f"[rejected  ] {src['package']:13s} | ERR: {src_err}")
                continue
            md, ms, backend, err = fut.result()
            chunks = chunk_markdown(
                md,
                package=src["package"],
                default_version=src["version"],
                published_at=src["published_at"],
                doc_type=src["doc_type"],
                url=src["url"],
                max_chunks_per_page=1500,
            )
            added = 0
            for ch in chunks:
                if ch.chunk_id not in seen_ids and ch.content_hash not in seen_hashes:
                    seen_ids.add(ch.chunk_id)
                    seen_hashes.add(ch.content_hash)
                    all_chunks.append(ch)
                    added += 1
            page_stats.append(
                {
                    "url": src["url"],
                    "package": src["package"],
                    "backend": backend,
                    "duration_ms": ms,
                    "chars": len(md),
                    "chunks_added": added,
                    "error": err,
                }
            )
            status = f"ERR: {err[:45]}" if err else f"{added:4d} chunks"
            print(f"[{backend:10s}] {src['package']:13s} | {status:14s} | {len(md):7d} chars | {ms:7.1f} ms")

    wall_ms = round((time.perf_counter() - t0) * 1000, 1)
    with scale_jsonl.open("w", encoding="utf-8") as fh:
        for ch in all_chunks:
            fh.write(ch.model_dump_json() + "\n")

    by_pkg: dict[str, int] = {}
    for ch in all_chunks:
        by_pkg[ch.package] = by_pkg.get(ch.package, 0) + 1
    by_pkg = dict(sorted(by_pkg.items(), key=lambda kv: -kv[1]))

    stats_path = Path("benchmarks/scale_corpus_stats.json")
    prev_stats = json.loads(stats_path.read_text(encoding="utf-8")) if stats_path.exists() else {}
    summary = {
        "total_chunks": len(all_chunks),
        "phase1_chunks": prev_n,
        "phase2_added": len(all_chunks) - prev_n,
        "phase2_crawl_wall_ms": wall_ms,
        "num_packages": len(by_pkg),
        "chunks_by_package": by_pkg,
        "injection_flagged_chunks": sum(1 for c in all_chunks if c.prompt_injection_flagged),
        "output_path": str(scale_jsonl),
        "phase2_pages": sorted(page_stats, key=lambda p: (p["package"], p["url"])),
        "phase1_pages": prev_stats.get("pages", []),
    }
    stats_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nDONE in {wall_ms/1000:.1f}s | TOTAL CHUNKS: {len(all_chunks)} (+{len(all_chunks)-prev_n} new) | PACKAGES: {len(by_pkg)}")
    print(f"By package: {by_pkg}")
    print(f"Injection-flagged: {summary['injection_flagged_chunks']}")


if __name__ == "__main__":
    main()
