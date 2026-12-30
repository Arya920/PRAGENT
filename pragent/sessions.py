"""Sign-in sessions and the credentials used in them, kept in this server process's memory only.

The browser holds just a random session id (inside Flask's signed, httpOnly cookie). The GitHub token and any
AI keys the user chose to use "for this session only" live here and are never written to disk or logs. A session
ends on sign-out, after `idle_seconds` without a request, or `max_seconds` after sign-in, whichever comes first.
Restarting PRAgent ends every session.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class SessionKey:
    """An AI key used for this session only."""
    key: str = field(repr=False)
    hint: str
    authorized: bool
    status: str               # valid | invalid | unverified | unchecked
    status_message: str = ""
    checked_at: Optional[str] = None


@dataclass
class Session:
    sid: str
    profile_id: int
    github_token: str = field(repr=False)
    created: float
    last_seen: float
    github: Any = None                                     # GitHub client built from the token
    ai_keys: Dict[str, SessionKey] = field(default_factory=dict)
    pools: Optional[Tuple[str, Any]] = None                # (fingerprint of the keys, llm.Pools)
    checks: Dict[str, Tuple[str, Dict[str, Any], float]] = field(default_factory=dict)  # provider -> recent check
    check_times: List[float] = field(default_factory=list)
    repo_access: Dict[str, float] = field(default_factory=dict)   # repo -> time access was confirmed
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class SessionStore:
    def __init__(self, idle_seconds: float, max_seconds: float, clock: Callable[[], float] = time.time,
                 on_end: Optional[Callable[[Session], None]] = None):
        self.idle_seconds = idle_seconds
        self.max_seconds = max_seconds
        self._clock = clock
        self._on_end = on_end
        self._lock = threading.Lock()
        self._sessions: Dict[str, Session] = {}

    def create(self, profile_id: int, github_token: str, github: Any = None) -> Session:
        now = self._clock()
        session = Session(secrets.token_urlsafe(32), int(profile_id), github_token, now, now, github)
        with self._lock:
            self._sessions[session.sid] = session
        return session

    def _expired(self, session: Session, now: float) -> bool:
        return now - session.last_seen > self.idle_seconds or now - session.created > self.max_seconds

    def get(self, sid: Optional[str], touch: bool = True) -> Optional[Session]:
        """The live session, or None (unknown, ended or expired)."""
        if not sid:
            return None
        now = self._clock()
        ended = None
        with self._lock:
            session = self._sessions.get(sid)
            if session is not None and self._expired(session, now):
                ended = self._sessions.pop(sid)
                session = None
            elif session is not None and touch:
                session.last_seen = now
        if ended is not None:
            self._finish(ended)
        return session

    def end(self, sid: Optional[str]) -> Optional[Session]:
        with self._lock:
            session = self._sessions.pop(sid, None) if sid else None
        if session is not None:
            self._finish(session)
        return session

    def end_profile(self, profile_id: int) -> int:
        with self._lock:
            ended = [s for s in self._sessions.values() if s.profile_id == int(profile_id)]
            for s in ended:
                self._sessions.pop(s.sid, None)
        for s in ended:
            self._finish(s)
        return len(ended)

    def of_profile(self, profile_id: int) -> List[Session]:
        with self._lock:
            return [s for s in self._sessions.values() if s.profile_id == int(profile_id)]

    def sweep(self) -> int:
        now = self._clock()
        with self._lock:
            ended = [s for s in self._sessions.values() if self._expired(s, now)]
            for s in ended:
                self._sessions.pop(s.sid, None)
        for s in ended:
            self._finish(s)
        return len(ended)

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)

    def _finish(self, session: Session) -> None:
        if self._on_end is not None:
            try:
                self._on_end(session)
            except Exception:
                pass
        # forget the secrets right away rather than waiting for garbage collection of the object
        session.github_token = ""
        session.github = None
        session.ai_keys.clear()
        session.checks.clear()
        session.pools = None
