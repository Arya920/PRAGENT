import pytest

from pragent.github_client import GitHubClient, GitHubError, validate_full_name
from tests.fixtures.record_github import REPO, FakeResponse, ReplaySession

PR1_HEAD = "a8692b431e9ababa83816cc932a29eaffaf86805"
PR1_MERGE_BASE = "a5a29e2caea8b5e456d16148c7408840fc0b041b"
API = "https://api.github.com"


def client(**overrides):
    session = ReplaySession()
    session.overrides.update(overrides)
    return GitHubClient(session=session), session


def test_replay_pr_snapshot_and_merge_base():
    gh, _ = client()
    snap = gh.fetch_pr_snapshot(REPO, 1)
    assert snap.head_sha == PR1_HEAD
    assert [f["path"] for f in snap.files] == ["backend/app.py"]
    assert snap.pull["base_ref"] == "main" and snap.pull["author"]
    assert gh.merge_base(REPO, "main", PR1_HEAD) == PR1_MERGE_BASE
    assert sorted(p["number"] for p in gh.list_open_pulls(REPO)) == [1, 2]


def test_pagination_follows_link_header():
    page1 = f"{API}/repos/o/r/branches?per_page=100"
    page2 = f"{API}/repos/o/r/branches?per_page=100&page=2"
    gh, _ = client(**{
        page1: FakeResponse(200, [{"name": "main", "commit": {"sha": "a"}}], headers={"Link": f'<{page2}>; rel="next"'}),
        page2: FakeResponse(200, [{"name": "dev", "commit": {"sha": "b"}}]),
    })
    assert [b["name"] for b in gh.list_branches("o/r")] == ["main", "dev"]


def _pull(sha):
    return FakeResponse(200, {"number": 5, "head": {"sha": sha, "ref": "f"}, "base": {"ref": "main"}})


def test_snapshot_rereads_when_head_moves_once():
    heads = iter(["1" * 40, "2" * 40, "2" * 40, "2" * 40])
    gh, _ = client(**{f"{API}/repos/o/r/pulls/5": lambda key: _pull(next(heads)),
                      f"{API}/repos/o/r/pulls/5/files?per_page=100": FakeResponse(200, [])})
    snap = gh.fetch_pr_snapshot("o/r", 5)
    assert snap.head_sha == "2" * 40
    assert snap.notes


def test_snapshot_fails_clearly_when_head_keeps_moving():
    counter = iter(range(100))
    gh, _ = client(**{f"{API}/repos/o/r/pulls/5": lambda key: _pull(f"{next(counter):040d}"),
                      f"{API}/repos/o/r/pulls/5/files?per_page=100": FakeResponse(200, [])})
    with pytest.raises(GitHubError) as err:
        gh.fetch_pr_snapshot("o/r", 5)
    assert err.value.code == "pr_head_moving"


@pytest.mark.parametrize("response, code, status", [
    (FakeResponse(403, text="<html>blocked</html>", headers={"Content-Type": "text/html"}), "proxy_blocked", 403),
    (FakeResponse(403, {"message": "API rate limit exceeded"}, headers={"X-RateLimit-Remaining": "0",
                                                                        "X-RateLimit-Reset": "1700000000"}),
     "github_rate_limited", 429),
    (FakeResponse(401, {"message": "Bad credentials"}), "github_unauthorized", 401),
    (FakeResponse(404, {"message": "Not Found"}), "github_not_found", 404),
])
def test_errors_are_explained(response, code, status):
    gh, _ = client(**{f"{API}/repos/o/r": response})
    with pytest.raises(GitHubError) as err:
        gh.get_repo("o/r")
    assert (err.value.code, err.value.status) == (code, status)
    assert err.value.message


def test_get_file_missing_returns_none_and_sha_reads_are_cached():
    gh, session = client()
    assert gh.get_file(REPO, "nope.txt", PR1_HEAD) is None
    gh.get_file(REPO, "nope.txt", PR1_HEAD)
    assert sum(1 for c in session.calls if "nope.txt" in c) == 1
    assert isinstance(gh.get_file(REPO, "README.md", "main"), str)


@pytest.mark.parametrize("raw, expected", [
    ("Arya920/ticketdesk", "Arya920/ticketdesk"),
    (" https://github.com/Arya920/ticketdesk.git ", "Arya920/ticketdesk"),
])
def test_validate_full_name_accepts(raw, expected):
    assert validate_full_name(raw) == expected


@pytest.mark.parametrize("raw", ["", "justone", "a/b/c", "../etc/passwd", "o/r?x=1"])
def test_validate_full_name_rejects(raw):
    with pytest.raises(GitHubError):
        validate_full_name(raw)
