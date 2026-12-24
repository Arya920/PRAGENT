"""All GitHub REST v3 calls. Deterministic; never logs or returns the token."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

API = "https://api.github.com"
FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubError(Exception):
    def __init__(self, status: int, code: str, message: str, reset_at: Optional[datetime] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.reset_at = reset_at


@dataclass
class PRSnapshot:
    pull: Dict[str, Any]
    files: List[Dict[str, Any]]
    head_sha: str
    notes: List[str] = field(default_factory=list)


def validate_full_name(full_name: str) -> str:
    name = (full_name or "").strip().strip("/")
    if name.lower().startswith("https://github.com/"):
        name = name[len("https://github.com/"):].strip("/")
    if name.endswith(".git"):
        name = name[:-4]
    if not FULL_NAME_RE.match(name):
        raise GitHubError(400, "invalid_repo_name", "Use the form owner/repo, for example octocat/hello-world.")
    return name


def _normalize_pull(p: Dict[str, Any]) -> Dict[str, Any]:
    head = p.get("head") or {}
    base = p.get("base") or {}
    return {
        "number": p.get("number"),
        "title": p.get("title") or "",
        "body": p.get("body") or "",
        "author": (p.get("user") or {}).get("login") or "unknown",
        "state": p.get("state"),
        "draft": bool(p.get("draft")),
        "html_url": p.get("html_url"),
        "head_ref": head.get("ref"),
        "head_sha": head.get("sha"),
        "head_repo": ((head.get("repo") or {}).get("full_name")),
        "base_ref": base.get("ref"),
        "base_sha": base.get("sha"),
        "created_at": p.get("created_at"),
        "updated_at": p.get("updated_at"),
        "additions": p.get("additions"),
        "deletions": p.get("deletions"),
        "changed_files": p.get("changed_files"),
        "commits": p.get("commits"),
        "labels": [lbl.get("name") for lbl in p.get("labels") or [] if isinstance(lbl, dict)],
    }


def _normalize_file(f: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "path": f.get("filename"),
        "status": f.get("status"),
        "previous_path": f.get("previous_filename"),
        "additions": f.get("additions", 0),
        "deletions": f.get("deletions", 0),
        "changes": f.get("changes", 0),
        "patch": f.get("patch"),
        "blob_url": f.get("blob_url"),
    }


class GitHubClient:
    def __init__(self, token: Optional[str] = None, session: Any = None, timeout: float = 20.0, api: str = API):
        self._token = token
        self.session = session or requests.Session()
        self.timeout = timeout
        self.api = api.rstrip("/")
        self._etags: Dict[str, Tuple[str, Any]] = {}
        self._immutable: Dict[str, Any] = {}
        self._lock = threading.Lock()
        self.rate: Dict[str, Any] = {}

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    # ------------------------------------------------------------------ transport
    def _headers(self, accept: str) -> Dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "PRAgent/1.0",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _request(self, url: str, params: Optional[Dict[str, Any]] = None, accept: str = "application/vnd.github+json",
                 allow_404: bool = False):
        cache_key = url + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params or {})) + "|" + accept
        headers = self._headers(accept)
        with self._lock:
            cached = self._etags.get(cache_key)
        if cached:
            headers["If-None-Match"] = cached[0]
        try:
            resp = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
        except requests.exceptions.Timeout:
            raise GitHubError(504, "github_timeout", "GitHub did not respond in time. Try again.")
        except requests.exceptions.RequestException as exc:
            raise GitHubError(502, "github_unreachable",
                              f"Could not reach GitHub ({type(exc).__name__}). Check the network or proxy.")
        self._record_rate(resp)
        if resp.status_code == 304 and cached:
            return cached[1], resp
        if resp.status_code == 404 and allow_404:
            return None, resp
        if resp.status_code >= 400:
            raise self._error(resp)
        body = resp.json() if "json" in accept and "raw" not in accept else resp.content
        etag = resp.headers.get("ETag")
        if etag:
            with self._lock:
                self._etags[cache_key] = (etag, body)
        return body, resp

    def _record_rate(self, resp) -> None:
        remaining = resp.headers.get("X-RateLimit-Remaining")
        if remaining is not None:
            self.rate = {
                "limit": resp.headers.get("X-RateLimit-Limit"),
                "remaining": remaining,
                "reset": resp.headers.get("X-RateLimit-Reset"),
            }

    def _error(self, resp) -> GitHubError:
        try:
            gh_message = (resp.json() or {}).get("message", "")
        except ValueError:
            gh_message = ""
        status = resp.status_code
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if status == 403 and "html" in content_type:
            return GitHubError(403, "proxy_blocked",
                               "A network proxy blocked this GitHub request (it returned an HTML page instead of "
                               "GitHub's API response). Your corporate proxy may filter some file downloads.")
        remaining = resp.headers.get("X-RateLimit-Remaining")
        if status in (403, 429) and (remaining == "0" or "rate limit" in gh_message.lower()):
            reset_at = None
            reset = resp.headers.get("X-RateLimit-Reset")
            if reset and reset.isdigit():
                reset_at = datetime.fromtimestamp(int(reset))
            when = reset_at.strftime("%H:%M") if reset_at else "later"
            hint = "" if self._token else " Sign in with a GitHub token for a much higher limit."
            return GitHubError(429, "github_rate_limited",
                               f"GitHub API rate limit reached. It resets at {when} (local time).{hint}", reset_at)
        if status == 401:
            return GitHubError(401, "github_unauthorized",
                               "GitHub rejected the token (401). It may be expired or revoked. Sign out and sign in "
                               "again with a new token.")
        if status == 403:
            return GitHubError(403, "github_forbidden",
                               "GitHub refused access (403). The token may lack read access to 'Contents' or "
                               "'Pull requests' for this repository.")
        if status == 404:
            return GitHubError(404, "github_not_found",
                               "Not found on GitHub (404). Check the repository name, or that the token can see it.")
        detail = f": {gh_message[:200]}" if gh_message else ""
        return GitHubError(502, "github_error", f"GitHub returned HTTP {status}{detail}")

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None, allow_404: bool = False):
        body, _ = self._request(f"{self.api}{path}", params=params, allow_404=allow_404)
        return body

    def _paginate(self, path: str, params: Optional[Dict[str, Any]] = None, max_pages: int = 30) -> List[Any]:
        items: List[Any] = []
        url: Optional[str] = f"{self.api}{path}"
        query = dict(params or {})
        query.setdefault("per_page", 100)
        pages = 0
        while url and pages < max_pages:
            body, resp = self._request(url, params=query)
            items.extend(body or [])
            pages += 1
            match = _LINK_NEXT_RE.search(resp.headers.get("Link", "") or "")
            url = match.group(1) if match else None
            query = None  # the next link already carries the query string
        return items

    # ------------------------------------------------------------------ account
    def get_user(self) -> Dict[str, Any]:
        """The account that owns the token (used to validate a token at sign-in)."""
        if not self._token:
            raise GitHubError(401, "github_token_missing", "A GitHub token is required.")
        u = self._get("/user") or {}
        return {"login": u.get("login") or "", "name": u.get("name") or "", "avatar_url": u.get("avatar_url") or ""}

    # ------------------------------------------------------------------ repository
    def get_repo(self, full_name: str) -> Dict[str, Any]:
        r = self._get(f"/repos/{full_name}")
        return {
            "full_name": r.get("full_name"),
            "description": r.get("description") or "",
            "default_branch": r.get("default_branch"),
            "private": bool(r.get("private")),
            "html_url": r.get("html_url"),
            "pushed_at": r.get("pushed_at"),
            "language": r.get("language"),
        }

    def list_branches(self, full_name: str) -> List[Dict[str, Any]]:
        return [
            {"name": b.get("name"), "sha": (b.get("commit") or {}).get("sha"), "protected": bool(b.get("protected"))}
            for b in self._paginate(f"/repos/{full_name}/branches")
        ]

    def list_open_pulls(self, full_name: str) -> List[Dict[str, Any]]:
        pulls = self._paginate(f"/repos/{full_name}/pulls", {"state": "open", "sort": "updated", "direction": "desc"})
        return [_normalize_pull(p) for p in pulls]

    def last_commit_date(self, full_name: str, ref: str) -> Optional[str]:
        commits = self._get(f"/repos/{full_name}/commits", {"sha": ref, "per_page": 1})
        if commits:
            return ((commits[0].get("commit") or {}).get("committer") or {}).get("date")
        return None

    def list_accessible_repos(self) -> List[Dict[str, Any]]:
        if not self._token:
            raise GitHubError(401, "github_token_missing",
                              "Listing your repositories needs a GitHub token. Sign in with one, or browse an "
                              "owner's public repositories instead.")
        repos = self._paginate("/user/repos", {"sort": "updated", "affiliation": "owner,collaborator,organization_member"},
                               max_pages=5)
        return [self._repo_summary(r) for r in repos]

    def list_owner_repos(self, owner: str) -> List[Dict[str, Any]]:
        if not re.match(r"^[A-Za-z0-9_.-]+$", owner or ""):
            raise GitHubError(400, "invalid_owner", "Owner must be a GitHub user or organization name.")
        repos = self._paginate(f"/users/{owner}/repos", {"sort": "updated", "type": "owner"}, max_pages=3)
        return [self._repo_summary(r) for r in repos]

    @staticmethod
    def _repo_summary(r: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "full_name": r.get("full_name"),
            "description": r.get("description") or "",
            "private": bool(r.get("private")),
            "updated_at": r.get("pushed_at") or r.get("updated_at"),
            "language": r.get("language"),
            "html_url": r.get("html_url"),
            "archived": bool(r.get("archived")),
        }

    # ------------------------------------------------------------------ pull requests
    def get_pull(self, full_name: str, number: int) -> Dict[str, Any]:
        return _normalize_pull(self._get(f"/repos/{full_name}/pulls/{int(number)}"))

    def list_pull_files(self, full_name: str, number: int) -> List[Dict[str, Any]]:
        return [_normalize_file(f) for f in self._paginate(f"/repos/{full_name}/pulls/{int(number)}/files")]

    def list_pull_commits(self, full_name: str, number: int) -> List[Dict[str, Any]]:
        out = []
        for c in self._paginate(f"/repos/{full_name}/pulls/{int(number)}/commits", max_pages=3):
            commit = c.get("commit") or {}
            out.append({
                "sha": c.get("sha"),
                "message": (commit.get("message") or "").split("\n", 1)[0][:200],
                "author": ((c.get("author") or {}).get("login") or (commit.get("author") or {}).get("name") or ""),
                "date": (commit.get("author") or {}).get("date"),
            })
        return out

    def fetch_pr_snapshot(self, full_name: str, number: int) -> PRSnapshot:
        """PR details and changed files pinned to one head SHA (re-read once if it moved)."""
        notes: List[str] = []
        for attempt in range(2):
            before = self.get_pull(full_name, number)
            files = self.list_pull_files(full_name, number)
            after = self.get_pull(full_name, number)
            if before["head_sha"] == after["head_sha"]:
                return PRSnapshot(pull=after, files=files, head_sha=after["head_sha"], notes=notes)
            notes.append("The PR head changed while it was being read; retried.")
        raise GitHubError(409, "pr_head_moving",
                          "The pull request is being updated right now (its head commit changed twice while "
                          "reading it). Wait a moment and run the review again.")

    def merge_base(self, full_name: str, base: str, head: str) -> str:
        data = self._get(f"/repos/{full_name}/compare/{quote(base, safe='')}...{quote(head, safe='')}",
                         {"per_page": 1})
        sha = ((data or {}).get("merge_base_commit") or {}).get("sha")
        if not sha:
            raise GitHubError(502, "github_no_merge_base", "GitHub did not return a merge base for this PR.")
        return sha

    # ------------------------------------------------------------------ contents
    def get_file(self, full_name: str, path: str, ref: str) -> Optional[str]:
        """File text at a ref, or None if it does not exist there."""
        is_sha = bool(re.fullmatch(r"[0-9a-f]{40}", ref or ""))
        key = f"{full_name}@{ref}:{path}"
        if is_sha and key in self._immutable:
            return self._immutable[key]
        body, _ = self._request(
            f"{self.api}/repos/{full_name}/contents/{quote(path)}",
            params={"ref": ref},
            accept="application/vnd.github.raw+json",
            allow_404=True,
        )
        text = None if body is None else body.decode("utf-8", errors="replace")
        if is_sha:
            with self._lock:
                self._immutable[key] = text
        return text

    def get_tree(self, full_name: str, ref: str) -> Tuple[List[Dict[str, Any]], bool]:
        data = self._get(f"/repos/{full_name}/git/trees/{quote(ref, safe='')}", {"recursive": "1"})
        entries = [
            {"path": e.get("path"), "size": e.get("size") or 0}
            for e in (data or {}).get("tree", [])
            if e.get("type") == "blob"
        ]
        return entries, bool((data or {}).get("truncated"))
