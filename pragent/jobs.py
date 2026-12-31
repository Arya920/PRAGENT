"""Background review jobs: one review at a time (protects LLM and GitHub rate limits); inside a review the
worker models run in parallel. Jobs can be cancelled; failures carry a plain-English explanation."""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional

from .errors import describe
from .pipeline import Deps, PipelineError, run_review
from .store import now_iso
from .trace import Tracer

log = logging.getLogger("pragent.jobs")
MAX_KEPT_JOBS = 200
ACTIVITY_IN_SNAPSHOT = 60
FINAL_STATES = ("done", "failed", "cancelled")
ANY = object()   # owner filter that matches every job (tests, the evaluation harness)


class Job:
    def __init__(self, repo: str, number: int, force: bool, tracer: Tracer, deps: Optional[Deps] = None,
                 owner: Optional[int] = None, sid: Optional[str] = None):
        self.id = tracer.job_id
        self.owner = owner      # profile that started the review; only it can see or stop the job
        self.sid = sid          # sign-in session that started it; signing out stops the job
        self.repo = repo
        self.number = number
        self.force = force
        self.tracer = tracer
        self.deps = deps
        self.status = "queued"
        self.created_at = now_iso()
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.review_id: Optional[int] = None
        self.error: Optional[Dict[str, Any]] = None
        self.partial: Dict[str, Any] = {}
        self.cancel_requested = False
        self.purge = False      # the owner's account was deleted: forget the job once it stops

    def should_stop(self) -> Optional[str]:
        return "cancelled" if self.cancel_requested else None

    def snapshot(self, position: Optional[int] = None) -> Dict[str, Any]:
        trace = self.tracer.snapshot()
        return {
            "job_id": self.id, "repo": self.repo, "pr_number": self.number, "force": self.force,
            "status": self.status, "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "review_id": self.review_id, "error": self.error,
            "queue_position": position, "partial": dict(self.partial),
            "cancel_requested": self.cancel_requested,
            "steps": trace["steps"],
            "activity": trace["activity"][-ACTIVITY_IN_SNAPSHOT:],
            "models": trace["models"],
            "totals": {k: trace[k] for k in ("tokens_in", "tokens_out", "llm_calls", "cache_hits", "seconds",
                                             "model", "provider")},
        }


class JobManager:
    def __init__(self, deps_factory: Callable[[], Deps], start: bool = True,
                 runner: Callable[..., int] = run_review):
        self._deps_factory = deps_factory
        self._runner = runner
        self._jobs: "OrderedDict[str, Job]" = OrderedDict()
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        if start:
            self.start()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="pragent-review-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(None)

    # ------------------------------------------------------------------ public
    def submit(self, repo: str, number: int, force: bool = False, deps: Optional[Deps] = None,
               owner: Optional[int] = None, sid: Optional[str] = None) -> Job:
        """Queue a review. `deps` carries the caller's GitHub client and AI models; defaults to the factory's."""
        with self._lock:
            active = self._active_locked(repo, number, owner)
            if active:
                return active
            deps = deps or self._deps_factory()
            tracer = Tracer(uuid.uuid4().hex[:12], store=deps.store,
                            model=deps.llm.label if deps.llm else "none",
                            provider=deps.llm.provider if deps.llm else "none", owner=owner)
            job = Job(repo, number, force, tracer, deps, owner=owner, sid=sid)
            self._jobs[job.id] = job
            while len(self._jobs) > MAX_KEPT_JOBS:
                oldest_id = next(iter(self._jobs))
                if self._jobs[oldest_id].status in ("queued", "running"):
                    break
                self._jobs.pop(oldest_id)
        self._queue.put(job.id)
        return job

    def _owned_locked(self, job_id: str, owner: Any) -> Optional[Job]:
        job = self._jobs.get(job_id)
        return job if job is not None and (owner is ANY or job.owner == owner) else None

    def get(self, job_id: str, owner: Any = ANY) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._owned_locked(job_id, owner)
            return job.snapshot(self._position_locked(job)) if job else None

    def active(self, repo: str, number: int, owner: Any = ANY) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._active_locked(repo, number, owner)
            return job.snapshot(self._position_locked(job)) if job else None

    def active_numbers(self, repo: str, owner: Any = ANY) -> Dict[int, str]:
        with self._lock:
            return {j.number: j.status for j in self._jobs.values()
                    if j.repo.lower() == repo.lower() and j.status in ("queued", "running")
                    and (owner is ANY or j.owner == owner)}

    def cancel(self, job_id: str, owner: Any = ANY) -> Optional[Dict[str, Any]]:
        """Stop a job. A queued job is cancelled at once; a running one stops at its next model call or step."""
        with self._lock:
            job = self._owned_locked(job_id, owner)
            if job is None:
                return None
            self._cancel_locked(job)
            return job.snapshot(self._position_locked(job))

    def cancel_where(self, *, sid: Optional[str] = None, owner: Optional[int] = None) -> int:
        """Stop every unfinished job of a session (sign-out, expiry) or of a profile (account deleted)."""
        stopped = 0
        with self._lock:
            for job in self._jobs.values():
                if job.status in ("queued", "running") and \
                        ((sid is not None and job.sid == sid) or (owner is not None and job.owner == owner)):
                    self._cancel_locked(job)
                    stopped += 1
        return stopped

    def purge_owner(self, owner: int) -> int:
        """Account deleted: stop the profile's unfinished jobs and forget all of its jobs, including their
        in-memory activity and partial results. A running job is forgotten as soon as it stops."""
        removed = 0
        with self._lock:
            for job_id, job in list(self._jobs.items()):
                if job.owner != owner:
                    continue
                self._cancel_locked(job)
                if job.status == "running":
                    job.purge = True
                else:
                    self._jobs.pop(job_id, None)
                removed += 1
        return removed

    @staticmethod
    def _cancel_locked(job: Job) -> None:
        if job.status == "queued":
            job.status = "cancelled"
            job.finished_at = now_iso()
            job.error = describe("cancelled")
            job.deps = None
        elif job.status == "running":
            job.cancel_requested = True

    def wait(self, job_id: str, timeout: float = 30.0) -> Optional[Dict[str, Any]]:
        """Block until the job finishes (used by tests and the eval harness)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = self.get(job_id)
            if snap is None or snap["status"] in FINAL_STATES:
                return snap
            time.sleep(0.05)
        return self.get(job_id)

    # ------------------------------------------------------------------ internals
    def _active_locked(self, repo: str, number: int, owner: Any = ANY) -> Optional[Job]:
        for job in self._jobs.values():
            if job.repo.lower() == repo.lower() and job.number == number and job.status in ("queued", "running") \
                    and (owner is ANY or job.owner == owner):
                return job
        return None

    def _position_locked(self, job: Job) -> Optional[int]:
        if job.status != "queued":
            return None
        waiting = [j for j in self._jobs.values() if j.status in ("queued", "running")]
        return waiting.index(job)

    def _loop(self) -> None:
        while True:
            job_id = self._queue.get()
            if job_id is None:
                return
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                job.status = "running"         # claimed under the lock, so a cancel cannot slip in between
                job.started_at = now_iso()
            self.run_job(job)

    def run_job(self, job: Job) -> None:
        job.status = "running"
        job.started_at = job.started_at or now_iso()
        job.tracer.event("job", {"status": "running", "repo": job.repo, "pr": job.number, "force": job.force})
        status = "failed"
        try:
            deps = job.deps or self._deps_factory()
            job.review_id = self._runner(deps, job.repo, job.number, job.tracer, force=job.force,
                                         on_partial=lambda p: job.partial.update(p), should_stop=job.should_stop)
            status = "done"
        except PipelineError as exc:
            job.error = describe(exc.code, exc.message)
            status = "cancelled" if exc.code == "cancelled" else "failed"
            if status == "failed":
                job.tracer.say(f"The review stopped: {job.error['title']}.", "error")
        except Exception as exc:  # never leak internals to the UI
            log.exception("review job %s failed", job.id)
            job.error = describe("internal_error", type(exc).__name__)
        finally:
            job.deps = None   # drop the user's GitHub client and AI keys as soon as the review is over
            job.tracer.event("job", {"status": status, "review_id": job.review_id, "error": job.error})
            job.finished_at = now_iso()
            job.status = status   # published last: whoever sees the final status also sees the complete record
            if job.purge:
                with self._lock:
                    self._jobs.pop(job.id, None)
