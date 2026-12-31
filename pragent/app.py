"""Flask app: JSON API under /api/v1 and the static single-page frontend. Run: python -m pragent

Every user signs in with their own GitHub token and adds their own AI provider keys (AI Models page). With the
user's consent a credential is saved encrypted (vault.py); otherwise it lives only in this process's memory for the
session (sessions.py). User credentials are never read from environment variables or .env files.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import mimetypes
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace as with_fields
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from flask import Flask, g, jsonify, request, send_from_directory, session
from werkzeug.exceptions import HTTPException

from . import __version__, redact
from .accounts import AccountService
from .ai_keys import KEY_RE, KeyChecker, default_checker, mask
from .brief import brief_sections, build_brief, fallback_brief, readme_about
from .config import ROOT, Settings, enable_system_certificates, load_settings
from .errors import describe
from .github_client import GitHubClient, GitHubError, validate_full_name
from .jobs import JobManager
from .llm import (Health, LLMClient, LLMError, ModelPool, OpenAICompatibleClient, Pools, build_pools,
                  chat_candidates, list_remote_models, make_client, ping)
from .pipeline import README_NAMES, Deps, _read_first
from .rules import RuleSet, RulesError, parse_rules
from .sessions import Session, SessionKey, SessionStore
from .store import Store, now_iso
from .summary import change_facts
from .vault import Vault, VaultError, fingerprint
from .verdict import finalize

log = logging.getLogger("pragent.app")
STATIC_DIR = ROOT / "static"
DECISIONS = ("approve", "request_changes", "comment")
_AUTO = object()
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-]{20,255}$")
_DEVICE_RE = re.compile(r"^[A-Za-z0-9_\-]{30,100}$")
DEVICE_COOKIE = "pragent_device"
# Reachable without signing in. Every other /api/ route needs a live session.
_PUBLIC_ENDPOINTS = {"health", "config", "get_session", "sign_in", "resume_session", "sign_out", "list_profiles",
                     "forget_profile", "delete_account"}   # delete_account checks the session or a GitHub token itself
# How many not-yet-configured models "Find working models" tries per provider (each try is one real request).
DISCOVER_LIMITS = {"freeai": 4, "nvidia": 6, "groq": 5, "openrouter": 6, "sambanova": 3}
CHECK_CACHE_SECONDS = 600       # a key that was just checked is not checked again on Save
CHECKS_PER_MINUTE = 12          # key checks one session may run per minute
REPO_ACCESS_SECONDS = 300       # how long a confirmed "this user can read this repository" is trusted
LLM_CACHE_DAYS = 30             # cached AI answers older than this are deleted
CACHE_PRUNE_SECONDS = 6 * 3600  # how often a running server deletes them
MAX_BRIEFS = 200                # repository briefs kept in memory (per user, newest first)
AI_REQUIREMENT = ("Add at least one AI provider key. FreeAI is recommended: its free routes can handle every AI "
                  "step on their own. Other providers are optional backups.")

# Windows can map .js to text/plain in the registry, which breaks ES modules in the browser.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _error(status: int, code: str, message: str):
    return jsonify({"error": {"code": code, "message": message}}), status


def _body() -> Dict[str, Any]:
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_body", "The request body must be a JSON object.")
    return data


def _repo_name(owner: str, repo: str) -> str:
    return validate_full_name(f"{owner}/{repo}")


def _context(profile_id: int, kind: str) -> str:
    """What a saved secret is bound to: it decrypts only for this profile and purpose."""
    return f"profile:{int(profile_id)}:{kind}"


def housekeeping(store: Store, vault: Vault, settings: Settings) -> None:
    """Start-up clean-up: tokens saved by older versions, forgotten browsers, a replaced encryption key."""
    wiped = store.wipe_legacy_tokens()
    if wiped:
        log.warning("Removed %d GitHub token(s) saved by an older PRAgent version. Those users sign in with their "
                    "token once more and choose whether it is saved.", wiped)
    vault.retire_legacy_key()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=settings.remember_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    store.prune_devices(cutoff)
    prune_cache(store)
    store.prune_orphan_repos()
    saved = store.count_credentials()
    if vault.created and saved:
        log.warning("A new encryption key was created, but %d credential(s) saved earlier exist. They were encrypted "
                    "with a different key and cannot be read; their owners will be asked to enter them again. "
                    "(Did the key folder or PRAGENT_KEY_DIR change?)", saved)


def prune_cache(store: Store) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=LLM_CACHE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return store.prune_cache(cutoff)


def create_app(settings: Optional[Settings] = None, github: Optional[GitHubClient] = None, llm: Any = _AUTO,
               store: Optional[Store] = None, start_jobs: bool = True,
               github_factory: Optional[Callable[[Optional[str]], GitHubClient]] = None,
               vault: Optional[Vault] = None, key_checker: Optional[KeyChecker] = None,
               clock: Callable[[], float] = time.time) -> Flask:
    """`github_factory(token)` builds a user's GitHub client; `github` (tests) is shared by everyone.
    `llm`: leave out to build each user's models from their own keys; None turns AI off; a `Pools` or a single
    client (tests, previews) is used for users who added at least one usable key.
    `key_checker(provider, key)` validates an AI key (default: one tiny request to the provider)."""
    settings = settings or load_settings()
    store = store or Store(settings.db_path)
    if github_factory is None:
        github_factory = (lambda token: github) if github is not None else (lambda token: GitHubClient(token=token))
    vault = vault or Vault(settings.key_dir, master_key=settings.master_key, master_key_file=settings.master_key_file,
                           legacy_dir=settings.db_path.parent)
    check_key = key_checker or default_checker(settings)
    ai_enabled = llm is not None
    injected: Optional[Pools] = None
    if llm is not _AUTO and llm is not None:
        injected = llm if isinstance(llm, Pools) else Pools(master=llm, workers=None, health=Health())
    lineup = settings.lineup_providers()
    jobs = JobManager(lambda: Deps(gh=github_factory(None), llm=None, store=store, settings=settings, workers=None),
                      start=start_jobs)
    sessions = SessionStore(settings.session_idle_minutes * 60, settings.session_max_hours * 3600, clock=clock,
                            on_end=lambda s: jobs.cancel_where(sid=s.sid))
    briefs: "OrderedDict[Tuple[int, str, str], Dict[str, Any]]" = OrderedDict()   # (profile, repo, pushed_at)
    brief_lock = threading.Lock()
    swept = [clock()]
    pruned = [clock()]

    def forget_briefs(pid: int) -> int:
        with brief_lock:
            gone = [k for k in briefs if k[0] == pid]
            for k in gone:
                briefs.pop(k, None)
        return len(gone)

    accounts = AccountService(store, jobs, sessions, forget_memory=forget_briefs)
    housekeeping(store, vault, settings)

    app = Flask(__name__, static_folder=None)
    app.json.sort_keys = False
    # A fresh key on every start: restarting PRAgent ends every session (session-only credentials are forgotten).
    app.secret_key = secrets.token_hex(32)
    app.config.update(PRAGENT_JOBS=jobs, PRAGENT_SESSIONS=sessions, PRAGENT_STORE=store, PRAGENT_VAULT=vault,
                      PRAGENT_ACCOUNTS=accounts,
                      SESSION_COOKIE_NAME="pragent_session", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_SECURE=settings.secure_cookies)

    # ------------------------------------------------------------------ errors
    @app.errorhandler(ApiError)
    def _api_error(exc: ApiError):
        return _error(exc.status, exc.code, exc.message)

    @app.errorhandler(GitHubError)
    def _gh_error(exc: GitHubError):
        sess = getattr(g, "sess", None)
        if exc.status == 401 and sess is not None and request.endpoint not in _PUBLIC_ENDPOINTS:
            github_rejected(sess)
            return _error(401, "github_unauthorized", "GitHub no longer accepts your token (it expired or was "
                                                      "revoked). Sign in again with a new token.")
        status = exc.status if 400 <= exc.status < 600 else 502
        return _error(status, exc.code, exc.message)

    @app.errorhandler(LLMError)
    def _llm_error(exc: LLMError):
        return _error(502, exc.code, exc.message)

    @app.errorhandler(VaultError)
    def _vault_error(exc: VaultError):
        return _error(503, "vault_unavailable", str(exc))

    @app.errorhandler(sqlite3.Error)
    def _storage_error(exc: sqlite3.Error):
        log.error("Database error on %s: %s", request.path, exc)
        return _error(503, "storage_unavailable", "PRAgent could not read or write its database. Check that the data "
                                                  "folder exists, is writable and has free space.")

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException):
        if request.path.startswith("/api/"):
            code = {404: "not_found", 405: "method_not_allowed"}.get(exc.code or 0, "http_error")
            return _error(exc.code or 500, code, exc.description or exc.name)
        return exc

    @app.errorhandler(Exception)
    def _unexpected(exc: Exception):
        log.exception("unhandled error on %s", request.path)
        return _error(500, "internal_error", "Something went wrong on the server. Details are in the server log.")

    # ------------------------------------------------------------------ session guard
    def gh() -> GitHubClient:
        return g.gh

    def profile_id() -> int:
        return int(g.profile["id"])

    def current() -> Session:
        return g.sess

    @app.before_request
    def _load_session():
        g.profile = g.sess = g.gh = None
        g.expired = False
        now = clock()
        if now - swept[0] > 60:
            swept[0] = now
            sessions.sweep()
        if now - pruned[0] > CACHE_PRUNE_SECONDS:
            pruned[0] = now
            try:
                prune_cache(store)
            except sqlite3.Error as exc:
                log.warning("Could not prune the AI answer cache: %s", exc)
        sid = session.get("sid")
        if sid:
            sess = sessions.get(sid)
            profile = store.get_profile(sess.profile_id) if sess is not None else None
            if sess is None or profile is None or sess.profile_id != session.get("profile_id"):
                if sess is not None:
                    sessions.end(sess.sid)
                session.clear()
                g.expired = True
            else:
                g.sess, g.profile, g.gh = sess, profile, sess.github
        elif session:
            session.clear()   # a cookie from an older version
        if not request.path.startswith("/api/") or request.url_rule is None or request.endpoint in _PUBLIC_ENDPOINTS:
            return None
        if g.sess is None:
            if g.expired:
                return _error(401, "session_expired", "Your session has ended (it was inactive for a while, or "
                                                      "PRAgent restarted). Sign in again to continue.")
            return _error(401, "login_required", "Sign in to continue.")
        return None

    def device_raw() -> Optional[str]:
        raw = request.cookies.get(DEVICE_COOKIE) or ""
        return raw if _DEVICE_RE.match(raw) else None

    def remember_browser(pid: int) -> None:
        raw = device_raw() or secrets.token_urlsafe(32)
        store.link_device(fingerprint(raw), pid)
        g.device_cookie = raw

    def start_session(pid: int, token: str, client: GitHubClient) -> Dict[str, Any]:
        old = session.get("sid")
        if old:
            sessions.end(old)
        sess = sessions.create(pid, token, client)
        session.clear()
        session["sid"], session["profile_id"] = sess.sid, pid
        remember_browser(pid)
        store.touch_profile(pid)
        return store.get_profile(pid)  # type: ignore[return-value]

    def save_github_token(pid: int, token: str) -> None:
        store.put_credential(pid, "github", vault.encrypt(token, _context(pid, "github")), fingerprint(token),
                             mask(token), authorized=True, status="valid", checked_at=now_iso())

    def github_rejected(sess: Session) -> None:
        """GitHub said 401 for a signed-in user: the token was revoked or expired. End the session."""
        if store.get_credential(sess.profile_id, "github") is not None:
            store.update_credential(sess.profile_id, "github", status="invalid", checked_at=now_iso(),
                                    status_message="GitHub no longer accepts this token.")
        sessions.end(sess.sid)
        session.clear()

    # ------------------------------------------------------------------ AI keys and each user's models
    def provider_name(provider: str) -> str:
        return str((settings.providers.get(provider) or {}).get("name") or provider)

    def needs_key(provider: str) -> bool:
        return bool((settings.providers.get(provider) or {}).get("needs_key", True))

    def key_info(sess: Session) -> Dict[str, Dict[str, Any]]:
        """provider -> what the user added: saved (encrypted) or for this session. Never the key itself."""
        info: Dict[str, Dict[str, Any]] = {}
        for cred in store.list_credentials(sess.profile_id, with_digest=True):
            if cred["kind"] != "github":
                info[cred["kind"]] = {"hint": cred["hint"], "stored": "saved", "authorized": cred["authorized"],
                                      "status": cred["status"], "status_message": cred["status_message"] or "",
                                      "checked_at": cred["checked_at"], "sha": cred["secret_sha256"]}
        with sess.lock:
            for provider, k in sess.ai_keys.items():
                info[provider] = {"hint": k.hint, "stored": "session", "authorized": k.authorized,
                                  "status": k.status, "status_message": k.status_message,
                                  "checked_at": k.checked_at, "sha": fingerprint(k.key)}
        return info

    def usable(i: Optional[Dict[str, Any]]) -> bool:
        return bool(i) and bool(i["authorized"]) and i["status"] != "invalid"  # type: ignore[index]

    def public_key(i: Dict[str, Any]) -> Dict[str, Any]:
        return {k: i[k] for k in ("hint", "stored", "authorized", "status", "status_message", "checked_at")}

    def secret_keys(sess: Session, info: Dict[str, Dict[str, Any]], providers: List[str]) -> Dict[str, str]:
        """The keys themselves, for building model clients. A saved key that cannot be decrypted is marked."""
        keys: Dict[str, str] = {}
        for provider in providers:
            if info[provider]["stored"] == "session":
                with sess.lock:
                    k = sess.ai_keys.get(provider)
                if k is not None:
                    keys[provider] = k.key
                continue
            cred = store.get_credential(sess.profile_id, provider)
            if cred is None:
                continue
            try:
                keys[provider] = vault.decrypt(cred["secret_encrypted"], _context(sess.profile_id, provider))
            except VaultError as exc:
                log.warning("A saved %s key of profile %s cannot be read: %s", provider, sess.profile_id, exc)
                store.update_credential(sess.profile_id, provider, status="invalid", checked_at=now_iso(),
                                        status_message="This saved key can no longer be read on this server (its "
                                                       "encryption key changed). Enter the key again.")
        return keys

    def key_rejected(sess: Session, provider: str, message: str) -> None:
        """A provider rejected the user's key during use (called from review threads)."""
        text = f"{provider_name(provider)} rejected this key while it was in use. {message}"[:400]
        with sess.lock:
            k = sess.ai_keys.get(provider)
            if k is not None:
                k.status, k.status_message, k.checked_at = "invalid", text, now_iso()
                return
        store.update_credential(sess.profile_id, provider, status="invalid", status_message=text,
                                checked_at=now_iso())

    def ai_for(sess: Session, info: Optional[Dict[str, Dict[str, Any]]] = None) -> Optional[Pools]:
        """The user's master/worker models, built from their usable keys (cached until the keys change)."""
        if not ai_enabled:
            return None
        info = key_info(sess) if info is None else info
        use = sorted(p for p, i in info.items() if p in lineup and usable(i))
        keyless = [p for p in lineup if not needs_key(p)]
        digest = hashlib.sha256("|".join(f"{p}:{info[p]['stored']}:{info[p]['sha']}" for p in use)
                                .encode("utf-8")).hexdigest()
        with sess.lock:
            if sess.pools is not None and sess.pools[0] == digest:
                return sess.pools[1]
        pools: Optional[Pools] = None
        if injected is not None:
            pools = injected if use else None
        else:
            keys = secret_keys(sess, info, use)
            if keys or keyless:
                health = Health(on_auth_failure=lambda provider, message: key_rejected(sess, provider, message))
                built = build_pools(settings, cache=store.cache_for(sess.profile_id), health=health, keys=keys)
                pools = built if built.master is not None else None
        with sess.lock:
            sess.pools = (digest, pools)
        return pools

    def recommended_provider() -> Optional[str]:
        for provider in lineup:
            if (settings.providers.get(provider) or {}).get("recommended"):
                return provider
        return next((p for p in lineup if needs_key(p)), None)

    def ai_setup(info: Dict[str, Dict[str, Any]], pools: Optional[Pools]) -> Dict[str, Any]:
        ready = pools is not None
        return {
            "ready": ready,
            "enabled": ai_enabled and bool(lineup),
            "features": {"pr_review": ready, "repo_summary": ready},
            "usable_providers": [p for p in lineup if not needs_key(p) or usable(info.get(p))],
            "attention": [{"provider": p, "name": provider_name(p), "message": i["status_message"]}
                          for p, i in info.items() if p in lineup and i["status"] == "invalid"],
            "unauthorized": [p for p, i in info.items() if p in lineup and not i["authorized"]],
            "recommended": recommended_provider(),
            "vault_available": vault.available,
            "requirement": AI_REQUIREMENT,
        }

    def provider_models(provider: str) -> List[Dict[str, Any]]:
        rows: Dict[str, Dict[str, Any]] = {}
        for role, specs in (("master", settings.master_models), ("worker", settings.worker_models)):
            for spec in specs:
                if spec.provider == provider:
                    row = rows.setdefault(spec.model, {"model": spec.model, "roles": []})
                    if role not in row["roles"]:
                        row["roles"].append(role)
        return list(rows.values())

    def providers_payload(sess: Session) -> Dict[str, Any]:
        info = key_info(sess)
        pools = ai_for(sess, info)
        cards = []
        for provider in lineup:
            meta = settings.providers.get(provider) or {}
            i = info.get(provider)
            cards.append({"provider": provider, "name": provider_name(provider),
                          "description": str(meta.get("description") or ""),
                          "signup_url": str(meta.get("signup_url") or ""),
                          "recommended": provider == recommended_provider(), "needs_key": needs_key(provider),
                          "models": provider_models(provider), "key": public_key(i) if i else None,
                          "usable": not needs_key(provider) or usable(i)})
        return {"providers": cards, "ai_setup": ai_setup(info, pools)}

    def known_provider(provider: str) -> str:
        name = (provider or "").strip().lower()
        if name not in lineup or not needs_key(name):
            raise ApiError(404, "provider_not_found", f"'{provider}' is not one of the AI providers this server uses.")
        return name

    def clean_key(value: Any) -> str:
        key = value.strip() if isinstance(value, str) else ""
        if not KEY_RE.match(key):
            raise ApiError(400, "invalid_key", "Paste the whole API key (8 to 512 visible characters, no spaces).")
        return key

    def run_check(sess: Session, provider: str, key: str, fresh: bool = False) -> Dict[str, Any]:
        digest, now = fingerprint(key), clock()
        with sess.lock:
            cached = sess.checks.get(provider)
            if not fresh and cached and cached[0] == digest and now - cached[2] < CHECK_CACHE_SECONDS:
                return dict(cached[1])
            sess.check_times[:] = [t for t in sess.check_times if now - t < 60]
            if len(sess.check_times) >= CHECKS_PER_MINUTE:
                raise ApiError(429, "key_checks_limited", "Too many key checks in a short time. Wait a minute and "
                                                          "try again.")
            sess.check_times.append(now)
        try:
            result = dict(check_key(provider, key))
        except Exception:
            log.exception("Checking a %s key failed unexpectedly", provider)
            result = {"status": "unverified", "code": "", "message": "The key could not be checked right now."}
        result["checked_at"] = now_iso()
        if result.get("status") in ("valid", "invalid"):
            with sess.lock:
                sess.checks[provider] = (digest, dict(result), now)
        return result

    def record_status(sess: Session, provider: str, stored: str, result: Dict[str, Any]) -> None:
        if stored == "session":
            with sess.lock:
                k = sess.ai_keys.get(provider)
                if k is not None:
                    k.status, k.status_message, k.checked_at = result["status"], result["message"], \
                        result["checked_at"]
            return
        store.update_credential(sess.profile_id, provider, status=result["status"],
                                status_message=result["message"], checked_at=result["checked_at"])

    def model_entries(info: Dict[str, Dict[str, Any]], pools: Optional[Pools]) -> List[Dict[str, Any]]:
        """Every listed model with its roles and the user's live client for it (if any)."""
        entries: Dict[str, Dict[str, Any]] = {}

        def add(label: str, provider: str, model: str, role: str, client: Optional[LLMClient]) -> None:
            entry = entries.setdefault(label, {"label": label, "provider": provider,
                                               "provider_name": provider_name(provider), "model": model,
                                               "roles": [], "client": client})
            if role not in entry["roles"]:
                entry["roles"].append(role)
            if entry["client"] is None:
                entry["client"] = client

        for role, specs in (("master", settings.master_models), ("worker", settings.worker_models)):
            for spec in specs:
                add(spec.label, spec.provider, spec.model, role, pools.clients.get(spec.label) if pools else None)
        if pools is not None:
            for role, pool in (("master", pools.master), ("worker", pools.workers or pools.master)):
                members = pool.clients if isinstance(pool, ModelPool) else [pool] if pool is not None else []
                for client in members:
                    add(client.label, client.provider, client.model, role, client)
        return list(entries.values())

    def model_states(entries: List[Dict[str, Any]], info: Dict[str, Dict[str, Any]],
                     pools: Optional[Pools]) -> List[Dict[str, Any]]:
        out = []
        for entry in entries:
            item = {k: v for k, v in entry.items() if k != "client"}
            provider, key = entry["provider"], info.get(entry["provider"])
            idle = dict(until="", calls=0, ok=0, failures=0, avg_seconds=None)
            if entry["client"] is not None and pools is not None:
                item.update(pools.health.describe(entry["client"]))
            elif needs_key(provider) and key is None:
                item.update(state="no_key", reason=f"Add a {provider_name(provider)} key under Your AI keys to use "
                                                   "this model.", **idle)
            elif needs_key(provider) and not usable(key):
                why = "is not authorized for use" if not key["authorized"] else "needs attention"  # type: ignore
                item.update(state="key_attention", reason=f"Your {provider_name(provider)} key {why}. Update it "
                                                          "under Your AI keys.", **idle)
            else:
                item.update(state="unused", reason="", **idle)
            out.append(item)
        return out

    def missing_providers(info: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [{"provider": p, "name": provider_name(p)} for p in lineup if needs_key(p) and not usable(info.get(p))]

    # ------------------------------------------------------------------ helpers
    def load_rules(repo: str, ref: str) -> Dict[str, Any]:
        text = _read_first(gh(), repo, ("RULES.yaml",), ref)
        if text is None:
            return {"status": "no_rules", "ruleset": None, "errors": [], "warnings": [],
                    "message": f"This repository has no RULES.yaml on '{ref}'. PR summaries still work, but no "
                               "rules can be checked until you add one."}
        try:
            ruleset = parse_rules(text)
        except RulesError as exc:
            return {"status": "rules_invalid", "ruleset": None, "errors": exc.errors, "warnings": [],
                    "message": "RULES.yaml is invalid: " + "; ".join(exc.errors[:3])}
        return {"status": "ok", "ruleset": ruleset, "errors": [], "warnings": ruleset.warnings,
                "message": f"{len(ruleset.rules)} rules loaded from RULES.yaml on '{ref}'."}

    def rules_payload(ruleset: Optional[RuleSet]) -> List[Dict[str, Any]]:
        return [dict(r.to_dict(), mode="AI + automatic check" if r.deterministic else "AI")
                for r in (ruleset.rules if ruleset else [])]

    def review_payload(row: Dict[str, Any], check_stale: bool = True) -> Dict[str, Any]:
        result = finalize(row["result"], store.dismissals(row["repo"], profile_id()))
        result.pop("all_findings", None)
        current_head, stale = None, None
        if check_stale:
            try:
                current_head = gh().get_pull(row["repo"], row["pr_number"])["head_sha"]
                stale = current_head != row["head_sha"]
            except GitHubError:
                stale = None
        return {"id": row["id"], "repo": row["repo"], "pr_number": row["pr_number"], "head_sha": row["head_sha"],
                "rules_hash": row["rules_hash"], "status": row["status"], "created_at": row["created_at"],
                "stale": stale, "current_head_sha": current_head,
                "decision": store.latest_decision(row["id"], profile_id()), **result}

    def verdict_of(result: Dict[str, Any], dismissed: Dict[Tuple[str, str], str]) -> Dict[str, Any]:
        return finalize(result, dismissed)["verdict"]

    def ensure_repo_access(repo: str) -> None:
        """A stored review is shown only while the user's token can still read its repository."""
        sess, key, now = current(), repo.lower(), clock()
        with sess.lock:
            seen = sess.repo_access.get(key)
        if seen is not None and now - seen < REPO_ACCESS_SECONDS:
            return
        try:
            gh().get_repo(repo)
        except GitHubError as exc:
            if exc.status in (403, 404):
                raise ApiError(404, "review_not_found", "That review does not exist, or your GitHub account cannot "
                                                        "read its repository.")
            raise
        with sess.lock:
            sess.repo_access[key] = now

    def get_review_row(review_id: int) -> Dict[str, Any]:
        row = store.get_review(review_id, profile_id())   # only the user's own reviews
        if row is None:
            raise ApiError(404, "review_not_found", f"Review {review_id} does not exist.")
        ensure_repo_access(row["repo"])
        return row

    def find_finding(row: Dict[str, Any], fingerprint_: str) -> Dict[str, Any]:
        for f in row["result"].get("all_findings") or []:
            if f.get("fingerprint") == fingerprint_:
                return f
        raise ApiError(404, "finding_not_found", "No finding with that fingerprint in this review.")

    def job_not_found() -> ApiError:
        return ApiError(404, "job_not_found", "That job does not exist (jobs are kept in memory until restart).")

    # ------------------------------------------------------------------ system
    @app.get("/api/v1/health")
    def health():
        return jsonify({"status": "ok", "version": __version__})

    @app.get("/api/v1/config")
    def config():
        out: Dict[str, Any] = {
            "version": __version__, "messages": settings.messages(), "traceai_enabled": settings.traceai_enabled,
            "github_token_present": g.sess is not None, "github_rate": {}, "llm_active": False,
            "llm": {"ready": False, "ready_count": 0, "usable_count": 0, "provider": None, "model": None,
                    "master": [s.label for s in settings.master_models],
                    "workers": [s.label for s in settings.worker_models]},
            "ai_setup": None, "vault_available": vault.available}
        if g.sess is None:
            return jsonify(out)
        info = key_info(g.sess)
        pools = ai_for(g.sess, info)
        states = model_states(model_entries(info, pools), info, pools)
        live = [s for s in states if s["state"] not in ("no_key", "key_attention", "unused")]
        out["github_rate"] = dict(getattr(g.gh, "rate", {}) or {})
        out["llm_active"] = pools is not None
        out["llm"].update(ready=pools is not None, ready_count=len(live),
                          usable_count=sum(1 for s in live if s["state"] in ("ready", "cooling")))
        if pools is not None and pools.master is not None:
            out["llm"].update(provider=pools.master.provider, model=pools.master.model)
        out["ai_setup"] = ai_setup(info, pools)
        return jsonify(out)

    # ------------------------------------------------------------------ AI models
    @app.get("/api/v1/models")
    def list_models():
        info = key_info(g.sess)
        pools = ai_for(g.sess, info)
        return jsonify({"models": model_states(model_entries(info, pools), info, pools), "ready": pools is not None,
                        "max_parallel_workers": settings.max_parallel_workers,
                        "missing_providers": missing_providers(info), "messages": settings.messages(),
                        "ai_setup": ai_setup(info, pools)})

    def record_test(health_: Health, client: LLMClient, outcome: Dict[str, Any]) -> None:
        if outcome["ok"]:
            health_.success(client, outcome["seconds"])
        else:
            health_.failure(client, LLMError(outcome["code"], outcome["message"]))

    def with_error(outcome: Dict[str, Any]) -> Dict[str, Any]:
        return dict(outcome, **({"error": describe(outcome["code"], outcome["message"])} if not outcome["ok"] else {}))

    @app.post("/api/v1/models/check")
    def check_models():
        """Send each of the user's models one tiny request; for models the provider does not know, suggest ids."""
        info = key_info(g.sess)
        pools = ai_for(g.sess, info)
        entries = model_entries(info, pools)
        targets = [e for e in entries if e["client"] is not None]
        results: Dict[str, Dict[str, Any]] = {}
        if pools is not None and targets:
            pools.health.reset()
            with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
                for entry, outcome in zip(targets, pool.map(lambda e: ping(e["client"]), targets)):
                    results[entry["label"]] = outcome
                    record_test(pools.health, entry["client"], outcome)
        suggestions: Dict[str, List[str]] = {}
        for entry in targets:
            outcome, client = results[entry["label"]], entry["client"]
            if outcome["ok"] or outcome["code"] != "llm_model_unavailable" \
                    or not isinstance(client, OpenAICompatibleClient) or client.provider in suggestions:
                continue
            try:
                suggestions[client.provider] = chat_candidates(client.provider, list_remote_models(client), limit=80)
            except LLMError:
                suggestions[client.provider] = []
        states = model_states(entries, info, pools)
        for item in states:
            if item["label"] in results:
                item["test"] = with_error(results[item["label"]])
        return jsonify({"models": states, "suggestions": suggestions,
                        "working": sum(1 for r in results.values() if r["ok"]), "tested": len(results)})

    def discover_provider(provider: str, key: str, entries: List[Dict[str, Any]],
                          pools: Optional[Pools]) -> Dict[str, Any]:
        """Ask one provider for its model list (with the user's key), then try the listed models plus the most
        promising others."""
        out: Dict[str, Any] = {"provider": provider, "name": provider_name(provider), "catalog": 0, "error": None,
                               "results": []}
        configured = [e for e in entries if e["provider"] == provider]
        ids: List[str] = []
        probe = settings.provider_spec(provider, "models")
        try:
            ids = list_remote_models(make_client(with_fields(probe, api_key=key), settings)) if probe else []
            out["catalog"] = len(ids)
        except LLMError as err:
            out["error"] = describe(err.code, err.message)
            if err.code in ("llm_auth", "llm_unreachable", "llm_quota"):
                return out
        # Models of one account share its limits (FreeAI: 2 requests at a time), also while discovering.
        gates: Dict[str, Any] = {}
        for e in configured:
            client = e["client"]
            if client is not None and getattr(client, "limit_scope", "") == "account" \
                    and getattr(client, "gate", None) is not None:
                gates[provider] = client.gate
        trials: List[Tuple[LLMClient, bool, int]] = []
        for entry in configured:
            client = entry["client"]
            if client is None:
                spec = settings.provider_spec(provider, entry["model"])
                client = make_client(with_fields(spec, api_key=key), settings, gates=gates) if spec else None
            if client is not None:
                trials.append((client, True, len(trials)))
        extra = chat_candidates(provider, ids, skip=[e["model"] for e in configured],
                                limit=DISCOVER_LIMITS.get(provider, 4))
        for rank, model in enumerate(extra):
            spec = settings.provider_spec(provider, model)
            if spec is not None:
                trials.append((make_client(with_fields(spec, api_key=key), settings, gates=gates), False, 100 + rank))
        if not trials:
            return out
        with ThreadPoolExecutor(max_workers=min(3, len(trials))) as pool:
            outcomes = list(pool.map(lambda t: ping(t[0], timeout=40.0, first_token=25.0), trials))
        for (client, is_configured, rank), outcome in zip(trials, outcomes):
            if is_configured and pools is not None and client in pools.clients.values():
                record_test(pools.health, client, outcome)
            out["results"].append(dict(with_error(outcome), label=client.label, model=client.model,
                                       provider=provider, configured=is_configured, rank=rank))
        return out

    def suggested_lines(found: List[Dict[str, Any]]) -> List[str]:
        """LLM_MASTER / LLM_WORKERS lines (server configuration) made of models that answered: listed ones keep
        their order, fast ones before slow ones, SambaNova (20 requests a day) last."""
        ok = [r for r in found if r["ok"]]
        if not ok:
            return []
        master_order = [s.label for s in settings.master_models]
        worker_order = [s.label for s in settings.worker_models]

        def order(r: Dict[str, Any], preferred: List[str], by_speed: bool) -> Tuple[Any, ...]:
            place = preferred.index(r["label"]) if r["label"] in preferred else 50 + (
                r["seconds"] if by_speed else r["rank"])
            return (r["slow"], r["provider"] == "sambanova", place)

        master = [r["label"] for r in sorted(ok, key=lambda r: order(r, master_order, False))][:4]
        workers = [r["label"] for r in sorted(ok, key=lambda r: order(r, worker_order, True))][:5]
        return [f"LLM_MASTER={','.join(master)}", f"LLM_WORKERS={','.join(workers)}"]

    @app.post("/api/v1/models/discover")
    def discover_models():
        """Try models on every provider the user has a usable key for."""
        sess = current()
        info = key_info(sess)
        pools = ai_for(sess, info)
        entries = model_entries(info, pools)
        keyed = [p for p in lineup if needs_key(p) and usable(info.get(p))]
        keys = secret_keys(sess, info, keyed)
        providers = [p for p in keyed if p in keys]
        reports: List[Dict[str, Any]] = []
        if providers:
            with ThreadPoolExecutor(max_workers=len(providers)) as pool:
                reports = list(pool.map(lambda p: discover_provider(p, keys[p], entries, pools), providers))
        found = [r for rep in reports for r in rep["results"]]
        tested = {r["label"]: r for r in found if r["configured"]}
        states = model_states(entries, info, pools)
        for item in states:
            if item["label"] in tested:
                item["test"] = tested[item["label"]]
        return jsonify({"providers": reports, "env_lines": suggested_lines(found), "models": states,
                        "working": sum(1 for r in found if r["ok"]), "tested": len(found),
                        "missing_providers": missing_providers(info)})

    # ------------------------------------------------------------------ the user's AI provider keys
    @app.get("/api/v1/ai/providers")
    def ai_providers():
        return jsonify(providers_payload(current()))

    @app.post("/api/v1/ai/keys/<provider>/validate")
    def validate_key(provider: str):
        """Check a key without saving it, or (no key in the body) check the key already added again."""
        name, sess, body = known_provider(provider), current(), _body()
        if body.get("key") not in (None, ""):
            return jsonify(dict(run_check(sess, name, clean_key(body.get("key"))), provider=name, stored=False))
        info = key_info(sess).get(name)
        if info is None:
            raise ApiError(404, "key_not_found", f"You have not added a {provider_name(name)} key.")
        keys = secret_keys(sess, {name: info}, [name])
        if name not in keys:
            raise ApiError(409, "credential_unreadable", f"Your saved {provider_name(name)} key can no longer be read "
                                                         "on this server. Enter it again.")
        result = run_check(sess, name, keys[name], fresh=True)
        record_status(sess, name, info["stored"], result)
        return jsonify(dict(providers_payload(sess), result=dict(result, provider=name, stored=True)))

    @app.put("/api/v1/ai/keys/<provider>")
    def put_key(provider: str):
        name, sess, body = known_provider(provider), current(), _body()
        key = clean_key(body.get("key"))
        if body.get("authorized") is not True:
            raise ApiError(400, "authorization_required", "Confirm that you authorize PRAgent to use this key for "
                                                          "your reviews.")
        save = body.get("save")
        if not isinstance(save, bool):
            raise ApiError(400, "consent_required", "Choose whether to save this key or use it for this session only.")
        if save and not vault.available:
            raise ApiError(503, "vault_unavailable", "Keys cannot be saved on this server right now (its encryption "
                                                     "key is unavailable). Use the key for this session only.")
        result = run_check(sess, name, key)
        if result["status"] == "invalid":
            raise ApiError(400, "key_invalid", result["message"])
        pid, hint = sess.profile_id, mask(key)
        if save:
            store.put_credential(pid, name, vault.encrypt(key, _context(pid, name)), fingerprint(key), hint,
                                 authorized=True, status=result["status"], status_message=result["message"],
                                 checked_at=result["checked_at"])
            with sess.lock:
                sess.ai_keys.pop(name, None)
        else:
            with sess.lock:
                sess.ai_keys[name] = SessionKey(key, hint, True, result["status"], result["message"],
                                                result["checked_at"])
            store.delete_credential(pid, name)
        return jsonify(dict(providers_payload(sess), result=dict(result, provider=name)))

    @app.patch("/api/v1/ai/keys/<provider>")
    def authorize_key(provider: str):
        name, sess = known_provider(provider), current()
        authorized = _body().get("authorized")
        if not isinstance(authorized, bool):
            raise ApiError(400, "invalid_body", "authorized must be true or false.")
        with sess.lock:
            k = sess.ai_keys.get(name)
            if k is not None:
                k.authorized = authorized
        if k is None and not store.update_credential(sess.profile_id, name, authorized=authorized):
            raise ApiError(404, "key_not_found", f"You have not added a {provider_name(name)} key.")
        return jsonify(providers_payload(sess))

    @app.delete("/api/v1/ai/keys/<provider>")
    def delete_key(provider: str):
        name, sess = known_provider(provider), current()
        with sess.lock:
            removed = sess.ai_keys.pop(name, None) is not None
            sess.checks.pop(name, None)
        removed = store.delete_credential(sess.profile_id, name) or removed
        if not removed:
            raise ApiError(404, "key_not_found", f"You have not added a {provider_name(name)} key.")
        return jsonify(providers_payload(sess))

    # ------------------------------------------------------------------ account and privacy
    @app.get("/api/v1/account")
    def account():
        sess = current()
        cred = store.get_credential(sess.profile_id, "github")
        info = key_info(sess)
        return jsonify({
            "user": g.profile,
            "github_token": {"stored": "saved" if cred else "session",
                             "hint": cred["hint"] if cred else mask(sess.github_token),
                             "status": cred["status"] if cred else "valid"},
            "ai_keys": [dict(public_key(i), provider=p, name=provider_name(p)) for p, i in sorted(info.items())],
            "vault_available": vault.available,
            "session": {"idle_minutes": settings.session_idle_minutes, "max_hours": settings.session_max_hours},
            "remember_days": settings.remember_days})

    @app.put("/api/v1/account/github-token")
    def github_token_storage():
        save = _body().get("save")
        if not isinstance(save, bool):
            raise ApiError(400, "consent_required", "Choose whether PRAgent may save your GitHub token.")
        pid = profile_id()
        if save:
            if not vault.available:
                raise ApiError(503, "vault_unavailable", "Tokens cannot be saved on this server right now (its "
                                                         "encryption key is unavailable).")
            save_github_token(pid, current().github_token)
        else:
            store.delete_credential(pid, "github")
        store.set_token_consent(pid, save)
        g.profile = store.get_profile(pid)
        return account()

    @app.delete("/api/v1/account")
    def delete_account():
        """Permanently delete an account and everything stored for it (the one endpoint behind both the sign-up
        page and My Account). Proof of ownership: the signed-in session, or, from the sign-up page, the
        account's GitHub token (verified with GitHub). Body: {"confirm": "DELETE", "token"?, "profile_id"?}."""
        body = _body()
        if body.get("confirm") != "DELETE":
            raise ApiError(400, "confirmation_required", "Type DELETE to confirm that the account and all its data "
                                                         "should be permanently deleted.")
        wanted = body.get("profile_id")
        if wanted is not None and (not isinstance(wanted, int) or isinstance(wanted, bool)):
            raise ApiError(400, "invalid_profile", "profile_id must be a number.")
        token = str(body.get("token") or "").strip()
        if token:
            pid = owner_of_token(token)
        elif g.sess is not None:
            pid = profile_id()
        elif g.expired:
            raise ApiError(401, "session_expired", "Your session has ended. Sign in again, or enter the account's "
                                                   "GitHub token, to delete the account.")
        else:
            raise ApiError(401, "login_required", "Sign in, or enter the account's GitHub token, to delete it.")
        if wanted is not None and wanted != pid:
            raise ApiError(403, "forbidden", "You can only delete your own account: this GitHub token or session "
                                             "belongs to a different profile.")
        try:
            report = accounts.delete(pid)
        except sqlite3.Error as exc:
            log.error("Deleting account %s failed; nothing was deleted (%s)", pid, type(exc).__name__)
            raise ApiError(503, "deletion_failed", "The account could not be deleted because PRAgent could not "
                                                   "write its database. Nothing was deleted. Please try again.")
        if session.get("profile_id") == pid:
            session.clear()
        return jsonify({"deleted": True, "removed": report.removed, "warnings": report.warnings})

    def owner_of_token(token: str) -> int:
        """The profile owned by the GitHub account behind this token (GitHub confirms the token is valid)."""
        if not _TOKEN_RE.match(token):
            raise ApiError(400, "invalid_token", "That does not look like a GitHub token. Paste the personal access "
                                                 "token of the account you want to delete.")
        try:
            user = github_factory(token).get_user()
        except GitHubError as exc:
            if exc.status == 401:
                raise ApiError(400, "invalid_token", "GitHub rejected this token. Check that it was copied completely "
                                                     "and has not expired or been revoked.")
            raise
        profile = store.get_profile_by_login(user.get("login") or "") if user.get("login") else None
        if profile is None:
            raise ApiError(404, "profile_not_found", "There is no PRAgent account for the GitHub user of this token "
                                                     "(it may already be deleted).")
        return int(profile["id"])

    # ------------------------------------------------------------------ sign in / sessions
    @app.get("/api/v1/session")
    def get_session():
        return jsonify({"user": g.profile, "expired": g.expired})

    @app.post("/api/v1/session")
    def sign_in():
        body = _body()
        name = " ".join(str(body.get("name") or "").split())
        if not name or len(name) > 60:
            raise ApiError(400, "invalid_name", "Enter your name (up to 60 characters).")
        token = str(body.get("token") or "").strip()
        if not _TOKEN_RE.match(token):
            raise ApiError(400, "invalid_token", "That does not look like a GitHub token. Paste a personal access "
                                                 "token (it usually starts with ghp_ or github_pat_).")
        save = body.get("save_token")
        if not isinstance(save, bool):
            raise ApiError(400, "consent_required", "Choose whether PRAgent may save your GitHub token, or use it for "
                                                    "this session only.")
        if save and not vault.available:
            raise ApiError(503, "vault_unavailable", "Tokens cannot be saved on this server right now (its encryption "
                                                     "key is unavailable). Choose \"use for this session only\".")
        client = github_factory(token)
        try:
            user = client.get_user()
        except GitHubError as exc:
            if exc.status == 401:
                raise ApiError(400, "invalid_token", "GitHub rejected this token. Check that it was copied completely "
                                                     "and has not expired or been revoked.")
            raise
        if not user["login"]:
            raise ApiError(502, "github_error", "GitHub did not return the account that owns this token.")
        profile = store.save_profile(name, user["login"], user["avatar_url"], save)
        pid = int(profile["id"])
        if save:
            save_github_token(pid, token)
        else:
            store.delete_credential(pid, "github")
        return jsonify({"user": start_session(pid, token, client)})

    @app.post("/api/v1/session/resume")
    def resume_session():
        pid = _body().get("profile_id")
        if not isinstance(pid, int) or isinstance(pid, bool):
            raise ApiError(400, "invalid_profile", "profile_id must be a number.")
        raw = device_raw()
        if raw is None or not store.device_linked(fingerprint(raw), pid):
            raise ApiError(403, "not_remembered", "This browser is not remembered for that profile. Sign in with your "
                                                  "GitHub token.")
        profile = store.get_profile(pid)
        if profile is None:
            raise ApiError(404, "profile_not_found", "That profile no longer exists. Create a new one.")
        cred = store.get_credential(pid, "github")
        if cred is None or not profile["save_github_token"]:
            raise ApiError(409, "token_required", f"{profile['name']} chose not to save the GitHub token. Enter it to "
                                                  "continue.")
        try:
            token = vault.decrypt(cred["secret_encrypted"], _context(pid, "github"))
        except VaultError:
            store.update_credential(pid, "github", status="invalid", checked_at=now_iso(),
                                    status_message="The saved token can no longer be read on this server.")
            raise ApiError(409, "token_required", "The saved GitHub token can no longer be read on this server. Enter "
                                                  "it again to continue.")
        client = github_factory(token)
        try:
            user = client.get_user()
        except GitHubError as exc:
            if exc.status == 401:
                store.update_credential(pid, "github", status="invalid", checked_at=now_iso(),
                                        status_message="GitHub no longer accepts this token.")
                raise ApiError(409, "token_expired", f"GitHub no longer accepts the saved token for "
                                                     f"{profile['name']}. Enter a new token to continue.")
            raise
        if (user.get("login") or "").lower() != str(profile["github_login"]).lower():
            raise ApiError(409, "token_required", "The saved token now belongs to a different GitHub account. Enter "
                                                  "your token to continue.")
        return jsonify({"user": start_session(pid, token, client)})

    @app.delete("/api/v1/session")
    def sign_out():
        sessions.end(session.get("sid"))
        session.clear()
        return "", 204

    @app.get("/api/v1/profiles")
    def list_profiles():
        raw = device_raw()
        return jsonify({"profiles": store.device_profiles(fingerprint(raw)) if raw else [],
                        "vault_available": vault.available, "token_storage": vault.name})

    @app.delete("/api/v1/profiles/<int:pid>")
    def forget_profile(pid: int):
        """Remove a profile from this browser's Continue-as list (the account itself stays)."""
        raw = device_raw()
        if raw is None or not store.unlink_device(fingerprint(raw), pid):
            raise ApiError(404, "profile_not_found", "That profile is not remembered on this browser.")
        if session.get("profile_id") == pid:
            sessions.end(session.get("sid"))
            session.clear()
        return "", 204

    # ------------------------------------------------------------------ GitHub discovery (repo picker)
    @app.get("/api/v1/github/repos")
    def github_repos():
        owner = (request.args.get("owner") or "").strip()
        repos = gh().list_owner_repos(owner) if owner else gh().list_accessible_repos()
        saved = {r["full_name"].lower() for r in store.list_repos(profile_id())}
        for r in repos:
            r["saved"] = (r["full_name"] or "").lower() in saved
        return jsonify({"owner": owner or None, "repos": repos})

    # ------------------------------------------------------------------ saved repositories
    @app.get("/api/v1/repos")
    def list_repos():
        return jsonify({"repos": store.list_repos(profile_id())})

    @app.post("/api/v1/repos")
    def add_repo():
        full_name = validate_full_name(str(_body().get("full_name") or ""))
        info = gh().get_repo(full_name)
        full_name = info["full_name"] or full_name
        rules = load_rules(full_name, info["default_branch"])
        count = len(rules["ruleset"].rules) if rules["ruleset"] else 0
        store.upsert_repo(full_name, rules["status"], rules["message"], info["default_branch"] or "",
                          info["description"], count, profile_id=profile_id())
        return jsonify({"repo": store.get_repo(full_name, profile_id()), "message": rules["message"],
                        "rules_errors": rules["errors"], "rules_warnings": rules["warnings"]}), 201

    @app.delete("/api/v1/repos/<owner>/<repo>")
    def remove_repo(owner: str, repo: str):
        name = _repo_name(owner, repo)
        if not store.remove_repo(name, profile_id()):
            raise ApiError(404, "repo_not_saved", f"{name} is not in your saved repositories.")
        return "", 204

    @app.get("/api/v1/repos/<owner>/<repo>/overview")
    def overview(owner: str, repo: str):
        name = _repo_name(owner, repo)
        info = gh().get_repo(name)
        name = info["full_name"] or name
        branch = info["default_branch"]
        rules = load_rules(name, branch)
        readme = _read_first(gh(), name, README_NAMES, branch)
        try:
            last_commit = gh().last_commit_date(name, branch)
        except GitHubError:
            last_commit = None
        pulls = gh().list_open_pulls(name)
        saved = store.get_repo(name, profile_id())
        if saved:
            count = len(rules["ruleset"].rules) if rules["ruleset"] else 0
            store.upsert_repo(name, rules["status"], rules["message"], branch or "", info["description"], count)
        ai_ready = ai_for(current()) is not None
        key = (profile_id(), name.lower(), info.get("pushed_at") or "")
        with brief_lock:
            cached = briefs.get(key)
        if cached:
            brief = cached
        else:
            brief = {"text": fallback_brief(readme or "", []), "source": "readme_excerpt", "pending": ai_ready,
                     "about": readme_about(readme, info["description"]), "areas": [],
                     "note": "" if ai_ready else "Add an AI key on the AI Models page to get a short AI summary."}
        return jsonify({
            "full_name": name, "description": info["description"], "html_url": info["html_url"],
            "private": info["private"], "language": info["language"], "default_branch": branch,
            "last_commit_date": last_commit, "open_pr_count": len(pulls), "saved": saved is not None,
            "rules_status": rules["status"], "rules_message": rules["message"], "rules_errors": rules["errors"],
            "rules_warnings": rules["warnings"], "rules_count": len(rules["ruleset"].rules) if rules["ruleset"] else 0,
            "rules": rules_payload(rules["ruleset"]), "brief": brief, "llm_ready": ai_ready, "ai_ready": ai_ready,
        })

    @app.get("/api/v1/repos/<owner>/<repo>/brief")
    def repo_brief(owner: str, repo: str):
        name = _repo_name(owner, repo)
        info = gh().get_repo(name)
        name = info["full_name"] or name
        key = (profile_id(), name.lower(), info.get("pushed_at") or "")
        with brief_lock:
            if key in briefs:
                briefs.move_to_end(key)
                return jsonify(briefs[key])
        pools = ai_for(current())
        writer = (pools.workers or pools.master) if pools is not None else None
        readme = _read_first(gh(), name, README_NAMES, info["default_branch"])
        try:
            tree, _ = gh().get_tree(name, info["default_branch"])
        except GitHubError:
            tree = []
        note = "" if writer is not None else "Add an AI key on the AI Models page to get a short AI summary."
        try:
            text, source, _ = build_brief(writer, name, readme, tree)
        except LLMError as exc:
            text, source, _ = build_brief(None, name, readme, tree)
            note = f"AI brief unavailable: {describe(exc.code)['title'].lower()}."
        payload = {"text": text, "source": source, "pending": False, "note": note}
        sections = brief_sections(text) if source == "llm" else {"about": "", "areas": []}
        payload.update(sections, about=sections["about"] or readme_about(readme, info["description"]))
        if source == "llm":
            with brief_lock:
                briefs[key] = payload
                while len(briefs) > MAX_BRIEFS:
                    briefs.popitem(last=False)
        return jsonify(payload)

    @app.get("/api/v1/repos/<owner>/<repo>/branches")
    def branches(owner: str, repo: str):
        name = _repo_name(owner, repo)
        return jsonify({"branches": gh().list_branches(name)})

    @app.get("/api/v1/repos/<owner>/<repo>/pulls")
    def pulls(owner: str, repo: str):
        name = _repo_name(owner, repo)
        open_pulls = gh().list_open_pulls(name)
        latest = store.latest_reviews_by_pr(name, profile_id())
        dismissed = store.dismissals(name, profile_id())
        running = jobs.active_numbers(name, owner=profile_id())
        out = []
        for p in open_pulls:
            rev = latest.get(int(p["number"]))
            if rev is not None:
                verdict = verdict_of(rev.pop("result"), dismissed)
                rev.update(verdict=verdict["code"], verdict_label=verdict["label"])
            if p["number"] in running:
                status = running[p["number"]]
            elif rev is None:
                status = "not_reviewed"
            elif rev["head_sha"] == p["head_sha"]:
                status = "reviewed"
            else:
                status = "stale"
            out.append({**{k: p[k] for k in ("number", "title", "author", "head_ref", "base_ref", "head_sha",
                                             "draft", "created_at", "updated_at", "html_url", "labels")},
                        "review_status": status,
                        "review": rev})
        return jsonify({"pulls": out})

    @app.get("/api/v1/repos/<owner>/<repo>/pulls/<int:number>")
    def pull_detail(owner: str, repo: str, number: int):
        name = _repo_name(owner, repo)
        pull = gh().get_pull(name, number)
        files = gh().list_pull_files(name, number)
        try:
            commits = gh().list_pull_commits(name, number)
        except GitHubError:
            commits = []
        latest = store.latest_review(name, number, profile_id())
        latest_info = None
        if latest:
            verdict = verdict_of(latest["result"], store.dismissals(name, profile_id()))
            latest_info = {"id": latest["id"], "head_sha": latest["head_sha"], "created_at": latest["created_at"],
                           "stale": latest["head_sha"] != pull["head_sha"],
                           "verdict": verdict["code"], "verdict_label": verdict["label"]}
        ai_ready = ai_for(current()) is not None
        return jsonify({"repo": name, "pull": pull, "facts": change_facts(files, commits),
                        "latest_review": latest_info, "active_job": jobs.active(name, number, owner=profile_id()),
                        "llm_ready": ai_ready, "ai_ready": ai_ready})

    @app.post("/api/v1/repos/<owner>/<repo>/pulls/<int:number>/review")
    def start_review(owner: str, repo: str, number: int):
        name = _repo_name(owner, repo)
        force = bool(_body().get("force", False))
        sess = current()
        pools = ai_for(sess)
        if pools is None:
            raise ApiError(409, "ai_not_configured", "AI features are not configured. Add an AI provider key on the "
                                                     "AI Models page to run reviews.")
        job = jobs.submit(name, number, force=force, owner=profile_id(), sid=sess.sid,
                          deps=Deps(gh=gh(), llm=pools.master, store=store, settings=settings,
                                    workers=pools.workers or pools.master, owner=profile_id()))
        return jsonify({"job_id": job.id, "status": job.status}), 202

    # ------------------------------------------------------------------ jobs and reviews
    @app.get("/api/v1/jobs/<job_id>")
    def job_status(job_id: str):
        snap = jobs.get(job_id, owner=profile_id())
        if snap is None:
            raise job_not_found()
        return jsonify(snap)

    @app.post("/api/v1/jobs/<job_id>/cancel")
    def cancel_job(job_id: str):
        snap = jobs.cancel(job_id, owner=profile_id())
        if snap is None:
            raise job_not_found()
        return jsonify(snap)

    @app.get("/api/v1/reviews/<int:review_id>")
    def get_review(review_id: int):
        return jsonify(review_payload(get_review_row(review_id)))

    @app.post("/api/v1/reviews/<int:review_id>/findings/dismiss")
    def dismiss(review_id: int):
        row = get_review_row(review_id)
        body = _body()
        finding = find_finding(row, str(body.get("fingerprint") or ""))
        reason = str(body.get("reason") or "").strip()[:500]
        store.add_dismissal(row["repo"], finding["rule_id"], finding["path"], finding["quote_hash"], reason,
                            profile_id=profile_id())
        return jsonify(review_payload(row, check_stale=False))

    @app.post("/api/v1/reviews/<int:review_id>/findings/undismiss")
    def undismiss(review_id: int):
        row = get_review_row(review_id)
        finding = find_finding(row, str(_body().get("fingerprint") or ""))
        store.remove_dismissal(row["repo"], finding["rule_id"], finding["quote_hash"], profile_id())
        return jsonify(review_payload(row, check_stale=False))

    @app.post("/api/v1/reviews/<int:review_id>/decision")
    def decision(review_id: int):
        get_review_row(review_id)
        body = _body()
        choice = str(body.get("decision") or "")
        if choice not in DECISIONS:
            raise ApiError(400, "invalid_decision", "decision must be one of: approve, request_changes, comment.")
        comment = body.get("comment")
        if not isinstance(comment, str):
            raise ApiError(400, "invalid_comment", "comment must be a string (the edited Markdown).")
        if len(comment) > 65536:
            raise ApiError(400, "comment_too_long", "GitHub comments are limited to 65,536 characters.")
        return jsonify(store.add_decision(review_id, choice, comment, profile_id=profile_id())), 201

    # ------------------------------------------------------------------ static frontend
    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/static/<path:filename>")
    def static_files(filename: str):
        response = send_from_directory(STATIC_DIR, filename)
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.after_request
    def _after(response):
        raw = getattr(g, "device_cookie", None)
        if raw:
            response.set_cookie(DEVICE_COOKIE, raw, max_age=settings.remember_days * 86400, path="/api/",
                                httponly=True, samesite="Strict", secure=settings.secure_cookies)
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: https://avatars.githubusercontent.com; "
            "style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        return response

    return app


def _port_in_use(exc: OSError) -> bool:
    # Windows reports a taken (or reserved) port as WSAEADDRINUSE 10048 or WSAEACCES 10013; Linux as EADDRINUSE,
    # or EACCES for privileged ports.
    return (exc.errno in (errno.EADDRINUSE, errno.EACCES, 10048, 10013)
            or getattr(exc, "winerror", None) in (10048, 10013))


def _stop_on_sigterm() -> None:
    """`docker stop`, service managers and the launchers send SIGTERM: stop like Ctrl+C instead of being killed."""
    def handler(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, handler)
    except (ValueError, OSError):   # not the main thread, or not supported here
        pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _stop_on_sigterm()
    redact.install()
    enable_system_certificates()
    settings = load_settings()
    for note in settings.messages():
        log.warning(note)
    try:
        store = Store(settings.db_path)
    except (sqlite3.Error, OSError) as exc:
        log.error("Cannot open the database at %s (%s). Check PRAGENT_DB and that the folder is writable.",
                  settings.db_path, exc)
        sys.exit(2)
    log.info("AI models: %d lead, %d worker (each user adds their own provider keys on the AI Models page)",
             len(settings.master_models), len(settings.worker_models))
    app = create_app(settings, store=store)
    shown = "localhost" if settings.host in ("0.0.0.0", "::", "127.0.0.1") else settings.host
    try:
        from waitress import create_server
    except ImportError:
        create_server = None
    try:
        if create_server is None:
            log.info("PRAgent running at http://%s:%d", shown, settings.port)
            app.run(host=settings.host, port=settings.port, debug=False, threaded=True, use_reloader=False)
            return
        server = create_server(app, host=settings.host, port=settings.port, threads=settings.threads,
                               ident="PRAgent")
    except OSError as exc:
        if _port_in_use(exc):
            log.error("Port %d cannot be used: another program is using it (is PRAgent already running?) or it is "
                      "blocked. Stop the other program, or start PRAgent on another port by setting PRAGENT_PORT, "
                      "for example PRAGENT_PORT=5050.", settings.port)
            sys.exit(2)
        raise
    log.info("PRAgent running at http://%s:%d (open it in your browser and sign in)", shown, settings.port)
    try:
        server.run()
    except KeyboardInterrupt:
        log.info("PRAgent stopped")
    finally:
        server.close()


if __name__ == "__main__":
    main()
