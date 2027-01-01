"""Build a real 500-2,000 chunk versioned RAG corpus via blood-browser-0.1.10 (zero REST API limit!).

Crawls official release notes, changelogs, and migration guides for:
  - HTTPX (0.27 / 0.28 / changelog / compatibility)
  - Pydantic (V2 migration guide / changelog)
  - FastAPI (release notes / lifespan events / query params)
  - Pandas (whatsnew v2.0.0 / v1.5.0)
  - LangChain (v0.3 / v0.2 migration docs)
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from driftguard.config import DriftGuardConfig
from driftguard.ingestion.blood_browser import BloodBrowserCrawler
from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.ingestion.ecosystem import parse_semver
from driftguard.models import DocChunk
from driftguard.security import scan_prompt_injection

# Real public documentation & migration URLs (versioned + timestamped!)
DOC_SOURCES: list[dict[str, str]] = [
    # HTTPX
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "release_notes", "url": "https://raw.githubusercontent.com/encode/httpx/master/CHANGELOG.md"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/compatibility/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/advanced/transports/"},
    {"package": "httpx", "version": "0.28.0", "published_at": "2024-11-28T00:00:00Z", "doc_type": "official_docs", "url": "https://www.python-httpx.org/advanced/proxies/"},
    # Pydantic
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "migration_guide", "url": "https://docs.pydantic.dev/latest/migration/"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/validators/"},
    {"package": "pydantic", "version": "2.0.0", "published_at": "2023-06-30T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/latest/concepts/config/"},
    {"package": "pydantic", "version": "1.10.13", "published_at": "2023-09-20T00:00:00Z", "doc_type": "official_docs", "url": "https://docs.pydantic.dev/1.10/usage/models/"},
    # FastAPI
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "release_notes", "url": "https://fastapi.tiangolo.com/release-notes/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/advanced/events/"},
    {"package": "fastapi", "version": "0.115.0", "published_at": "2024-09-18T00:00:00Z", "doc_type": "official_docs", "url": "https://fastapi.tiangolo.com/tutorial/query-params-str-validations/"},
    # Pandas
    {"package": "pandas", "version": "2.0.0", "published_at": "2023-04-03T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v2.0.0.html"},
    {"package": "pandas", "version": "1.5.3", "published_at": "2023-01-19T00:00:00Z", "doc_type": "release_notes", "url": "https://pandas.pydata.org/docs/whatsnew/v1.5.0.html"},
    # LangChain
    {"package": "langchain", "version": "0.3.0", "published_at": "2024-09-16T00:00:00Z", "doc_type": "migration_guide", "url": "https://python.langchain.com/docs/versions/v0_3/"},
    {"package": "langchain", "version": "0.2.0", "published_at": "2024-05-20T00:00:00Z", "doc_type": "migration_guide", "url": "https://python.langchain.com/docs/versions/v0_2/"},
]

VER_HEAD_RE = re.compile(r"(?m)^##+\s+(?:v|version\s+)?(\d+\.\d+(?:\.\d+)?)\b.*$", re.IGNORECASE)
HEADING_RE = re.compile(r"(?m)^(#{1,4}\s+.+)$")
CODE_TOKEN_RE = re.compile(r"\b(?:AsyncClient|Client|ASGITransport|WSGITransport|HTTPTransport|AsyncHTTPTransport|BaseModel|ConfigDict|model_validate|model_validate_json|model_dump|model_dump_json|model_fields|field_validator|model_validator|parse_obj|parse_raw|validator|root_validator|orm_mode|from_attributes|lifespan|on_event|Query|Path|Body|regex|pattern|append|concat|iteritems|items|ChatOpenAI|langchain_openai|langchain_community|invoke|proxies|proxy|mounts|params|LLMChain|pydantic_v1)\b")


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
) -> list[DocChunk]:
    """Split Markdown by headings into version-tagged DocChunks (tracks changelog versions dynamically!)."""
    if not md.strip():
        return []

    sections = HEADING_RE.split(md)
    chunks: list[DocChunk] = []
    cur_title = f"{package} {default_version}"
    cur_version = default_version

    def _emit(title: str, body: str, ver: str, idx: int) -> None:
        text = body.strip()
        if len(text) < min_chars:
            return
        scan = scan_prompt_injection(text)
        digest = hashlib.sha256(f"{url}|{title}|{text}".encode("utf-8")).hexdigest()[:16]
        low = text.lower()
        if "breaking" in low or "removed" in low:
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
                chunk_id=f"real-{package}-{ver}-{digest[:10]}",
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
                title=f"{title[:110]}",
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

    while i < len(sections):
        part = sections[i]
        if part.lstrip().startswith("#"):
            # Flush previous
            if buf.strip():
                for sub_i in range(0, len(buf), max_chars):
                    _emit(cur_title, buf[sub_i : sub_i + max_chars], cur_version, sub_i)
                buf = ""
            heading = part.strip().lstrip("#").strip()
            cur_title = f"{package}: {heading}"
            # Detect exact version header in changelogs (e.g. "## 0.27.0", "## 0.114.2")
            m_ver = re.match(r"^(?:version\s+|v)?(\d+\.\d+(?:\.\d+)?)\b", heading, re.IGNORECASE)
            if m_ver and doc_type == "release_notes":
                cur_version = m_ver.group(1)
        else:
            buf += "\n" + part
        i += 1

    if buf.strip():
        for sub_i in range(0, len(buf), max_chars):
            _emit(cur_title, buf[sub_i : sub_i + max_chars], cur_version, sub_i)

    return chunks


def fetch_raw_text_fallback(url: str) -> tuple[str, float, str]:
    import httpx

    t0 = time.perf_counter()
    r = httpx.get(url, timeout=20.0, follow_redirects=True, headers={"User-Agent": "DriftGuard-AI/0.3"})
    r.raise_for_status()
    return r.text, round((time.perf_counter() - t0) * 1000, 1), "httpx-raw"


def main() -> None:
    cfg = DriftGuardConfig()
    crawler = BloodBrowserCrawler(cfg)
    out_dir = cfg.data_dir / "real_corpus"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_jsonl = out_dir / "chunks.jsonl"
    stats_path = Path("benchmarks/real_corpus_stats.json")

    all_chunks: list[DocChunk] = []
    seen_ids: set[str] = set()
    page_stats: list[dict] = []

    for src in DOC_SOURCES:
        url = src["url"]
        if url.endswith(".md"):
            try:
                md, ms, backend = fetch_raw_text_fallback(url)
                err = None
                flagged = False
            except Exception as exc:
                md, ms, backend, err, flagged = "", 0.0, "httpx-raw", str(exc), False
        else:
            res = crawler.fetch_markdown(url, timeout_sec=40)
            md, ms, backend, err, flagged = res.markdown, res.duration_ms, res.backend, res.error, res.injection_flagged

        chunks = chunk_markdown(
            md,
            package=src["package"],
            default_version=src["version"],
            published_at=src["published_at"],
            doc_type=src["doc_type"],
            url=url,
        )
        added = 0
        for ch in chunks:
            if ch.chunk_id not in seen_ids:
                seen_ids.add(ch.chunk_id)
                all_chunks.append(ch)
                added += 1
        page_stats.append(
            {
                "url": url,
                "package": src["package"],
                "backend": backend,
                "duration_ms": ms,
                "chars": len(md),
                "chunks_added": added,
                "injection_flagged": flagged,
                "error": err,
            }
        )
        print(f"[{backend}] {src['package']:10s} | {added:4d} chunks | {len(md):7d} chars | {ms:7.1f} ms | {url}")

    # Also include curated canonical seed chunks (so version lineage checks remain testable)
    for ch in build_seed_corpus():
        if ch.chunk_id not in seen_ids:
            seen_ids.add(ch.chunk_id)
            all_chunks.append(ch)

    with out_jsonl.open("w", encoding="utf-8") as fh:
        for ch in all_chunks:
            fh.write(ch.model_dump_json() + "\n")

    by_pkg: dict[str, int] = {}
    for ch in all_chunks:
        by_pkg[ch.package] = by_pkg.get(ch.package, 0) + 1

    summary = {
        "total_chunks": len(all_chunks),
        "chunks_by_package": by_pkg,
        "injection_flagged_chunks": sum(1 for c in all_chunks if c.prompt_injection_flagged),
        "output_path": str(out_jsonl),
        "pages": page_stats,
    }
    stats_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nTOTAL REAL CHUNKS: {len(all_chunks)} | By package: {by_pkg}")


if __name__ == "__main__":
    main()
