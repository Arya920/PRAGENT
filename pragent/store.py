"""SQLite storage (standard library). One connection per call; safe across threads."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
    full_name TEXT PRIMARY KEY,
    added_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unknown',
    status_message TEXT NOT NULL DEFAULT '',
    default_branch TEXT,
    description TEXT,
    rules_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    rules_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_pr ON reviews(repo, pr_number, created_at);
CREATE TABLE IF NOT EXISTS dismissals (
    repo TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    path TEXT NOT NULL,
    normalized_quote_hash TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (repo, rule_id, normalized_quote_hash)
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id INTEGER NOT NULL,
    decision TEXT NOT NULL,
    edited_comment TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id);
CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    github_login TEXT NOT NULL UNIQUE COLLATE NOCASE,
    avatar_url TEXT NOT NULL DEFAULT '',
    token_sha256 TEXT NOT NULL DEFAULT '',
    token_encrypted BLOB NOT NULL DEFAULT X'',
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    save_github_token INTEGER NOT NULL DEFAULT 0,
    consent_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS profile_repos (
    profile_id INTEGER NOT NULL,
    full_name TEXT NOT NULL COLLATE NOCASE,
    added_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, full_name)
);
CREATE TABLE IF NOT EXISTS credentials (
    profile_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    secret_encrypted BLOB NOT NULL,
    secret_sha256 TEXT NOT NULL,
    hint TEXT NOT NULL DEFAULT '',
    authorized INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'unchecked',
    status_message TEXT NOT NULL DEFAULT '',
    checked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, kind)
);
CREATE TABLE IF NOT EXISTS devices (
    token_sha256 TEXT NOT NULL,
    profile_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    PRIMARY KEY (token_sha256, profile_id)
);
"""
# token_sha256 / token_encrypted in `profiles` are only read once, to move tokens saved by older versions into
# `credentials`; they stay empty afterwards.
PROFILE_PUBLIC = ("id, name, github_login, avatar_url, created_at, last_used_at, save_github_token, "
                  "EXISTS(SELECT 1 FROM credentials k WHERE k.profile_id = profiles.id AND k.kind = 'github') "
                  "AS token_saved")
CREDENTIAL_PUBLIC = "kind, hint, authorized, status, status_message, checked_at, created_at, updated_at"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._memory_conn: Optional[sqlite3.Connection] = None
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        """Bring databases made by older versions up to the current schema (idempotent)."""
        def columns(table: str) -> set:
            return {row[1] for row in c.execute(f"PRAGMA table_info({table})")}

        profile_cols = columns("profiles")
        if "save_github_token" not in profile_cols:
            c.execute("ALTER TABLE profiles ADD COLUMN save_github_token INTEGER NOT NULL DEFAULT 0")
        if "consent_updated_at" not in profile_cols:
            c.execute("ALTER TABLE profiles ADD COLUMN consent_updated_at TEXT")
        if "profile_id" not in columns("decisions"):
            c.execute("ALTER TABLE decisions ADD COLUMN profile_id INTEGER")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if str(self.path) == ":memory:":
                if self._memory_conn is None:
                    self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
                    self._memory_conn.row_factory = sqlite3.Row
                conn = self._memory_conn
                yield conn
                conn.commit()
                return
            conn = sqlite3.connect(str(self.path), timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------ repos
    # `repos` holds repository metadata; `profile_repos` records which profile saved which repository.
    def upsert_repo(self, full_name: str, status: str, status_message: str = "", default_branch: str = "",
                    description: str = "", rules_count: int = 0, profile_id: Optional[int] = None) -> None:
        with self._conn() as c:
            c.execute(
                """INSERT INTO repos (full_name, added_at, status, status_message, default_branch, description,
                   rules_count) VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(full_name) DO UPDATE SET status=excluded.status,
                   status_message=excluded.status_message, default_branch=excluded.default_branch,
                   description=excluded.description, rules_count=excluded.rules_count""",
                (full_name, now_iso(), status, status_message, default_branch, description, rules_count),
            )
            if profile_id is not None:
                c.execute("INSERT OR IGNORE INTO profile_repos (profile_id, full_name, added_at) VALUES (?, ?, ?)",
                          (int(profile_id), full_name, now_iso()))

    _REPO_COLUMNS = ("r.full_name, l.added_at, r.status, r.status_message, r.default_branch, r.description, "
                     "r.rules_count")

    def list_repos(self, profile_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._conn() as c:
            if profile_id is None:
                return [dict(r) for r in c.execute("SELECT * FROM repos ORDER BY added_at DESC")]
            rows = c.execute(f"SELECT {self._REPO_COLUMNS} FROM profile_repos l JOIN repos r "
                             "ON r.full_name = l.full_name COLLATE NOCASE WHERE l.profile_id = ? "
                             "ORDER BY l.added_at DESC", (int(profile_id),))
            return [dict(r) for r in rows]

    def get_repo(self, full_name: str, profile_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            if profile_id is None:
                row = c.execute("SELECT * FROM repos WHERE full_name = ? COLLATE NOCASE", (full_name,)).fetchone()
            else:
                row = c.execute(f"SELECT {self._REPO_COLUMNS} FROM profile_repos l JOIN repos r "
                                "ON r.full_name = l.full_name COLLATE NOCASE "
                                "WHERE l.profile_id = ? AND l.full_name = ? COLLATE NOCASE",
                                (int(profile_id), full_name)).fetchone()
            return dict(row) if row else None

    def remove_repo(self, full_name: str, profile_id: Optional[int] = None) -> bool:
        with self._conn() as c:
            if profile_id is not None:
                return c.execute("DELETE FROM profile_repos WHERE profile_id = ? AND full_name = ? COLLATE NOCASE",
                                 (int(profile_id), full_name)).rowcount > 0
            c.execute("DELETE FROM profile_repos WHERE full_name = ? COLLATE NOCASE", (full_name,))
            return c.execute("DELETE FROM repos WHERE full_name = ? COLLATE NOCASE", (full_name,)).rowcount > 0

    # ------------------------------------------------------------------ profiles
    # A profile is the GitHub account (identified by login). Secrets live in `credentials`, already encrypted
    # (see vault.py); public reads never include them.
    def save_profile(self, name: str, github_login: str, avatar_url: str, save_github_token: bool) -> Dict[str, Any]:
        now = now_iso()
        with self._conn() as c:
            first = c.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] == 0
            c.execute(
                """INSERT INTO profiles (name, github_login, avatar_url, token_sha256, token_encrypted, created_at,
                   last_used_at, save_github_token, consent_updated_at) VALUES (?, ?, ?, '', X'', ?, ?, ?, ?)
                   ON CONFLICT(github_login) DO UPDATE SET name=excluded.name, avatar_url=excluded.avatar_url,
                   last_used_at=excluded.last_used_at, save_github_token=excluded.save_github_token,
                   consent_updated_at=excluded.consent_updated_at""",
                (name, github_login, avatar_url, now, now, int(bool(save_github_token)), now))
            profile_id = int(c.execute("SELECT id FROM profiles WHERE github_login = ?", (github_login,)).fetchone()[0])
            if first:  # repositories saved before profiles existed belong to the first profile
                c.execute("INSERT OR IGNORE INTO profile_repos (profile_id, full_name, added_at) "
                          "SELECT ?, full_name, added_at FROM repos", (profile_id,))
        return self.get_profile(profile_id)  # type: ignore[return-value]

    def set_token_consent(self, profile_id: int, save_github_token: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE profiles SET save_github_token = ?, consent_updated_at = ? WHERE id = ?",
                      (int(bool(save_github_token)), now_iso(), int(profile_id)))

    @staticmethod
    def _profile(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        data = dict(row)
        data["save_github_token"] = bool(data["save_github_token"])
        data["token_saved"] = bool(data["token_saved"])
        return data

    def get_profile(self, profile_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._profile(c.execute(f"SELECT {PROFILE_PUBLIC} FROM profiles WHERE id = ?",
                                           (int(profile_id),)).fetchone())

    def touch_profile(self, profile_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE profiles SET last_used_at = ? WHERE id = ?", (now_iso(), int(profile_id)))

    def delete_profile(self, profile_id: int) -> bool:
        """The account and everything saved for it: credentials, remembered browsers, saved repositories and
        decisions. Shared repository data (stored reviews, dismissed findings) stays for the other users."""
        pid = int(profile_id)
        with self._conn() as c:
            for table in ("credentials", "devices", "profile_repos", "decisions"):
                c.execute(f"DELETE FROM {table} WHERE profile_id = ?", (pid,))
            return c.execute("DELETE FROM profiles WHERE id = ?", (pid,)).rowcount > 0

    def wipe_legacy_tokens(self) -> int:
        """Erase GitHub tokens saved by versions before per-user credentials (they could be resumed by anyone)."""
        with self._conn() as c:
            return c.execute("UPDATE profiles SET token_sha256 = '', token_encrypted = X'' "
                             "WHERE length(token_encrypted) > 0 OR token_sha256 != ''").rowcount

    # ------------------------------------------------------------------ credentials
    # kind is "github" or an AI provider name. `status`: valid | invalid | unverified | unchecked.
    def put_credential(self, profile_id: int, kind: str, encrypted: bytes, sha256: str, hint: str, *,
                       authorized: bool, status: str, status_message: str = "",
                       checked_at: Optional[str] = None) -> None:
        now = now_iso()
        with self._conn() as c:
            c.execute(
                """INSERT INTO credentials (profile_id, kind, secret_encrypted, secret_sha256, hint, authorized, status,
                   status_message, checked_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(profile_id, kind) DO UPDATE SET secret_encrypted=excluded.secret_encrypted,
                   secret_sha256=excluded.secret_sha256, hint=excluded.hint, authorized=excluded.authorized,
                   status=excluded.status, status_message=excluded.status_message, checked_at=excluded.checked_at,
                   updated_at=excluded.updated_at""",
                (int(profile_id), kind, sqlite3.Binary(encrypted), sha256, hint, int(bool(authorized)), status,
                 status_message, checked_at, now, now))

    @staticmethod
    def _credential(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        data = dict(row)
        data["authorized"] = bool(data["authorized"])
        if "secret_encrypted" in data:
            data["secret_encrypted"] = bytes(data["secret_encrypted"])
        return data

    def get_credential(self, profile_id: int, kind: str) -> Optional[Dict[str, Any]]:
        """Includes the encrypted secret; for the server only."""
        with self._conn() as c:
            return self._credential(c.execute(
                f"SELECT {CREDENTIAL_PUBLIC}, secret_encrypted, secret_sha256 FROM credentials "
                "WHERE profile_id = ? AND kind = ?", (int(profile_id), kind)).fetchone())

    def list_credentials(self, profile_id: int, with_digest: bool = False) -> List[Dict[str, Any]]:
        """Public fields only (never the secret); `with_digest` adds the SHA-256 fingerprint for server use."""
        columns = CREDENTIAL_PUBLIC + (", secret_sha256" if with_digest else "")
        with self._conn() as c:
            rows = c.execute(f"SELECT {columns} FROM credentials WHERE profile_id = ? ORDER BY kind",
                             (int(profile_id),)).fetchall()
        return [self._credential(r) for r in rows]  # type: ignore[misc]

    def update_credential(self, profile_id: int, kind: str, *, authorized: Optional[bool] = None,
                          status: Optional[str] = None, status_message: Optional[str] = None,
                          checked_at: Optional[str] = None) -> bool:
        sets, args = ["updated_at = ?"], [now_iso()]
        for column, value in (("authorized", None if authorized is None else int(bool(authorized))),
                              ("status", status), ("status_message", status_message), ("checked_at", checked_at)):
            if value is not None:
                sets.append(f"{column} = ?")
                args.append(value)
        with self._conn() as c:
            return c.execute(f"UPDATE credentials SET {', '.join(sets)} WHERE profile_id = ? AND kind = ?",
                             (*args, int(profile_id), kind)).rowcount > 0

    def delete_credential(self, profile_id: int, kind: str) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM credentials WHERE profile_id = ? AND kind = ?",
                             (int(profile_id), kind)).rowcount > 0

    def delete_credentials(self, profile_id: int, *, except_kind: Optional[str] = None) -> int:
        with self._conn() as c:
            if except_kind:
                return c.execute("DELETE FROM credentials WHERE profile_id = ? AND kind != ?",
                                 (int(profile_id), except_kind)).rowcount
            return c.execute("DELETE FROM credentials WHERE profile_id = ?", (int(profile_id),)).rowcount

    def count_credentials(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM credentials").fetchone()[0])

    # ------------------------------------------------------------------ remembered browsers
    # A browser that signed in keeps a random cookie; only its SHA-256 is stored. "Continue as" lists only the
    # profiles linked to that browser.
    def link_device(self, device_sha256: str, profile_id: int) -> None:
        now = now_iso()
        with self._conn() as c:
            c.execute("INSERT INTO devices (token_sha256, profile_id, created_at, last_used_at) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT(token_sha256, profile_id) DO UPDATE SET last_used_at = excluded.last_used_at",
                      (device_sha256, int(profile_id), now, now))

    def device_linked(self, device_sha256: str, profile_id: int) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM devices WHERE token_sha256 = ? AND profile_id = ?",
                             (device_sha256, int(profile_id))).fetchone() is not None

    def device_profiles(self, device_sha256: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(f"SELECT {PROFILE_PUBLIC} FROM profiles WHERE id IN "
                             "(SELECT profile_id FROM devices WHERE token_sha256 = ?) "
                             "ORDER BY last_used_at DESC, id DESC", (device_sha256,)).fetchall()
        return [self._profile(r) for r in rows]  # type: ignore[misc]

    def unlink_device(self, device_sha256: str, profile_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM devices WHERE token_sha256 = ? AND profile_id = ?",
                             (device_sha256, int(profile_id))).rowcount > 0

    def prune_devices(self, older_than_iso: str) -> int:
        with self._conn() as c:
            return c.execute("DELETE FROM devices WHERE last_used_at < ?", (older_than_iso,)).rowcount

    # ------------------------------------------------------------------ reviews
    def save_review(self, repo: str, pr_number: int, head_sha: str, rules_hash: str, status: str,
                    result: Dict[str, Any]) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO reviews (repo, pr_number, head_sha, rules_hash, status, result_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (repo, int(pr_number), head_sha, rules_hash, status, json.dumps(result), now_iso()),
            )
            return int(cur.lastrowid)

    def update_review_result(self, review_id: int, result: Dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute("UPDATE reviews SET result_json = ? WHERE id = ?", (json.dumps(result), review_id))

    @staticmethod
    def _review_row(row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["result"] = json.loads(data.pop("result_json"))
        return data

    def get_review(self, review_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM reviews WHERE id = ?", (int(review_id),)).fetchone()
            return self._review_row(row) if row else None

    def find_review(self, repo: str, pr_number: int, head_sha: str, rules_hash: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM reviews WHERE repo = ? COLLATE NOCASE AND pr_number = ? AND head_sha = ? AND rules_hash = ? "
                "AND status = 'done' ORDER BY id DESC LIMIT 1",
                (repo, int(pr_number), head_sha, rules_hash),
            ).fetchone()
            return self._review_row(row) if row else None

    def latest_review(self, repo: str, pr_number: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM reviews WHERE repo = ? COLLATE NOCASE AND pr_number = ? ORDER BY id DESC LIMIT 1",
                (repo, int(pr_number)),
            ).fetchone()
            return self._review_row(row) if row else None

    def latest_reviews_by_pr(self, repo: str) -> Dict[int, Dict[str, Any]]:
        """pr_number -> {id, head_sha, status, created_at, result} for the newest review of each PR."""
        out: Dict[int, Dict[str, Any]] = {}
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, pr_number, head_sha, status, created_at, result_json FROM reviews WHERE repo = ? COLLATE NOCASE "
                "ORDER BY id ASC", (repo,)).fetchall()
        for row in rows:
            out[int(row["pr_number"])] = {
                "id": row["id"], "head_sha": row["head_sha"], "status": row["status"],
                "created_at": row["created_at"], "result": json.loads(row["result_json"]),
            }
        return out

    # ------------------------------------------------------------------ dismissals and decisions
    def add_dismissal(self, repo: str, rule_id: str, path: str, quote_hash: str, reason: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO dismissals (repo, rule_id, path, normalized_quote_hash, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", (repo, rule_id, path, quote_hash, reason, now_iso()))

    def remove_dismissal(self, repo: str, rule_id: str, quote_hash: str) -> bool:
        with self._conn() as c:
            return c.execute(
                "DELETE FROM dismissals WHERE repo = ? COLLATE NOCASE AND rule_id = ? AND normalized_quote_hash = ?",
                (repo, rule_id, quote_hash)).rowcount > 0

    def dismissals(self, repo: str) -> Dict[Tuple[str, str], str]:
        with self._conn() as c:
            rows = c.execute("SELECT rule_id, normalized_quote_hash, reason FROM dismissals WHERE repo = ? COLLATE NOCASE",
                             (repo,)).fetchall()
        return {(r["rule_id"], r["normalized_quote_hash"]): r["reason"] for r in rows}

    def add_decision(self, review_id: int, decision: str, comment: str,
                     profile_id: Optional[int] = None) -> Dict[str, Any]:
        created = now_iso()
        with self._conn() as c:
            c.execute("INSERT INTO decisions (review_id, decision, edited_comment, created_at, profile_id) "
                      "VALUES (?, ?, ?, ?, ?)",
                      (int(review_id), decision, comment, created, None if profile_id is None else int(profile_id)))
        return {"review_id": int(review_id), "decision": decision, "comment": comment, "created_at": created}

    def latest_decision(self, review_id: int, profile_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The user's own latest decision (decisions saved before accounts existed are visible to everyone)."""
        with self._conn() as c:
            if profile_id is None:
                row = c.execute("SELECT * FROM decisions WHERE review_id = ? ORDER BY id DESC LIMIT 1",
                                (int(review_id),)).fetchone()
            else:
                row = c.execute("SELECT * FROM decisions WHERE review_id = ? AND (profile_id = ? OR profile_id IS NULL) "
                                "ORDER BY id DESC LIMIT 1", (int(review_id), int(profile_id))).fetchone()
        if not row:
            return None
        return {"review_id": row["review_id"], "decision": row["decision"], "comment": row["edited_comment"],
                "created_at": row["created_at"]}

    # ------------------------------------------------------------------ LLM cache and events
    def cache_get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT response_json FROM llm_cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row["response_json"]) if row else None

    def cache_put(self, key: str, value: Dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO llm_cache (key, response_json, created_at) VALUES (?, ?, ?)",
                      (key, json.dumps(value), now_iso()))

    def add_event(self, job_id: str, kind: str, payload: Dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO events (job_id, ts, kind, payload_json) VALUES (?, ?, ?, ?)",
                      (job_id, now_iso(), kind, json.dumps(payload, default=str)))

    def events(self, job_id: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT ts, kind, payload_json FROM events WHERE job_id = ? ORDER BY id",
                             (job_id,)).fetchall()
        return [{"ts": r["ts"], "kind": r["kind"], "payload": json.loads(r["payload_json"])} for r in rows]
