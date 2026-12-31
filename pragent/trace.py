"""Local trace of every review (always on): stages, a plain-English activity feed, model usage, tool calls.
Optional Future AGI TraceAI export. Thread-safe: worker agents report from several threads."""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, List, Optional

log = logging.getLogger("pragent.trace")

STEPS = [
    ("read", "Reading the pull request"),
    ("plan", "Planning the review"),
    ("check", "Checking the rules"),
    ("verify", "Double-checking findings"),
    ("verdict", "Writing the verdict"),
]
STEP_LABELS = dict(STEPS)
ACTIVITY_KEEP = 400

_otel_lock = threading.Lock()
_otel_tracer: Any = None
_otel_tried = False


def _traceai_tracer() -> Any:
    """OpenTelemetry tracer registered with Future AGI, or None. Never raises."""
    global _otel_tracer, _otel_tried
    if os.environ.get("TRACEAI_ENABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
        return None
    with _otel_lock:
        if _otel_tried:
            return _otel_tracer
        _otel_tried = True
        try:
            if not (os.environ.get("FI_API_KEY") and os.environ.get("FI_SECRET_KEY")):
                return None
            from fi_instrumentation import register  # type: ignore
            from fi_instrumentation.fi_types import ProjectType  # type: ignore

            provider = register(project_type=ProjectType.OBSERVE, project_name="pragent")
            _otel_tracer = provider.get_tracer("pragent")
        except Exception:  # missing packages or keys: silently skip
            _otel_tracer = None
        return _otel_tracer


class Tracer:
    def __init__(self, job_id: str, store: Any = None, on_update: Optional[Callable[[], None]] = None,
                 model: str = "", provider: str = "", owner: Optional[int] = None):
        self.job_id = job_id
        self.store = store
        self.owner = owner      # profile whose review this is; its stored events are deleted with the account
        self.on_update = on_update
        self.model = model
        self.provider = provider
        self.steps: List[Dict[str, Any]] = [
            {"name": name, "label": label, "status": "pending", "seconds": None, "tokens_in": 0, "tokens_out": 0,
             "llm_calls": 0, "cache_hits": 0, "detail": "", "tool_calls": [], "notes": [], "progress": None}
            for name, label in STEPS
        ]
        self.activity: List[Dict[str, Any]] = []
        self.models: Dict[str, Dict[str, Any]] = {}
        self.started = time.time()
        self._current: Optional[Dict[str, Any]] = None
        self._lock = threading.RLock()
        self._otel = _traceai_tracer()

    def _step(self, name: Optional[str]) -> Optional[Dict[str, Any]]:
        if name is None:
            return self._current
        return next((s for s in self.steps if s["name"] == name), None)

    def _changed(self) -> None:
        if self.on_update:
            try:
                self.on_update()
            except Exception:  # noqa: BLE001
                log.exception("trace update callback failed")

    def event(self, kind: str, payload: Dict[str, Any]) -> None:
        if self.store is not None:
            try:
                self.store.add_event(self.job_id, kind, payload, profile_id=self.owner)
            except Exception:
                log.exception("could not store trace event")

    @contextmanager
    def step(self, name: str):
        with self._lock:
            step = self._step(name)
            step["status"] = "running"
            self._current = step
        started = time.time()
        self._changed()
        span_cm = self._otel.start_as_current_span(f"pragent.{name}") if self._otel else None
        span = span_cm.__enter__() if span_cm else None
        try:
            yield step
            with self._lock:
                if step["status"] == "running":
                    step["status"] = "done"
        except Exception:
            with self._lock:
                step["status"] = "failed"
            raise
        finally:
            with self._lock:
                step["seconds"] = round(time.time() - started, 2)
                if self._current is step:
                    self._current = None
                record = {k: step[k] for k in ("name", "status", "seconds", "tokens_in", "tokens_out", "llm_calls",
                                                "cache_hits", "detail")}
            if span is not None:
                try:
                    for key in ("tokens_in", "tokens_out", "llm_calls", "cache_hits"):
                        span.set_attribute(f"pragent.{key}", step[key])
                    span.set_attribute("pragent.status", step["status"])
                    span_cm.__exit__(None, None, None)
                except Exception:
                    pass
            self.event("step", record)
            self._changed()

    def skip(self, name: str, reason: str) -> None:
        with self._lock:
            step = self._step(name)
            step["status"] = "skipped"
            step["detail"] = reason
        self.event("step", {"name": name, "status": "skipped", "detail": reason})
        self._changed()

    def detail(self, text: str, step: Optional[str] = None) -> None:
        with self._lock:
            target = self._step(step)
            if target is not None:
                target["detail"] = text
        self._changed()

    def progress(self, done: int, total: int, step: str = "check") -> None:
        with self._lock:
            target = self._step(step)
            if target is not None:
                target["progress"] = {"done": done, "total": total}
        self._changed()

    def say(self, text: str, kind: str = "info") -> None:
        """One line in the activity feed. kind: info | tool | think | warn | switch | wait | error."""
        with self._lock:
            entry = {"t": round(time.time() - self.started, 1), "kind": kind, "text": text[:300],
                     "step": self._current["name"] if self._current else ""}
            self.activity.append(entry)
            if len(self.activity) > ACTIVITY_KEEP:
                del self.activity[: len(self.activity) - ACTIVITY_KEEP]
        self.event("activity", entry)
        self._changed()

    def note(self, text: str) -> None:
        """A warning worth keeping with the review (shown under Review details)."""
        with self._lock:
            if self._current is not None:
                self._current["notes"].append(text)
        self.say(text, "warn")

    def llm(self, results: Iterable[Any], step: Optional[str] = None) -> None:
        with self._lock:
            target = self._step(step)
            for r in results:
                label = r.label if hasattr(r, "label") else (
                    f"{r.provider}:{r.model}" if getattr(r, "provider", "") else r.model)
                usage = self.models.setdefault(label, {"model": label, "calls": 0, "tokens_in": 0, "tokens_out": 0,
                                                       "cache_hits": 0, "seconds": 0.0, "purposes": {}})
                usage["calls"] += 1
                usage["cache_hits"] += 1 if r.cached else 0
                usage["tokens_in"] += 0 if r.cached else r.tokens_in
                usage["tokens_out"] += 0 if r.cached else r.tokens_out
                usage["seconds"] = round(usage["seconds"] + (r.seconds or 0), 2)
                kind = (r.purpose or "other").split(":")[0]
                usage["purposes"][kind] = usage["purposes"].get(kind, 0) + 1
                if target is not None:
                    target["llm_calls"] += 1
                    target["tokens_in"] += 0 if r.cached else r.tokens_in
                    target["tokens_out"] += 0 if r.cached else r.tokens_out
                    target["cache_hits"] += 1 if r.cached else 0
                self.event("llm", {"purpose": r.purpose, "model": label, "tokens_in": r.tokens_in,
                                   "tokens_out": r.tokens_out, "cached": r.cached, "seconds": r.seconds})
        self._changed()

    def tool(self, call: Dict[str, Any], step: Optional[str] = None) -> None:
        with self._lock:
            target = self._step(step)
            if target is not None:
                target["tool_calls"].append(call)
        self.event("tool", call)
        args = ", ".join(f"{k}={v}" for k, v in (call.get("args") or {}).items())
        self.say(f"{call.get('task', '')}: {call.get('tool')}({args[:120]})".strip(": "), "tool")

    def totals(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "tokens_in": sum(s["tokens_in"] for s in self.steps),
                "tokens_out": sum(s["tokens_out"] for s in self.steps),
                "llm_calls": sum(s["llm_calls"] for s in self.steps),
                "cache_hits": sum(s["cache_hits"] for s in self.steps),
                "seconds": round(time.time() - self.started, 2),
                "model": self.model,
                "provider": self.provider,
            }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {"steps": [dict(s, tool_calls=list(s["tool_calls"]), notes=list(s["notes"])) for s in self.steps],
                    "activity": [dict(a) for a in self.activity],
                    "models": sorted((dict(m, purposes=dict(m["purposes"])) for m in self.models.values()),
                                     key=lambda m: -m["calls"]),
                    **self.totals()}
