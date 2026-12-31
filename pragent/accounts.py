"""Deleting an account. Every entry point (the sign-up page and My Account) goes through `AccountService.delete`,
so an account is always removed the same, complete way.

Order matters. The database is cleared first, in one transaction (Store.delete_account): if that fails nothing
was deleted and the caller is told so. Only then is the process memory cleared: running or queued reviews are
stopped and forgotten, every sign-in session of the account ends (which also drops its in-memory GitHub token, AI
keys and model clients), and per-user caches are emptied. Anything still in flight cannot write the account back:
every insert of user data checks that its owner still exists.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("pragent.accounts")


@dataclass
class DeletionReport:
    profile_id: int
    removed: Dict[str, int]                                 # table -> rows deleted
    warnings: List[str] = field(default_factory=list)       # in-memory clean-up steps that failed

    @property
    def existed(self) -> bool:
        return self.removed.get("profiles", 0) > 0


class AccountService:
    def __init__(self, store: Any, jobs: Any, sessions: Any,
                 forget_memory: Optional[Callable[[int], int]] = None):
        self.store = store
        self.jobs = jobs
        self.sessions = sessions
        self.forget_memory = forget_memory      # per-user in-memory caches of the web app (repository briefs)
        self._lock = threading.Lock()           # deletions are rare; one at a time keeps them simple and safe

    def delete(self, profile_id: int) -> DeletionReport:
        """Delete the account and all its data. Raises (and deletes nothing) when the database step fails."""
        pid = int(profile_id)
        with self._lock:
            removed = self.store.delete_account(pid)
            warnings: List[str] = []
            steps = (("stop and forget its reviews in progress", lambda: self.jobs.purge_owner(pid)),
                     ("end its sign-in sessions", lambda: self.sessions.end_profile(pid)),
                     ("clear its cached data in memory", lambda: self.forget_memory(pid) if self.forget_memory else 0))
            for what, step in steps:
                try:
                    step()
                except Exception:
                    log.exception("Account %s: could not %s", pid, what)
                    warnings.append(f"Could not {what}; it is cleared when PRAgent restarts.")
            log.info("Account %s deleted (%s)", pid,
                     ", ".join(f"{n} {t}" for t, n in removed.items() if n) or "nothing was stored")
            return DeletionReport(pid, removed, warnings)
