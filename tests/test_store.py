import logging
import sqlite3

from pragent.store import Store

REPO = "Arya920/ticketdesk"
# The tables as an older PRAgent created them: reviews, dismissals, decisions, cached AI answers and events had no
# owner and were shared by every user.
LEGACY = f"""
CREATE TABLE repos (full_name TEXT PRIMARY KEY, added_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'unknown',
    status_message TEXT NOT NULL DEFAULT '', default_branch TEXT, description TEXT,
    rules_count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, pr_number INTEGER NOT NULL,
    head_sha TEXT NOT NULL, rules_hash TEXT NOT NULL, status TEXT NOT NULL, result_json TEXT NOT NULL,
    created_at TEXT NOT NULL);
CREATE TABLE dismissals (repo TEXT NOT NULL, rule_id TEXT NOT NULL, path TEXT NOT NULL,
    normalized_quote_hash TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    PRIMARY KEY (repo, rule_id, normalized_quote_hash));
CREATE TABLE decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, review_id INTEGER NOT NULL, decision TEXT NOT NULL,
    edited_comment TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE llm_cache (key TEXT PRIMARY KEY, response_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, ts TEXT NOT NULL, kind TEXT NOT NULL,
    payload_json TEXT NOT NULL);
INSERT INTO repos (full_name, added_at) VALUES ('{REPO}', '2024-01-01T00:00:00Z');
INSERT INTO reviews (repo, pr_number, head_sha, rules_hash, status, result_json, created_at)
    VALUES ('{REPO}', 1, 'abc', 'h', 'done', '{{}}', '2024-01-01T00:00:00Z');
INSERT INTO dismissals VALUES ('{REPO}', 'SEC-003', 'backend/app.py', 'q', '', '2024-01-01T00:00:00Z');
INSERT INTO decisions (review_id, decision, edited_comment, created_at) VALUES (1, 'approve', '', '2024-01-01');
INSERT INTO llm_cache VALUES ('k', '{{"text": "shared answer"}}', '2024-01-01T00:00:00Z');
INSERT INTO events (job_id, ts, kind, payload_json) VALUES ('j', '2024-01-01T00:00:00Z', 'job', '{{}}');
"""
SHARED_TABLES = ("reviews", "dismissals", "decisions", "llm_cache", "events")


def count(db, table):
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def owned_everything(store, pid):
    store.upsert_repo(REPO, "ok", profile_id=pid)
    store.put_credential(pid, "github", b"sealed", "digest", "••••1234", authorized=True, status="valid")
    store.link_device("d" * 64, pid)
    review_id = store.save_review(REPO, 1, "abc", "h", "done", {}, profile_id=pid)
    store.add_decision(review_id, "approve", "", profile_id=pid)
    store.add_dismissal(REPO, "SEC-003", "backend/app.py", "q", "", profile_id=pid)
    store.cache_put("prompt", {"text": "answer"}, profile_id=pid)
    store.add_event("job1", "job", {"status": "done"}, profile_id=pid)
    return review_id


def test_upgrading_an_old_database_removes_the_data_that_had_no_owner(tmp_path, caplog):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(LEGACY)
    conn.close()

    with caplog.at_level(logging.WARNING, logger="pragent.store"):
        store = Store(db)
    assert {t: count(db, t) for t in SHARED_TABLES} == dict.fromkeys(SHARED_TABLES, 0)
    assert "1 reviews" in caplog.text and "1 llm_cache" in caplog.text and "1 dismissals" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="pragent.store"):
        Store(db)                                               # the upgrade runs once
    assert "Upgraded the database" not in caplog.text

    first = store.save_profile("Arya", "Arya920", "", False)   # repositories saved before profiles are adopted once
    assert [r["full_name"] for r in store.list_repos(first["id"])] == [REPO]
    owned_everything(store, first["id"])
    assert all(store.owned_counts(first["id"]).values())


def test_deleting_an_account_is_complete_idempotent_and_final(tmp_path):
    store = Store(tmp_path / "s.db")
    pid = store.save_profile("Arya", "Arya920", "", True)["id"]
    review_id = owned_everything(store, pid)

    removed = store.delete_account(pid)
    assert removed == {"decisions": 1, "dismissals": 1, "reviews": 1, "llm_cache": 1, "events": 1,
                       "credentials": 1, "devices": 1, "profile_repos": 1, "repos": 1, "profiles": 1}
    assert set(store.owned_counts(pid).values()) == {0}
    assert set(store.delete_account(pid).values()) == {0}          # deleting again is harmless

    # Work that was still in flight for the account cannot write anything for it any more.
    assert store.save_review(REPO, 1, "abc", "h", "done", {}, profile_id=pid) is None
    store.add_decision(review_id, "approve", "", profile_id=pid)
    store.add_dismissal(REPO, "SEC-003", "backend/app.py", "q", "", profile_id=pid)
    store.cache_put("prompt", {"text": "answer"}, profile_id=pid)
    store.add_event("job1", "job", {}, profile_id=pid)
    store.put_credential(pid, "github", b"sealed", "digest", "", authorized=True, status="valid")
    store.link_device("d" * 64, pid)
    store.upsert_repo(REPO, "ok", profile_id=pid)
    assert set(store.owned_counts(pid).values()) == {0}

    again = store.save_profile("Arya", "Arya920", "", False)      # signing up again is a new, empty account
    assert again["id"] != pid and store.list_repos(again["id"]) == []
    assert store.prune_orphan_repos() == 1                           # the metadata the late write left behind
    assert store.cache_get("prompt", again["id"]) is None


def test_cached_ai_answers_are_per_user_and_expire(tmp_path):
    store = Store(tmp_path / "s.db")
    arya = store.save_profile("Arya", "Arya920", "", False)["id"]
    priya = store.save_profile("Priya", "priya-dev", "", False)["id"]
    store.cache_for(arya).cache_put("same prompt", {"text": "for Arya"})
    store.cache_for(priya).cache_put("same prompt", {"text": "for Priya"})
    assert store.cache_for(arya).cache_get("same prompt") == {"text": "for Arya"}
    assert store.cache_for(priya).cache_get("same prompt") == {"text": "for Priya"}
    assert store.cache_get("same prompt") is None                   # not visible without an owner either

    store.delete_account(priya)
    assert store.cache_for(arya).cache_get("same prompt") == {"text": "for Arya"}
    assert store.prune_cache("9999-01-01T00:00:00Z") == 1
    assert store.cache_for(arya).cache_get("same prompt") is None
