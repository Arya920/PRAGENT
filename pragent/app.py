"""Flask app: JSON API under /api/v1 and the static single-page frontend. Run: python -m pragent.app"""

from __future__ import annotations

import logging
import mimetypes
import threading
from typing import Any, Dict, List, Optional, Tuple

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from . import __version__
from .brief import build_brief, fallback_brief
from .config import ROOT, Settings, enable_system_certificates, load_settings
from .github_client import GitHubClient, GitHubError, validate_full_name
from .jobs import JobManager
from .llm import LLMClient, LLMError, build_llm
from .pipeline import README_NAMES, Deps, _read_first
from .rules import RuleSet, RulesError, parse_rules
from .store import Store
from .summary import change_facts
from .verdict import finalize

log = logging.getLogger("pragent.app")
STATIC_DIR = ROOT / "static"
DECISIONS = ("approve", "request_changes", "comment")
_AUTO = object()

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


def create_app(settings: Optional[Settings] = None, github: Optional[GitHubClient] = None, llm: Any = _AUTO,
               store: Optional[Store] = None, start_jobs: bool = True) -> Flask:
    settings = settings or load_settings()
    store = store or Store(settings.db_path)
    gh = github or GitHubClient(token=settings.github_token)
    llm_client: Optional[LLMClient] = build_llm(settings, cache=store) if llm is _AUTO else llm
    deps = Deps(gh=gh, llm=llm_client, store=store, settings=settings)
    jobs = JobManager(lambda: deps, start=start_jobs)
    briefs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    brief_lock = threading.Lock()

    app = Flask(__name__, static_folder=None)
    app.json.sort_keys = False
    app.config.update(PRAGENT_DEPS=deps, PRAGENT_JOBS=jobs)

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

    # ------------------------------------------------------------------ helpers
    def load_rules(repo: str, ref: str) -> Dict[str, Any]:
        text = _read_first(gh, repo, ("RULES.yaml",), ref)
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
        return [dict(r.to_dict(), mode="deterministic" if r.deterministic else "LLM-judged")
                for r in (ruleset.rules if ruleset else [])]

    def review_payload(row: Dict[str, Any], check_stale: bool = True) -> Dict[str, Any]:
        result = finalize(row["result"], store.dismissals(row["repo"]))
        result.pop("all_findings", None)
        current_head, stale = None, None
        if check_stale:
            try:
                current_head = gh.get_pull(row["repo"], row["pr_number"])["head_sha"]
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
        status["github_rate"] = dict(gh.rate)
        status["llm_active"] = llm_client is not None
        return jsonify(status)

    # ------------------------------------------------------------------ GitHub discovery (repo picker)
    @app.get("/api/v1/github/repos")
    def github_repos():
        owner = (request.args.get("owner") or "").strip()
        repos = gh.list_owner_repos(owner) if owner else gh.list_accessible_repos()
        saved = {r["full_name"].lower() for r in store.list_repos()}
        for r in repos:
            r["saved"] = (r["full_name"] or "").lower() in saved
        return jsonify({"owner": owner or None, "repos": repos})

    # ------------------------------------------------------------------ saved repositories
    @app.get("/api/v1/repos")
    def list_repos():
        return jsonify({"repos": store.list_repos()})

    @app.post("/api/v1/repos")
    def add_repo():
        full_name = validate_full_name(str(_body().get("full_name") or ""))
        info = gh.get_repo(full_name)
        full_name = info["full_name"] or full_name
        rules = load_rules(full_name, info["default_branch"])
        count = len(rules["ruleset"].rules) if rules["ruleset"] else 0
        store.upsert_repo(full_name, rules["status"], rules["message"], info["default_branch"] or "",
                          info["description"], count)
        return jsonify({"repo": store.get_repo(full_name), "message": rules["message"],
                        "rules_errors": rules["errors"], "rules_warnings": rules["warnings"]}), 201

    @app.delete("/api/v1/repos/<owner>/<repo>")
    def remove_repo(owner: str, repo: str):
        name = _repo_name(owner, repo)
        if not store.remove_repo(name):
            raise ApiError(404, "repo_not_saved", f"{name} is not in your saved repositories.")
        return "", 204

    @app.get("/api/v1/repos/<owner>/<repo>/overview")
    def overview(owner: str, repo: str):
        name = _repo_name(owner, repo)
        info = gh.get_repo(name)
        name = info["full_name"] or name
        branch = info["default_branch"]
        rules = load_rules(name, branch)
        readme = _read_first(gh, name, README_NAMES, branch)
        try:
            last_commit = gh.last_commit_date(name, branch)
        except GitHubError:
            last_commit = None
        pulls = gh.list_open_pulls(name)
        saved = store.get_repo(name)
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
                     "pending": llm_client is not None}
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
        info = gh.get_repo(name)
        name = info["full_name"] or name
        key = (name.lower(), info.get("pushed_at") or "")
        with brief_lock:
            if key in briefs:
                return jsonify(briefs[key])
        readme = _read_first(gh, name, README_NAMES, info["default_branch"])
        try:
            tree, _ = gh.get_tree(name, info["default_branch"])
        except GitHubError:
            tree = []
        note = ""
        try:
            text, source, _ = build_brief(llm_client, name, readme, tree)
        except LLMError as exc:
            text, source, _ = build_brief(None, name, readme, tree)
            note = f"AI brief unavailable: {exc.message}"
        payload = {"text": text, "source": source, "pending": False, "note": note}
        if source == "llm":
            with brief_lock:
                briefs[key] = payload
        return jsonify(payload)

    @app.get("/api/v1/repos/<owner>/<repo>/branches")
    def branches(owner: str, repo: str):
        name = _repo_name(owner, repo)
        return jsonify({"branches": gh.list_branches(name)})

    @app.get("/api/v1/repos/<owner>/<repo>/pulls")
    def pulls(owner: str, repo: str):
        name = _repo_name(owner, repo)
        open_pulls = gh.list_open_pulls(name)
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
        pull = gh.get_pull(name, number)
        files = gh.list_pull_files(name, number)
        try:
            commits = gh.list_pull_commits(name, number)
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
        job = jobs.submit(name, number, force=force)
        return jsonify({"job_id": job.id, "status": job.status}), 202

    # ------------------------------------------------------------------ jobs and reviews
    @app.get("/api/v1/jobs/<job_id>")
    def job_status(job_id: str):
        snap = jobs.get(job_id)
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
    llm_state = (f"{settings.llm_provider} / {settings.llm_model}" if settings.llm_ready
                 else "not configured (AI summaries and LLM-judged rules will be skipped)")
    log.info("LLM: %s", llm_state)
    app = create_app(settings)
    log.info("PRAgent running at http://%s:%d", settings.host, settings.port)
    app.run(host=settings.host, port=settings.port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
