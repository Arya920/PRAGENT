import sqlite3

import pytest

from pragent.app import create_app
from pragent.config import parse_model_specs
from pragent.llm import FakeLLM, Health, LLMError, ModelPool, Pools
from pragent.store import Store
from tests.conftest import make_settings
from tests.fixtures.record_github import FakeResponse
from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm

BASE = "/api/v1/repos/Arya920/ticketdesk"
TOKEN = "ghp_" + "a" * 36
TOKEN2 = "github_pat_" + "b" * 40
ACCOUNTS = {TOKEN: "Arya920", TOKEN2: "priya-dev"}


@pytest.fixture
def revoked():
    return set()


@pytest.fixture
def github_factory(revoked):
    """Replayed TicketDesk data; GET /user answers for the tokens in ACCOUNTS unless revoked."""
    def factory(token):
        client = replay_github(spec_rules=True)
        client._token = token

        def user(_key):
            if token in ACCOUNTS and token not in revoked:
                return FakeResponse(200, {"login": ACCOUNTS[token], "name": None,
                                          "avatar_url": "https://avatars.githubusercontent.com/u/1"})
            return FakeResponse(401, {"message": "Bad credentials"})
        client.session.overrides["https://api.github.com/user"] = user
        return client
    return factory


def db_exec(path, sql, args=()):
    db = sqlite3.connect(str(path))
    try:
        rows = db.execute(sql, args).fetchall()
        db.commit()
        return rows
    finally:
        db.close()


def make_app(settings, tmp_path, github_factory):
    return create_app(settings, github_factory=github_factory, llm=ticketdesk_llm(),
                      store=Store(tmp_path / "api.db"), start_jobs=True)


@pytest.fixture
def app(settings, tmp_path, github_factory):
    app = make_app(settings, tmp_path, github_factory)
    yield app
    app.config["PRAGENT_JOBS"].stop()


@pytest.fixture
def anon(app):
    return app.test_client()


@pytest.fixture
def client(app):
    c = app.test_client()
    assert c.post("/api/v1/session", json={"name": "Arya", "token": TOKEN}).status_code == 200
    return c


def run_review(app, client, number, force=False):
    res = client.post(f"{BASE}/pulls/{number}/review", json={"force": force})
    assert res.status_code == 202
    job = app.config["PRAGENT_JOBS"].wait(res.json["job_id"], timeout=30)
    assert job["status"] == "done", job
    return job


def test_health_config_and_error_shape(client):
    assert client.get("/api/v1/health").json["status"] == "ok"
    config = client.get("/api/v1/config").json
    assert config["github_token_present"] is True and config["llm_active"] is True
    assert config["env_token_available"] is False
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
    assert modes["OBS-001"] == "AI + automatic check" and modes["SEC-003"] == "AI"
    assert overview["brief"]["pending"] is True
    brief = client.get(f"{BASE}/brief").json
    assert brief["source"] == "llm"
    assert brief["about"] == "TicketDesk is a small Flask API with a Streamlit UI for support tickets."
    assert brief["areas"][1] == {"path": "backend/repository.py", "what": "SQLite access"}
    assert len(brief["areas"]) == 4 and "#" not in overview["brief"]["about"]
    assert client.get(f"{BASE}/branches").json["branches"]
    pulls = client.get(f"{BASE}/pulls").json["pulls"]
    assert {p["number"]: p["review_status"] for p in pulls} == {1: "not_reviewed", 2: "not_reviewed"}
    detail = client.get(f"{BASE}/pulls/2").json
    assert detail["facts"]["files_changed"] == 3 and detail["latest_review"] is None


def test_review_dismiss_decision_flow(app, client):
    job = run_review(app, client, 1)
    assert [s["status"] for s in job["steps"]] == ["done"] * 5 and job["partial"]["summary"]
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


def test_api_requires_sign_in(anon):
    assert anon.get("/api/v1/health").status_code == 200
    assert anon.get("/api/v1/config").json["github_token_present"] is False
    assert anon.get("/api/v1/session").json == {"user": None}
    for path in ("/api/v1/repos", f"{BASE}/pulls", "/api/v1/github/repos"):
        res = anon.get(path)
        assert res.status_code == 401 and res.json["error"]["code"] == "login_required", path
    assert anon.get("/api/v1/nope").status_code == 404


def test_sign_in_validates_and_encrypts_the_token(anon, tmp_path):
    def sign_in(**body):
        return anon.post("/api/v1/session", json=body)
    assert sign_in(name=" ", token=TOKEN).json["error"]["code"] == "invalid_name"
    assert sign_in(name="Arya", token="hunter2").json["error"]["code"] == "invalid_token"
    rejected = sign_in(name="Arya", token="ghp_" + "z" * 36)
    assert rejected.status_code == 400 and "GitHub rejected this token" in rejected.json["error"]["message"]
    assert sign_in(name="Arya", use_env_token=True).json["error"]["code"] == "no_env_token"

    ok = sign_in(name="  Arya   Sen ", token=TOKEN)
    assert ok.status_code == 200 and ok.json["user"]["name"] == "Arya Sen"
    assert ok.json["user"]["github_login"] == "Arya920" and TOKEN not in ok.get_data(as_text=True)
    assert anon.get("/api/v1/session").json["user"]["github_login"] == "Arya920"
    assert anon.get("/api/v1/repos").status_code == 200
    listed = anon.get("/api/v1/profiles").json
    assert [p["name"] for p in listed["profiles"]] == ["Arya Sen"] and TOKEN not in str(listed)
    assert not any("token" in key for key in listed["profiles"][0])

    raw = (tmp_path / "api.db").read_bytes()
    assert TOKEN.encode() not in raw   # stored encrypted, never in plain text
    (sha,), = db_exec(tmp_path / "api.db", "SELECT token_sha256 FROM profiles")
    assert len(sha) == 64 and sha != TOKEN


def test_resume_switch_and_forget_profiles(app, client, revoked, tmp_path, github_factory):
    client.post("/api/v1/repos", json={"full_name": "Arya920/ticketdesk"})
    assert client.delete("/api/v1/session").status_code == 204
    assert client.get("/api/v1/repos").json["error"]["code"] == "login_required"

    priya = client.post("/api/v1/session", json={"name": "Priya", "token": TOKEN2}).json["user"]
    assert client.get("/api/v1/repos").json["repos"] == []          # saved repositories are per profile
    client.delete("/api/v1/session")

    profiles = client.get("/api/v1/profiles").json["profiles"]
    assert [p["name"] for p in profiles] == ["Priya", "Arya"]          # most recently used first
    arya_id = profiles[1]["id"]
    assert client.post("/api/v1/session/resume", json={"profile_id": "1"}).status_code == 400
    resumed = client.post("/api/v1/session/resume", json={"profile_id": arya_id})
    assert resumed.status_code == 200 and resumed.json["user"]["name"] == "Arya"
    assert [r["full_name"] for r in client.get("/api/v1/repos").json["repos"]] == ["Arya920/ticketdesk"]

    revoked.add(TOKEN2)
    expired = client.post("/api/v1/session/resume", json={"profile_id": priya["id"]})
    assert expired.status_code == 409 and expired.json["error"]["code"] == "token_expired"
    assert client.get("/api/v1/session").json["user"]["name"] == "Arya"   # a failed resume keeps the session

    db_exec(tmp_path / "api.db", "UPDATE profiles SET token_encrypted = ? WHERE id = ?", (b"garbage", priya["id"]))
    fresh = make_app(make_settings(tmp_path), tmp_path, github_factory)   # no cached client: must decrypt
    unreadable = fresh.test_client().post("/api/v1/session/resume", json={"profile_id": priya["id"]})
    assert unreadable.status_code == 401 and unreadable.json["error"]["code"] == "token_unreadable"
    fresh.config["PRAGENT_JOBS"].stop()

    assert client.delete(f"/api/v1/profiles/{arya_id}").status_code == 204
    assert client.get("/api/v1/session").json["user"] is None          # forgetting yourself signs you out
    assert client.post("/api/v1/session/resume", json={"profile_id": arya_id}).status_code == 404
    assert client.delete(f"/api/v1/profiles/{arya_id}").status_code == 404


def test_sign_in_with_the_env_token(tmp_path, github_factory):
    app = make_app(make_settings(tmp_path, github_token=TOKEN), tmp_path, github_factory)
    c = app.test_client()
    assert c.get("/api/v1/profiles").json["env_token_available"] is True
    res = c.post("/api/v1/session", json={"name": "Arya", "use_env_token": True})
    assert res.status_code == 200 and res.json["user"]["github_login"] == "Arya920"
    app.config["PRAGENT_JOBS"].stop()


def test_first_profile_adopts_repositories_saved_before_profiles(tmp_path):
    store = Store(tmp_path / "old.db")
    store.upsert_repo("Arya920/ticketdesk", "ok", rules_count=10)
    first = store.save_profile("Arya", "Arya920", "", "f" * 64, b"x")
    second = store.save_profile("Priya", "priya-dev", "", "e" * 64, b"y")
    assert [r["full_name"] for r in store.list_repos(first["id"])] == ["Arya920/ticketdesk"]
    assert store.list_repos(second["id"]) == []


def test_models_page_lists_roles_states_and_tests_each_model(settings, tmp_path, github_factory):
    health = Health()
    good = FakeLLM(lambda m, p: "OK", model="good", provider="openrouter")
    gone = FakeLLM(lambda m, p: LLMError("llm_model_unavailable", "nvidia:gone is not available on this account."),
                   model="gone", provider="nvidia")
    pools = Pools(master=ModelPool([gone, good], health, name="master"), workers=ModelPool([good], health),
                  health=health, clients={})
    app = create_app(settings, github_factory=github_factory, llm=pools, store=Store(tmp_path / "m.db"),
                     start_jobs=False)
    c = app.test_client()
    c.post("/api/v1/session", json={"name": "Arya", "token": TOKEN})
    models = {m["label"]: m for m in c.get("/api/v1/models").json["models"]}
    assert models["openrouter:good"]["roles"] == ["master", "worker"] and models["nvidia:gone"]["roles"] == ["master"]
    assert {m["state"] for m in models.values()} == {"ready"}
    checked = c.post("/api/v1/models/check").json
    assert (checked["working"], checked["tested"]) == (1, 2)
    states = {m["label"]: m for m in checked["models"]}
    assert states["nvidia:gone"]["state"] == "unavailable"
    error = states["nvidia:gone"]["test"]["error"]
    assert error["title"] and error["hints"] and states["openrouter:good"]["test"]["ok"] is True


class ProviderSession:
    """Answers like a provider: a model list, and chat replies (one model id is gone)."""

    def get(self, url, headers=None, timeout=None):
        return FakeResponse(200, {"data": [{"id": i} for i in ("openai/gpt-oss-120b", "whisper-large-v3",
                                                               "qwen/qwen3-32b", "gone-model-70b")]})

    def post(self, url, json=None, headers=None, timeout=None, **kw):
        if json["model"] == "gone-model-70b":
            return FakeResponse(404, {"error": {"message": "The model `gone-model-70b` does not exist"}})
        return FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})


def test_find_working_models_tries_catalog_models_and_suggests_env_lines(tmp_path, github_factory, monkeypatch):
    providers = {"groq": {"base_url": "https://g/v1", "key_env": "TEST_GROQ_KEY", "rpm": 25},
                 "sambanova": {"base_url": "https://s/v1", "key_env": "TEST_SN_KEY"}}
    monkeypatch.setenv("TEST_GROQ_KEY", "gsk_" + "r" * 20)
    monkeypatch.delenv("TEST_SN_KEY", raising=False)
    monkeypatch.setattr("pragent.llm.requests.Session", ProviderSession)
    settings = make_settings(tmp_path, providers=providers,
                             master_models=parse_model_specs(["groq:openai/gpt-oss-120b"], providers, []))
    app = create_app(settings, github_factory=github_factory, store=Store(tmp_path / "d.db"), start_jobs=False)
    c = app.test_client()
    c.post("/api/v1/session", json={"name": "Arya", "token": TOKEN})
    found = c.post("/api/v1/models/discover").json
    assert [p["provider"] for p in found["providers"]] == ["groq"] and found["missing_keys"] == ["TEST_SN_KEY"]
    results = {r["model"]: r for r in found["providers"][0]["results"]}
    assert set(results) == {"openai/gpt-oss-120b", "qwen/qwen3-32b", "gone-model-70b"}   # whisper is not a chat model
    assert results["openai/gpt-oss-120b"]["configured"] and results["qwen/qwen3-32b"]["ok"]
    assert results["gone-model-70b"]["code"] == "llm_model_unavailable"
    assert (found["working"], found["tested"]) == (2, 3)
    master_line, workers_line = found["env_lines"]
    assert master_line == "LLM_MASTER=groq:openai/gpt-oss-120b,groq:qwen/qwen3-32b"      # configured order first
    assert set(workers_line.split("=", 1)[1].split(",")) == {"groq:openai/gpt-oss-120b", "groq:qwen/qwen3-32b"}
    table = {m["label"]: m for m in found["models"]}
    assert table["groq:openai/gpt-oss-120b"]["test"]["ok"]      # the models table shows the result too


def test_cancel_a_queued_job_and_errors_are_explained(settings, tmp_path, github_factory):
    app = create_app(settings, github_factory=github_factory, llm=ticketdesk_llm(), store=Store(tmp_path / "c.db"),
                     start_jobs=False)
    c = app.test_client()
    c.post("/api/v1/session", json={"name": "Arya", "token": TOKEN})
    job_id = c.post(f"{BASE}/pulls/1/review", json={}).json["job_id"]
    cancelled = c.post(f"/api/v1/jobs/{job_id}/cancel").json
    assert cancelled["status"] == "cancelled" and cancelled["error"]["title"]
    assert c.post("/api/v1/jobs/nope/cancel").json["error"]["code"] == "job_not_found"

    jobs = app.config["PRAGENT_JOBS"]
    missing = jobs.submit("Arya920/ticketdesk", 999)
    jobs.run_job(missing)
    snap = jobs.get(missing.id)
    assert snap["status"] == "failed"
    assert set(snap["error"]) >= {"code", "title", "message", "hints"} and snap["error"]["title"]
    assert snap["activity"][-1]["kind"] == "error"
