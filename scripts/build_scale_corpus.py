"""Build a MASSIVE real-world versioned Python docs & changelog corpus (10,000-20,000+ chunks!).

Reuses the existing 2,346 crawled chunks under `.driftguard/real_corpus/chunks.jsonl` and adds
real official changelogs, release notes, and migration guides across 10+ major Python ecosystems:
  - HTTPX, Pydantic (HISTORY.md + docs), FastAPI, Pandas (1.2-2.2), LangChain
  - NumPy (1.24, 1.26, 2.0 release notes & migration guide)
  - SQLAlchemy (1.4 & 2.0 migration guides + changelog)
  - Django (4.0, 4.2, 5.0 release notes)
  - Requests, Starlette, pytest, SQLModel, Typer, Polars, Uvicorn (raw CHANGELOG/HISTORY markdown/rst)

Uses fast direct HTTP (with SSRF guard & size cap via fetch_http_markdown_fallback) for raw static
docs/changelogs and blood-browser-0.1.10 for JS-rendered pages. Saves to `.driftguard/scale_corpus/`.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx

from driftguard.config import DriftGuardConfig
from driftguard.ingestion.blood_browser import _HTMLToMarkdown
from driftguard.ingestion.ecosystem import parse_semver
from driftguard.models import DocChunk
from driftguard.security import scan_prompt_injection, validate_outbound_url

SCALE_SOURCES: list[dict[str, str]] = [
    # --- Pydantic (massive HISTORY.md + core docs) ---
    {"package": "pydantic", "version": "2.9.0", "published_at": "2024-09-05T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/pydantic/pydantic/main/HISTORY.md"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/models/"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/fields/"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/serialization/"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/json_schema/"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/pydantic_settings/"},
    {"package": "pydantic", "version": "1.10.13", "published_at": "2023-09-20T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/1.10/usage/validators/"},
    {"package": "pydantic", "version": "1.10.13", "published_at": "2023-09-20T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/1.10/usage/model_config/"},
    {"package": "pydantic", "version": "1.10.13", "published_at": "2023-09-20T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/1.10/usage/exporting_models/"},
    # --- HTTPX extra docs ---
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/advanced/clients/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/advanced/ssl/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/advanced/timeouts/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/advanced/authentication/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/exceptions/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/async/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/quickstart/"},
    # --- Pandas whatsnew series (huge real release notes!) ---
    {"package": "pandas", "version": "2.2.0", "published_at": "2024-01-20T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v2.2.0.html"},
    {"package": "pandas", "version": "2.1.0", "published_at": "2023-08-30T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v2.1.0.html"},
    {"package": "pandas", "version": "1.4.0", "published_at": "2022-01-22T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v1.4.0.html"},
    {"package": "pandas", "version": "1.3.0", "published_at": "2021-07-02T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v1.3.0.html"},
    {"package": "pandas", "version": "1.2.0", "published_at": "2020-12-26T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v1.2.0.html"},
    {"package": "pandas", "version": "1.1.0", "published_at": "2020-07-28T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v1.1.0.html"},
    {"package": "pandas", "version": "1.0.0", "published_at": "2020-01-29T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v1.0.0.html"},
    # --- NumPy 1.24 / 1.25 / 1.26 / 2.0 release notes & migration guide ---
    {"package": "numpy", "version": "2.0.0", "published_at": "2024-06-16T00:00:00Z", "doc_type": "migration_guide", "url": "https://numpy.org/doc/stable/numpy_2_0_migration_guide.html"},
    {"package": "numpy", "version": "2.0.0", "published_at": "2024-06-16T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/2.0.0-notes.html"},
    {"package": "numpy", "version": "2.1.0", "published_at": "2024-08-18T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/2.1.0-notes.html"},
    {"package": "numpy", "version": "1.26.0", "published_at": "2023-09-16T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.26.0-notes.html"},
    {"package": "numpy", "version": "1.25.0", "published_at": "2023-06-17T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.25.0-notes.html"},
    {"package": "numpy", "version": "1.24.0", "published_at": "2022-12-18T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.24.0-notes.html"},
    {"package": "numpy", "version": "1.23.0", "published_at": "2022-06-22T00:00:00Z", "doc_type": "release_notes", "url": "https://numpy.org/doc/stable/release/1.23.0-notes.html"},
    # --- SQLAlchemy 1.4 & 2.0 migration guides + changelogs ---
    {"package": "sqlalchemy", "version": "2.0.0", "published_at": "2023-01-26T00:00:00Z", "doc_type": "migration_guide", "url": "https://docs.sqlalchemy.org/en/20/changelog/migration_20.html"},
    {"package": "sqlalchemy", "version": "2.0.0", "published_at": "2023-01-26T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.sqlalchemy.org/en/20/changelog/changelog_20.html"},
    {"package": "sqlalchemy", "version": "1.4.0", "published_at": "2021-03-15T00:00:00Z", "doc_type": "migration_guide", "url": "https://docs.sqlalchemy.org/en/20/changelog/migration_14.html"},
    {"package": "sqlalchemy", "version": "2.0.0", "published_at": "2023-01-26T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.sqlalchemy.org/en/20/changelog/whatsnew_20.html"},
    # --- Django release notes ---
    {"package": "django", "version": "5.0.0", "published_at": "2023-12-04T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/5.0/"},
    {"package": "django", "version": "4.2.0", "published_at": "2023-04-03T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/4.2/"},
    {"package": "django", "version": "4.1.0", "published_at": "2022-08-03T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/4.1/"},
    {"package": "django", "version": "4.0.0", "published_at": "2021-12-07T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.djangoproject.com/en/5.0/releases/4.0/"},
    # --- FastAPI extra docs ---
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/body/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/dependencies/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/"},
    # --- Raw GitHub changelogs (huge, clean, fast!) ---
    {"package": "requests", "version": "2.32.0", "published_at": "2024-05-20T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/psf/requests/main/HISTORY.md"},
    {"package": "starlette", "version": "0.41.0", "published_at": "2024-10-16T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/encode/starlette/master/docs/release-notes.md"},
    {"package": "uvicorn", "version": "0.32.0", "published_at": "2024-10-18T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/encode/uvicorn/master/CHANGELOG.md"},
    {"package": "pytest", "version": "8.3.0", "published_at": "2024-07-20T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.pytest.org/en/stable/changelog.html"},
    {"package": "ruff", "version": "0.8.0", "published_at": "2024-11-21T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/astral-sh/ruff/main/CHANGELOG.md"},
    {"package": "sqlalchemy", "version": "1.3.0", "published_at": "2019-03-04T00:00:00Z", "doc_type": "release_notes", "url": "https://docs.sqlalchemy.org/en/20/changelog/changelog_14.html"},
]

HEADING_RE = re.compile(r"(?m)^(#{1,4}\s+.+)$")
CODE_TOKEN_RE = re.compile(
    r"\b(?:AsyncClient|Client|ASGITransport|WSGITransport|HTTPTransport|AsyncHTTPTransport|"
    r"BaseModel|ConfigDict|model_validate|model_validate_json|model_dump|model_dump_json|model_fields|"
    r"field_validator|model_validator|parse_obj|parse_raw|validator|root_validator|orm_mode|from_attributes|"
    r"lifespan|on_event|Query|Path|Body|regex|pattern|append|concat|iteritems|items|"
    r"ChatOpenAI|langchain_openai|langchain_community|invoke|proxies|proxy|mounts|params|LLMChain|pydantic_v1|"
    r"declarative_base|DeclarativeBase|sessionmaker|select|float64|int64|bool_|ndarray|dtype|copy|reshape|"
    r"Session|HTTPAdapter|TestClient|pytest|fixture|parametrize|middleware)\b"
)


def fetch_doc_safe(url: str, timeout_sec: float = 25.0, max_bytes: int = 4_000_000) -> tuple[str, float, str, str | None]:
    """Fetch public doc URL with SSRF check, redirect check, and bounded body read."""
    from urllib.parse import urljoin

    t0 = time.perf_counter()
    cur = url
    try:
        with httpx.Client(
            timeout=timeout_sec,
            follow_redirects=False,
            headers={"User-Agent": "DriftGuard-AI/0.5 (research-benchmark)"},
        ) as client:
            for _ in range(6):
                ok, reason = validate_outbound_url(cur, allow_private=False)
                if not ok:
                    return "", round((time.perf_counter() - t0) * 1000, 1), "blocked", reason
                with client.stream("GET", cur) as r:
                    if r.status_code in {301, 302, 303, 307, 308}:
                        loc = r.headers.get("location")
                        if not loc:
                            return "", round((time.perf_counter() - t0) * 1000, 1), "http", "Redirect missing Location"
                        cur = urljoin(cur, loc)
                        continue
                    r.raise_for_status()
                    buf = bytearray()
                    for chunk in r.iter_bytes(chunk_size=32768):
                        buf.extend(chunk)
                        if len(buf) >= max_bytes:
                            break
                    raw = bytes(buf).decode(r.encoding or "utf-8", errors="replace")
                    ctype = r.headers.get("content-type", "").lower()
                    if "html" in ctype or url.endswith(".html") or "<html" in raw[:400].lower():
                        p = _HTMLToMarkdown()
                        p.feed(raw)
                        return p.markdown(), round((time.perf_counter() - t0) * 1000, 1), "httpx-html", None
                    return raw, round((time.perf_counter() - t0) * 1000, 1), "httpx-raw", None
            return "", round((time.perf_counter() - t0) * 1000, 1), "http", "Too many redirects"
    except Exception as exc:
        return "", round((time.perf_counter() - t0) * 1000, 1), "http-err", str(exc)


def chunk_markdown(
    md: str,
    *,
    package: str,
    default_version: str,
    published_at: str,
    doc_type: str,
    url: str,
    max_chars: int = 900,
    min_chars: int = 120,
    max_chunks_per_page: int = 900,
) -> list[DocChunk]:
    if not md.strip():
        return []
    sections = HEADING_RE.split(md)
    chunks: list[DocChunk] = []
    cur_title = f"{package} {default_version}"
    cur_version = default_version

    def _emit(title: str, body: str, ver: str) -> None:
        if len(chunks) >= max_chunks_per_page:
            return
        text = body.strip()
        if len(text) < min_chars:
            return
        scan = scan_prompt_injection(text)
        digest = hashlib.sha256(f"{url}|{title}|{text}".encode("utf-8")).hexdigest()[:16]
        low = text.lower()
        if "breaking" in low or "removed" in low or "incompatible" in low:
            ctype = "breaking_change"
        elif "deprecat" in low:
            ctype = "deprecation"
        elif "changed" in low or "behaviour" in low or "behavior" in low:
            ctype = "behavior_change"
        else:
            ctype = "migration_guide" if doc_type == "migration_guide" else "release_note"
        apis = sorted(set(CODE_TOKEN_RE.findall(title + " " + text)))[:10]
        chunks.append(
            DocChunk(
                chunk_id=f"scale-{package}-{ver}-{digest[:10]}",
                package=package,
                version=ver,
                semver_tuple=parse_semver(ver),
                document_type=doc_type,
                change_type=ctype,  # type: ignore[arg-type]
                affected_api=apis,
                replacement_api=[],
                source_url=url,
                published_at=published_at,
                superseded_by=None,
                title=title[:110],
                content=scan.sanitized_text,
                content_hash=digest,
                prompt_injection_flagged=scan.flagged,
                injection_matches=scan.matched_rules,
            )
        )

    i = 0
    buf = ""
    if sections and not sections[0].lstrip().startswith("#"):
        buf = sections[0]
        i = 1
    while i < len(sections) and len(chunks) < max_chunks_per_page:
        part = sections[i]
        if part.lstrip().startswith("#"):
            if buf.strip():
                for sub_i in range(0, len(buf), max_chars):
                    _emit(cur_title, buf[sub_i : sub_i + max_chars], cur_version)
                buf = ""
            heading = part.strip().lstrip("#").strip()
            cur_title = f"{package}: {heading}"
            m_ver = re.match(r"^(?:version\s+|v|release\s+)?(\d+\.\d+(?:\.\d+)?)\b", heading, re.IGNORECASE)
            if m_ver and doc_type == "release_notes":
                cur_version = m_ver.group(1)
        else:
            buf += "\n" + part
        i += 1
    if buf.strip() and len(chunks) < max_chunks_per_page:
        for sub_i in range(0, len(buf), max_chars):
            _emit(cur_title, buf[sub_i : sub_i + max_chars], cur_version)
    return chunks


def main() -> None:
    cfg = DriftGuardConfig()
    prev_jsonl = cfg.data_dir / "real_corpus" / "chunks.jsonl"
    out_dir = cfg.data_dir / "scale_corpus"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_jsonl = out_dir / "chunks.jsonl"

    all_chunks: list[DocChunk] = []
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()

    # 1. Start from the exact 2,346 existing real chunks (preserves apples-to-apples query targets!)
    if prev_jsonl.exists():
        for line in prev_jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            ch = DocChunk.model_validate_json(line)
            if ch.chunk_id not in seen_ids:
                seen_ids.add(ch.chunk_id)
                if ch.content_hash:
                    seen_hashes.add(ch.content_hash)
                all_chunks.append(ch)
    base_count = len(all_chunks)
    print(f"Loaded {base_count} existing real chunks")

    # 2. Fetch all new sources concurrently (6 threads)
    t_start = time.perf_counter()
    page_stats: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(fetch_doc_safe, src["url"]): src for src in SCALE_SOURCES}
        for fut in as_completed(futs):
            src = futs[fut]
            md, ms, backend, err = fut.result()
            chunks = chunk_markdown(
                md,
                package=src["package"],
                default_version=src["version"],
                published_at=src["published_at"],
                doc_type=src["doc_type"],
                url=src["url"],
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
            status = f"ERR: {err[:50]}" if err else f"{added:4d} chunks"
            print(f"[{backend:10s}] {src['package']:11s} | {status:14s} | {len(md):7d} chars | {ms:7.1f} ms | {src['url']}")

    total_ms = round((time.perf_counter() - t_start) * 1000, 1)
    with out_jsonl.open("w", encoding="utf-8") as fh:
        for ch in all_chunks:
            fh.write(ch.model_dump_json() + "\n")

    by_pkg: dict[str, int] = {}
    for ch in all_chunks:
        by_pkg[ch.package] = by_pkg.get(ch.package, 0) + 1
    by_pkg = dict(sorted(by_pkg.items(), key=lambda kv: -kv[1]))

    summary = {
        "total_chunks": len(all_chunks),
        "base_chunks": base_count,
        "new_chunks_added": len(all_chunks) - base_count,
        "crawl_wall_ms": total_ms,
        "chunks_by_package": by_pkg,
        "injection_flagged_chunks": sum(1 for c in all_chunks if c.prompt_injection_flagged),
        "output_path": str(out_jsonl),
        "pages": sorted(page_stats, key=lambda p: (p["package"], p["url"])),
    }
    Path("benchmarks/scale_corpus_stats.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nDONE in {total_ms/1000:.1f}s | TOTAL CHUNKS: {len(all_chunks)} (+{len(all_chunks)-base_count} new)")
    print(f"By package: {by_pkg}")
    print(f"Injection-flagged chunks: {summary['injection_flagged_chunks']}")


if __name__ == "__main__":
    main()
