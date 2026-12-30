"""Server settings from the environment (or config.env / .env). User credentials are NOT configured here: every
user adds their own GitHub token and AI provider keys in the app (see app.py, vault.py)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from dotenv import load_dotenv

from . import llm_provider

ROOT = Path(__file__).resolve().parent.parent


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
    """One model at one provider. `api_key` is the signed-in user's key for that provider (never serialized)."""

    provider: str
    model: str
    base_url: str
    needs_key: bool = True
    api_key: Optional[str] = field(default=None, repr=False)
    limits: Dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model) and (not self.needs_key or bool(self.api_key))

    def public(self) -> Dict[str, Any]:
        return {"label": self.label, "provider": self.provider, "model": self.model, "needs_key": self.needs_key,
                "key_present": bool(self.api_key) or not self.needs_key, "ready": self.ready}


def parse_model_specs(entries: Sequence[str], providers: Dict[str, Dict[str, Any]],
                      errors: List[str]) -> List[ModelSpec]:
    """"provider:model-id" strings -> specs without keys. Model ids may contain ':' (e.g. OpenRouter's ':free')."""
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
        limits = {k: info.get(k) for k in ("rpm", "tpm", "input_tokens_per_call", "limit_scope", "stream",
                                           "max_concurrent", "first_token_seconds", "thinking_tokens",
                                           "request_seconds") if k in info}
        out.append(ModelSpec(provider, model, str(info.get("base_url") or "").rstrip("/"),
                             bool(info.get("needs_key", True)), None, limits))
    return out


def with_keys(specs: Sequence[ModelSpec], keys: Mapping[str, str]) -> List[ModelSpec]:
    """Copies of `specs` carrying one user's keys (provider -> key). Providers that need no key stay usable."""
    return [replace(s, api_key=keys.get(s.provider) if s.needs_key else None) for s in specs]


@dataclass
class Settings:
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
    # credentials and sessions
    key_dir: Optional[Path] = None      # where the per-installation encryption key lives (vault.py)
    master_key: Optional[str] = field(default=None, repr=False)
    master_key_file: Optional[Path] = None
    session_idle_minutes: int = 240     # session-only credentials are forgotten after this much inactivity
    session_max_hours: int = 24         # ... and at the latest after this long
    remember_days: int = 90             # how long a browser stays on the "Continue as" list without use
    secure_cookies: bool = False        # set when PRAGENT is served over HTTPS (reverse proxy)
    key_check_seconds: float = 30.0     # time allowed for validating an AI provider key
    threads: int = 8

    def provider_spec(self, provider: str, model: str) -> Optional[ModelSpec]:
        """A spec for any model of a configured provider (used to try models that are not in the lists)."""
        specs = parse_model_specs([f"{provider}:{model}"], self.providers, [])
        return specs[0] if specs else None

    def lineup(self, keys: Optional[Mapping[str, str]] = None) -> Tuple[List[ModelSpec], List[ModelSpec]]:
        """(master, workers) with one user's keys applied."""
        keys = keys or {}
        return with_keys(self.master_models, keys), with_keys(self.worker_models, keys)

    def lineup_providers(self) -> List[str]:
        """Providers used by the model lists, in order of first use (these are the ones users can add keys for)."""
        out: List[str] = []
        for spec in self.master_models + self.worker_models:
            if spec.provider not in out:
                out.append(spec.provider)
        return out

    def messages(self) -> List[str]:
        """Server configuration problems (never includes values). Per-user AI setup is reported by the app."""
        notes = list(self.config_errors)
        if not (self.master_models or self.worker_models):
            notes.append("No AI models are listed in pragent/llm_provider.py: AI summaries and rule checks are "
                         "skipped. Only the owner's automatic checks run.")
        return notes


def _list_env(name: str) -> Optional[List[str]]:
    value = os.environ.get(name, "").strip()
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def _path_env(name: str) -> Optional[Path]:
    value = os.environ.get(name, "").strip()
    return Path(value).expanduser() if value else None


def load_settings(env_file: Optional[Path] = None) -> Settings:
    # config.env (see config.example.env) first; .env still works for existing installs. Real environment wins.
    for candidate in ([env_file] if env_file else [ROOT / "config.env", ROOT / ".env"]):
        load_dotenv(candidate, override=False)
    errors: List[str] = []
    providers = {k.lower(): v for k, v in llm_provider.PROVIDERS.items()}
    master = parse_model_specs(_list_env("LLM_MASTER") or llm_provider.MASTER, providers, errors)
    workers = parse_model_specs(_list_env("LLM_WORKERS") or llm_provider.WORKERS, providers, errors)
    return Settings(
        master_models=master,
        worker_models=workers,
        config_errors=errors,
        max_parallel_workers=max(1, min(8, _int("LLM_MAX_PARALLEL", llm_provider.MAX_PARALLEL_WORKERS))),
        traceai_enabled=_flag("TRACEAI_ENABLED"),
        db_path=_path_env("PRAGENT_DB") or ROOT / "data" / "pragent.db",
        host=os.environ.get("PRAGENT_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_int("PRAGENT_PORT", 5000),
        providers=providers,
        key_dir=_path_env("PRAGENT_KEY_DIR"),
        master_key=os.environ.get("PRAGENT_MASTER_KEY", "").strip() or None,
        master_key_file=_path_env("PRAGENT_MASTER_KEY_FILE"),
        session_idle_minutes=max(5, _int("PRAGENT_SESSION_IDLE_MINUTES", 240)),
        session_max_hours=max(1, _int("PRAGENT_SESSION_MAX_HOURS", 24)),
        remember_days=max(1, _int("PRAGENT_REMEMBER_DAYS", 90)),
        secure_cookies=_flag("PRAGENT_SECURE_COOKIES"),
        threads=max(2, min(32, _int("PRAGENT_THREADS", 8))),
    )


def dev_env_keys(settings: Settings) -> Dict[str, str]:
    """Provider keys from environment variables, for the developer evaluation CLI only (python -m pragent.eval
    --live). The web app never reads AI keys from the environment."""
    keys: Dict[str, str] = {}
    for name, info in settings.providers.items():
        value = os.environ.get(str(info.get("dev_env") or ""), "").strip() if info.get("dev_env") else ""
        if value and not value.lower().startswith(("your_", "your-", "<", "changeme", "placeholder", "xxx")):
            keys[name] = value
    return keys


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
