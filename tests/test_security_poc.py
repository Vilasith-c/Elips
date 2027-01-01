"""PoC regression tests for IP-pinned SSRF/DNS-rebinding defense and AST CWE gate hardening."""

from __future__ import annotations

import socket
from unittest.mock import MagicMock, patch

import pytest

from driftguard.ingestion.blood_browser import fetch_http_markdown_fallback
from driftguard.security import resolve_and_validate_ips, scan_patch_security


def _addrinfo(ip: str, port: int = 443) -> tuple[object, ...]:
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return (family, socket.SOCK_STREAM, 6, "", sockaddr)


def _mock_stream_response(
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    body: bytes = b"<html><body><h1>Docs</h1><p>Safe content</p></body></html>",
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {"content-type": "text/html; charset=utf-8"}
    resp.encoding = "utf-8"
    resp.iter_bytes.return_value = [body]
    resp.raise_for_status.return_value = None
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = None
    return resp


def test_resolve_and_validate_ips_accepts_public_and_deduplicates() -> None:
    infos = [
        _addrinfo("93.184.216.34"),
        _addrinfo("93.184.216.34"),
        _addrinfo("2606:2800:220:1:248:1893:25c8:1946"),
    ]
    with patch("driftguard.security.socket.getaddrinfo", return_value=infos):
        ips, reason = resolve_and_validate_ips("https://docs.example.com/guide")
    assert reason == ""
    assert ips == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]


@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_resolve_and_validate_ips_rejects_any_private_record_in_mixed_answer(bad_ip: str) -> None:
    # Mixed DNS answer with a safe public IPv4 AND a forbidden A/AAAA record MUST be rejected.
    infos = [_addrinfo("93.184.216.34"), _addrinfo(bad_ip)]
    with patch("driftguard.security.socket.getaddrinfo", return_value=infos):
        ips, reason = resolve_and_validate_ips("https://dual.example.com/")
    assert ips is None
    assert "blocked" in reason.lower()


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/admin",
        "http://sub.localhost/admin",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://[fe80::1%25eth0]/",
        "http://100.64.0.1/internal",
        "http://[::ffff:127.0.0.1]/admin",
    ],
)
def test_resolve_and_validate_ips_blocks_restricted_urls(url: str) -> None:
    ips, reason = resolve_and_validate_ips(url)
    assert ips is None
    assert reason


def test_resolve_and_validate_ips_handles_dns_failure_and_allow_private() -> None:
    with patch("driftguard.security.socket.getaddrinfo", side_effect=OSError("NXDOMAIN")):
        ips, reason = resolve_and_validate_ips("https://nonexistent.example.invalid/")
    assert ips is None
    assert "resolve" in reason.lower()

    ips_priv, reason_priv = resolve_and_validate_ips("http://127.0.0.1:8080/health", allow_private=True)
    assert reason_priv == ""
    assert ips_priv == ["127.0.0.1"]


def test_fetch_pins_ipv4_sets_host_and_sni_prevents_dns_rebinding() -> None:
    # Simulate a 0-TTL DNS rebinding attack: 1st lookup returns public IP, 2nd returns metadata IP.
    # Because fetch_http_markdown_fallback pins the 1st validated IP and calls getaddrinfo ONCE,
    # httpx connects to 93.184.216.34 directly with Host + sni_hostname for docs.example.com.
    getaddrinfo_mock = MagicMock(
        side_effect=[
            [_addrinfo("93.184.216.34", 443)],
            [_addrinfo("169.254.169.254", 443)],
        ]
    )
    stream_mock = MagicMock(return_value=_mock_stream_response())

    with (
        patch("driftguard.security.socket.getaddrinfo", getaddrinfo_mock),
        patch("httpx.Client.stream", stream_mock),
    ):
        res = fetch_http_markdown_fallback("https://docs.example.com/guide?v=2#intro")

    assert res.error is None
    assert res.backend == "httpx-html-fallback"
    assert res.url == "https://docs.example.com/guide?v=2#intro"
    assert getaddrinfo_mock.call_count == 1

    args, kwargs = stream_mock.call_args
    assert args == ("GET", "https://93.184.216.34/guide?v=2")
    assert kwargs["headers"] == {"Host": "docs.example.com"}
    assert kwargs["extensions"] == {"sni_hostname": "docs.example.com"}


def test_fetch_pins_ipv6_and_preserves_custom_port_and_http_skips_sni() -> None:
    ipv6 = "2606:2800:220:1:248:1893:25c8:1946"
    stream_mock = MagicMock(return_value=_mock_stream_response())
    with (
        patch("driftguard.security.socket.getaddrinfo", return_value=[_addrinfo(ipv6, 8443)]),
        patch("httpx.Client.stream", stream_mock),
    ):
        res = fetch_http_markdown_fallback("https://docs.example.com:8443/api")

    assert res.error is None
    args, kwargs = stream_mock.call_args
    assert args == ("GET", f"https://[{ipv6}]:8443/api")
    assert kwargs["headers"] == {"Host": "docs.example.com:8443"}
    assert kwargs["extensions"] == {"sni_hostname": "docs.example.com"}

    http_stream_mock = MagicMock(return_value=_mock_stream_response())
    with (
        patch("driftguard.security.socket.getaddrinfo", return_value=[_addrinfo("93.184.216.34", 80)]),
        patch("httpx.Client.stream", http_stream_mock),
    ):
        http_res = fetch_http_markdown_fallback("http://docs.example.com/plain")

    assert http_res.error is None
    http_args, http_kwargs = http_stream_mock.call_args
    assert http_args == ("GET", "http://93.184.216.34/plain")
    assert http_kwargs["headers"] == {"Host": "docs.example.com"}
    assert http_kwargs["extensions"] is None


def test_fetch_blocks_redirect_hop_resolving_to_private_ip_and_resolves_relative_hops() -> None:
    redir_resp = _mock_stream_response(status_code=302, headers={"location": "/next-page"})
    final_resp = _mock_stream_response(status_code=200)
    stream_mock = MagicMock(side_effect=[redir_resp, final_resp])

    with (
        patch("driftguard.security.socket.getaddrinfo", return_value=[_addrinfo("93.184.216.34", 443)]),
        patch("httpx.Client.stream", stream_mock),
    ):
        ok_res = fetch_http_markdown_fallback("https://docs.example.com/start")

    assert ok_res.error is None
    assert ok_res.url == "https://docs.example.com/next-page"
    assert stream_mock.call_args_list[1].args == ("GET", "https://93.184.216.34/next-page")

    rebind_redir = _mock_stream_response(status_code=302, headers={"location": "https://rebind.example.com/secret"})
    with (
        patch(
            "driftguard.security.socket.getaddrinfo",
            side_effect=[
                [_addrinfo("93.184.216.34", 443)],
                [_addrinfo("93.184.216.34", 443), _addrinfo("169.254.169.254", 443)],
            ],
        ),
        patch("httpx.Client.stream", return_value=rebind_redir),
    ):
        blocked_res = fetch_http_markdown_fallback("https://docs.example.com/start")

    assert blocked_res.backend == "httpx-html-fallback-blocked"
    assert blocked_res.error is not None and "169.254.169.254" in blocked_res.error


@pytest.mark.parametrize(
    ("code", "expected_rules"),
    [
        # Constant-folded BinOp(Add) strings
        ('import builtins\ngetattr(builtins, "ex" + "ec")("print(1)")\n', {"CWE-94_EXEC"}),
        ('import os\ngetattr(os, "sys" + "tem")("id")\n', {"CWE-78_OS_SYSTEM"}),
        ('getattr(x, "e" + "v" + "a" + "l")("1+1")\n', {"CWE-94_EVAL"}),
        ('import importlib\nimportlib.import_module("pic" + "kle").loads(b"x")\n', {"CWE-94_DYNAMIC_IMPORT", "CWE-502_PICKLE"}),
        ('import sys\nsys.modules["buil" + "tins"].exec("1")\n', {"CWE-94_EXEC"}),
        ('getattr(object, "__sub" + "classes__")()\n', {"CWE-94_DUNDER_TRAVERSAL"}),
        # builtins & module aliasing
        ('import builtins as b\nb.exec("x = 1")\n', {"CWE-94_EXEC"}),
        ('from builtins import eval as e\ne("1 + 1")\n', {"CWE-94_EVAL"}),
        ('from builtins import exec as run_code\nrun_code("x = 1")\n', {"CWE-94_EXEC"}),
        ('from builtins import __import__ as imp\nimp("os")\n', {"CWE-94_DYNAMIC_IMPORT"}),
        ('import builtins\nb = builtins\nb.eval("1 + 1")\n', {"CWE-94_EVAL"}),
        ('import sys\nb = sys.modules["builtins"]\nb.exec("x = 1")\n', {"CWE-94_EXEC"}),
        ('import pickle as p\np.loads(data)\n', {"CWE-502_PICKLE"}),
        ('import yaml as y\ny.load(data)\n', {"CWE-502_YAML"}),
        # CVE-2025-63603: omitted "__builtins__" in exec/eval globals dict
        ('exec(code, {"pd": pd})\n', {"CWE-94_EXEC", "CWE-94_UNRESTRICTED_GLOBALS"}),
        ('eval(expr, {"x": 1})\n', {"CWE-94_EVAL", "CWE-94_UNRESTRICTED_GLOBALS"}),
        ('from builtins import exec as x\nx(code, {"a": 1})\n', {"CWE-94_EXEC", "CWE-94_UNRESTRICTED_GLOBALS"}),
        ('import builtins as b\nb.eval(expr, {"a": 1})\n', {"CWE-94_EVAL", "CWE-94_UNRESTRICTED_GLOBALS"}),
        # Dunder sandbox traversal attributes
        ("().__class__.__mro__\n", {"CWE-94_DUNDER_TRAVERSAL"}),
        ("object.__subclasses__()\n", {"CWE-94_DUNDER_TRAVERSAL"}),
        ("fn.__globals__\n", {"CWE-94_DUNDER_TRAVERSAL"}),
        ("mod.__builtins__\n", {"CWE-94_DUNDER_TRAVERSAL"}),
    ],
)
def test_scan_patch_security_catches_ast_bypasses(code: str, expected_rules: set[str]) -> None:
    hits = scan_patch_security("", code)
    found_rules = {h.rule_id for h in hits}
    assert expected_rules.issubset(found_rules), f"Expected {expected_rules}, got {found_rules} for:\n{code}"


def test_scan_patch_security_distinguishes_explicit_builtins_key() -> None:
    exec_with_builtins = 'exec(code, {"__builtins__": {}})\n'
    rules = {h.rule_id for h in scan_patch_security("", exec_with_builtins)}
    assert "CWE-94_EXEC" in rules
    assert "CWE-94_UNRESTRICTED_GLOBALS" not in rules

    eval_with_folded_builtins = 'eval(expr, {"__built" + "ins__": {}})\n'
    eval_rules = {h.rule_id for h in scan_patch_security("", eval_with_folded_builtins)}
    assert "CWE-94_EVAL" in eval_rules
    assert "CWE-94_UNRESTRICTED_GLOBALS" not in eval_rules


def test_scan_patch_security_zero_false_positives_on_safe_code() -> None:
    safe_code = '''"""Parse configuration files and validate types safely."""

import json
import yaml
import yaml as y
from yaml import CSafeLoader


def load_cfg(raw: str, stream) -> dict:
    """Load YAML and JSON safely without dynamic execution."""
    parsed = yaml.load(raw, Loader=yaml.SafeLoader)
    aliased = y.load(raw, Loader=y.SafeLoader)
    csafe = yaml.load(raw, Loader=CSafeLoader)
    data = json.load(stream)
    if isinstance(parsed, dict) and isinstance(aliased, dict) and isinstance(csafe, dict):
        return {**parsed, **data}
    return {"name": getattr(data, "name", "default")}
'''
    assert scan_patch_security("", safe_code) == []
