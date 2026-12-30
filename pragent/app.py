"""Flask app: JSON API under /api/v1 and the static single-page frontend. Run: python -m pragent.app"""

from __future__ import annotations

import logging
import mimetypes
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from flask import Flask, g, jsonify, request, send_from_directory, session
from werkzeug.exceptions import HTTPException

from . import __version__
from .brief import brief_sections, build_brief, fallback_brief, readme_about
from .config import ROOT, Settings, enable_system_certificates, load_settings
from .github_client import GitHubClient, GitHubError, validate_full_name
from .errors import describe
from .jobs import JobManager
from .llm import (Health, LLMClient, LLMError, OpenAICompatibleClient, Pools, build_pools, chat_candidates,
                  list_remote_models, make_client, ping)
from .pipeline import README_NAMES, Deps, _read_first
from .rules import RuleSet, RulesError, parse_rules
from .store import Store
from .summary import change_facts
from .vault import Vault, VaultError, fingerprint
from .verdict import finalize

log = logging.getLogger("pragent.app")
STATIC_DIR = ROOT / "static"
DECISIONS = ("approve", "request_changes", "comment")
_AUTO = object()
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-]{20,255}$")
# Reachable without signing in. Every other /api/ route needs a profile in the session.
_PUBLIC_ENDPOINTS = {"health", "config", "get_session", "sign_in", "resume_session", "sign_out", "list_profiles",
                     "forget_profile"}
# How many not-yet-configured models "Find working models" tries per provider (each try is one real request).
DISCOVER_LIMITS = {"freeai": 4, "nvidia": 6, "groq": 5, "openrouter": 6, "sambanova": 3}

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


def _model_entries(settings: Settings, pools: Optional[Pools], injected: Optional[LLMClient]) -> List[Dict[str, Any]]:
    """Every configured model with its roles, whether its key is present and its live client (if any)."""
    entries: Dict[str, Dict[str, Any]] = {}

    def add(label: str, provider: str, model: str, role: str, key_env: str, has_key: bool,
            client: Optional[LLMClient]) -> None:
        entry = entries.setdefault(label, {"label": label, "provider": provider, "model": model, "roles": [],
                                           "key_env": key_env, "has_key": has_key, "client": client})
        if role not in entry["roles"]:
            entry["roles"].append(role)

    for role, specs in (("master", settings.master_models), ("worker", settings.worker_models)):
        for spec in specs:
            add(spec.label, spec.provider, spec.model, role, spec.key_env, bool(spec.ready),
                pools.clients.get(spec.label) if pools else None)
    if pools is not None:
        for role, pool in (("master", pools.master), ("worker", pools.workers)):
            for client in (pool.clients if pool else []):
                add(client.label, client.provider, client.model, role, "", True, client)
    elif injected is not None:
        for role in ("master", "worker"):
            add(injected.label, injected.provider, injected.model, role, "", True, injected)
    return list(entries.values())


def create_app(settings: Optional[Settings] = None, github: Optional[GitHubClient] = None, llm: Any = _AUTO,
               store: Optional[Store] = None, start_jobs: bool = True,
               github_factory: Optional[Callable[[Optional[str]], GitHubClient]] = None,
               vault: Optional[Vault] = None) -> Flask:
    """`github_factory(token)` builds the GitHub client for a signed-in profile; `github` (tests) is shared by all.
    `llm`: leave out to build the master/worker model pools from settings; pass a `Pools` or a single client (tests)."""
    settings = settings or load_settings()
    store = store or Store(settings.db_path)
    if github_factory is None:
        github_factory = (lambda token: github) if github is not None else (lambda token: GitHubClient(token=token))
    vault = vault or Vault(settings.db_path.parent)
    pools: Optional[Pools] = build_pools(settings, cache=store) if llm is _AUTO else llm if isinstance(llm, Pools) \
        else None
    llm_client: Optional[LLMClient] = pools.master if pools else llm
    worker_client: Optional[LLMClient] = (pools.workers if pools else None) or llm_client
    model_health = pools.health if pools else Health()
    model_entries = _model_entries(settings, pools, None if pools else llm_client)
    deps = Deps(gh=github_factory(None), llm=llm_client, store=store, settings=settings, workers=worker_client)
    jobs = JobManager(lambda: deps, start=start_jobs)
    briefs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    brief_lock = threading.Lock()
    clients: Dict[int, Tuple[str, GitHubClient]] = {}  # profile id -> (token fingerprint, client)
    clients_lock = threading.Lock()

    app = Flask(__name__, static_folder=None)
    app.json.sort_keys = False
    # A fresh key on every start: restarting PRAgent (or closing the browser) asks who is using it again.
    app.secret_key = secrets.token_hex(32)
    app.config.update(PRAGENT_DEPS=deps, PRAGENT_JOBS=jobs, SESSION_COOKIE_NAME="pragent_session",
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict")

    # ------------------------------------------------------------------ errors
    @app.errorhandler(ApiError)
    def _api_error(exc: ApiError):
        return _error(exc.status, exc.code, exc.message)

    @app.errorhandler(GitHubError)
    def _gh_error(exc: GitHubError):
        status = exc.status if 400 <= exc.status < 600 else 502
        return _error(status, exc.code, exc.message)

    @app.errorhandler(LLMError)
    def _llm_error(exc: LLMError):
        return _error(502, exc.code, exc.message)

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

    # ------------------------------------------------------------------ profiles and the session guard
    def gh() -> GitHubClient:
        return g.gh

    def profile_id() -> int:
        return int(g.profile["id"])

    def client_for(pid: int) -> GitHubClient:
        secret = store.profile_secret(pid)
        if secret is None:
            session.clear()
            raise ApiError(401, "login_required", "Sign in to continue.")
        sha, blob = secret
        with clients_lock:
            cached = clients.get(pid)
        if cached and cached[0] == sha:
            return cached[1]
        try:
            token = vault.decrypt(blob)
        except VaultError:
            session.clear()
            raise ApiError(401, "token_unreadable", "The saved GitHub token for this profile cannot be decrypted on "
                                                    "this computer. Sign in again with your token.")
        client = github_factory(token)
        with clients_lock:
            clients[pid] = (sha, client)
        return client

    def remember_client(pid: int, token: str, client: GitHubClient) -> None:
        with clients_lock:
            clients[pid] = (fingerprint(token), client)

    @app.before_request
    def _load_profile():
        g.profile = None
        pid = session.get("profile_id")
        if isinstance(pid, int):
            g.profile = store.get_profile(pid)
            if g.profile is None:
                session.clear()
        if not request.path.startswith("/api/") or request.url_rule is None or request.endpoint in _PUBLIC_ENDPOINTS:
            return None
        if g.profile is None:
            return _error(401, "login_required", "Sign in to continue.")
        g.gh = client_for(g.profile["id"])
        return None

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
        result = finalize(row["result"], store.dismissals(row["repo"]))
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
                "stale": stale, "current_head_sha": current_head, "decision": store.latest_decision(row["id"]),
                **result}

    def verdict_of(result: Dict[str, Any], dismissed: Dict[Tuple[str, str], str]) -> Dict[str, Any]:
        return finalize(result, dismissed)["verdict"]

    def get_review_row(review_id: int) -> Dict[str, Any]:
        row = store.get_review(review_id)
        if row is None:
            raise ApiError(404, "review_not_found", f"Review {review_id} does not exist.")
        return row

    def find_finding(row: Dict[str, Any], fingerprint: str) -> Dict[str, Any]:
        for f in row["result"].get("all_findings") or []:
            if f.get("fingerprint") == fingerprint:
                return f
        raise ApiError(404, "finding_not_found", "No finding with that fingerprint in this review.")

    # ------------------------------------------------------------------ system
    @app.get("/api/v1/health")
    def health():
        return jsonify({"status": "ok", "version": __version__})

    @app.get("/api/v1/config")
    def config():
        status = settings.key_status()
        with clients_lock:
            cached = clients.get(g.profile["id"]) if g.profile else None
        status["github_token_present"] = g.profile is not None
        status["github_rate"] = dict(cached[1].rate) if cached else {}
        status["llm_active"] = llm_client is not None
        status["llm"]["ready"] = llm_client is not None
        live = [e for e in model_entries if e["client"] is not None]
        status["llm"]["ready_count"] = len(live)
        status["llm"]["usable_count"] = sum(1 for m in model_states() if m["state"] in ("ready", "cooling"))
        if live and not settings.llm_ready:  # models passed in directly (tests, demo)
            status["llm"].update(provider=live[0]["provider"], model=live[0]["model"])
            status["messages"] = list(settings.config_errors)
        return jsonify(status)

    # ------------------------------------------------------------------ AI models
    def model_states() -> List[Dict[str, Any]]:
        out = []
        for entry in model_entries:
            item = {k: v for k, v in entry.items() if k != "client"}
            if not entry["has_key"]:
                item.update(state="no_key", reason=f"Add {entry['key_env']} to .env and restart PRAgent.", until="",
                            calls=0, ok=0, failures=0, avg_seconds=None)
            elif entry["client"] is None:
                item.update(state="unused", reason="", until="", calls=0, ok=0, failures=0, avg_seconds=None)
            else:
                item.update(model_health.describe(entry["client"]))
            out.append(item)
        return out

    @app.get("/api/v1/models")
    def list_models():
        return jsonify({"models": model_states(), "ready": llm_client is not None,
                        "max_parallel_workers": settings.max_parallel_workers,
                        "missing_keys": settings.missing_keys(), "messages": settings.messages()})

    @app.post("/api/v1/models/check")
    def check_models():
        """Send every usable model one tiny request; for models the provider does not know, suggest real ids."""
        targets = [e for e in model_entries if e["client"] is not None]
        model_health.reset()
        results: Dict[str, Dict[str, Any]] = {}
        if targets:
            with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
                for entry, outcome in zip(targets, pool.map(lambda e: ping(e["client"]), targets)):
                    results[entry["label"]] = outcome
                    record_test(entry["client"], outcome)
        suggestions: Dict[str, List[str]] = {}
        for entry in targets:
            outcome = results[entry["label"]]
            client = entry["client"]
            if outcome["ok"] or outcome["code"] != "llm_model_unavailable" \
                    or not isinstance(client, OpenAICompatibleClient) or client.provider in suggestions:
                continue
            try:
                suggestions[client.provider] = chat_candidates(client.provider, list_remote_models(client), limit=80)
            except LLMError:
                suggestions[client.provider] = []
        states = model_states()
        for item in states:
            outcome = results.get(item["label"])
            if outcome:
                item["test"] = with_error(outcome)
        return jsonify({"models": states, "suggestions": suggestions,
                        "working": sum(1 for r in results.values() if r["ok"]), "tested": len(results)})

    def record_test(client: LLMClient, outcome: Dict[str, Any]) -> None:
        if outcome["ok"]:
            model_health.success(client, outcome["seconds"])
        else:
            model_health.failure(client, LLMError(outcome["code"], outcome["message"]))

    def with_error(outcome: Dict[str, Any]) -> Dict[str, Any]:
        return dict(outcome, **({"error": describe(outcome["code"], outcome["message"])} if not outcome["ok"] else {}))

    def discover_provider(provider: str) -> Dict[str, Any]:
        """Ask one provider for its model list, then try the configured models plus the most promising others."""
        info = settings.providers.get(provider) or {}
        out: Dict[str, Any] = {"provider": provider, "key_env": info.get("key_env", ""), "catalog": 0,
                               "error": None, "results": []}
        configured = [e for e in model_entries if e["provider"] == provider and e["has_key"]]
        ids: List[str] = []
        probe = settings.provider_spec(provider, "models")
        try:
            ids = list_remote_models(make_client(probe, settings)) if probe else []
            out["catalog"] = len(ids)
        except LLMError as err:
            out["error"] = describe(err.code, err.message)
            if err.code in ("llm_auth", "llm_unreachable", "llm_quota"):
                return out
        trials: List[Tuple[LLMClient, bool, int]] = []
        # Models of one account share its limits (FreeAI: 2 requests at a time), also while discovering.
        gates: Dict[str, Any] = {provider: e["client"].gate for e in configured
                                 if e["client"] is not None and e["client"].limit_scope == "account"
                                 and e["client"].gate is not None}
        for entry in configured:
            spec = settings.provider_spec(provider, entry["model"])
            client = entry["client"] or (make_client(spec, settings, gates=gates) if spec else None)
            if client is not None:
                trials.append((client, True, len(trials)))
        extra = chat_candidates(provider, ids, skip=[e["model"] for e in configured],
                                limit=DISCOVER_LIMITS.get(provider, 4))
        for rank, model in enumerate(extra):
            spec = settings.provider_spec(provider, model)
            if spec is not None:
                trials.append((make_client(spec, settings, gates=gates), False, 100 + rank))
        if not trials:
            return out
        with ThreadPoolExecutor(max_workers=min(3, len(trials))) as pool:
            outcomes = list(pool.map(lambda t: ping(t[0], timeout=40.0, first_token=25.0), trials))
        for (client, is_configured, rank), outcome in zip(trials, outcomes):
            if is_configured:
                record_test(client, outcome)
            out["results"].append(dict(with_error(outcome), label=client.label, model=client.model,
                                       provider=provider, configured=is_configured, rank=rank))
        return out

    def suggested_lines(found: List[Dict[str, Any]]) -> List[str]:
        """LLM_MASTER / LLM_WORKERS lines made of models that answered: configured ones keep their order, fast
        ones before slow ones, SambaNova (20 requests a day) last."""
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
        """Try models on every provider that has a key, and suggest .env lines made of the ones that answer."""
        providers = [p for p in settings.providers_with_keys() if (settings.providers[p] or {}).get("key_env")]
        reports: List[Dict[str, Any]] = []
        if providers:
            with ThreadPoolExecutor(max_workers=len(providers)) as pool:
                reports = list(pool.map(discover_provider, providers))
        found = [r for rep in reports for r in rep["results"]]
        tested = {r["label"]: r for r in found if r["configured"]}
        states = model_states()
        for item in states:
            if item["label"] in tested:
                item["test"] = tested[item["label"]]
        return jsonify({"providers": reports, "env_lines": suggested_lines(found), "models": states,
                        "working": sum(1 for r in found if r["ok"]), "tested": len(found),
                        "missing_keys": sorted(str((settings.providers[p] or {}).get("key_env"))
                                               for p in settings.providers
                                               if (settings.providers[p] or {}).get("key_env")
                                               and p not in providers)})

    # ------------------------------------------------------------------ session (sign in as a profile)
    @app.get("/api/v1/session")
    def get_session():
        return jsonify({"user": g.profile})

    @app.post("/api/v1/session")
    def sign_in():
        body = _body()
        name = " ".join(str(body.get("name") or "").split())
        if not name or len(name) > 60:
            raise ApiError(400, "invalid_name", "Enter your name (up to 60 characters).")
        if body.get("use_env_token"):
            token = settings.github_token
            if not token:
                raise ApiError(400, "no_env_token", "There is no GITHUB_TOKEN in the server's .env file.")
        else:
            token = str(body.get("token") or "").strip()
            if not _TOKEN_RE.match(token):
                raise ApiError(400, "invalid_token", "That does not look like a GitHub token. Paste a personal access "
                                                     "token (it usually starts with ghp_ or github_pat_).")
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
        try:
            sealed = vault.encrypt(token)
        except VaultError as exc:
            raise ApiError(500, "vault_unavailable", str(exc))
        profile = store.save_profile(name, user["login"], user["avatar_url"], fingerprint(token), sealed)
        remember_client(profile["id"], token, client)
        session.clear()
        session["profile_id"] = profile["id"]
        return jsonify({"user": profile})

    @app.post("/api/v1/session/resume")
    def resume_session():
        pid = _body().get("profile_id")
        if not isinstance(pid, int) or isinstance(pid, bool):
            raise ApiError(400, "invalid_profile", "profile_id must be a number.")
        profile = store.get_profile(pid)
        if profile is None:
            raise ApiError(404, "profile_not_found", "That profile no longer exists. Create a new one.")
        try:
            client_for(pid).get_user()
        except GitHubError as exc:
            if exc.status == 401:
                raise ApiError(409, "token_expired", f"GitHub no longer accepts the saved token for {profile['name']}. "
                                                     "Enter a new token to continue.")
            raise
        store.touch_profile(pid)
        session.clear()
        session["profile_id"] = pid
        return jsonify({"user": store.get_profile(pid)})

    @app.delete("/api/v1/session")
    def sign_out():
        session.clear()
        return "", 204

    @app.get("/api/v1/profiles")
    def list_profiles():
        return jsonify({"profiles": store.list_profiles(), "env_token_available": bool(settings.github_token),
                        "token_storage": vault.name})

    @app.delete("/api/v1/profiles/<int:pid>")
    def forget_profile(pid: int):
        if not store.delete_profile(pid):
            raise ApiError(404, "profile_not_found", "That profile no longer exists.")
        with clients_lock:
            clients.pop(pid, None)
        if session.get("profile_id") == pid:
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
        key = (name.lower(), info.get("pushed_at") or "")
        with brief_lock:
            cached = briefs.get(key)
        if cached:
            brief = cached
        else:
            brief = {"text": fallback_brief(readme or "", []), "source": "readme_excerpt",
                     "pending": worker_client is not None,
                     "about": readme_about(readme, info["description"]), "areas": []}
        return jsonify({
            "full_name": name, "description": info["description"], "html_url": info["html_url"],
            "private": info["private"], "language": info["language"], "default_branch": branch,
            "last_commit_date": last_commit, "open_pr_count": len(pulls), "saved": saved is not None,
            "rules_status": rules["status"], "rules_message": rules["message"], "rules_errors": rules["errors"],
            "rules_warnings": rules["warnings"], "rules_count": len(rules["ruleset"].rules) if rules["ruleset"] else 0,
            "rules": rules_payload(rules["ruleset"]), "brief": brief, "llm_ready": llm_client is not None,
        })

    @app.get("/api/v1/repos/<owner>/<repo>/brief")
    def repo_brief(owner: str, repo: str):
        name = _repo_name(owner, repo)
        info = gh().get_repo(name)
        name = info["full_name"] or name
        key = (name.lower(), info.get("pushed_at") or "")
        with brief_lock:
            if key in briefs:
                return jsonify(briefs[key])
        readme = _read_first(gh(), name, README_NAMES, info["default_branch"])
        try:
            tree, _ = gh().get_tree(name, info["default_branch"])
        except GitHubError:
            tree = []
        note = ""
        try:
            text, source, _ = build_brief(worker_client, name, readme, tree)
        except LLMError as exc:
            text, source, _ = build_brief(None, name, readme, tree)
            note = f"AI brief unavailable: {describe(exc.code)['title'].lower()}."
        payload = {"text": text, "source": source, "pending": False, "note": note}
        sections = brief_sections(text) if source == "llm" else {"about": "", "areas": []}
        payload.update(sections, about=sections["about"] or readme_about(readme, info["description"]))
        if source == "llm":
            with brief_lock:
                briefs[key] = payload
        return jsonify(payload)

    @app.get("/api/v1/repos/<owner>/<repo>/branches")
    def branches(owner: str, repo: str):
        name = _repo_name(owner, repo)
        return jsonify({"branches": gh().list_branches(name)})

    @app.get("/api/v1/repos/<owner>/<repo>/pulls")
    def pulls(owner: str, repo: str):
        name = _repo_name(owner, repo)
        open_pulls = gh().list_open_pulls(name)
        latest = store.latest_reviews_by_pr(name)
        dismissed = store.dismissals(name)
        running = jobs.active_numbers(name)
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
        latest = store.latest_review(name, number)
        latest_info = None
        if latest:
            verdict = verdict_of(latest["result"], store.dismissals(name))
            latest_info = {"id": latest["id"], "head_sha": latest["head_sha"], "created_at": latest["created_at"],
                           "stale": latest["head_sha"] != pull["head_sha"],
                           "verdict": verdict["code"], "verdict_label": verdict["label"]}
        return jsonify({"repo": name, "pull": pull, "facts": change_facts(files, commits),
                        "latest_review": latest_info, "active_job": jobs.active(name, number),
                        "llm_ready": llm_client is not None})

    @app.post("/api/v1/repos/<owner>/<repo>/pulls/<int:number>/review")
    def start_review(owner: str, repo: str, number: int):
        name = _repo_name(owner, repo)
        force = bool(_body().get("force", False))
        job = jobs.submit(name, number, force=force,
                          deps=Deps(gh=gh(), llm=llm_client, store=store, settings=settings, workers=worker_client))
        return jsonify({"job_id": job.id, "status": job.status}), 202

    # ------------------------------------------------------------------ jobs and reviews
    @app.get("/api/v1/jobs/<job_id>")
    def job_status(job_id: str):
        snap = jobs.get(job_id)
        if snap is None:
            raise ApiError(404, "job_not_found", "That job does not exist (jobs are kept in memory until restart).")
        return jsonify(snap)

    @app.post("/api/v1/jobs/<job_id>/cancel")
    def cancel_job(job_id: str):
        snap = jobs.cancel(job_id)
        if snap is None:
            raise ApiError(404, "job_not_found", "That job does not exist (jobs are kept in memory until restart).")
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
        store.add_dismissal(row["repo"], finding["rule_id"], finding["path"], finding["quote_hash"], reason)
        return jsonify(review_payload(row, check_stale=False))

    @app.post("/api/v1/reviews/<int:review_id>/findings/undismiss")
    def undismiss(review_id: int):
        row = get_review_row(review_id)
        finding = find_finding(row, str(_body().get("fingerprint") or ""))
        store.remove_dismissal(row["repo"], finding["rule_id"], finding["quote_hash"])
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
        return jsonify(store.add_decision(review_id, choice, comment)), 201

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
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: https://avatars.githubusercontent.com; "
            "style-src 'self'; script-src 'self'; connect-src 'self'")
        return response

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    enable_system_certificates()
    settings = load_settings()
    for note in settings.messages():
        log.warning(note)
    if settings.llm_ready:
        log.info("AI master models: %s", ", ".join(m.label for m in settings.ready_master) or "(workers stand in)")
        log.info("AI worker models: %s (up to %d in parallel)",
                 ", ".join(m.label for m in settings.ready_workers) or "(master stands in)",
                 settings.max_parallel_workers)
    else:
        log.info("AI: not configured (AI summaries and AI rule checks will be skipped)")
    app = create_app(settings)
    log.info("PRAgent running at http://%s:%d (sign in there with your name and a GitHub token)",
             settings.host, settings.port)
    app.run(host=settings.host, port=settings.port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
