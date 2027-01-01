"""Deterministic Python dependency conflict resolver (requirements.txt / pyproject.toml + PyPI)."""

from __future__ import annotations

import logging
import re
import tomllib
from dataclasses import asdict, dataclass
from typing import Any

import httpx
from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import InvalidVersion, Version

from driftguard.config import DriftGuardConfig
from driftguard.ingestion.ecosystem import EcosystemClient

logger = logging.getLogger(__name__)

PIN_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(?:==|>=|<=|~=|!=|>|<)?\s*([^\s;#]+)?")


@dataclass(slots=True)
class DependencyConflict:
    requester: str
    requester_version: str
    dependency: str
    required_spec: str
    pinned_version: str
    reason: str
    suggested_fix: str


@dataclass(slots=True)
class ResolutionReport:
    pins: dict[str, str]
    checked_edges: int
    conflicts: list[DependencyConflict]
    compatible: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "pins": self.pins,
            "checked_edges": self.checked_edges,
            "conflicts": [asdict(c) for c in self.conflicts],
            "compatible": self.compatible,
        }


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirements_text(text: str) -> dict[str, str]:
    """Parse pinned or minimum versions from requirements.txt text."""
    pins: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped.startswith("-"):
            continue
        try:
            req = Requirement(stripped)
            name = normalize_name(req.name)
            for spec in req.specifier:
                if spec.operator in {"==", "===", ">=", "~="}:
                    pins[name] = spec.version.rstrip(".*")
                    break
            else:
                pins.setdefault(name, "")
        except InvalidRequirement:
            m = PIN_RE.match(stripped)
            if m:
                pins[normalize_name(m.group(1))] = m.group(2) or ""
    return pins


def parse_pyproject_text(text: str) -> dict[str, str]:
    """Parse [project].dependencies from pyproject.toml text."""
    data = tomllib.loads(text)
    deps = data.get("project", {}).get("dependencies", [])
    return parse_requirements_text("\n".join(str(d) for d in deps))


def resolve_conflicts_from_metadata(
    pins: dict[str, str],
    requires_map: dict[str, list[str]],
) -> ResolutionReport:
    """Deterministically verify every pinned package against requires_dist constraints."""
    norm_pins = {normalize_name(k): v for k, v in pins.items()}
    conflicts: list[DependencyConflict] = []
    edges = 0

    for pkg, raw_reqs in requires_map.items():
        norm_pkg = normalize_name(pkg)
        pkg_ver = norm_pins.get(norm_pkg, "unknown")
        for req_str in raw_reqs:
            try:
                req = Requirement(req_str)
            except InvalidRequirement:
                continue
            # Ignore optional extras when marker specifies extra == ...
            if req.marker is not None and "extra" in str(req.marker):
                continue
            dep = normalize_name(req.name)
            if dep not in norm_pins or not norm_pins[dep] or not req.specifier:
                continue
            edges += 1
            pinned_ver_str = norm_pins[dep]
            try:
                pinned_ver = Version(pinned_ver_str)
            except InvalidVersion:
                continue
            if not req.specifier.contains(pinned_ver, prereleases=True):
                conflicts.append(
                    DependencyConflict(
                        requester=norm_pkg,
                        requester_version=pkg_ver,
                        dependency=dep,
                        required_spec=str(req.specifier),
                        pinned_version=pinned_ver_str,
                        reason=f"{norm_pkg}=={pkg_ver} requires {dep}{req.specifier}, but {dep}=={pinned_ver_str} is pinned.",
                        suggested_fix=f"Update {dep} to satisfy {dep}{req.specifier} (or pin an older {norm_pkg}).",
                    )
                )

    return ResolutionReport(
        pins=norm_pins,
        checked_edges=edges,
        conflicts=conflicts,
        compatible=not conflicts,
    )


def check_requirements_with_pypi(
    requirements_text: str,
    config: DriftGuardConfig,
    overrides: dict[str, str] | None = None,
    *,
    is_pyproject: bool = False,
) -> ResolutionReport:
    """Parse requirements/pyproject, apply hypothetical upgrades, and validate against live/cached PyPI."""
    pins = parse_pyproject_text(requirements_text) if is_pyproject else parse_requirements_text(requirements_text)
    if overrides:
        for k, v in overrides.items():
            pins[normalize_name(k)] = v

    eco = EcosystemClient(config)
    requires_map: dict[str, list[str]] = {}
    for pkg, ver in pins.items():
        if not ver:
            continue
        try:
            meta = eco.fetch_pypi_package(pkg, ver)
            requires_map[pkg] = meta.requires_dist
        except (httpx.HTTPError, ValueError, KeyError, OSError) as exc:
            logger.warning("Skipping PyPI lookup for %s==%s: %s", pkg, ver, exc)
    return resolve_conflicts_from_metadata(pins, requires_map)
