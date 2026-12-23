"""Recorded GitHub responses for offline tests.

`RecordingSession` captures real API responses; `ReplaySession` serves them back without network.
Re-record with:  python -m tests.fixtures.record_github
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode

FIXTURE_FILE = Path(__file__).resolve().parent / "ticketdesk_github.json"
REPO = "Arya920/ticketdesk"


def request_key(url: str, params: Optional[Dict[str, Any]]) -> str:
    if params:
        return url + "?" + urlencode(sorted((k, str(v)) for k, v in params.items()))
    return url


class FakeResponse:
    def __init__(self, status_code: int, body: Any = None, headers: Optional[Dict[str, str]] = None,
                 text: Optional[str] = None):
        self.status_code = status_code
        self.headers = dict(headers or {})
        if text is None:
            text = "" if body is None else json.dumps(body)
        self.text = text
        self.content = text.encode("utf-8")
        self.ok = status_code < 400

    def json(self):
        return json.loads(self.text) if self.text else None


class ReplaySession:
    """Serves recorded responses; unknown URLs return 404. Records every request for assertions."""

    def __init__(self, recordings: Optional[Dict[str, Dict[str, Any]]] = None):
        self.recordings = dict(recordings if recordings is not None else load_recordings())
        self.calls = []
        self.overrides: Dict[str, Any] = {}

    def get(self, url, params=None, headers=None, timeout=None):
        key = request_key(url, params)
        self.calls.append(key)
        if key in self.overrides:
            value = self.overrides[key]
            return value(key) if callable(value) else value
        rec = self.recordings.get(key)
        if rec is None:
            return FakeResponse(404, {"message": "Not Found"})
        return FakeResponse(rec["status"], headers=rec.get("headers"), text=rec["text"])


def load_recordings() -> Dict[str, Dict[str, Any]]:
    return json.loads(FIXTURE_FILE.read_text(encoding="utf-8"))


class RecordingSession:
    def __init__(self):
        import requests

        self._session = requests.Session()
        self.recordings: Dict[str, Dict[str, Any]] = {}

    def get(self, url, params=None, headers=None, timeout=None):
        headers = {k: v for k, v in (headers or {}).items() if k != "If-None-Match"}
        resp = self._session.get(url, params=params, headers=headers, timeout=timeout)
        kept = {k: v for k, v in resp.headers.items() if k in ("Link", "Content-Type")}
        self.recordings[request_key(url, params)] = {"status": resp.status_code, "headers": kept, "text": resp.text}
        return resp


def record() -> None:
    from pragent.config import enable_system_certificates
    from pragent.github_client import GitHubClient, GitHubError

    enable_system_certificates()
    session = RecordingSession()
    gh = GitHubClient(token=None, session=session)
    repo = gh.get_repo(REPO)
    branch = repo["default_branch"]
    gh.list_branches(REPO)
    gh.list_open_pulls(REPO)
    gh.last_commit_date(REPO, branch)
    gh.get_tree(REPO, branch)
    gh.list_owner_repos(REPO.split("/")[0])
    for path in ("RULES.yaml", "README.md"):
        gh.get_file(REPO, path, branch)
    for number in (1, 2):
        snap = gh.fetch_pr_snapshot(REPO, number)
        gh.list_pull_commits(REPO, number)
        base = gh.merge_base(REPO, snap.pull["base_ref"], snap.head_sha)
        for f in snap.files:
            for path, ref in ((f["path"], snap.head_sha), (f["previous_path"] or f["path"], base)):
                try:
                    gh.get_file(REPO, path, ref)
                except GitHubError as exc:
                    print(f"skipped {path}@{ref[:7]}: {exc.code}")
    # Never keep proxy block pages; tests synthesize those file contents from the patches instead.
    kept = {k: v for k, v in session.recordings.items()
            if not (v["status"] == 403 and "html" in (v["headers"].get("Content-Type") or "").lower())}
    FIXTURE_FILE.write_text(json.dumps(kept, indent=1, sort_keys=True), encoding="utf-8")
    print(f"Recorded {len(kept)} responses to {FIXTURE_FILE}")


if __name__ == "__main__":
    record()
