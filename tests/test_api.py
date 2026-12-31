import sqlite3

import pytest

from pragent import llm_provider
from pragent.app import create_app
from pragent.config import parse_model_specs
from pragent.llm import FakeLLM, Health, LLMError, ModelPool, Pools
from pragent.store import Store
from pragent.vault import Vault
from tests.conftest import make_settings
from tests.fixtures.record_github import REPO, FakeResponse
from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm

BASE = "/api/v1/repos/Arya920/ticketdesk"
TOKEN = "ghp_" + "a" * 36
TOKEN2 = "github_pat_" + "b" * 40
OUTSIDER = "ghp_" + "c" * 36                  # a valid account that cannot read the TicketDesk repository
ACCOUNTS = {TOKEN: "Arya920", TOKEN2: "priya-dev", OUTSIDER: "outsider"}
KEY = "fai_" + "k" * 30
PROVIDERS = {k.lower(): v for k, v in llm_provider.PROVIDERS.items()}


def lineup_settings(tmp_path, master=("freeai:auto/coding:free",), workers=(), providers=None, **overrides):
    providers = providers or PROVIDERS
    return make_settings(tmp_path, providers=providers, master_models=parse_model_specs(list(master), providers, []),
                         worker_models=parse_model_specs(list(workers), providers, []), **overrides)


class Checker:
    """Stands in for the one-request key check; answers per key (default: valid) and counts calls."""

    def __init__(self):
        self.calls, self.answers = [], {}

    def __call__(self, provider, key):
        self.calls.append((provider, key))
        status = self.answers.get(key, "valid")
        return {"status": status, "code": "llm_auth" if status == "invalid" else "",
                "message": {"valid": "The key works.", "invalid": "The provider rejected this key."}.get(status, "")}


@pytest.fixture
def settings(tmp_path):
    return lineup_settings(tmp_path)


@pytest.fixture
def revoked():
    return set()


@pytest.fixture
def github_factory(revoked):
    """Replayed TicketDesk data per token: revoked tokens get 401 everywhere; OUTSIDER cannot see the repository."""
    def factory(token):
        client = replay_github(spec_rules=True)
        client._token = token
        replay = client.session.get

        def get(url, params=None, headers=None, timeout=None):
            if token in revoked or (token and token not in ACCOUNTS):
                return FakeResponse(401, {"message": "Bad credentials"})
            if url == "https://api.github.com/user":
                return FakeResponse(200, {"login": ACCOUNTS[token], "name": None,
                                          "avatar_url": "https://avatars.githubusercontent.com/u/1"})
            if token == OUTSIDER and url.startswith(f"https://api.github.com/repos/{REPO}"):
                return FakeResponse(404, {"message": "Not Found"})
            return replay(url, params=params, headers=headers, timeout=timeout)
        client.session.get = get
        return client
    return factory


@pytest.fixture
def checker():
    return Checker()


def db_exec(path, sql, args=()):
    db = sqlite3.connect(str(path))
    try:
        rows = db.execute(sql, args).fetchall()
        db.commit()
        return rows
    finally:
        db.close()


def make_app(settings, tmp_path, github_factory, checker=None, llm="ticketdesk", start_jobs=True, **kw):
    if llm == "ticketdesk":
        llm = ticketdesk_llm()
    kw = dict(kw)
    kw.setdefault("store", Store(tmp_path / "api.db"))
    return create_app(settings, github_factory=github_factory, start_jobs=start_jobs,
                      key_checker=checker or Checker(), **({} if llm == "auto" else {"llm": llm}), **kw)


@pytest.fixture
def apps():
    made = []
    yield made
    for app in made:
        app.config["PRAGENT_JOBS"].stop()


@pytest.fixture
def app(settings, tmp_path, github_factory, checker, apps):
    apps.append(make_app(settings, tmp_path, github_factory, checker))
    return apps[-1]


def sign_in(c, name="Arya", token=TOKEN, save=True, **extra):
    return c.post("/api/v1/session", json=dict({"name": name, "token": token, "save_token": save}, **extra))


def add_key(c, provider="freeai", key=KEY, save=True, authorized=True):
    return c.put(f"/api/v1/ai/keys/{provider}", json={"key": key, "save": save, "authorized": authorized})


@pytest.fixture
def anon(app):
    return app.test_client()


@pytest.fixture
def client(app):
    c = app.test_client()
    assert sign_in(c).status_code == 200
    assert add_key(c).status_code == 200
    return c


def run_review(app, client, number, force=False):
    res = client.post(f"{BASE}/pulls/{number}/review", json={"force": force})
    assert res.status_code == 202
    job = app.config["PRAGENT_JOBS"].wait(res.json["job_id"], timeout=30)
    assert job["status"] == "done", job
    return job


def card(payload, provider="freeai"):
    return next(p for p in payload["providers"] if p["provider"] == provider)


def test_health_config_and_error_shape(client):
    assert client.get("/api/v1/health").json["status"] == "ok"
    res = client.get("/api/v1/config")
    config = res.json
    assert config["github_token_present"] is True and config["llm_active"] is True
    assert config["ai_setup"]["ready"] is True and config["ai_setup"]["features"]["pr_review"] is True
    assert KEY not in res.get_data(as_text=True) and TOKEN not in res.get_data(as_text=True)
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
    assert overview["brief"]["pending"] is True and overview["ai_ready"] is True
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


def test_frontend_is_served_with_security_headers(client):
    page = client.get("/")
    assert page.status_code == 200 and b'id="view"' in page.data
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert page.headers["X-Frame-Options"] == "DENY"
    js = client.get("/static/js/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["Content-Type"]
    assert client.get("/api/v1/account").headers["Cache-Control"] == "no-store"


def test_api_requires_sign_in(anon):
    assert anon.get("/api/v1/health").status_code == 200
    config = anon.get("/api/v1/config").json
    assert config["github_token_present"] is False and config["ai_setup"] is None
    assert anon.get("/api/v1/session").json == {"user": None, "expired": False}
    for path in ("/api/v1/repos", f"{BASE}/pulls", "/api/v1/github/repos", "/api/v1/ai/providers",
                 "/api/v1/account", "/api/v1/models"):
        res = anon.get(path)
        assert res.status_code == 401 and res.json["error"]["code"] == "login_required", path
    assert anon.get("/api/v1/nope").status_code == 404


def test_sign_in_asks_for_consent_and_encrypts_a_saved_token(app, anon, tmp_path):
    assert sign_in(anon, name=" ").json["error"]["code"] == "invalid_name"
    assert sign_in(anon, token="hunter2").json["error"]["code"] == "invalid_token"
    unasked = anon.post("/api/v1/session", json={"name": "Arya", "token": TOKEN})
    assert unasked.status_code == 400 and unasked.json["error"]["code"] == "consent_required"
    assert sign_in(anon, save="yes").json["error"]["code"] == "consent_required"
    rejected = sign_in(anon, token="ghp_" + "z" * 36)
    assert rejected.status_code == 400 and "GitHub rejected this token" in rejected.json["error"]["message"]

    ok = sign_in(anon, name="  Arya   Sen ")
    assert ok.status_code == 200 and ok.json["user"]["name"] == "Arya Sen"
    assert ok.json["user"]["github_login"] == "Arya920" and TOKEN not in ok.get_data(as_text=True)
    assert ok.json["user"]["save_github_token"] is True and ok.json["user"]["token_saved"] is True
    assert anon.get("/api/v1/session").json["user"]["github_login"] == "Arya920"
    assert anon.get("/api/v1/repos").status_code == 200
    listed = anon.get("/api/v1/profiles")
    assert [p["name"] for p in listed.json["profiles"]] == ["Arya Sen"] and TOKEN not in listed.get_data(as_text=True)
    assert listed.json["vault_available"] is True

    db = tmp_path / "api.db"
    assert TOKEN.encode() not in db.read_bytes()                       # stored encrypted, never in plain text
    (kind, sha, hint), = db_exec(db, "SELECT kind, secret_sha256, hint FROM credentials")
    assert (kind, len(sha), hint) == ("github", 64, "••••" + TOKEN[-4:])

    other = app.test_client()                                          # session only: nothing is stored
    priya = sign_in(other, name="Priya", token=TOKEN2, save=False).json["user"]
    assert priya["save_github_token"] is False and priya["token_saved"] is False
    assert db_exec(db, "SELECT COUNT(*) FROM credentials WHERE profile_id = ?", (priya["id"],)) == [(0,)]
    assert other.get("/api/v1/repos").status_code == 200


def test_resume_only_from_a_remembered_browser_with_a_saved_token(app, client, revoked, tmp_path):
    db = tmp_path / "api.db"
    client.post("/api/v1/repos", json={"full_name": "Arya920/ticketdesk"})
    arya_id = client.get("/api/v1/session").json["user"]["id"]
    assert client.delete("/api/v1/session").status_code == 204
    assert client.get("/api/v1/repos").json["error"]["code"] == "login_required"

    stranger = app.test_client()                                       # another browser: nothing to continue as
    assert stranger.get("/api/v1/profiles").json["profiles"] == []
    refused = stranger.post("/api/v1/session/resume", json={"profile_id": arya_id})
    assert refused.status_code == 403 and refused.json["error"]["code"] == "not_remembered"

    priya = sign_in(client, name="Priya", token=TOKEN2, save=False).json["user"]
    assert client.get("/api/v1/repos").json["repos"] == []            # saved repositories are per profile
    client.delete("/api/v1/session")
    assert [p["name"] for p in client.get("/api/v1/profiles").json["profiles"]] == ["Priya", "Arya"]
    assert client.post("/api/v1/session/resume", json={"profile_id": "1"}).status_code == 400
    needs_token = client.post("/api/v1/session/resume", json={"profile_id": priya["id"]})
    assert needs_token.status_code == 409 and needs_token.json["error"]["code"] == "token_required"

    resumed = client.post("/api/v1/session/resume", json={"profile_id": arya_id})
    assert resumed.status_code == 200 and resumed.json["user"]["name"] == "Arya"
    assert [r["full_name"] for r in client.get("/api/v1/repos").json["repos"]] == ["Arya920/ticketdesk"]
    assert card(client.get("/api/v1/ai/providers").json)["key"]["stored"] == "saved"   # saved AI key comes back

    sign_in(client, name="Priya", token=TOKEN2, save=False)
    revoked.add(TOKEN)
    expired = client.post("/api/v1/session/resume", json={"profile_id": arya_id})
    assert expired.status_code == 409 and expired.json["error"]["code"] == "token_expired"
    assert client.get("/api/v1/session").json["user"]["name"] == "Priya"   # a failed resume keeps the session
    assert db_exec(db, "SELECT status FROM credentials WHERE profile_id = ? AND kind = 'github'",
                   (arya_id,)) == [("invalid",)]

    revoked.clear()
    db_exec(db, "UPDATE credentials SET secret_encrypted = ? WHERE profile_id = ? AND kind = 'github'",
            (b"garbage", arya_id))
    unreadable = client.post("/api/v1/session/resume", json={"profile_id": arya_id})
    assert unreadable.status_code == 409 and unreadable.json["error"]["code"] == "token_required"

    assert client.delete(f"/api/v1/profiles/{arya_id}").status_code == 204
    assert client.post("/api/v1/session/resume", json={"profile_id": arya_id}).status_code == 403
    assert client.delete(f"/api/v1/profiles/{arya_id}").status_code == 404
    assert client.delete(f"/api/v1/profiles/{priya['id']}").status_code == 204
    assert client.get("/api/v1/session").json["user"] is None          # forgetting yourself signs you out


def test_a_copied_secret_does_not_decrypt_for_another_profile(app, client, tmp_path):
    db = tmp_path / "api.db"
    other = app.test_client()
    priya = sign_in(other, name="Priya", token=TOKEN2, save=True).json["user"]
    (arya_secret,), = db_exec(db, "SELECT secret_encrypted FROM credentials WHERE kind = 'github' AND "
                                   "profile_id != ?", (priya["id"],))
    db_exec(db, "UPDATE credentials SET secret_encrypted = ? WHERE profile_id = ? AND kind = 'github'",
            (arya_secret, priya["id"]))
    other.delete("/api/v1/session")
    res = other.post("/api/v1/session/resume", json={"profile_id": priya["id"]})
    assert res.status_code == 409 and res.json["error"]["code"] == "token_required"


def test_sessions_expire_and_session_only_keys_are_forgotten(tmp_path, github_factory, apps):
    now = [1_000_000.0]
    app = make_app(lineup_settings(tmp_path, session_idle_minutes=10), tmp_path, github_factory,
                   start_jobs=False, clock=lambda: now[0])
    apps.append(app)
    c = app.test_client()
    sign_in(c, save=False)
    assert card(add_key(c, save=False).json)["key"]["stored"] == "session"
    assert c.get("/api/v1/config").json["ai_setup"]["ready"] is True
    job_id = c.post(f"{BASE}/pulls/1/review", json={}).json["job_id"]

    now[0] += 9 * 60
    assert c.get("/api/v1/repos").status_code == 200                  # activity keeps the session alive
    now[0] += 11 * 60
    gone = c.get("/api/v1/repos")
    assert gone.status_code == 401 and gone.json["error"]["code"] == "session_expired"
    assert app.config["PRAGENT_JOBS"].get(job_id)["status"] == "cancelled"   # its running work stops too
    assert c.get("/api/v1/session").json == {"user": None, "expired": False}

    sign_in(c, save=False)
    assert card(c.get("/api/v1/ai/providers").json)["key"] is None    # the session-only key is gone
    assert c.get("/api/v1/config").json["ai_setup"]["ready"] is False
    assert db_exec(tmp_path / "api.db", "SELECT COUNT(*) FROM credentials") == [(0,)]


def test_sign_out_cancels_the_users_running_reviews(tmp_path, github_factory, apps):
    app = make_app(lineup_settings(tmp_path), tmp_path, github_factory, start_jobs=False)
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    add_key(c)
    job_id = c.post(f"{BASE}/pulls/1/review", json={}).json["job_id"]
    c.delete("/api/v1/session")
    assert app.config["PRAGENT_JOBS"].get(job_id)["status"] == "cancelled"


def test_ai_features_need_a_users_own_key(app, anon, checker, tmp_path):
    sign_in(anon)
    setup = anon.get("/api/v1/config").json["ai_setup"]
    assert setup["ready"] is False and setup["features"] == {"pr_review": False, "repo_summary": False}
    assert setup["recommended"] == "freeai" and setup["requirement"]
    gated = anon.post(f"{BASE}/pulls/1/review", json={})
    assert gated.status_code == 409 and gated.json["error"]["code"] == "ai_not_configured"
    overview = anon.get(f"{BASE}/overview").json
    assert overview["ai_ready"] is False and overview["brief"]["pending"] is False and overview["brief"]["note"]
    assert anon.get(f"{BASE}/brief").json["source"] != "llm"
    assert {m["state"] for m in anon.get("/api/v1/models").json["models"]} == {"no_key"}

    checker.answers["fai_" + "x" * 30] = "invalid"
    bad = add_key(anon, key="fai_" + "x" * 30)
    assert bad.status_code == 400 and bad.json["error"]["code"] == "key_invalid"
    checked = anon.post("/api/v1/ai/keys/freeai/validate", json={"key": KEY}).json
    assert (checked["status"], checked["stored"]) == ("valid", False)
    assert card(anon.get("/api/v1/ai/providers").json)["key"] is None   # validating saves nothing

    for body, code in (({"key": KEY, "save": True}, "authorization_required"),
                       ({"key": KEY, "authorized": True}, "consent_required"),
                       ({"key": "has space", "authorized": True, "save": True}, "invalid_key")):
        res = anon.put("/api/v1/ai/keys/freeai", json=body)
        assert res.status_code == 400 and res.json["error"]["code"] == code
    assert add_key(anon, provider="openai").json["error"]["code"] == "provider_not_found"

    saved = add_key(anon)
    assert saved.status_code == 200 and KEY not in saved.get_data(as_text=True)
    key = card(saved.json)["key"]
    assert (key["stored"], key["authorized"], key["status"], key["hint"]) == ("saved", True, "valid", "••••kkkk")
    assert saved.json["ai_setup"]["ready"] is True and card(saved.json)["usable"] is True
    assert len(checker.calls) == 2                                     # the validated key was not checked again
    assert KEY.encode() not in (tmp_path / "api.db").read_bytes()

    paused = anon.patch("/api/v1/ai/keys/freeai", json={"authorized": False}).json
    assert paused["ai_setup"]["ready"] is False and paused["ai_setup"]["unauthorized"] == ["freeai"]
    assert anon.post(f"{BASE}/pulls/1/review", json={}).status_code == 409
    assert anon.patch("/api/v1/ai/keys/freeai", json={"authorized": True}).json["ai_setup"]["ready"] is True

    rechecked = anon.post("/api/v1/ai/keys/freeai/validate", json={}).json
    assert rechecked["result"]["stored"] is True and len(checker.calls) == 3   # a re-check always asks again

    session_only = add_key(anon, save=False).json
    assert card(session_only)["key"]["stored"] == "session"
    assert db_exec(tmp_path / "api.db", "SELECT kind FROM credentials") == [("github",)]
    assert card(anon.delete("/api/v1/ai/keys/freeai").json)["key"] is None
    assert anon.delete("/api/v1/ai/keys/freeai").json["error"]["code"] == "key_not_found"
    assert anon.post("/api/v1/ai/keys/freeai/validate", json={}).json["error"]["code"] == "key_not_found"


def test_key_checks_are_rate_limited(tmp_path, github_factory, apps):
    now = [5_000.0]
    app = make_app(lineup_settings(tmp_path), tmp_path, github_factory, start_jobs=False, clock=lambda: now[0])
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    for i in range(12):
        assert c.post("/api/v1/ai/keys/freeai/validate", json={"key": f"fai_{i:02d}" + "q" * 20}).status_code == 200
    limited = c.post("/api/v1/ai/keys/freeai/validate", json={"key": "fai_" + "w" * 20})
    assert limited.status_code == 429 and limited.json["error"]["code"] == "key_checks_limited"
    now[0] += 61
    assert c.post("/api/v1/ai/keys/freeai/validate", json={"key": "fai_" + "w" * 20}).status_code == 200


class ProviderSession:
    """Answers like a provider: a model list, and chat replies (one model id is gone)."""

    def get(self, url, headers=None, timeout=None):
        return FakeResponse(200, {"data": [{"id": i} for i in ("openai/gpt-oss-120b", "whisper-large-v3",
                                                               "qwen/qwen3-32b", "gone-model-70b")]})

    def post(self, url, json=None, headers=None, timeout=None, **kw):
        if json["model"] == "gone-model-70b":
            return FakeResponse(404, {"error": {"message": "The model `gone-model-70b` does not exist"}})
        return FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})


class RejectingSession(ProviderSession):
    def post(self, url, json=None, headers=None, timeout=None, **kw):
        return FakeResponse(401, {"error": {"message": "Invalid API key"}})


TEST_PROVIDERS = {"groq": {"base_url": "https://g/v1", "needs_key": True, "name": "Groq", "rpm": 25},
                  "sambanova": {"base_url": "https://s/v1", "needs_key": True, "name": "SambaNova"}}


def test_a_key_the_provider_rejects_during_use_is_marked(tmp_path, github_factory, apps, monkeypatch):
    monkeypatch.setattr("pragent.llm.requests.Session", RejectingSession)
    settings = lineup_settings(tmp_path, master=["groq:openai/gpt-oss-120b"], providers=TEST_PROVIDERS)
    app = make_app(settings, tmp_path, github_factory, llm="auto", start_jobs=False)
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    assert add_key(c, provider="groq", key="gsk_" + "r" * 20).json["ai_setup"]["ready"] is True
    assert c.post("/api/v1/models/check").json["working"] == 0
    after = c.get("/api/v1/ai/providers").json
    assert card(after, "groq")["key"]["status"] == "invalid" and "rejected" in card(after, "groq")["key"][
        "status_message"]
    assert after["ai_setup"]["ready"] is False and after["ai_setup"]["attention"][0]["provider"] == "groq"
    assert c.post(f"{BASE}/pulls/1/review", json={}).json["error"]["code"] == "ai_not_configured"
    states = {m["label"]: m["state"] for m in c.get("/api/v1/models").json["models"]}
    assert states == {"groq:openai/gpt-oss-120b": "key_attention"}


def test_users_see_only_their_own_jobs_and_decisions(app, client, github_factory):
    job = run_review(app, client, 1)
    review_id = job["review_id"]
    client.post(f"/api/v1/reviews/{review_id}/decision", json={"decision": "approve", "comment": "ok"})

    priya = app.test_client()
    sign_in(priya, name="Priya", token=TOKEN2, save=False)
    add_key(priya, save=False)
    assert priya.get(f"/api/v1/jobs/{job['job_id']}").json["error"]["code"] == "job_not_found"
    assert priya.post(f"/api/v1/jobs/{job['job_id']}/cancel").status_code == 404
    hidden_from_priya = priya.get(f"/api/v1/reviews/{review_id}")             # reviews belong to who ran them
    assert hidden_from_priya.status_code == 404 and hidden_from_priya.json["error"]["code"] == "review_not_found"
    assert priya.post(f"/api/v1/reviews/{review_id}/decision",
                      json={"decision": "approve", "comment": ""}).status_code == 404
    assert {p["number"]: p for p in priya.get(f"{BASE}/pulls").json["pulls"]}[1]["review"] is None
    assert client.get(f"/api/v1/reviews/{review_id}").json["decision"]["decision"] == "approve"

    outsider = app.test_client()
    sign_in(outsider, name="Out", token=OUTSIDER, save=False)
    hidden = outsider.get(f"/api/v1/reviews/{review_id}")
    assert hidden.status_code == 404 and hidden.json["error"]["code"] == "review_not_found"
    assert outsider.post(f"/api/v1/reviews/{review_id}/decision",
                         json={"decision": "approve", "comment": ""}).status_code == 404


def test_a_revoked_github_token_ends_the_session(client, revoked, tmp_path):
    revoked.add(TOKEN)
    res = client.get(f"{BASE}/pulls")
    assert res.status_code == 401 and res.json["error"]["code"] == "github_unauthorized"
    assert client.get("/api/v1/session").json["user"] is None
    assert db_exec(tmp_path / "api.db", "SELECT status FROM credentials WHERE kind = 'github'") == [("invalid",)]


def test_account_privacy_controls_and_deleting_the_account(app, client, tmp_path):
    db = tmp_path / "api.db"
    account = client.get("/api/v1/account")
    data = account.json
    assert data["github_token"] == {"stored": "saved", "hint": "••••" + TOKEN[-4:], "status": "valid"}
    assert [k["provider"] for k in data["ai_keys"]] == ["freeai"] and data["vault_available"] is True
    assert TOKEN not in account.get_data(as_text=True) and KEY not in account.get_data(as_text=True)

    assert client.put("/api/v1/account/github-token", json={"save": "no"}).json["error"]["code"] == \
        "consent_required"
    unsaved = client.put("/api/v1/account/github-token", json={"save": False}).json
    assert unsaved["github_token"]["stored"] == "session" and unsaved["user"]["save_github_token"] is False
    assert db_exec(db, "SELECT kind FROM credentials") == [("freeai",)]
    assert client.get("/api/v1/repos").status_code == 200              # still signed in for this session
    resaved = client.put("/api/v1/account/github-token", json={"save": True}).json
    assert resaved["github_token"]["stored"] == "saved"

    pid = data["user"]["id"]
    assert client.delete("/api/v1/account").json["error"]["code"] == "confirmation_required"
    deleted = client.delete("/api/v1/account", json={"confirm": "DELETE"})
    assert deleted.status_code == 200 and deleted.json["deleted"] is True and deleted.json["warnings"] == []
    assert deleted.json["removed"]["profiles"] == 1 and deleted.json["removed"]["credentials"] == 2
    assert client.get("/api/v1/session").json["user"] is None
    assert client.get("/api/v1/profiles").json["profiles"] == []
    for table in ("profiles", "credentials", "devices"):
        column = "id" if table == "profiles" else "profile_id"
        assert db_exec(db, f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (pid,)) == [(0,)], table


USER_TABLES = ("profiles", "profile_repos", "credentials", "devices", "reviews", "decisions", "dismissals",
               "llm_cache", "events")
NOTHING = dict.fromkeys(USER_TABLES, 0)


def rows_of(db, pid):
    """Rows each user-data table still holds for profile `pid`, read straight from the database file."""
    return {t: db_exec(db, f"SELECT COUNT(*) FROM {t} WHERE {'id' if t == 'profiles' else 'profile_id'} = ?",
                       (pid,))[0][0] for t in USER_TABLES}


def fill_account(app, c, db):
    """Give the signed-in account one of everything: a saved repository, a review with a decision and a
    dismissal, the review's activity events and a cached AI answer. Returns (profile id, job)."""
    pid = c.get("/api/v1/session").json["user"]["id"]
    assert c.post("/api/v1/repos", json={"full_name": "Arya920/ticketdesk"}).status_code == 201
    job = run_review(app, c, 1)
    review = c.get(f"/api/v1/reviews/{job['review_id']}").json
    assert c.post(f"/api/v1/reviews/{review['id']}/decision",
                  json={"decision": "approve", "comment": "ok"}).status_code == 201
    assert c.post(f"/api/v1/reviews/{review['id']}/findings/dismiss",
                  json={"fingerprint": review["findings"][0]["fingerprint"], "reason": "known"}).status_code == 200
    app.config["PRAGENT_STORE"].cache_put("prompt-digest", {"text": f"answer for {pid}"}, profile_id=pid)
    counts = rows_of(db, pid)
    assert all(counts.values()), counts
    return pid, job


def test_my_account_delete_removes_every_trace_and_ends_every_session(app, client, tmp_path):
    db = tmp_path / "api.db"
    pid, job = fill_account(app, client, db)
    second_browser = app.test_client()
    sign_in(second_browser)
    assert second_browser.get("/api/v1/repos").status_code == 200

    deleted = client.delete("/api/v1/account", json={"confirm": "DELETE", "profile_id": pid})
    assert deleted.status_code == 200 and deleted.json["deleted"] is True and deleted.json["warnings"] == []
    removed = deleted.json["removed"]
    assert removed["reviews"] == 1 and removed["decisions"] == 1 and removed["dismissals"] == 1
    assert removed["llm_cache"] == 1 and removed["events"] > 0 and removed["repos"] == 1
    assert rows_of(db, pid) == NOTHING
    assert app.config["PRAGENT_STORE"].owned_counts(pid) == dict.fromkeys(USER_TABLES[1:] + ("profiles",), 0)
    assert db_exec(db, "SELECT COUNT(*) FROM repos") == [(0,)]              # nobody else had saved it
    assert app.config["PRAGENT_JOBS"].get(job["job_id"]) is None             # in-memory activity forgotten too

    assert client.get("/api/v1/session").json["user"] is None
    assert client.get("/api/v1/profiles").json["profiles"] == []
    elsewhere = second_browser.get("/api/v1/repos")
    assert elsewhere.status_code == 401 and elsewhere.json["error"]["code"] == "session_expired"
    assert second_browser.get(f"/api/v1/reviews/{job['review_id']}").status_code == 401
    again = client.delete("/api/v1/account", json={"confirm": "DELETE"})
    assert again.status_code == 401 and again.json["error"]["code"] == "login_required"


def test_sign_up_page_delete_needs_the_accounts_github_token(app, client, tmp_path, revoked):
    db = tmp_path / "api.db"
    pid, _ = fill_account(app, client, db)
    before = rows_of(db, pid)
    assert client.delete("/api/v1/session").status_code == 204       # back on the sign-up page
    page = client

    def delete(**body):
        return page.delete("/api/v1/account", json=dict({"confirm": "DELETE"}, **body))

    assert page.delete("/api/v1/account", json={"token": TOKEN}).json["error"]["code"] == "confirmation_required"
    assert delete().status_code == 401 and delete().json["error"]["code"] == "login_required"
    assert delete(token="not-a-token").json["error"]["code"] == "invalid_token"
    assert delete(token=TOKEN, profile_id=str(pid)).json["error"]["code"] == "invalid_profile"
    nobody = delete(token=TOKEN2)                                      # a real GitHub user without an account
    assert nobody.status_code == 404 and nobody.json["error"]["code"] == "profile_not_found"
    other = delete(token=TOKEN, profile_id=pid + 1)
    assert other.status_code == 403 and other.json["error"]["code"] == "forbidden"
    revoked.add(TOKEN)
    rejected = delete(token=TOKEN, profile_id=pid)
    assert rejected.status_code == 400 and rejected.json["error"]["code"] == "invalid_token"
    assert rows_of(db, pid) == before                                  # none of the refused attempts deleted data
    revoked.clear()

    ok = delete(token=TOKEN, profile_id=pid)
    assert ok.status_code == 200 and ok.json["deleted"] is True
    assert rows_of(db, pid) == NOTHING
    assert page.get("/api/v1/profiles").json["profiles"] == []
    gone = delete(token=TOKEN)
    assert gone.status_code == 404 and gone.json["error"]["code"] == "profile_not_found"
    assert TOKEN not in ok.get_data(as_text=True) and TOKEN not in gone.get_data(as_text=True)


def test_signing_up_again_after_deleting_starts_with_an_empty_account(app, client, tmp_path):
    db = tmp_path / "api.db"
    pid, job = fill_account(app, client, db)
    assert client.delete("/api/v1/account", json={"confirm": "DELETE"}).status_code == 200

    fresh = sign_in(client).json["user"]
    assert fresh["id"] != pid and fresh["github_login"] == "Arya920"
    assert client.get("/api/v1/repos").json["repos"] == []
    account = client.get("/api/v1/account").json
    assert account["ai_keys"] == [] and account["github_token"]["stored"] == "saved"
    assert client.get(f"/api/v1/reviews/{job['review_id']}").status_code == 404
    assert app.config["PRAGENT_STORE"].cache_get("prompt-digest", fresh["id"]) is None
    add_key(client)
    assert {p["number"]: p for p in client.get(f"{BASE}/pulls").json["pulls"]}[1]["review"] is None
    assert [p["id"] for p in client.get("/api/v1/profiles").json["profiles"]] == [fresh["id"]]
    assert rows_of(db, pid) == NOTHING


def test_deleting_one_account_never_touches_another(app, client, tmp_path):
    db = tmp_path / "api.db"
    arya, arya_job = fill_account(app, client, db)
    priya_client = app.test_client()
    sign_in(priya_client, name="Priya", token=TOKEN2)
    add_key(priya_client)
    priya, _ = fill_account(app, priya_client, db)
    arya_before = rows_of(db, arya)

    refused = priya_client.delete("/api/v1/account", json={"confirm": "DELETE", "profile_id": arya})
    assert refused.status_code == 403 and refused.json["error"]["code"] == "forbidden"
    assert rows_of(db, arya) == arya_before

    assert priya_client.delete("/api/v1/account", json={"confirm": "DELETE"}).status_code == 200
    assert rows_of(db, priya) == NOTHING and rows_of(db, arya) == arya_before
    store = app.config["PRAGENT_STORE"]
    assert store.cache_get("prompt-digest", arya) == {"text": f"answer for {arya}"}    # caches are per user
    assert client.get(f"/api/v1/reviews/{arya_job['review_id']}").json["decision"]["decision"] == "approve"
    assert [r["full_name"] for r in client.get("/api/v1/repos").json["repos"]] == ["Arya920/ticketdesk"]
    assert app.config["PRAGENT_JOBS"].get(arya_job["job_id"]) is not None


def test_a_failed_deletion_deletes_nothing_and_says_so(app, client, tmp_path, monkeypatch):
    db = tmp_path / "api.db"
    pid, _ = fill_account(app, client, db)
    before = rows_of(db, pid)
    store = app.config["PRAGENT_STORE"]

    def fail_late(*a, **kw):          # fails after the other tables were already emptied in the transaction
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(store, "_drop_orphan_repos", fail_late)
    failed = client.delete("/api/v1/account", json={"confirm": "DELETE"})
    assert failed.status_code == 503 and failed.json["error"]["code"] == "deletion_failed"
    assert "Nothing was deleted" in failed.json["error"]["message"]
    assert rows_of(db, pid) == before
    assert client.get("/api/v1/session").json["user"]["id"] == pid        # still signed in, can try again

    monkeypatch.undo()
    assert client.delete("/api/v1/account", json={"confirm": "DELETE"}).status_code == 200
    assert rows_of(db, pid) == NOTHING


def test_a_deleted_account_stays_deleted_after_a_restart(settings, tmp_path, github_factory, apps):
    db = tmp_path / "api.db"
    apps.append(make_app(settings, tmp_path, github_factory))
    first = apps[-1].test_client()
    sign_in(first)
    add_key(first)
    pid, _ = fill_account(apps[-1], first, db)
    assert first.delete("/api/v1/account", json={"confirm": "DELETE"}).status_code == 200

    apps.append(make_app(settings, tmp_path, github_factory))              # a new process on the same database
    restarted = apps[-1].test_client()
    assert restarted.get("/api/v1/profiles").json["profiles"] == []
    assert apps[-1].config["PRAGENT_STORE"].get_profile_by_login("Arya920") is None
    assert rows_of(db, pid) == NOTHING
    assert sign_in(restarted).json["user"]["id"] != pid


def test_a_review_still_running_cannot_write_into_a_deleted_account(settings, tmp_path, github_factory, apps):
    app = make_app(settings, tmp_path, github_factory, start_jobs=False)
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    add_key(c)
    queued = c.post(f"{BASE}/pulls/1/review", json={}).json
    jobs = app.config["PRAGENT_JOBS"]
    job = jobs._jobs[queued["job_id"]]
    pid = job.owner
    job.status = "running"                       # as if a worker had already picked it up
    assert c.delete("/api/v1/account", json={"confirm": "DELETE"}).status_code == 200
    assert job.cancel_requested is True and job.purge is True

    jobs.run_job(job)                            # the worker carries on with what it already had
    assert job.status == "cancelled" and job.review_id is None
    assert jobs.get(queued["job_id"]) is None
    assert rows_of(tmp_path / "api.db", pid) == NOTHING


def test_without_an_encryption_key_nothing_can_be_saved(tmp_path, github_factory, apps):
    app = make_app(lineup_settings(tmp_path), tmp_path, github_factory, start_jobs=False,
                   vault=Vault(tmp_path / "keys", master_key="not-a-key"))
    apps.append(app)
    c = app.test_client()
    assert c.get("/api/v1/profiles").json["vault_available"] is False
    refused = sign_in(c, save=True)
    assert refused.status_code == 503 and refused.json["error"]["code"] == "vault_unavailable"
    assert sign_in(c, save=False).status_code == 200
    assert add_key(c, save=True).json["error"]["code"] == "vault_unavailable"
    assert add_key(c, save=False).json["ai_setup"]["ready"] is True


def test_database_errors_are_reported_plainly(client, app, monkeypatch):
    store = app.config["PRAGENT_STORE"]

    def broken(*a, **kw):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(store, "list_repos", broken)
    res = client.get("/api/v1/repos")
    assert res.status_code == 503 and res.json["error"]["code"] == "storage_unavailable"
    assert "disk I/O" not in res.json["error"]["message"]


def test_first_profile_adopts_repositories_saved_before_profiles(tmp_path):
    store = Store(tmp_path / "old.db")
    store.upsert_repo("Arya920/ticketdesk", "ok", rules_count=10)
    first = store.save_profile("Arya", "Arya920", "", True)
    second = store.save_profile("Priya", "priya-dev", "", False)
    assert [r["full_name"] for r in store.list_repos(first["id"])] == ["Arya920/ticketdesk"]
    assert store.list_repos(second["id"]) == []


def test_tokens_saved_by_older_versions_are_wiped(tmp_path, github_factory, apps):
    store = Store(tmp_path / "api.db")
    profile = store.save_profile("Arya", "Arya920", "", False)
    db_exec(tmp_path / "api.db", "UPDATE profiles SET token_sha256 = ?, token_encrypted = ? WHERE id = ?",
            ("f" * 64, b"old-secret", profile["id"]))
    apps.append(make_app(lineup_settings(tmp_path), tmp_path, github_factory, start_jobs=False, store=store))
    assert db_exec(tmp_path / "api.db", "SELECT token_sha256, length(token_encrypted) FROM profiles") == [("", 0)]


def test_models_page_lists_roles_states_and_tests_each_model(tmp_path, github_factory, apps):
    health = Health()
    good = FakeLLM(lambda m, p: "OK", model="good", provider="openrouter")
    gone = FakeLLM(lambda m, p: LLMError("llm_model_unavailable", "nvidia:gone is not available on this account."),
                   model="gone", provider="nvidia")
    pools = Pools(master=ModelPool([gone, good], health, name="master"), workers=ModelPool([good], health),
                  health=health, clients={})
    settings = lineup_settings(tmp_path, master=["nvidia:gone", "openrouter:good"], workers=["openrouter:good"])
    app = make_app(settings, tmp_path, github_factory, llm=pools, start_jobs=False)
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    assert {m["state"] for m in c.get("/api/v1/models").json["models"]} == {"no_key"}
    add_key(c, provider="openrouter", key="sk-or-" + "o" * 30)
    listed = c.get("/api/v1/models").json
    models = {m["label"]: m for m in listed["models"]}
    assert models["openrouter:good"]["roles"] == ["master", "worker"] and models["nvidia:gone"]["roles"] == ["master"]
    assert models["openrouter:good"]["provider_name"] == "OpenRouter"
    assert {m["state"] for m in models.values()} == {"ready"}
    assert listed["missing_providers"] == [{"provider": "nvidia", "name": "NVIDIA"}]
    checked = c.post("/api/v1/models/check").json
    assert (checked["working"], checked["tested"]) == (1, 2)
    states = {m["label"]: m for m in checked["models"]}
    assert states["nvidia:gone"]["state"] == "unavailable"
    error = states["nvidia:gone"]["test"]["error"]
    assert error["title"] and error["hints"] and states["openrouter:good"]["test"]["ok"] is True


def test_find_working_models_tries_catalog_models_with_the_users_key(tmp_path, github_factory, apps, monkeypatch):
    monkeypatch.setattr("pragent.llm.requests.Session", ProviderSession)
    settings = lineup_settings(tmp_path, master=["groq:openai/gpt-oss-120b"], workers=["sambanova:some-model"],
                               providers=TEST_PROVIDERS)
    app = make_app(settings, tmp_path, github_factory, llm="auto", start_jobs=False)
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    add_key(c, provider="groq", key="gsk_" + "r" * 20)
    found = c.post("/api/v1/models/discover").json
    assert [p["provider"] for p in found["providers"]] == ["groq"]
    assert found["missing_providers"] == [{"provider": "sambanova", "name": "SambaNova"}]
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
    assert table["sambanova:some-model"]["state"] == "no_key"


def test_cancel_a_queued_job_and_errors_are_explained(tmp_path, github_factory, apps):
    app = make_app(lineup_settings(tmp_path), tmp_path, github_factory, start_jobs=False)
    apps.append(app)
    c = app.test_client()
    sign_in(c)
    add_key(c)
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


def test_server_exits_with_a_clear_message_when_the_port_is_taken(tmp_path, monkeypatch, caplog):
    import socket
    from pragent import app as app_module
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    monkeypatch.setattr(app_module, "load_settings", lambda: make_settings(tmp_path, port=port))
    monkeypatch.setattr(app_module, "enable_system_certificates", lambda: None)
    monkeypatch.setattr(app_module, "_stop_on_sigterm", lambda: None)
    try:
        with pytest.raises(SystemExit) as exc:
            app_module.main()
    finally:
        blocker.close()
    assert exc.value.code == 2
    assert f"Port {port} cannot be used" in caplog.text
