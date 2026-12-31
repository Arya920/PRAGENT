"""SQLite storage (standard library). One connection per call; safe across threads.

Everything a user creates is owned by their profile (`profile_id`): saved credentials, remembered browsers, saved
repositories, reviews, decisions, dismissed findings, cached AI answers and review events. Deleting an account
removes all of it in one transaction (`delete_account`). Rows written with no owner (profile_id NULL) come only
from the offline evaluation harness and tests.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

log = logging.getLogger("pragent.store")
ANY_OWNER = object()   # get_review(): no owner filter (server internals, tests, the evaluation harness)
# An insert carrying an owner happens only while that profile exists, so work still in flight when an account is
# deleted cannot write data for it again. Profile ids are AUTOINCREMENT and never reused.
_OWNER_ALIVE = "(? IS NULL OR EXISTS (SELECT 1 FROM profiles WHERE id = ?))"

DISMISSALS_TABLE = """
CREATE TABLE IF NOT EXISTS dismissals (
    profile_id INTEGER,
    repo TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    path TEXT NOT NULL,
    normalized_quote_hash TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, repo, rule_id, normalized_quote_hash)
);"""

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
    created_at TEXT NOT NULL,
    profile_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_reviews_pr ON reviews(repo, pr_number, created_at);
""" + DISMISSALS_TABLE + """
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
    created_at TEXT NOT NULL,
    profile_id INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    profile_id INTEGER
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
        # Older versions shared reviews, dismissals, cached AI answers and events between all users, so their
        # owner cannot be known. They are deleted rather than hidden: a deleted account's data must not survive,
        # and hidden-but-kept rows would. Reviews can be run again.
        purged: Dict[str, int] = {}
        for table in ("reviews", "llm_cache", "events"):
            if "profile_id" not in columns(table):
                c.execute(f"ALTER TABLE {table} ADD COLUMN profile_id INTEGER")
                purged[table] = c.execute(f"DELETE FROM {table}").rowcount
        if "profile_id" not in columns("dismissals"):
            purged["dismissals"] = c.execute("SELECT COUNT(*) FROM dismissals").fetchone()[0]
            c.execute("DROP TABLE dismissals")
            c.execute(DISMISSALS_TABLE)
        if purged:
            purged["decisions"] = c.execute("DELETE FROM decisions WHERE profile_id IS NULL OR review_id NOT IN "
                                            "(SELECT id FROM reviews)").rowcount
            if any(purged.values()):
                log.warning("Upgraded the database to per-user data. Removed data saved by an older PRAgent version "
                            "that had no owner (it was shared by every user): %s. Run those reviews again.",
                            ", ".join(f"{n} {t}" for t, n in purged.items() if n))
        c.execute("CREATE INDEX IF NOT EXISTS idx_reviews_owner ON reviews(profile_id, repo, pr_number)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_dismissals_owner ON dismissals(profile_id, repo)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_llm_cache_owner ON llm_cache(profile_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_llm_cache_created ON llm_cache(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_events_owner ON events(profile_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_decisions_owner ON decisions(profile_id)")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """One transaction: committed when the block succeeds, rolled back when it raises."""
        with self._lock:
            if str(self.path) == ":memory:":
                if self._memory_conn is None:
                    self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
                    self._memory_conn.row_factory = sqlite3.Row
                conn = self._memory_conn
                try:
                    yield conn
                except BaseException:
                    conn.rollback()   # the connection is shared: never let a failed block's changes leak out
                    raise
                conn.commit()
                return
            conn = sqlite3.connect(str(self.path), timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _profiles_ever_existed(self, c: sqlite3.Connection) -> bool:
        row = c.execute("SELECT seq FROM sqlite_sequence WHERE name = 'profiles'").fetchone()
        return bool(row and row[0])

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
                c.execute("INSERT OR IGNORE INTO profile_repos (profile_id, full_name, added_at) "
                          f"SELECT ?, ?, ? WHERE {_OWNER_ALIVE}",
                          (int(profile_id), full_name, now_iso(), int(profile_id), int(profile_id)))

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
                removed = c.execute("DELETE FROM profile_repos WHERE profile_id = ? AND full_name = ? COLLATE NOCASE",
                                    (int(profile_id), full_name)).rowcount > 0
                self._drop_orphan_repos(c, [full_name])
                return removed
            c.execute("DELETE FROM profile_repos WHERE full_name = ? COLLATE NOCASE", (full_name,))
            return c.execute("DELETE FROM repos WHERE full_name = ? COLLATE NOCASE", (full_name,)).rowcount > 0

    def _drop_orphan_repos(self, c: sqlite3.Connection, names: Optional[List[str]] = None) -> int:
        """Repository metadata nobody has saved any more (`names`: only these). Kept while no profile has ever
        existed, because the first profile adopts the repositories saved before profiles."""
        if not self._profiles_ever_existed(c):
            return 0
        orphan = ("NOT EXISTS (SELECT 1 FROM profile_repos l WHERE l.full_name = repos.full_name COLLATE NOCASE)")
        if names is None:
            return c.execute(f"DELETE FROM repos WHERE {orphan}").rowcount
        removed = 0
        for name in names:
            removed += c.execute(f"DELETE FROM repos WHERE full_name = ? COLLATE NOCASE AND {orphan}",
                                 (name,)).rowcount
        return removed

    def prune_orphan_repos(self) -> int:
        with self._conn() as c:
            return self._drop_orphan_repos(c)

    # ------------------------------------------------------------------ profiles
    # A profile is the GitHub account (identified by login). Secrets live in `credentials`, already encrypted
    # (see vault.py); public reads never include them.
    def save_profile(self, name: str, github_login: str, avatar_url: str, save_github_token: bool) -> Dict[str, Any]:
        now = now_iso()
        with self._conn() as c:
            # Only a database from before profiles existed has repositories without an owner to hand over. After an
            # account is deleted, signing up again must start empty, so "no profiles right now" is not enough.
            adopt = not self._profiles_ever_existed(c)
            c.execute(
                """INSERT INTO profiles (name, github_login, avatar_url, token_sha256, token_encrypted, created_at,
                   last_used_at, save_github_token, consent_updated_at) VALUES (?, ?, ?, '', X'', ?, ?, ?, ?)
                   ON CONFLICT(github_login) DO UPDATE SET name=excluded.name, avatar_url=excluded.avatar_url,
                   last_used_at=excluded.last_used_at, save_github_token=excluded.save_github_token,
                   consent_updated_at=excluded.consent_updated_at""",
                (name, github_login, avatar_url, now, now, int(bool(save_github_token)), now))
            profile_id = int(c.execute("SELECT id FROM profiles WHERE github_login = ?", (github_login,)).fetchone()[0])
            if adopt:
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

    def get_profile_by_login(self, github_login: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            return self._profile(c.execute(f"SELECT {PROFILE_PUBLIC} FROM profiles WHERE github_login = ?",
                                           (github_login,)).fetchone())

    def touch_profile(self, profile_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE profiles SET last_used_at = ? WHERE id = ?", (now_iso(), int(profile_id)))

    # Everything an account owns, in deletion order (children before the rows they point to).
    ACCOUNT_TABLES = ("decisions", "dismissals", "reviews", "llm_cache", "events", "credentials", "devices",
                      "profile_repos")

    def delete_account(self, profile_id: int, *, attempts: int = 3) -> Dict[str, int]:
        """Delete the account and everything it owns in ONE transaction: either all of it is gone, or nothing
        changed and the error is raised. Deleted pages are overwritten (secure_delete), so saved secrets do not
        linger in the database file. Idempotent: an account that is already gone returns zero counts.
        Retries briefly when another process holds the database lock."""
        pid = int(profile_id)
        for attempt in range(1, attempts + 1):
            try:
                with self._conn() as c:
                    c.execute("PRAGMA secure_delete = ON")
                    c.execute("BEGIN IMMEDIATE")
                    saved = [r[0] for r in c.execute("SELECT full_name FROM profile_repos WHERE profile_id = ?",
                                                     (pid,))]
                    counts: Dict[str, int] = {}
                    counts["decisions"] = c.execute(
                        "DELETE FROM decisions WHERE profile_id = ? OR review_id IN "
                        "(SELECT id FROM reviews WHERE profile_id = ?)", (pid, pid)).rowcount
                    for table in self.ACCOUNT_TABLES[1:]:
                        counts[table] = c.execute(f"DELETE FROM {table} WHERE profile_id = ?", (pid,)).rowcount
                    counts["repos"] = self._drop_orphan_repos(c, saved)
                    counts["profiles"] = c.execute("DELETE FROM profiles WHERE id = ?", (pid,)).rowcount
                    return counts
            except sqlite3.OperationalError as exc:
                busy = "locked" in str(exc).lower() or "busy" in str(exc).lower()
                if not busy or attempt == attempts:
                    raise
                log.warning("Database busy while deleting an account (attempt %d of %d); retrying.", attempt,
                            attempts)
                time.sleep(0.25 * attempt)
        raise AssertionError("unreachable")

    def owned_counts(self, profile_id: int) -> Dict[str, int]:
        """How many rows each table still holds for this owner (the account-deletion check and tests)."""
        pid = int(profile_id)
        with self._conn() as c:
            out = {t: int(c.execute(f"SELECT COUNT(*) FROM {t} WHERE profile_id = ?", (pid,)).fetchone()[0])
                   for t in self.ACCOUNT_TABLES}
            out["profiles"] = int(c.execute("SELECT COUNT(*) FROM profiles WHERE id = ?", (pid,)).fetchone()[0])
        return out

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
        pid = int(profile_id)
        with self._conn() as c:
            c.execute(
                f"""INSERT INTO credentials (profile_id, kind, secret_encrypted, secret_sha256, hint, authorized, status,
                   status_message, checked_at, created_at, updated_at)
                   SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE {_OWNER_ALIVE}
                   ON CONFLICT(profile_id, kind) DO UPDATE SET secret_encrypted=excluded.secret_encrypted,
                   secret_sha256=excluded.secret_sha256, hint=excluded.hint, authorized=excluded.authorized,
                   status=excluded.status, status_message=excluded.status_message, checked_at=excluded.checked_at,
                   updated_at=excluded.updated_at""",
                (pid, kind, sqlite3.Binary(encrypted), sha256, hint, int(bool(authorized)), status,
                 status_message, checked_at, now, now, pid, pid))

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
        pid = int(profile_id)
        with self._conn() as c:
            c.execute("INSERT INTO devices (token_sha256, profile_id, created_at, last_used_at) "
                      f"SELECT ?, ?, ?, ? WHERE {_OWNER_ALIVE} "
                      "ON CONFLICT(token_sha256, profile_id) DO UPDATE SET last_used_at = excluded.last_used_at",
                      (device_sha256, pid, now, now, pid, pid))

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
    # A review belongs to the profile that ran it. `profile_id` None is the owner-less data of the offline
    # evaluation harness and tests; `IS ?` matches it exactly, so owner-less rows never mix with a user's rows.
    def save_review(self, repo: str, pr_number: int, head_sha: str, rules_hash: str, status: str,
                    result: Dict[str, Any], profile_id: Optional[int] = None) -> Optional[int]:
        """The new review's id, or None when its owner's account was deleted while the review ran."""
        owner = None if profile_id is None else int(profile_id)
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO reviews (repo, pr_number, head_sha, rules_hash, status, result_json, created_at, "
                f"profile_id) SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE {_OWNER_ALIVE}",
                (repo, int(pr_number), head_sha, rules_hash, status, json.dumps(result), now_iso(), owner,
                 owner, owner),
            )
            return int(cur.lastrowid) if cur.rowcount > 0 else None

    def update_review_result(self, review_id: int, result: Dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute("UPDATE reviews SET result_json = ? WHERE id = ?", (json.dumps(result), review_id))

    @staticmethod
    def _review_row(row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["result"] = json.loads(data.pop("result_json"))
        return data

    def get_review(self, review_id: int, profile_id: Any = ANY_OWNER) -> Optional[Dict[str, Any]]:
        """`profile_id`: only that owner's review (None = owner-less); leave out for no owner check."""
        with self._conn() as c:
            if profile_id is ANY_OWNER:
                row = c.execute("SELECT * FROM reviews WHERE id = ?", (int(review_id),)).fetchone()
            else:
                row = c.execute("SELECT * FROM reviews WHERE id = ? AND profile_id IS ?",
                                (int(review_id), profile_id)).fetchone()
            return self._review_row(row) if row else None

    def find_review(self, repo: str, pr_number: int, head_sha: str, rules_hash: str,
                    profile_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM reviews WHERE profile_id IS ? AND repo = ? COLLATE NOCASE AND pr_number = ? "
                "AND head_sha = ? AND rules_hash = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                (profile_id, repo, int(pr_number), head_sha, rules_hash),
            ).fetchone()
            return self._review_row(row) if row else None

    def latest_review(self, repo: str, pr_number: int, profile_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM reviews WHERE profile_id IS ? AND repo = ? COLLATE NOCASE AND pr_number = ? "
                "ORDER BY id DESC LIMIT 1", (profile_id, repo, int(pr_number)),
            ).fetchone()
            return self._review_row(row) if row else None

    def latest_reviews_by_pr(self, repo: str, profile_id: Optional[int] = None) -> Dict[int, Dict[str, Any]]:
        """pr_number -> {id, head_sha, status, created_at, result} for the owner's newest review of each PR."""
        out: Dict[int, Dict[str, Any]] = {}
        with self._conn() as c:
            rows = c.execute(
                "SELECT r.id, r.pr_number, r.head_sha, r.status, r.created_at, r.result_json FROM reviews r "
                "JOIN (SELECT pr_number, MAX(id) AS id FROM reviews WHERE profile_id IS ? AND repo = ? COLLATE NOCASE "
                "GROUP BY pr_number) newest ON newest.id = r.id", (profile_id, repo)).fetchall()
        for row in rows:
            out[int(row["pr_number"])] = {
                "id": row["id"], "head_sha": row["head_sha"], "status": row["status"],
                "created_at": row["created_at"], "result": json.loads(row["result_json"]),
            }
        return out

    # ------------------------------------------------------------------ dismissals and decisions
    def add_dismissal(self, repo: str, rule_id: str, path: str, quote_hash: str, reason: str,
                      profile_id: Optional[int] = None) -> None:
        owner = None if profile_id is None else int(profile_id)
        with self._conn() as c:
            c.execute("DELETE FROM dismissals WHERE profile_id IS ? AND repo = ? COLLATE NOCASE AND rule_id = ? "
                      "AND normalized_quote_hash = ?", (owner, repo, rule_id, quote_hash))
            c.execute("INSERT INTO dismissals (profile_id, repo, rule_id, path, normalized_quote_hash, reason, "
                      f"created_at) SELECT ?, ?, ?, ?, ?, ?, ? WHERE {_OWNER_ALIVE}",
                      (owner, repo, rule_id, path, quote_hash, reason, now_iso(), owner, owner))

    def remove_dismissal(self, repo: str, rule_id: str, quote_hash: str, profile_id: Optional[int] = None) -> bool:
        with self._conn() as c:
            return c.execute(
                "DELETE FROM dismissals WHERE profile_id IS ? AND repo = ? COLLATE NOCASE AND rule_id = ? "
                "AND normalized_quote_hash = ?", (profile_id, repo, rule_id, quote_hash)).rowcount > 0

    def dismissals(self, repo: str, profile_id: Optional[int] = None) -> Dict[Tuple[str, str], str]:
        with self._conn() as c:
            rows = c.execute("SELECT rule_id, normalized_quote_hash, reason FROM dismissals "
                             "WHERE profile_id IS ? AND repo = ? COLLATE NOCASE", (profile_id, repo)).fetchall()
        return {(r["rule_id"], r["normalized_quote_hash"]): r["reason"] for r in rows}

    def add_decision(self, review_id: int, decision: str, comment: str,
                     profile_id: Optional[int] = None) -> Dict[str, Any]:
        created = now_iso()
        owner = None if profile_id is None else int(profile_id)
        with self._conn() as c:
            c.execute("INSERT INTO decisions (review_id, decision, edited_comment, created_at, profile_id) "
                      f"SELECT ?, ?, ?, ?, ? WHERE {_OWNER_ALIVE}",
                      (int(review_id), decision, comment, created, owner, owner, owner))
        return {"review_id": int(review_id), "decision": decision, "comment": comment, "created_at": created}

    def latest_decision(self, review_id: int, profile_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The owner's latest decision on a review (None = owner-less decisions of tests and evaluation)."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM decisions WHERE review_id = ? AND profile_id IS ? ORDER BY id DESC LIMIT 1",
                            (int(review_id), profile_id)).fetchone()
        if not row:
            return None
        return {"review_id": row["review_id"], "decision": row["decision"], "comment": row["edited_comment"],
                "created_at": row["created_at"]}

    # ------------------------------------------------------------------ LLM cache and events
    # Cached AI answers are per user: the key mixes in the owner, so two users never share (or overwrite) an
    # entry, and deleting an account deletes its entries. `cache_for(pid)` is the view handed to model clients.
    @staticmethod
    def _cache_key(key: str, profile_id: Optional[int]) -> str:
        if profile_id is None:
            return key
        return hashlib.sha256(f"profile:{int(profile_id)}:{key}".encode("utf-8")).hexdigest()

    def cache_get(self, key: str, profile_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT response_json FROM llm_cache WHERE key = ? AND profile_id IS ?",
                            (self._cache_key(key, profile_id), profile_id)).fetchone()
        return json.loads(row["response_json"]) if row else None

    def cache_put(self, key: str, value: Dict[str, Any], profile_id: Optional[int] = None) -> None:
        owner = None if profile_id is None else int(profile_id)
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO llm_cache (key, response_json, created_at, profile_id) "
                      f"SELECT ?, ?, ?, ? WHERE {_OWNER_ALIVE}",
                      (self._cache_key(key, owner), json.dumps(value), now_iso(), owner, owner, owner))

    def cache_for(self, profile_id: int) -> "OwnerCache":
        return OwnerCache(self, int(profile_id))

    def prune_cache(self, older_than_iso: str) -> int:
        with self._conn() as c:
            return c.execute("DELETE FROM llm_cache WHERE created_at < ?", (older_than_iso,)).rowcount

    def add_event(self, job_id: str, kind: str, payload: Dict[str, Any], profile_id: Optional[int] = None) -> None:
        owner = None if profile_id is None else int(profile_id)
        with self._conn() as c:
            c.execute("INSERT INTO events (job_id, ts, kind, payload_json, profile_id) "
                      f"SELECT ?, ?, ?, ?, ? WHERE {_OWNER_ALIVE}",
                      (job_id, now_iso(), kind, json.dumps(payload, default=str), owner, owner, owner))

    def events(self, job_id: str) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT ts, kind, payload_json FROM events WHERE job_id = ? ORDER BY id",
                             (job_id,)).fetchall()
        return [{"ts": r["ts"], "kind": r["kind"], "payload": json.loads(r["payload_json"])} for r in rows]


class OwnerCache:
    """One user's slice of the LLM answer cache (what `OpenAICompatibleClient(cache=...)` expects)."""

    def __init__(self, store: Store, profile_id: int):
        self.store = store
        self.profile_id = profile_id

    def cache_get(self, key: str) -> Optional[Dict[str, Any]]:
        return self.store.cache_get(key, self.profile_id)

    def cache_put(self, key: str, value: Dict[str, Any]) -> None:
        self.store.cache_put(key, value, self.profile_id)
