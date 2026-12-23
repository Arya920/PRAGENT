"""Local trace of every review step (always on) plus optional Future AGI TraceAI export."""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, List, Optional

log = logging.getLogger("pragent.trace")

STEPS = [
    ("load_context", "Load PR, rules and README"),
    ("project_brief", "Understand the project"),
    ("pr_summary", "Summarize the changes"),
    ("prefilter", "Route rules and run deterministic checks"),
    ("plan", "Plan which rules need judgment"),
    ("review_files", "Review files against rules"),
    ("verify", "Verify every finding"),
    ("verdict", "Build verdict and comment"),
    ("persist", "Save review"),
]
STEP_LABELS = dict(STEPS)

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
                 model: str = "", provider: str = ""):
        self.job_id = job_id
        self.store = store
        self.on_update = on_update
        self.model = model
        self.provider = provider
        self.steps: List[Dict[str, Any]] = [
            {"name": name, "label": label, "status": "pending", "seconds": None, "tokens_in": 0, "tokens_out": 0,
             "llm_calls": 0, "cache_hits": 0, "detail": "", "tool_calls": [], "notes": []}
            for name, label in STEPS
        ]
        self.started = time.time()
        self._current: Optional[Dict[str, Any]] = None
        self._otel = _traceai_tracer()

    def _step(self, name: str) -> Dict[str, Any]:
        return next(s for s in self.steps if s["name"] == name)

    def _changed(self) -> None:
        if self.on_update:
            self.on_update()

    def event(self, kind: str, payload: Dict[str, Any]) -> None:
        if self.store is not None:
            try:
                self.store.add_event(self.job_id, kind, payload)
            except Exception:
                log.exception("could not store trace event")

    @contextmanager
    def step(self, name: str):
        step = self._step(name)
        step["status"] = "running"
        self._current = step
        started = time.time()
        self._changed()
        span_cm = self._otel.start_as_current_span(f"pragent.{name}") if self._otel else None
        span = span_cm.__enter__() if span_cm else None
        try:
            yield step
            if step["status"] == "running":
                step["status"] = "done"
        except Exception:
            step["status"] = "failed"
            raise
        finally:
            step["seconds"] = round(time.time() - started, 2)
            if span is not None:
                try:
                    for key in ("tokens_in", "tokens_out", "llm_calls", "cache_hits"):
                        span.set_attribute(f"pragent.{key}", step[key])
                    span.set_attribute("pragent.status", step["status"])
                    span_cm.__exit__(None, None, None)
                except Exception:
                    pass
            self.event("step", {k: step[k] for k in ("name", "status", "seconds", "tokens_in", "tokens_out",
                                                       "llm_calls", "cache_hits", "detail")})
            self._current = None
            self._changed()

    def skip(self, name: str, reason: str) -> None:
        step = self._step(name)
        step["status"] = "skipped"
        step["detail"] = reason
        self.event("step", {"name": name, "status": "skipped", "detail": reason})
        self._changed()

    def detail(self, text: str) -> None:
        if self._current is not None:
            self._current["detail"] = text
            self._changed()

    def note(self, text: str) -> None:
        if self._current is not None:
            self._current["notes"].append(text)
        self.event("note", {"text": text})

    def llm(self, results: Iterable[Any]) -> None:
        for r in results:
            target = self._current
            if target is None:
                continue
            target["llm_calls"] += 1
            target["tokens_in"] += 0 if r.cached else r.tokens_in
            target["tokens_out"] += 0 if r.cached else r.tokens_out
            target["cache_hits"] += 1 if r.cached else 0
            self.event("llm", {"purpose": r.purpose, "model": r.model, "tokens_in": r.tokens_in,
                               "tokens_out": r.tokens_out, "cached": r.cached, "seconds": r.seconds})
        self._changed()

    def tool(self, call: Dict[str, Any]) -> None:
        if self._current is not None:
            self._current["tool_calls"].append(call)
        self.event("tool", call)
        self._changed()

    def totals(self) -> Dict[str, Any]:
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
        return {"steps": [dict(s, tool_calls=list(s["tool_calls"]), notes=list(s["notes"])) for s in self.steps],
                **self.totals()}
