"""Environment loading and validation. Secrets are read here and never logged."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from dotenv import load_dotenv

from . import llm_provider

ROOT = Path(__file__).resolve().parent.parent
_PLACEHOLDER_PREFIXES = ("your_", "your-", "<", "changeme", "placeholder", "xxx")


def _secret(name: str) -> Optional[str]:
    """Return an env value, treating empty strings and template placeholders as missing."""
    if not name:
        return None
    value = os.environ.get(name, "").strip()
    if not value or value.lower().startswith(_PLACEHOLDER_PREFIXES):
        return None
    return value


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass
class Settings:
    github_token: Optional[str]
    llm_provider: str
    llm_base_url: str
    llm_model: str
    llm_api_key_env: str
    llm_api_key: Optional[str]
    llm_limits: Dict[str, int]
    traceai_enabled: bool = False
    db_path: Path = field(default_factory=lambda: ROOT / "data" / "pragent.db")
    host: str = "127.0.0.1"
    port: int = 5000
    max_tool_calls: int = 4
    max_patch_chars: int = 60_000
    max_files_reviewed: int = 40
    incomplete_share: float = 0.25
    llm_wait_cap_seconds: float = 120.0
    llm_max_output_tokens: int = 4096
    llm_timeout_seconds: float = 180.0

    @property
    def llm_needs_key(self) -> bool:
        return bool(self.llm_api_key_env)

    @property
    def llm_ready(self) -> bool:
        return bool(self.llm_base_url and self.llm_model) and (not self.llm_needs_key or bool(self.llm_api_key))

    def messages(self) -> List[str]:
        """Human-readable notes about missing configuration (never includes values)."""
        notes = []
        if not self.github_token:
            notes.append(
                "GITHUB_TOKEN is not set: only public repositories work, at GitHub's low anonymous rate "
                "limit (60 requests/hour), and 'My repositories' cannot be listed."
            )
        if not self.llm_ready:
            if self.llm_needs_key and not self.llm_api_key:
                notes.append(
                    f"{self.llm_api_key_env} is not set: AI summaries and LLM-judged rules are skipped. "
                    f"Deterministic checks still run. Add the key to .env and restart."
                )
            else:
                notes.append(
                    "The LLM provider is not configured (BASE_URL / MODEL in pragent/llm_provider.py): AI summaries "
                    "and LLM-judged rules are skipped. Deterministic checks still run."
                )
        return notes

    def key_status(self) -> Dict[str, object]:
        return {
            "github_token_present": bool(self.github_token),
            "llm": {
                "provider": self.llm_provider,
                "model": self.llm_model,
                "base_url": self.llm_base_url,
                "api_key_env": self.llm_api_key_env,
                "api_key_present": bool(self.llm_api_key),
                "ready": self.llm_ready,
                "limits": dict(self.llm_limits),
            },
            "traceai_enabled": self.traceai_enabled,
            "messages": self.messages(),
        }


def load_settings(env_file: Optional[Path] = None) -> Settings:
    load_dotenv(env_file or ROOT / ".env", override=False)
    key_env = llm_provider.API_KEY_ENV
    db_path = os.environ.get("PRAGENT_DB", "").strip()
    return Settings(
        github_token=_secret("GITHUB_TOKEN"),
        llm_provider=llm_provider.PROVIDER,
        llm_base_url=llm_provider.BASE_URL.rstrip("/"),
        llm_model=os.environ.get("LLM_MODEL", "").strip() or llm_provider.MODEL,
        llm_api_key_env=key_env,
        llm_api_key=_secret(key_env),
        llm_limits=dict(llm_provider.LIMITS),
        traceai_enabled=_flag("TRACEAI_ENABLED"),
        db_path=Path(db_path) if db_path else ROOT / "data" / "pragent.db",
        host=os.environ.get("PRAGENT_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_int("PRAGENT_PORT", 5000),
    )


def enable_system_certificates() -> bool:
    """Trust the operating system's certificate store (needed behind TLS-inspecting proxies such as Zscaler).

    Uses the optional `truststore` package; returns False if it is unavailable or disabled with
    USE_SYSTEM_CERTS=false.
    """
    if not _flag("USE_SYSTEM_CERTS", default=True):
        return False
    try:
        import truststore  # type: ignore

        truststore.inject_into_ssl()
        return True
    except Exception:
        return False
