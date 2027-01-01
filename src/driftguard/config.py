"""Central configuration for DriftGuard AI and Blood stack adapters."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass(slots=True)
class DriftGuardConfig:
    """Runtime settings with safe local defaults for 15 GB RAM / RTX 4050 hosts."""

    project_root: Path = field(default_factory=_default_project_root)
    data_dir: Path = field(init=False)
    cache_dir: Path = field(init=False)
    trace_file: Path = field(init=False)
    store_path: Path = field(init=False)

    # Blood stack integration (WSL2 Ubuntu verified)
    wsl_distro: str = field(default_factory=lambda: os.getenv("DRIFTGUARD_WSL_DISTRO", "Ubuntu"))
    blood_browser_bin: str = field(
        default_factory=lambda: os.getenv(
            "DRIFTGUARD_BLOOD_BROWSER_BIN", "$HOME/.local/bin/blood-browser-0.1.10"
        )
    )
    blooddb_bin: str = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_BLOODDB_BIN", "$HOME/.local/bin/blooddb")
    )

    # Fast inference gateway (llama.blood / OpenRouter free tier / deterministic local fallback)
    llama_blood_url: str = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_LLAMA_BLOOD_URL", "http://127.0.0.1:8080/v1")
    )
    openrouter_api_key: str | None = field(default_factory=lambda: os.getenv("OPENROUTER_API_KEY"))
    openrouter_url: str = field(
        default_factory=lambda: os.getenv(
            "DRIFTGUARD_OPENROUTER_URL", "https://openrouter.ai/api/v1"
        )
    )
    openrouter_model: str = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_OPENROUTER_MODEL", "openrouter/free")
    )
    allow_paid_models: bool = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_ALLOW_PAID_MODELS", "0") == "1"
    )
    github_token: str | None = field(default_factory=lambda: os.getenv("GITHUB_TOKEN"))

    # RAG & orchestration limits
    rrf_k: int = 60
    max_repair_retries: int = 3
    sandbox_timeout_sec: int = 30
    use_docker_sandbox: bool = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_DOCKER_SANDBOX", "0") == "1"
    )
    docker_image: str = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_DOCKER_IMAGE", "python:3.11-slim")
    )

    # Optional external Langfuse OTLP endpoint
    langfuse_otlp_endpoint: str | None = field(
        default_factory=lambda: os.getenv("LANGFUSE_OTLP_ENDPOINT")
    )

    # Security boundaries (safe local-first defaults)
    allowed_repo_root: Path | None = field(
        default_factory=lambda: Path(os.environ["DRIFTGUARD_ALLOWED_REPO_ROOT"]).resolve()
        if os.getenv("DRIFTGUARD_ALLOWED_REPO_ROOT")
        else None
    )
    allow_private_crawl: bool = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_ALLOW_PRIVATE_CRAWL", "0") == "1"
    )
    disable_docs: bool = field(
        default_factory=lambda: os.getenv("DRIFTGUARD_DISABLE_DOCS", "0") == "1"
    )
    api_token: str | None = field(default_factory=lambda: os.getenv("DRIFTGUARD_API_TOKEN"))
    allowed_hosts: list[str] = field(
        default_factory=lambda: [
            h.strip()
            for h in os.getenv("DRIFTGUARD_ALLOWED_HOSTS", "127.0.0.1,localhost,testserver").split(",")
            if h.strip()
        ]
    )

    def __post_init__(self) -> None:
        self.data_dir = self.project_root / ".driftguard"
        self.cache_dir = self.data_dir / "cache"
        self.trace_file = self.data_dir / "traces.jsonl"
        self.store_path = self.data_dir / "knowledge.sqlite"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
