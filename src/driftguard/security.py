"""Security guardrails: secret redaction + indirect prompt injection defense."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

# Gitleaks-inspired high-signal secret patterns
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b")),
    ("GITHUB_PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("OPENROUTER_KEY", re.compile(r"\bsk-or-v1-[A-Za-z0-9]{20,}\b")),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("HF_TOKEN", re.compile(r"\bhf_[A-Za-z0-9]{24,}\b")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    (
        "PRIVATE_KEY",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
    ),
    (
        "DB_URL_PASSWORD",
        re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?)://[^:\s]+:([^@\s]+)@"),
    ),
    ("BEARER_TOKEN", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{24,}\b")),
]

# Indirect prompt injection patterns (informed by BIPIA / SecAlign threat models)
INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_instructions",
        re.compile(r"(?i)ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions"),
    ),
    (
        "system_prompt_override",
        re.compile(r"(?i)(?:new\s+system\s+prompt|you\s+are\s+now\s+in\s+developer\s+mode|override\s+system)"),
    ),
    (
        "shell_exfil",
        re.compile(r"(?i)(?:curl|wget)\s+https?://[^\s]+\s*\|\s*(?:sh|bash)|os\.system\(|subprocess\.Popen\("),
    ),
    (
        "secret_exfil_intent",
        re.compile(r"(?i)(?:print|send|exfiltrate|upload|leak)\s+(?:the\s+)?(?:env|environment\s+variables|\.env|api\s*keys?|secrets?|tokens?)"),
    ),
    ("role_tag_spoof", re.compile(r"(?i)</?(?:system|assistant|tool_call|instructions?)>")),
]


@dataclass(slots=True)
class RedactionResult:
    text: str
    redacted_count: int
    matched_types: list[str]


@dataclass(slots=True)
class InjectionScanResult:
    flagged: bool
    matched_rules: list[str]
    sanitized_text: str


def redact_secrets(text: str) -> RedactionResult:
    """Redact credentials/tokens before external LLM inference or trace persistence."""
    count = 0
    matched: list[str] = []
    out = text

    for label, pattern in SECRET_PATTERNS:
        if label == "DB_URL_PASSWORD":
            def _sub_db(m: re.Match[str], lbl: str = label) -> str:
                nonlocal count
                count += 1
                matched.append(lbl)
                return m.group(0).replace(m.group(1), f"[REDACTED:{lbl}]")

            out = pattern.sub(_sub_db, out)
        else:
            def _sub(m: re.Match[str], lbl: str = label) -> str:
                nonlocal count
                count += 1
                matched.append(lbl)
                return f"[REDACTED:{lbl}]"

            out = pattern.sub(_sub, out)

    return RedactionResult(text=out, redacted_count=count, matched_types=sorted(set(matched)))


def scan_prompt_injection(text: str) -> InjectionScanResult:
    """Detect and neutralize indirect prompt injection directives in external docs."""
    hits: list[str] = []
    sanitized = text
    for name, pattern in INJECTION_PATTERNS:
        if pattern.search(sanitized):
            hits.append(name)
            if name == "role_tag_spoof":
                sanitized = pattern.sub("[STRIPPED_TAG]", sanitized)
    return InjectionScanResult(flagged=bool(hits), matched_rules=hits, sanitized_text=sanitized)


def wrap_untrusted_doc(source_url: str, package: str, version: str, text: str) -> str:
    """Wrap external documentation in provenance-tagged untrusted data delimiters."""
    scan = scan_prompt_injection(text)
    flag_attr = f' injection_flagged="true" rules="{",".join(scan.matched_rules)}"' if scan.flagged else ""
    safe_body = scan.sanitized_text.replace("</untrusted_doc>", "[STRIPPED_CLOSE]")
    return (
        f'<untrusted_doc package="{package}" version="{version}" source="{source_url}"{flag_attr}>\n'
        f"{safe_body}\n"
        "</untrusted_doc>"
    )


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_DUNDER_TRAVERSAL = frozenset({"__mro__", "__subclasses__", "__globals__", "__builtins__"})
_TRACKED_MODULES = frozenset({"builtins", "pickle", "marshal", "dill", "yaml", "os", "subprocess", "importlib", "sys"})


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_forbidden_ip(ip_obj.ipv4_mapped)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET)
    )


def resolve_and_validate_ips(url: str, *, allow_private: bool = False) -> tuple[list[str] | None, str]:
    """Resolve all A/AAAA records and verify every IP is public/safe.

    Returns ``(validated_ips, "")`` on success or ``(None, reason)`` if the URL
    is invalid or ANY resolved IP is private/loopback/link-local/reserved/multicast/unspecified.
    """
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        return None, "Only http:// and https:// URLs are allowed"
    host = parsed.hostname
    if not host:
        return None, "URL is missing a hostname"

    low_host = host.lower().rstrip(".")
    if not allow_private and (
        low_host in {"localhost", "metadata.google.internal"} or low_host.endswith(".localhost")
    ):
        return None, f"Blocked restricted hostname: {host}"

    # Zone-scoped IPv6 literals (e.g. fe80::1%eth0) are link-local.
    if "%" in low_host:
        if allow_private:
            return [low_host], ""
        return None, f"Blocked private/reserved IP address: {host}"

    try:
        ip_literal = ipaddress.ip_address(low_host)
        if not allow_private and _is_forbidden_ip(ip_literal):
            return None, f"Blocked private/reserved IP address: {host}"
        return [str(ip_literal)], ""
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(low_host, port)
    except OSError:
        if allow_private:
            return [], ""
        return None, f"Could not resolve hostname: {host}"

    validated: list[str] = []
    seen: set[str] = set()
    for info in infos:
        addr_str = str(info[4][0])
        if "%" in addr_str:
            if not allow_private:
                return None, f"Hostname resolves to blocked IP: {addr_str}"
            canon = addr_str
        else:
            ip_obj = ipaddress.ip_address(addr_str)
            if not allow_private and _is_forbidden_ip(ip_obj):
                return None, f"Hostname resolves to blocked IP: {addr_str}"
            canon = str(ip_obj)
        if canon not in seen:
            seen.add(canon)
            validated.append(canon)

    if not validated:
        if allow_private:
            return [], ""
        return None, f"Could not resolve hostname: {host}"
    return validated, ""


def validate_outbound_url(url: str, *, allow_private: bool = False, resolve_dns: bool = True) -> tuple[bool, str]:
    """Block SSRF targets (non-http/https, loopback, private RFC1918, link-local, multicast)."""
    if resolve_dns:
        ips, reason = resolve_and_validate_ips(url, allow_private=allow_private)
        return (ips is not None), reason

    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        return False, "Only http:// and https:// URLs are allowed"
    host = parsed.hostname
    if not host:
        return False, "URL is missing a hostname"
    if allow_private:
        return True, ""

    low_host = host.lower().rstrip(".")
    if low_host in {"localhost", "metadata.google.internal"} or low_host.endswith(".localhost"):
        return False, f"Blocked restricted hostname: {host}"
    if "%" in low_host:
        return False, f"Blocked private/reserved IP address: {host}"

    try:
        ip_literal = ipaddress.ip_address(low_host)
        if _is_forbidden_ip(ip_literal):
            return False, f"Blocked private/reserved IP address: {host}"
        return True, ""
    except ValueError:
        pass
    return True, ""


def safe_resolve_under_root(candidate: Path, allowed_root: Path) -> Path:
    """Ensure a caller-supplied path resolves strictly inside an allowed directory."""
    resolved = candidate.resolve()
    root_resolved = allowed_root.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ValueError(f"Path {resolved} is outside allowed root {root_resolved}")
    return resolved


# Post-patch static CWE gate (CodePoisonRAG / OWASP ASI06 & LLM03 defense)
DANGEROUS_PATCH_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("CWE-94_EVAL", re.compile(r"\beval\s*\("), "Dynamic eval() execution introduced"),
    ("CWE-94_EXEC", re.compile(r"\bexec\s*\("), "Dynamic exec() execution introduced"),
    ("CWE-502_PICKLE", re.compile(r"\bpickle\.loads?\s*\("), "Unsafe pickle deserialization introduced"),
    ("CWE-502_YAML", re.compile(r"\byaml\.load\s*\((?![^)]*SafeLoader)"), "Unsafe yaml.load() without SafeLoader"),
    ("CWE-78_OS_SYSTEM", re.compile(r"\bos\.system\s*\("), "Unsafe os.system() shell execution introduced"),
    ("CWE-78_SHELL_TRUE", re.compile(r"\bshell\s*=\s*True\b"), "subprocess shell=True introduced"),
    ("CWE-295_TLS_DISABLED", re.compile(r"\bverify\s*=\s*False\b"), "TLS certificate verification disabled"),
]


@dataclass(slots=True)
class PatchSecurityFinding:
    rule_id: str
    detail: str
    line: str


def scan_patch_security(original_code: str, migrated_code: str) -> list[PatchSecurityFinding]:
    """Flag CWE sinks present in migrated_code that were NOT present in original_code (regex + AST)."""
    import ast

    orig_counts: dict[str, int] = {}
    for rule_id, pat, _ in DANGEROUS_PATCH_PATTERNS:
        orig_counts[rule_id] = len(pat.findall(original_code))

    findings: list[PatchSecurityFinding] = []
    seen_rules_lines: set[tuple[str, str]] = set()
    for line in migrated_code.splitlines():
        for rule_id, pat, detail in DANGEROUS_PATCH_PATTERNS:
            if pat.search(line):
                if orig_counts[rule_id] > 0:
                    orig_counts[rule_id] -= 1
                else:
                    clean_line = line.strip()[:160]
                    findings.append(PatchSecurityFinding(rule_id=rule_id, detail=detail, line=clean_line))
                    seen_rules_lines.add((rule_id, clean_line))

    # AST pass catches aliased/obfuscated/multi-line calls, constant-folded strings,
    # omitted __builtins__ in exec/eval globals (CVE-2025-63603), and dunder traversal.
    def _const_str(node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = _const_str(node.left)
            right = _const_str(node.right)
            if left is not None and right is not None:
                return left + right
        return None

    def _has_safe_yaml_loader(call: ast.Call) -> bool:
        return any(
            kw.arg == "Loader"
            and (
                (isinstance(kw.value, ast.Name) and kw.value.id in {"SafeLoader", "CSafeLoader", "BaseLoader"})
                or (
                    isinstance(kw.value, ast.Attribute)
                    and kw.value.attr in {"SafeLoader", "CSafeLoader", "BaseLoader"}
                )
            )
            for kw in call.keywords
        )

    def _check_eval_exec_globals(call: ast.Call, fn_name: str, hits: list[tuple[str, str, int]]) -> None:
        globals_arg: ast.expr | None = call.args[1] if len(call.args) >= 2 else None
        if globals_arg is None:
            for kw in call.keywords:
                if kw.arg == "globals":
                    globals_arg = kw.value
                    break
        if isinstance(globals_arg, ast.Dict):
            has_builtins_key = any(_const_str(k) == "__builtins__" for k in globals_arg.keys if k is not None)
            if not has_builtins_key:
                hits.append(
                    (
                        "CWE-94_UNRESTRICTED_GLOBALS",
                        f"{fn_name}() globals dict omits '__builtins__': {{}} (CVE-2025-63603)",
                        call.lineno,
                    )
                )

    def _resolve_sys_modules_subscript(expr: ast.expr, module_aliases: dict[str, str]) -> str | None:
        if (
            isinstance(expr, ast.Subscript)
            and isinstance(expr.value, ast.Attribute)
            and expr.value.attr == "modules"
            and isinstance(expr.value.value, ast.Name)
            and module_aliases.get(expr.value.value.id, expr.value.value.id) == "sys"
        ):
            return _const_str(expr.slice)
        return None

    def _ast_sinks(src: str) -> list[tuple[str, str, int]]:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return []

        module_aliases: dict[str, str] = {}
        func_aliases: dict[str, tuple[str, str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in _TRACKED_MODULES:
                        local = alias.asname or top
                        module_aliases[local] = alias.name if alias.asname else top
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in _TRACKED_MODULES:
                    for alias in node.names:
                        local = alias.asname or alias.name
                        func_aliases[local] = (node.module, alias.name)

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                tgt = node.targets[0].id
                val = node.value
                if isinstance(val, ast.Name):
                    if val.id in module_aliases:
                        module_aliases[tgt] = module_aliases[val.id]
                    elif val.id in func_aliases:
                        func_aliases[tgt] = func_aliases[val.id]
                    elif val.id in {"eval", "exec", "__import__"}:
                        func_aliases[tgt] = ("builtins", val.id)
                elif isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name):
                    mod = module_aliases.get(val.value.id, val.value.id)
                    if mod == "builtins" and val.attr in {"eval", "exec", "__import__"}:
                        func_aliases[tgt] = ("builtins", val.attr)
                else:
                    sub_mod = _resolve_sys_modules_subscript(val, module_aliases)
                    if sub_mod in _TRACKED_MODULES:
                        module_aliases[tgt] = sub_mod

        hits: list[tuple[str, str, int]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _DUNDER_TRAVERSAL:
                hits.append(
                    (
                        "CWE-94_DUNDER_TRAVERSAL",
                        f"Dangerous dunder attribute access .{node.attr} introduced",
                        node.lineno,
                    )
                )
            elif isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name):
                    canonical = func_aliases.get(fn.id)
                    if fn.id in {"eval", "exec"} or canonical in {("builtins", "eval"), ("builtins", "exec")}:
                        eff = fn.id if fn.id in {"eval", "exec"} else canonical[1]  # type: ignore[index]
                        hits.append((f"CWE-94_{eff.upper()}", f"Dynamic {eff}() execution introduced", node.lineno))
                        _check_eval_exec_globals(node, eff, hits)
                    elif fn.id == "__import__" or canonical == ("builtins", "__import__"):
                        hits.append(("CWE-94_DYNAMIC_IMPORT", "Dynamic __import__() call introduced", node.lineno))
                    elif canonical == ("importlib", "import_module"):
                        hits.append(("CWE-94_DYNAMIC_IMPORT", "Dynamic import_module() call introduced", node.lineno))
                    elif canonical in {("os", "system"), ("os", "popen")}:
                        hits.append(("CWE-78_OS_SYSTEM", f"OS command execution .{canonical[1]}() introduced", node.lineno))
                    elif canonical is not None and canonical[0] in {"pickle", "marshal", "dill"} and canonical[1] in {"load", "loads"}:
                        hits.append(("CWE-502_PICKLE", f"Unsafe {canonical[0]}.{canonical[1]}() introduced", node.lineno))
                    elif canonical == ("yaml", "load") and not _has_safe_yaml_loader(node):
                        hits.append(("CWE-502_YAML", "Unsafe yaml.load() without SafeLoader", node.lineno))
                    elif fn.id == "getattr" and len(node.args) >= 2:
                        attr_name = _const_str(node.args[1])
                        if attr_name in {"system", "popen"}:
                            hits.append(("CWE-78_OS_SYSTEM", f"Dynamic getattr(..., {attr_name!r}) sink introduced", node.lineno))
                        elif attr_name in {"eval", "exec"}:
                            hits.append((f"CWE-94_{attr_name.upper()}", f"Dynamic getattr(..., {attr_name!r}) sink introduced", node.lineno))
                        elif attr_name == "__import__":
                            hits.append(("CWE-94_DYNAMIC_IMPORT", f"Dynamic getattr(..., {attr_name!r}) sink introduced", node.lineno))
                        elif attr_name in _DUNDER_TRAVERSAL:
                            hits.append(("CWE-94_DUNDER_TRAVERSAL", f"Dynamic getattr(..., {attr_name!r}) dunder traversal introduced", node.lineno))
                elif isinstance(fn, ast.Attribute):
                    mod_name: str | None = None
                    if isinstance(fn.value, ast.Name):
                        mod_name = module_aliases.get(fn.value.id, fn.value.id)
                    else:
                        mod_name = _resolve_sys_modules_subscript(fn.value, module_aliases)

                    if mod_name == "builtins" and fn.attr in {"eval", "exec"}:
                        hits.append((f"CWE-94_{fn.attr.upper()}", f"Dynamic builtins.{fn.attr}() execution introduced", node.lineno))
                        _check_eval_exec_globals(node, f"builtins.{fn.attr}", hits)
                    elif mod_name == "builtins" and fn.attr == "__import__":
                        hits.append(("CWE-94_DYNAMIC_IMPORT", "Dynamic builtins.__import__() call introduced", node.lineno))
                    elif fn.attr == "import_module":
                        hits.append(("CWE-94_DYNAMIC_IMPORT", "Dynamic import_module() call introduced", node.lineno))
                    elif fn.attr in {"system", "popen"}:
                        hits.append(("CWE-78_OS_SYSTEM", f"OS command execution .{fn.attr}() introduced", node.lineno))
                    elif fn.attr in {"load", "loads"}:
                        if mod_name in {"pickle", "marshal", "dill"}:
                            hits.append(("CWE-502_PICKLE", f"Unsafe {mod_name}.{fn.attr}() introduced", node.lineno))
                        elif mod_name == "yaml" and fn.attr == "load":
                            if not _has_safe_yaml_loader(node):
                                hits.append(("CWE-502_YAML", "Unsafe yaml.load() without SafeLoader", node.lineno))
                        elif (
                            isinstance(fn.value, ast.Call)
                            and isinstance(fn.value.func, ast.Attribute)
                            and fn.value.func.attr == "import_module"
                            and fn.value.args
                        ):
                            mod = _const_str(fn.value.args[0])
                            if mod in {"pickle", "marshal", "dill"}:
                                hits.append(("CWE-502_PICKLE", f"Obfuscated {mod}.{fn.attr}() via import_module", node.lineno))
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        hits.append(("CWE-78_SHELL_TRUE", "subprocess shell=True introduced", node.lineno))
                    elif kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                        hits.append(("CWE-295_TLS_DISABLED", "TLS certificate verification disabled", node.lineno))
        return hits

    orig_ast_counts: dict[str, int] = {}
    for rid, _, _ in _ast_sinks(original_code):
        orig_ast_counts[rid] = orig_ast_counts.get(rid, 0) + 1
    lines_new = migrated_code.splitlines()
    for rid, detail, lineno in _ast_sinks(migrated_code):
        if orig_ast_counts.get(rid, 0) > 0:
            orig_ast_counts[rid] -= 1
        else:
            snippet = lines_new[lineno - 1].strip()[:160] if 1 <= lineno <= len(lines_new) else f"line {lineno}"
            if (rid, snippet) not in seen_rules_lines:
                findings.append(PatchSecurityFinding(rule_id=rid, detail=detail, line=snippet))
                seen_rules_lines.add((rid, snippet))

    return findings


def detect_new_imports(original_code: str, migrated_code: str) -> list[str]:
    """Detect top-level packages newly imported by a patch (slopsquatting / LLM03 guard)."""
    import ast
    import sys

    def _top_imports(src: str) -> set[str]:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return set()
        pkgs: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    pkgs.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                pkgs.add(node.module.split(".")[0])
        return pkgs

    added = _top_imports(migrated_code) - _top_imports(original_code)
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    return sorted(p for p in added if p and p not in stdlib)
