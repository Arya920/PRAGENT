"""Environment loading and validation. Secrets are read here and never logged."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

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
class ModelSpec:
    """One model at one provider, with its key resolved from the environment (the key is never serialized)."""

    provider: str
    model: str
    base_url: str
    key_env: str
    api_key: Optional[str] = field(default=None, repr=False)
    limits: Dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model) and (not self.key_env or bool(self.api_key))

    def public(self) -> Dict[str, Any]:
        return {"label": self.label, "provider": self.provider, "model": self.model, "key_env": self.key_env,
                "key_present": bool(self.api_key) or not self.key_env, "ready": self.ready}


def parse_model_specs(entries: Sequence[str], providers: Dict[str, Dict[str, Any]],
                      errors: List[str]) -> List[ModelSpec]:
    """"provider:model-id" strings -> specs. Model ids may contain ':' (e.g. OpenRouter's ':free')."""
    out: List[ModelSpec] = []
    seen = set()
    for raw in entries:
        entry = str(raw or "").strip()
        if not entry:
            continue
        provider, _, model = entry.partition(":")
        provider, model = provider.strip().lower(), model.strip()
        info = providers.get(provider)
        if info is None or not model:
            errors.append(f"'{entry}' is not a valid model entry: use provider:model-id with a provider from "
                          f"{', '.join(sorted(providers))} (pragent/llm_provider.py).")
            continue
        if f"{provider}:{model}" in seen:
            continue
        seen.add(f"{provider}:{model}")
        key_env = str(info.get("key_env") or "")
        limits = {k: info.get(k) for k in ("rpm", "tpm", "input_tokens_per_call", "limit_scope", "stream",
                                           "max_concurrent", "first_token_seconds", "thinking_tokens",
                                           "request_seconds") if k in info}
        out.append(ModelSpec(provider, model, str(info.get("base_url") or "").rstrip("/"), key_env,
                             _secret(key_env) if key_env else None, limits))
    return out


@dataclass
class Settings:
    github_token: Optional[str]
    master_models: List[ModelSpec] = field(default_factory=list)
    worker_models: List[ModelSpec] = field(default_factory=list)
    config_errors: List[str] = field(default_factory=list)
    max_parallel_workers: int = 3
    traceai_enabled: bool = False
    db_path: Path = field(default_factory=lambda: ROOT / "data" / "pragent.db")
    host: str = "127.0.0.1"
    port: int = 5000
    max_tool_calls: int = 6             # tool calls one worker may make for one task
    max_rules_per_task: int = 3
    max_files_per_task: int = 4
    max_tasks: int = 30
    max_patch_chars: int = 60_000
    review_deadline_seconds: float = 900.0
    llm_wait_cap_seconds: float = 20.0  # longest a single model may sleep for its rate limit before failing over
    pool_wait_cap_seconds: float = 90.0  # longest the pool waits when every model is cooling down
    llm_max_output_tokens: int = 4096
    llm_timeout_seconds: float = 120.0
    llm_first_token_seconds: float = 45.0  # no first word by then -> the model is queued; fail over
    providers: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def provider_spec(self, provider: str, model: str) -> Optional[ModelSpec]:
        """A spec for any model of a configured provider (used to try models that are not in the lists)."""
        specs = parse_model_specs([f"{provider}:{model}"], self.providers, [])
        return specs[0] if specs else None

    def providers_with_keys(self) -> List[str]:
        return [name for name, info in self.providers.items()
                if not info.get("key_env") or _secret(str(info.get("key_env")))]

    @property
    def ready_master(self) -> List[ModelSpec]:
        return [m for m in self.master_models if m.ready]

    @property
    def ready_workers(self) -> List[ModelSpec]:
        return [m for m in self.worker_models if m.ready]

    @property
    def llm_ready(self) -> bool:
        return bool(self.ready_master or self.ready_workers)

    def missing_keys(self) -> List[str]:
        return sorted({m.key_env for m in self.master_models + self.worker_models if m.key_env and not m.api_key})

    def messages(self) -> List[str]:
        """Human-readable notes about missing configuration (never includes values).

        The GitHub token is not checked here: it comes from the signed-in profile (GITHUB_TOKEN in .env is only
        offered as a shortcut on the sign-in page).
        """
        notes = list(self.config_errors)
        if not (self.master_models or self.worker_models):
            notes.append("No AI models are listed in pragent/llm_provider.py: AI summaries and rule checks are "
                         "skipped. Only the owner's automatic checks run.")
        elif not self.llm_ready:
            keys = " or ".join(self.missing_keys()) or "an API key"
            notes.append(f"No AI model is ready: add {keys} to .env and restart. Until then AI summaries and rule "
                         "checks are skipped; only the owner's automatic checks run.")
        elif not self.ready_master:
            notes.append("No master model has its API key, so a worker model also plans and double-checks reviews.")
        elif not self.ready_workers:
            notes.append("No worker model has its API key, so the master model also checks every rule (slower).")
        return notes

    def key_status(self) -> Dict[str, object]:
        primary = (self.ready_master or self.ready_workers or self.master_models or self.worker_models or [None])[0]
        return {
            "env_token_available": bool(self.github_token),
            "llm": {
                "ready": self.llm_ready,
                "provider": primary.provider if primary else "none",
                "model": primary.model if primary else "",
                "master": [m.public() for m in self.master_models],
                "workers": [m.public() for m in self.worker_models],
                "ready_count": len({m.label for m in self.ready_master + self.ready_workers}),
                "max_parallel_workers": self.max_parallel_workers,
                "missing_keys": self.missing_keys(),
            },
            "traceai_enabled": self.traceai_enabled,
            "messages": self.messages(),
        }


def _list_env(name: str) -> Optional[List[str]]:
    value = os.environ.get(name, "").strip()
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def load_settings(env_file: Optional[Path] = None) -> Settings:
    load_dotenv(env_file or ROOT / ".env", override=False)
    db_path = os.environ.get("PRAGENT_DB", "").strip()
    errors: List[str] = []
    providers = {k.lower(): v for k, v in llm_provider.PROVIDERS.items()}
    master = parse_model_specs(_list_env("LLM_MASTER") or llm_provider.MASTER, providers, errors)
    workers = parse_model_specs(_list_env("LLM_WORKERS") or llm_provider.WORKERS, providers, errors)
    return Settings(
        github_token=_secret("GITHUB_TOKEN"),
        master_models=master,
        worker_models=workers,
        config_errors=errors,
        max_parallel_workers=max(1, min(8, _int("LLM_MAX_PARALLEL", llm_provider.MAX_PARALLEL_WORKERS))),
        traceai_enabled=_flag("TRACEAI_ENABLED"),
        db_path=Path(db_path) if db_path else ROOT / "data" / "pragent.db",
        host=os.environ.get("PRAGENT_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_int("PRAGENT_PORT", 5000),
        providers=providers,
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
