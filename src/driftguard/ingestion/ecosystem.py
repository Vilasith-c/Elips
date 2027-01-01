"""Live PyPI JSON / PEP 691 & GitHub Releases fetcher with SHA-256 disk cache."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from driftguard.config import DriftGuardConfig
from driftguard.models import DocChunk
from driftguard.security import scan_prompt_injection


def parse_semver(version: str) -> tuple[int, int, int]:
    """Best-effort major.minor.patch tuple for version lineage ordering."""
    cleaned = version.lstrip("vV").split("+", 1)[0]
    parts = cleaned.split(".")
    nums: list[int] = []
    for part in parts[:3]:
        digits = ""
        for ch in part:
            if ch.isdigit():
                digits += ch
            else:
                break
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


@dataclass(slots=True)
class PackageMetadata:
    package: str
    version: str
    requires_dist: list[str]
    requires_python: str | None
    upload_time: str | None
    summary: str
    source_url: str


class EcosystemClient:
    """Fetches PyPI and GitHub release metadata safely with local SHA-256 caching."""

    def __init__(self, config: DriftGuardConfig, client: httpx.Client | None = None) -> None:
        self.config = config
        self.cache_dir = config.cache_dir / "ecosystem"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._client = client

    def _cache_path(self, key: str) -> Path:
        h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
        return self.cache_dir / f"{h}.json"

    def _get_json(self, url: str, headers: dict[str, str] | None = None) -> Any:
        cpath = self._cache_path(url)
        if cpath.exists():
            return json.loads(cpath.read_text(encoding="utf-8"))

        req_headers = {"User-Agent": "DriftGuard-AI/0.1"}
        if headers:
            req_headers.update(headers)

        if self._client is not None:
            resp = self._client.get(url, headers=req_headers, timeout=15.0)
            resp.raise_for_status()
            data = resp.json()
        else:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(url, headers=req_headers)
                resp.raise_for_status()
                data = resp.json()

        cpath.write_text(json.dumps(data), encoding="utf-8")
        return data

    def fetch_pypi_package(self, package: str, version: str | None = None) -> PackageMetadata:
        """Fetch structured dependency constraints (handles PyPI v-specific endpoint changes)."""
        url = (
            f"https://pypi.org/pypi/{package}/{version}/json"
            if version
            else f"https://pypi.org/pypi/{package}/json"
        )
        data = self._get_json(url)
        info = data.get("info", {})
        resolved_ver = info.get("version", version or "0.0.0")
        upload_time: str | None = None
        urls = data.get("urls") or []
        if urls and isinstance(urls, list):
            upload_time = urls[0].get("upload_time_iso_8601") or urls[0].get("upload_time")
        return PackageMetadata(
            package=package.lower(),
            version=resolved_ver,
            requires_dist=list(info.get("requires_dist") or []),
            requires_python=info.get("requires_python"),
            upload_time=upload_time,
            summary=info.get("summary") or "",
            source_url=info.get("project_url") or f"https://pypi.org/project/{package}/{resolved_ver}/",
        )

    def fetch_github_releases(
        self,
        owner: str,
        repo: str,
        package: str,
        as_of_date: str | None = None,
        limit: int = 10,
    ) -> list[DocChunk]:
        """Fetch GitHub release notes as versioned, injection-scanned DocChunks."""
        url = f"https://api.github.com/repos/{owner}/{repo}/releases?per_page={limit}"
        headers = {"Accept": "application/vnd.github+json"}
        if self.config.github_token:
            headers["Authorization"] = f"Bearer {self.config.github_token}"
        releases = self._get_json(url, headers=headers)
        chunks: list[DocChunk] = []
        for rel in releases:
            published = rel.get("published_at") or "1970-01-01T00:00:00Z"
            if as_of_date and published > as_of_date:
                continue
            tag = str(rel.get("tag_name") or "0.0.0")
            ver = tag.lstrip("vV")
            body = (rel.get("body") or "").strip()
            if not body:
                continue
            scan = scan_prompt_injection(body)
            content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
            change_type = "breaking_change" if "break" in body.lower() or "removed" in body.lower() else "release_note"
            chunks.append(
                DocChunk(
                    chunk_id=f"gh-{package}-{ver}-{content_hash[:8]}",
                    package=package.lower(),
                    version=ver,
                    semver_tuple=parse_semver(ver),
                    document_type="release_notes",
                    change_type=change_type,  # type: ignore[arg-type]
                    affected_api=[],
                    replacement_api=[],
                    source_url=rel.get("html_url") or url,
                    published_at=published,
                    title=f"{package} {tag} Release Notes",
                    content=scan.sanitized_text[:6000],
                    content_hash=content_hash,
                    prompt_injection_flagged=scan.flagged,
                    injection_matches=scan.matched_rules,
                )
            )
        return chunks
