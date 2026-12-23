import pytest

from pragent.app import create_app
from pragent.store import Store
from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm

BASE = "/api/v1/repos/Arya920/ticketdesk"


@pytest.fixture
def app(settings, tmp_path):
    app = create_app(settings, github=replay_github(spec_rules=True), llm=ticketdesk_llm(),
                     store=Store(tmp_path / "api.db"), start_jobs=True)
    yield app
    app.config["PRAGENT_JOBS"].stop()


@pytest.fixture
def client(app):
    return app.test_client()


def run_review(app, client, number, force=False):
    res = client.post(f"{BASE}/pulls/{number}/review", json={"force": force})
    assert res.status_code == 202
    job = app.config["PRAGENT_JOBS"].wait(res.json["job_id"], timeout=30)
    assert job["status"] == "done", job
    return job


def test_health_config_and_error_shape(client):
    assert client.get("/api/v1/health").json["status"] == "ok"
    config = client.get("/api/v1/config").json
    assert config["github_token_present"] is False and config["llm_active"] is True
    assert "api_key" not in str({k: v for k, v in config["llm"].items() if k != "api_key_env"
                                 and k != "api_key_present"})
    missing = client.get("/api/v1/nope")
    assert missing.status_code == 404 and missing.json["error"]["code"] == "not_found"


def test_add_list_remove_repo(client):
    bad = client.post("/api/v1/repos", json={"full_name": "not a repo"})
    assert bad.status_code == 400 and bad.json["error"]["code"] == "invalid_repo_name"
    unknown = client.post("/api/v1/repos", json={"full_name": "nobody/nothing"})
    assert unknown.status_code == 404 and unknown.json["error"]["code"] == "github_not_found"
    added = client.post("/api/v1/repos", json={"full_name": "https://github.com/Arya920/ticketdesk"})
    assert added.status_code == 201
    assert (added.json["repo"]["status"], added.json["repo"]["rules_count"]) == ("ok", 10)
    assert [r["full_name"] for r in client.get("/api/v1/repos").json["repos"]] == ["Arya920/ticketdesk"]
    picker = client.get("/api/v1/github/repos?owner=Arya920").json["repos"]
    assert any(r["full_name"] == "Arya920/ticketdesk" and r["saved"] for r in picker)
    assert client.delete(BASE).status_code == 204
    assert client.delete(BASE).json["error"]["code"] == "repo_not_saved"


def test_overview_pulls_and_pull_detail(client):
    overview = client.get(f"{BASE}/overview").json
    assert overview["open_pr_count"] == 2 and overview["rules_count"] == 10
    modes = {r["id"]: r["mode"] for r in overview["rules"]}
    assert modes["OBS-001"] == "deterministic" and modes["SEC-003"] == "LLM-judged"
    assert overview["brief"]["pending"] is True
    assert client.get(f"{BASE}/brief").json["source"] == "llm"
    assert client.get(f"{BASE}/branches").json["branches"]
    pulls = client.get(f"{BASE}/pulls").json["pulls"]
    assert {p["number"]: p["review_status"] for p in pulls} == {1: "not_reviewed", 2: "not_reviewed"}
    detail = client.get(f"{BASE}/pulls/2").json
    assert detail["facts"]["files_changed"] == 3 and detail["latest_review"] is None


def test_review_dismiss_decision_flow(app, client):
    job = run_review(app, client, 1)
    assert [s["status"] for s in job["steps"]] == ["done"] * 9 and job["partial"]["summary"]
    review = client.get(f"/api/v1/reviews/{job['review_id']}").json
    assert review["verdict"]["code"] == "changes_requested" and review["stale"] is False
    assert "all_findings" not in review and len(review["findings"]) == 4
    assert "SEC-003" in review["comment"]
    pulls = {p["number"]: p for p in client.get(f"{BASE}/pulls").json["pulls"]}
    assert pulls[1]["review_status"] == "reviewed" and pulls[1]["review"]["verdict"] == "changes_requested"

    sec = next(f for f in review["findings"] if f["rule_id"] == "SEC-003")
    dismissed = client.post(f"/api/v1/reviews/{review['id']}/findings/dismiss",
                            json={"fingerprint": sec["fingerprint"], "reason": "internal only"}).json
    assert len(dismissed["findings"]) == 3 and dismissed["suppressed"][0]["dismiss_reason"] == "internal only"
    assert dismissed["verdict"]["code"] == "comments_only"
    rerun = client.get(f"/api/v1/reviews/{run_review(app, client, 1, force=True)['review_id']}").json
    assert [f["rule_id"] for f in rerun["suppressed"]] == ["SEC-003"]          # dismissal memory
    restored = client.post(f"/api/v1/reviews/{review['id']}/findings/undismiss",
                           json={"fingerprint": sec["fingerprint"]}).json
    assert len(restored["findings"]) == 4 and restored["suppressed"] == []
    assert client.post(f"/api/v1/reviews/{review['id']}/findings/dismiss",
                       json={"fingerprint": "nope"}).status_code == 404

    bad = client.post(f"/api/v1/reviews/{review['id']}/decision", json={"decision": "merge", "comment": ""})
    assert bad.status_code == 400
    saved = client.post(f"/api/v1/reviews/{review['id']}/decision",
                        json={"decision": "request_changes", "comment": review["comment"]})
    assert saved.status_code == 201 and saved.json["decision"] == "request_changes"
    assert client.get(f"/api/v1/reviews/{review['id']}").json["decision"]["decision"] == "request_changes"


def test_unknown_job_and_review(client):
    assert client.get("/api/v1/jobs/abc").json["error"]["code"] == "job_not_found"
    assert client.get("/api/v1/reviews/999").status_code == 404


def test_frontend_is_served_with_csp(client):
    page = client.get("/")
    assert page.status_code == 200 and b'id="view"' in page.data
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    js = client.get("/static/js/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["Content-Type"]
