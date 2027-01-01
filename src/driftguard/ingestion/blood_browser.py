"""Blood Browser (WSL2 native ~27 MB headless browser) documentation crawler adapter."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from driftguard.config import DriftGuardConfig
from driftguard.security import (
    resolve_and_validate_ips,
    scan_prompt_injection,
    validate_outbound_url,
)


class _HTMLToMarkdown(HTMLParser):
    """Zero-dependency HTML -> readable Markdown fallback when blood-browser is unavailable."""

    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag in {"h1", "h2", "h3", "h4"}:
            self._parts.append("\n" + "#" * int(tag[1]) + " ")
        elif tag in {"p", "br", "li", "div", "tr", "pre"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._skip > 0:
            self._skip -= 1
        elif tag in {"h1", "h2", "h3", "h4", "p", "pre"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            self._parts.append(data)

    def markdown(self) -> str:
        raw = "".join(self._parts)
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def _pin_url_to_ip(url: str, pinned_ip: str) -> tuple[str, dict[str, str], dict[str, object]]:
    """Rewrite URL netloc to a validated IP while preserving Host header and TLS SNI."""
    parsed = urlsplit(url)
    original_hostname = parsed.hostname or ""
    default_port = 443 if parsed.scheme == "https" else 80
    port = parsed.port

    host_is_ip = False
    try:
        ipaddress.ip_address(original_hostname.strip("[]"))
        host_is_ip = True
    except ValueError:
        pass

    display_host = f"[{original_hostname}]" if ":" in original_hostname else original_hostname
    original_host_header = (
        f"{display_host}:{port}" if port is not None and port != default_port else display_host
    )

    pinned_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    pinned_netloc = f"{pinned_host}:{port}" if port is not None else pinned_host
    pinned_url = urlunsplit((parsed.scheme, pinned_netloc, parsed.path or "/", parsed.query, ""))

    headers = {"Host": original_host_header}
    extensions: dict[str, object] = {}
    if parsed.scheme == "https" and original_hostname and not host_is_ip:
        extensions["sni_hostname"] = original_hostname
    return pinned_url, headers, extensions


def fetch_http_markdown_fallback(
    url: str,
    timeout_sec: int = 20,
    *,
    allow_private: bool = False,
    max_bytes: int = 2_000_000,
    max_redirects: int = 5,
) -> CrawlResult:
    """Cross-platform httpx + stdlib HTML->Markdown fallback with IP-pinned SSRF guard & size cap."""
    t0 = time.perf_counter()
    current_url = url
    try:
        with httpx.Client(
            timeout=float(timeout_sec),
            follow_redirects=False,
            headers={"User-Agent": "DriftGuard-AI/0.4"},
        ) as client:
            resp: httpx.Response | None = None
            for _ in range(max_redirects + 1):
                ok, reason = validate_outbound_url(current_url, allow_private=allow_private, resolve_dns=False)
                if not ok:
                    return CrawlResult(
                        url=url,
                        markdown="",
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                        backend="httpx-html-fallback-blocked",
                        content_hash="",
                        error=reason,
                    )
                ips, ip_reason = resolve_and_validate_ips(current_url, allow_private=allow_private)
                if ips is None:
                    return CrawlResult(
                        url=url,
                        markdown="",
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                        backend="httpx-html-fallback-blocked",
                        content_hash="",
                        error=ip_reason,
                    )
                if ips:
                    request_url, req_headers, req_extensions = _pin_url_to_ip(current_url, ips[0])
                else:
                    request_url, req_headers, req_extensions = current_url, {}, {}
                with client.stream(
                    "GET",
                    request_url,
                    headers=req_headers or None,
                    extensions=req_extensions or None,
                ) as r:
                    if r.status_code in {301, 302, 303, 307, 308}:
                        loc = r.headers.get("location")
                        if not loc:
                            break
                        current_url = urljoin(current_url, loc)
                        continue
                    r.raise_for_status()
                    buf = bytearray()
                    for chunk in r.iter_bytes(chunk_size=16384):
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise ValueError(f"Response exceeded {max_bytes} byte limit")
                    ctype = r.headers.get("content-type", "")
                    encoding = r.encoding or "utf-8"
                    raw_text = bytes(buf).decode(encoding, errors="replace")
                    resp = r
                    break
            if resp is None:
                return CrawlResult(
                    url=url,
                    markdown="",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    backend="httpx-html-fallback",
                    content_hash="",
                    error=f"Exceeded max redirects ({max_redirects})",
                )
        if "html" in ctype.lower():
            parser = _HTMLToMarkdown()
            parser.feed(raw_text)
            md = parser.markdown()
        else:
            md = raw_text.strip()
        scan = scan_prompt_injection(md)
        digest = hashlib.sha256(md.encode("utf-8")).hexdigest()[:16]
        return CrawlResult(
            url=current_url,
            markdown=scan.sanitized_text,
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            backend="httpx-html-fallback",
            content_hash=digest,
            injection_flagged=scan.flagged,
            injection_rules=scan.matched_rules,
        )
    except (httpx.HTTPError, ValueError) as exc:
        return CrawlResult(
            url=url,
            markdown="",
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            backend="httpx-html-fallback",
            content_hash="",
            error=str(exc),
        )


@dataclass(slots=True)
class CrawlResult:
    url: str
    markdown: str
    duration_ms: float
    backend: str
    content_hash: str
    injection_flagged: bool = False
    injection_rules: list[str] | None = None
    error: str | None = None


class BloodBrowserCrawler:
    """Invokes blood-browser-0.1.10 inside WSL2 Ubuntu with strict SSRF & zero-shell guards."""

    def __init__(self, config: DriftGuardConfig) -> None:
        self.config = config
        self._wsl_exe: str | None = shutil.which("wsl")
        self._resolved_bin: str | None = None
        self._available_cache: bool | None = None

    def _resolve_bin(self) -> str | None:
        if self._resolved_bin is not None:
            return self._resolved_bin
        if not self._wsl_exe:
            return None
        raw = self.config.blood_browser_bin
        if raw.startswith("$HOME/"):
            try:
                proc = subprocess.run(  # noqa: S603
                    [self._wsl_exe, "-d", self.config.wsl_distro, "--", "printenv", "HOME"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                home = proc.stdout.strip()
                if home.startswith("/"):
                    self._resolved_bin = f"{home}/{raw[6:]}"
                    return self._resolved_bin
            except (OSError, subprocess.SubprocessError):
                return None
            return None
        if raw.startswith("/"):
            self._resolved_bin = raw
            return raw
        return None

    def is_available(self) -> bool:
        if self._available_cache is not None:
            return self._available_cache
        resolved = self._resolve_bin()
        if not self._wsl_exe or not resolved:
            self._available_cache = False
            return False
        try:
            proc = subprocess.run(  # noqa: S603
                [self._wsl_exe, "-d", self.config.wsl_distro, "--", "test", "-x", resolved],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self._available_cache = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            self._available_cache = False
        return self._available_cache

    def fetch_markdown(self, url: str, timeout_sec: int = 30) -> CrawlResult:
        """Fetch clean LLM-ready Markdown from a public documentation URL via blood-browser."""
        ok, reason = validate_outbound_url(url, allow_private=self.config.allow_private_crawl)
        if not ok:
            return CrawlResult(
                url=url,
                markdown="",
                duration_ms=0.0,
                backend="blood-browser-blocked",
                content_hash="",
                error=reason,
            )

        t0 = time.perf_counter()
        if not self.is_available() or not self._wsl_exe:
            # Graceful cross-platform fallback (still SSRF-checked per redirect hop & injection-scanned!)
            return fetch_http_markdown_fallback(
                url,
                timeout_sec=timeout_sec,
                allow_private=self.config.allow_private_crawl,
            )

        resolved = self._resolve_bin() or self.config.blood_browser_bin
        cmd = [self._wsl_exe, "-d", self.config.wsl_distro, "--", resolved, "markdown", url]
        try:
            proc = subprocess.run(  # noqa: S603
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            md = proc.stdout.strip()
            if proc.returncode != 0 and not md:
                return CrawlResult(
                    url=url,
                    markdown="",
                    duration_ms=elapsed_ms,
                    backend="blood-browser-0.1.10",
                    content_hash="",
                    error=(proc.stderr or f"exit code {proc.returncode}").strip(),
                )
            scan = scan_prompt_injection(md)
            digest = hashlib.sha256(md.encode("utf-8")).hexdigest()[:16]
            return CrawlResult(
                url=url,
                markdown=scan.sanitized_text,
                duration_ms=elapsed_ms,
                backend="blood-browser-0.1.10",
                content_hash=digest,
                injection_flagged=scan.flagged,
                injection_rules=scan.matched_rules,
            )
        except subprocess.TimeoutExpired:
            return CrawlResult(
                url=url,
                markdown="",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                backend="blood-browser-0.1.10",
                content_hash="",
                error=f"Timed out after {timeout_sec}s",
            )

    def fetch_batch(self, urls: list[str], timeout_sec: int = 30) -> list[CrawlResult]:
        return [self.fetch_markdown(u, timeout_sec=timeout_sec) for u in urls]
