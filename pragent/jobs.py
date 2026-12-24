"""Background review jobs: one worker thread, one review at a time (protects LLM and GitHub rate limits)."""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional

from .pipeline import Deps, PipelineError, run_review
from .store import now_iso
from .trace import Tracer

log = logging.getLogger("pragent.jobs")
MAX_KEPT_JOBS = 200


class Job:
    def __init__(self, repo: str, number: int, force: bool, tracer: Tracer, deps: Optional[Deps] = None):
        self.id = tracer.job_id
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
        self.error: Optional[Dict[str, str]] = None
        self.partial: Dict[str, Any] = {}

    def snapshot(self, position: Optional[int] = None) -> Dict[str, Any]:
        trace = self.tracer.snapshot()
        return {
            "job_id": self.id, "repo": self.repo, "pr_number": self.number, "force": self.force,
            "status": self.status, "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "review_id": self.review_id, "error": self.error,
            "queue_position": position, "partial": dict(self.partial),
            "steps": trace["steps"],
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
    def submit(self, repo: str, number: int, force: bool = False, deps: Optional[Deps] = None) -> Job:
        """Queue a review. `deps` carries the caller's GitHub client; defaults to the factory's."""
        with self._lock:
            active = self._active_locked(repo, number)
            if active:
                return active
            deps = deps or self._deps_factory()
            tracer = Tracer(uuid.uuid4().hex[:12], store=deps.store,
                            model=deps.llm.model if deps.llm else "none",
                            provider=deps.llm.provider if deps.llm else "none")
            job = Job(repo, number, force, tracer, deps)
            self._jobs[job.id] = job
            while len(self._jobs) > MAX_KEPT_JOBS:
                oldest_id = next(iter(self._jobs))
                if self._jobs[oldest_id].status in ("queued", "running"):
                    break
                self._jobs.pop(oldest_id)
        self._queue.put(job.id)
        return job

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return job.snapshot(self._position_locked(job))

    def active(self, repo: str, number: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._active_locked(repo, number)
            return job.snapshot(self._position_locked(job)) if job else None

    def active_numbers(self, repo: str) -> Dict[int, str]:
        with self._lock:
            return {j.number: j.status for j in self._jobs.values()
                    if j.repo.lower() == repo.lower() and j.status in ("queued", "running")}

    def wait(self, job_id: str, timeout: float = 30.0) -> Optional[Dict[str, Any]]:
        """Block until the job finishes (used by tests and the eval harness)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = self.get(job_id)
            if snap is None or snap["status"] in ("done", "failed"):
                return snap
            time.sleep(0.05)
        return self.get(job_id)

    # ------------------------------------------------------------------ internals
    def _active_locked(self, repo: str, number: int) -> Optional[Job]:
        for job in self._jobs.values():
            if job.repo.lower() == repo.lower() and job.number == number and job.status in ("queued", "running"):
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
            if job is None:
                continue
            self.run_job(job)

    def run_job(self, job: Job) -> None:
        job.status = "running"
        job.started_at = now_iso()
        job.tracer.event("job", {"status": "running", "repo": job.repo, "pr": job.number, "force": job.force})
        try:
            deps = job.deps or self._deps_factory()
            job.review_id = self._runner(deps, job.repo, job.number, job.tracer, force=job.force,
                                         on_partial=lambda p: job.partial.update(p))
            job.status = "done"
        except PipelineError as exc:
            job.error = {"code": exc.code, "message": exc.message}
            job.status = "failed"
        except Exception:  # never leak internals to the UI
            log.exception("review job %s failed", job.id)
            job.error = {"code": "internal_error",
                         "message": "The review failed unexpectedly. Details are in the server log."}
            job.status = "failed"
        finally:
            job.finished_at = now_iso()
            job.tracer.event("job", {"status": job.status, "review_id": job.review_id, "error": job.error})
