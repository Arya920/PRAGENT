"""The review pipeline: one PR in, one verified, persisted review out.

Stages (trace.STEPS):
  read    - PR, files, RULES.yaml, README; project brief; the AI change summary starts in the background
  plan    - the owner's automatic checks run; the master model decides which rules matter for this PR
  check   - worker models check the rules in parallel (ReAct loops with read-only tools), with failover
  verify  - every finding is verified against the real diff; the master model double-checks AI-only findings
  verdict - per-rule checklist, verdict and GitHub comment, saved
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .agent import ReviewPlan, Task, TaskOutcome, applicable_rules, fallback_plan, judge_findings, make_tasks, \
    plan_review, run_task
from .brief import build_brief
from .checks import run_checks
from .config import Settings
from .diff import normalize_ws, parse_patch
from .errors import CATALOG, describe
from .github_client import GitHubClient, GitHubError
from .llm import STOP_CODES, LLMClient, LLMError, ModelPool
from .models import FileCtx, Finding, short_hash
from .rules import RuleSet, RulesError, parse_rules, route_rules, rules_hash
from .store import Store
from .summary import categorize, change_facts, summarize_pr
from .tools import ToolBox
from .trace import Tracer
from .verdict import finalize
from .verify import DROP_REASONS, GateInput, verify

log = logging.getLogger("pragent.pipeline")
README_NAMES = ("README.md", "readme.md", "Readme.md", "README.rst", "README.txt", "README")
_GENERATED = re.compile(r"(\.min\.(js|css)$|\.map$|(^|/)(dist|build|vendor|node_modules)/|_pb2\.py$|\.pb\.go$|"
                        r"\.generated\.|(^|/)generated/)", re.I)
_LOCKFILES = re.compile(r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Pipfile\.lock|"
                        r"Cargo\.lock|Gemfile\.lock|composer\.lock|go\.sum|uv\.lock)$", re.I)
# Skip reasons that mean "we could not look" (the rule is not checked), vs. "nothing to check".
GAP_REASONS = ("binary or too large", "patch too large")
_STATUS_ORDER = {"fail": 0, "uncertain": 1, "pass": 2, "not_applicable": 3}
_WORDS = {"fail": "failed", "pass": "passed", "not_applicable": "not relevant", "uncertain": "unsure"}
_LIVE = {"fail": "failed", "pass": "passed", "not_applicable": "not_applicable", "uncertain": "uncertain"}


def _title(code: str) -> str:
    return (CATALOG.get(code) or CATALOG["internal_error"])[0]


def _reason(code: str) -> str:
    """An error title for use mid-sentence: "no AI model could answer", "AI model not available"."""
    title = _title(code)
    return title if title.split(" ", 1)[0] in ("AI", "GitHub") else title[:1].lower() + title[1:]


def _files_text(paths: List[str], limit: int = 3) -> str:
    more = len(paths) - limit
    return ", ".join(paths[:limit]) + (f" and {more} more" if more > 0 else "")


class PipelineError(Exception):
    def __init__(self, code: str, message: str, status: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass
class Deps:
    gh: GitHubClient
    llm: Optional[LLMClient]               # master: plans the review and double-checks findings
    store: Store
    settings: Settings
    workers: Optional[LLMClient] = None    # check the rules; the master stands in when not set
    owner: Optional[int] = None            # profile the review belongs to (None: tests, evaluation)

    @property
    def worker_llm(self) -> Optional[LLMClient]:
        return self.workers or self.llm


def _labels(client: Optional[LLMClient]) -> List[str]:
    if client is None:
        return []
    return list(getattr(client, "labels", None) or [client.label])


def config_signature(deps: Deps) -> str:
    return short_hash(json.dumps([_labels(deps.llm), _labels(deps.worker_llm)]))


def _read_first(gh: GitHubClient, repo: str, names: Tuple[str, ...], ref: str) -> Optional[str]:
    for name in names:
        try:
            text = gh.get_file(repo, name, ref)
        except GitHubError as exc:
            if exc.code == "proxy_blocked":
                continue
            raise
        if text is not None:
            return text
    return None


def build_file_contexts(files: List[Dict[str, Any]], ruleset: Optional[RuleSet], settings: Settings) -> List[FileCtx]:
    routing = route_rules([f["path"] for f in files], ruleset) if ruleset else {}
    out = []
    for f in files:
        ctx = FileCtx(path=f["path"], status=f["status"], previous_path=f.get("previous_path"),
                      additions=f.get("additions", 0), deletions=f.get("deletions", 0), patch=f.get("patch"),
                      parsed=parse_patch(f.get("patch")), category=categorize(f["path"]),
                      rule_ids=list(routing.get(f["path"], [])))
        if f["status"] == "removed":
            ctx.reviewable, ctx.skip_reason = False, "deleted file (no added lines to check)"
        elif _LOCKFILES.search(f["path"]):
            ctx.reviewable, ctx.skip_reason = False, "lockfile (generated by a package manager)"
        elif _GENERATED.search(f["path"]):
            ctx.reviewable, ctx.skip_reason = False, "generated or minified file"
        elif not f.get("patch"):
            ctx.reviewable = False
            ctx.skip_reason = ("no content changes (rename only)" if f["status"] == "renamed" and not f.get("changes")
                               else "binary or too large (GitHub sent no diff)")
        elif len(f["patch"]) > settings.max_patch_chars:
            ctx.reviewable, ctx.skip_reason = False, f"patch too large (over {settings.max_patch_chars:,} characters)"
        elif not ctx.parsed.added_lines:
            ctx.reviewable = False
            ctx.skip_reason = ("whitespace-only changes" if ctx.parsed.whitespace_only
                               else "no added lines (only deletions)")
        out.append(ctx)
    return out


def _same_spot(a: Finding, b: Finding) -> bool:
    if a.rule_id != b.rule_id or a.path != b.path:
        return False
    if a.line is not None and a.line == b.line:
        return True
    qa, qb = normalize_ws(a.quote), normalize_ws(b.quote)
    return bool(qa and qb) and (qa in qb or qb in qa)


class _Review:
    def __init__(self, deps: Deps, repo: str, number: int, tracer: Tracer, force: bool,
                 on_partial: Optional[Callable[[Dict[str, Any]], None]],
                 should_stop: Optional[Callable[[], Optional[str]]]):
        self.deps, self.repo, self.number, self.tracer, self.force = deps, repo, number, tracer, force
        self.gh, self.store, self.settings = deps.gh, deps.store, deps.settings
        self.on_partial, self.should_stop = on_partial, should_stop
        self.deadline = time.time() + self.settings.review_deadline_seconds
        self.sig = config_signature(deps)
        self.partial: Dict[str, Any] = {}
        self._partial_lock = threading.Lock()
        self.master = self._bind(deps.llm)
        self.ai_ready = deps.llm is not None
        self.switches: List[str] = []
        # filled in by the stages
        self.ruleset: Optional[RuleSet] = None
        self.file_ctxs: List[FileCtx] = []
        self.plan: Optional[ReviewPlan] = None
        self.applicable: Dict[str, List[str]] = {}
        self.owner: List[Finding] = []
        self.owner_hits: Dict[str, List[Finding]] = {}
        self.tasks: List[Task] = []
        self.retried: Optional[Dict[str, Any]] = None        # {count, on}: unfinished tasks retried once
        self.overflow: List[str] = []
        self.live: Dict[str, str] = {}                       # rule id -> status shown while the review runs
        self.rule_ai: Dict[str, Dict[str, Any]] = {}         # rule id -> {status, reason, findings} from workers
        self.rule_errors: Dict[str, Tuple[str, str]] = {}    # rule id -> (error code, technical detail)
        self.findings: List[Finding] = []
        self.dropped: List[Dict[str, Any]] = []
        self.reanchored: List[Dict[str, Any]] = []
        self.head_lines: Dict[str, Optional[List[str]]] = {}
        self.base_lines: Dict[str, Optional[List[str]]] = {}
        self.ai_summary = ""
        self.raw_counts = {"check": 0, "ai": 0}
        self.summary: Dict[str, Any] = {}
        self.summary_future: Optional[Future] = None
        self._summary_exec: Optional[ThreadPoolExecutor] = None
        self.toolbox: Optional[ToolBox] = None

    # ------------------------------------------------------------------ plumbing
    def stop_code(self) -> Optional[str]:
        code = self.should_stop() if self.should_stop else None
        if code:
            return code
        return "review_deadline" if time.time() >= self.deadline else None

    def _check_cancel(self) -> None:
        if (self.should_stop() if self.should_stop else None) == "cancelled":
            raise PipelineError("cancelled", "The review was cancelled.", 499)

    def _on_pool_event(self, kind: str, text: str) -> None:
        if kind == "switch":
            self.switches.append(text)
        self.tracer.say(text, kind)

    def _bind(self, client: Optional[LLMClient], rotate: int = 0) -> Optional[LLMClient]:
        if isinstance(client, ModelPool):
            return client.bind(on_event=self._on_pool_event, should_stop=self.stop_code, deadline=self.deadline,
                               rotate=rotate, use_cache=not self.force)
        return client

    def publish(self, key: str, value: Any) -> None:
        with self._partial_lock:
            self.partial[key] = value
            snapshot = dict(self.partial)
        if self.on_partial:
            self.on_partial(snapshot)

    # ------------------------------------------------------------------ stage 1: read
    def read(self) -> Optional[int]:
        gh, tracer = self.gh, self.tracer
        try:
            with tracer.step("read"):
                snap = gh.fetch_pr_snapshot(self.repo, self.number)
                self.pull, self.files, self.head_sha = snap.pull, snap.files, snap.head_sha
                for note in snap.notes:
                    tracer.note(note)
                base_ref = self.pull["base_ref"]
                self.merge_base = gh.merge_base(self.repo, base_ref, self.head_sha)
                rules_text = _read_first(gh, self.repo, ("RULES.yaml",), base_ref)
                readme = _read_first(gh, self.repo, README_NAMES, base_ref)
                try:
                    self.commits = gh.list_pull_commits(self.repo, self.number)
                except GitHubError:
                    self.commits = []
                self.rules_errors: List[str] = []
                if rules_text is None:
                    self.rules_status = "missing"
                else:
                    try:
                        self.ruleset = parse_rules(rules_text)
                        self.rules_status = "ok"
                    except RulesError as exc:
                        self.rules_status, self.rules_errors = "invalid", exc.errors
                self.r_hash = (self.ruleset.hash if self.ruleset
                               else f"{self.rules_status}:{rules_hash(rules_text or '')}")
                rules_word = (f"{len(self.ruleset.rules)} rules" if self.ruleset else
                              "no RULES.yaml" if self.rules_status == "missing" else "RULES.yaml is invalid")
                tracer.say(f"Read PR #{self.number}: {len(self.files)} changed file(s), {rules_word}.")
                if not self.force:
                    cached = self.store.find_review(self.repo, self.number, self.head_sha, self.r_hash,
                                                    profile_id=self.deps.owner)
                    result = (cached or {}).get("result") or {}
                    if cached and result.get("config_sig") == self.sig and result.get("complete"):
                        tracer.say("Nothing changed since the last review (same commit, rules and models): "
                                   "showing it again.")
                        for name in ("plan", "check", "verify", "verdict"):
                            tracer.skip(name, "reused the stored review")
                        return int(cached["id"])
                try:
                    tree, truncated = gh.get_tree(self.repo, base_ref)
                    if truncated:
                        tracer.note("The repository is very large; code search covers part of it.")
                except GitHubError as exc:
                    tree = []
                    tracer.note(f"Could not list the repository files: {exc.message}")
                self.tree_paths = [e["path"] for e in tree]
                self.brief, self.brief_source = self._brief(readme, tree)
                tracer.detail(f"{len(self.files)} file(s) changed; {rules_word}")
        except GitHubError as exc:
            raise PipelineError(exc.code, exc.message, exc.status)
        self._start_summary()
        return None

    def _worker_then_lead(self, call: Callable[[LLMClient], Any], rotate: int = 0) -> Any:
        """Run a one-off job on the worker models; when they all fail, the lead model's pool tries it once."""
        try:
            return call(self._bind(self.deps.worker_llm, rotate=rotate))
        except LLMError as err:
            fallback, _ = self._retry_llm()
            if err.code in STOP_CODES or fallback is self.deps.worker_llm:
                raise
            self.tracer.say(f"The worker models could not answer ({_reason(err.code)}); "
                            "asking the lead model instead.", "warn")
            return call(self._bind(fallback, rotate=rotate))

    def _brief(self, readme: Optional[str], tree: List[Dict[str, Any]]) -> Tuple[str, str]:
        if self.deps.worker_llm is None:
            return build_brief(None, self.repo, readme, tree)[:2]
        try:
            brief, source, results = self._worker_then_lead(lambda llm: build_brief(llm, self.repo, readme, tree))
            self.tracer.llm(results)
            self.tracer.say("Understood the project from its README and file list.")
            return brief, source
        except LLMError as err:
            if err.code == "cancelled":
                raise PipelineError("cancelled", "The review was cancelled.", 499)
            self.tracer.note(f"Project brief taken from the README only ({_reason(err.code)}).")
            return build_brief(None, self.repo, readme, tree)[:2]

    def _start_summary(self) -> None:
        facts = change_facts(self.files, self.commits)
        if self.deps.worker_llm is None:
            self.summary = {"facts": facts, "ai": None, "note": "AI summary unavailable: no AI model has an API key."}
            self.publish("summary", self.summary)
            return

        def work() -> Dict[str, Any]:
            try:
                ai, results, note = self._worker_then_lead(
                    lambda llm: summarize_pr(llm, self.pull, self.files, self.brief), rotate=1)
                self.tracer.llm(results, step="read")
                if ai:
                    self.tracer.say("The change summary is ready.")
            except LLMError as err:
                ai, note = None, f"AI summary unavailable: {_reason(err.code)}."
                if err.code not in STOP_CODES:
                    self.tracer.say(note, "warn")
            summary = {"facts": facts, "ai": ai, "note": note}
            self.publish("summary", summary)
            return summary

        self._summary_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pragent-summary")
        self.summary_future = self._summary_exec.submit(work)

    def _wait_summary(self) -> Dict[str, Any]:
        if self.summary_future is None:
            return self.summary
        try:
            self.summary = self.summary_future.result(timeout=max(15.0, self.deadline - time.time() + 30))
        except Exception as exc:  # noqa: BLE001 - the summary must never sink the review
            log.warning("summary failed: %s", exc)
            self.summary = {"facts": change_facts(self.files, self.commits), "ai": None,
                            "note": "AI summary unavailable: it took too long."}
            self.publish("summary", self.summary)
        return self.summary

    # ------------------------------------------------------------------ stage 2: plan
    def make_plan(self) -> None:
        tracer, ruleset = self.tracer, self.ruleset
        with tracer.step("plan"):
            self.owner, _ = run_checks(ruleset, self.file_ctxs)
            for f in self.owner:
                self.owner_hits.setdefault(f.rule_id, []).append(f)
            self.raw_counts["check"] = len(self.owner)
            if self.owner:
                tracer.say(f"The owner's automatic checks flagged {len(self.owner)} line(s) "
                           f"({', '.join(sorted(self.owner_hits))}).")
            self.applicable = applicable_rules(ruleset, self.file_ctxs)
            known = set(self.tree_paths) | {f.path for f in self.file_ctxs}
            if not self.applicable:
                self.plan = ReviewPlan(checks={}, source="fallback")
                tracer.say("No rule covers the changed files that can be reviewed.")
            elif self.master is None:
                self.plan = fallback_plan(self.applicable)
                tracer.say("AI is not set up (no API key): only the owner's automatic checks run.", "warn")
            else:
                try:
                    self.plan = plan_review(self.master, pull=self.pull, files=self.file_ctxs, ruleset=ruleset,
                                            owner_hits=self.owner_hits, brief=self.brief, known_paths=known)
                    tracer.llm(self.plan.results)
                    if self.plan.thought:
                        tracer.say(f"Plan: {self.plan.thought}", "think")
                    for note in self.plan.notes:
                        tracer.say(note)
                except LLMError as err:
                    if err.code == "cancelled":
                        raise PipelineError("cancelled", "The review was cancelled.", 499)
                    self.plan = fallback_plan(self.applicable)
                    tracer.note(f"Planning failed ({_reason(err.code)}): checking every rule that covers "
                                "the changed files.")
            self.tasks, self.overflow = make_tasks(self.plan, ruleset, max_rules=self.settings.max_rules_per_task,
                                                   max_files=self.settings.max_files_per_task,
                                                   max_tasks=self.settings.max_tasks)
            if self.overflow:
                tracer.note(f"Too many checks for one review: {', '.join(self.overflow)} not checked "
                            f"(limit {self.settings.max_tasks} tasks).")
            n_na = len(self.plan.not_applicable)
            if self.plan.checks:
                tracer.say(f"Planned {len(self.plan.checks)} rule check(s) in {len(self.tasks)} task(s)"
                           + (f"; {n_na} rule(s) not relevant to this change." if n_na else "."))
            tracer.detail(f"{len(self.plan.checks)} rule(s) to check in {len(self.tasks)} task(s)"
                          + (f"; {n_na} not relevant" if n_na else ""))
            for rid in self.applicable:
                self.live[rid] = ("not_applicable" if rid in self.plan.not_applicable else
                                  "not_checked" if rid in self.overflow or (rid not in self.plan.checks) else
                                  "queued" if self.ai_ready else
                                  "passed" if ruleset.get(rid).deterministic and not self.owner_hits.get(rid) else
                                  "failed" if self.owner_hits.get(rid) else "not_checked")
            self.publish("rules", dict(self.live))

    # ------------------------------------------------------------------ stage 3: check
    def check(self) -> None:
        tracer = self.tracer
        with tracer.step("check"):
            if not self.tasks or self.deps.worker_llm is None:
                tracer.detail("Nothing for the AI to check" if not self.tasks else "AI is not set up")
                return
            self.toolbox = ToolBox(self.gh, self.repo, self.head_sha, self.merge_base, self.file_ctxs,
                                   self.tree_paths, self.ruleset, self.owner_hits)
            tracer.progress(0, len(self.tasks))
            outcomes = self._run_tasks(self.tasks, rotate_base=0)
            retry = [o.task for o in outcomes.values() if o.error_code and o.error_code not in STOP_CODES]
            if retry and not self.stop_code():
                client, where = self._retry_llm()
                self.retried = {"count": len(retry), "on": where}
                tracer.say(f"Retrying {len(retry)} unfinished task(s) on {where}.", "warn")
                outcomes.update(self._run_tasks(retry, rotate_base=len(self.tasks), client=client))
            self._check_cancel()
            for task in self.tasks:
                self._absorb(outcomes[task.id])
            done = sum(1 for o in outcomes.values() if not o.error_code)
            tracer.detail(f"{done} of {len(self.tasks)} task(s) finished")

    def _retry_llm(self) -> Tuple[Optional[LLMClient], str]:
        """Unfinished tasks go to the lead model's pool when it has models the workers don't (every worker may be
        down or rate-limited); otherwise the worker pool tries again from another model."""
        master, workers = self.deps.llm, self.deps.worker_llm
        if master is not None and set(_labels(master)) - set(_labels(workers)):
            return master, "the lead model"
        return workers, "other models"

    def _run_tasks(self, tasks: List[Task], rotate_base: int,
                   client: Optional[LLMClient] = None) -> Dict[str, TaskOutcome]:
        out: Dict[str, TaskOutcome] = {}
        client = client or self.deps.worker_llm
        workers = max(1, min(self.settings.max_parallel_workers, len(tasks)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pragent-worker") as pool:
            futures = {pool.submit(self._one_task, task, rotate_base + i, client): task
                       for i, task in enumerate(tasks)}
            for future in as_completed(futures):
                task = futures[future]
                try:
                    outcome = future.result()
                except Exception as exc:  # noqa: BLE001 - one broken task must not sink the review
                    log.exception("task %s crashed", task.id)
                    outcome = TaskOutcome(task, error_code="internal_error", error=type(exc).__name__)
                out[task.id] = outcome
                if rotate_base == 0:
                    self.tracer.progress(len(out), len(self.tasks))
                for rid in task.rule_ids:
                    result = outcome.results.get(rid)
                    if result is not None and self.live.get(rid) != "failed":
                        self.live[rid] = _LIVE[result.status]
                    elif result is None and self.live.get(rid) == "queued":
                        self.live[rid] = "not_checked"
                self.publish("rules", dict(self.live))
        return out

    def _one_task(self, task: Task, rotate: int, client: Optional[LLMClient]) -> TaskOutcome:
        code = self.stop_code()
        if code:
            return TaskOutcome(task, error_code=code, error="stopped")
        llm = self._bind(client, rotate=rotate)
        self.tracer.say(f"{task.id}: checking {', '.join(task.rule_ids)} in {_files_text(task.files)}.")
        outcome = run_task(llm, task, toolbox=self.toolbox, ruleset=self.ruleset, brief=self.brief, pull=self.pull,
                           focus=self.plan.focus, context_files=self.plan.context_files,
                           max_tool_calls=self.settings.max_tool_calls, should_stop=self.stop_code,
                           on_tool=lambda call: self.tracer.tool(call, step="check"),
                           on_thought=lambda text: self.tracer.say(f"{task.id}: {text}", "think"))
        self.tracer.llm(outcome.llm_results, step="check")
        for note in outcome.notes:
            self.tracer.say(note, "warn")
        if outcome.error_code and outcome.error_code not in STOP_CODES:
            self.tracer.say(f"{task.id} could not finish: {_reason(outcome.error_code)}.", "error")
        elif not outcome.error_code:
            states = ", ".join(f"{rid} {_WORDS[r.status]}" for rid, r in outcome.results.items())
            by = f" (by {', '.join(outcome.models)})" if outcome.models else ""
            self.tracer.say(f"{task.id} finished: {states or 'no answer'}{by}.")
        return outcome

    def _absorb(self, outcome: TaskOutcome) -> None:
        """Fold one task's answers into the per-rule state. A rule split over several tasks fails if any part
        fails; a part that could not run is remembered so the rule is not reported as passed."""
        for rid in outcome.task.rule_ids:
            result = outcome.results.get(rid)
            if outcome.error_code or result is None:
                code = outcome.error_code or "agent_no_answer"
                detail = "" if outcome.error == "stopped" else outcome.error
                self.rule_errors.setdefault(rid, (code, detail))
                continue
            mine = self.rule_ai.get(rid)
            if mine is None:
                self.rule_ai[rid] = {"status": result.status, "reason": result.reason,
                                     "findings": list(result.findings)}
                continue
            mine["findings"].extend(result.findings)
            if _STATUS_ORDER[result.status] < _STATUS_ORDER[mine["status"]]:
                mine["status"], mine["reason"] = result.status, result.reason

    # ------------------------------------------------------------------ stage 4: verify
    def verify(self) -> None:
        tracer = self.tracer
        with tracer.step("verify"):
            ai = [f for state in self.rule_ai.values() for f in state.get("findings", [])]
            self.raw_counts["ai"] = len(ai)
            owner = self._merge_owner_hits(ai)
            gate = self._gate(owner + ai)
            self.dropped, self.reanchored = list(gate.dropped), list(gate.reanchored)
            kept = gate.verified + gate.suppressed
            for item in gate.reanchored:
                tracer.say(f"Corrected the line of a {item['rule_id']} finding in {item['path']} "
                           f"({item['from']} -> {item['to']}).")
            if gate.dropped:
                tracer.say(f"Dropped {len(gate.dropped)} finding(s) that did not match the real diff.")
            self.findings = kept
            self._judge()
            tracer.detail(f"{len(self.findings)} finding(s) kept, {len(self.dropped)} dropped")

    def _merge_owner_hits(self, ai: List[Finding]) -> List[Finding]:
        merged: List[Finding] = []
        for hit in self.owner:
            state = self.rule_ai.get(hit.rule_id)
            twin = next((f for f in ai if _same_spot(hit, f)), None)
            if twin is not None:
                ai.remove(twin)
                hit.source = "check+ai"
                hit.problem = twin.problem or hit.problem
                hit.suggestion = twin.suggestion or hit.suggestion
            elif state and state["status"] in ("pass", "not_applicable"):
                hit.status = "needs_review"
                hit.review_note = ("The owner's automatic check flagged this line, but the AI checker thought it is "
                                   "fine" + (f": {state['reason']}" if state.get("reason") else "."))
            merged.append(hit)
        return merged

    def _gate(self, raw: List[Finding]):
        by_path = {f.path: f for f in self.file_ctxs}
        by_prev = {f.previous_path: f for f in self.file_ctxs if f.previous_path}
        unreadable: List[str] = []
        for path in sorted({f.path for f in raw}):
            ctx = by_path.get(path) or by_prev.get(path)
            if ctx is None or ctx.path in self.head_lines:
                continue
            try:
                text = self.gh.get_file(self.repo, ctx.path, self.head_sha)
                self.head_lines[ctx.path] = text.split("\n") if text is not None else None
                if ctx.status != "added":
                    base_text = self.gh.get_file(self.repo, ctx.base_path, self.merge_base)
                    self.base_lines[ctx.path] = base_text.split("\n") if base_text is not None else None
            except GitHubError as exc:
                self.head_lines.setdefault(ctx.path, None)
                unreadable.append(f"{ctx.path} ({exc.code})")
        if unreadable:
            self.tracer.note("Full file contents unavailable for " + ", ".join(unreadable)
                             + "; findings were verified against the diff only.")
        return verify(raw, GateInput(self.ruleset, self.file_ctxs, self.head_lines, self.base_lines,
                                     set(self.store.dismissals(self.repo, self.deps.owner))))

    def _judge(self) -> None:
        tracer = self.tracer
        ai_only = [f for f in self.findings if f.source == "ai"]
        uncertain = {rid: s.get("reason", "") for rid, s in self.rule_ai.items()
                     if "_seen" in s and s["status"] == "uncertain"}
        if self.master is None or not (ai_only or uncertain):
            return
        if self.stop_code():
            for f in ai_only:
                if f.confidence == "low":
                    f.status, f.review_note = "needs_review", "Not double-checked: the review ran out of time."
            return
        reasons = {rid: s.get("reason", "") for rid, s in self.rule_ai.items()}
        items = [(f"F{i}", f, reasons.get(f.rule_id, "")) for i, f in enumerate(ai_only, start=1)]
        passed = sum(1 for s in self.rule_ai.values() if s.get("status") == "pass")
        tracer.say(f"The lead model is double-checking {len(ai_only)} finding(s)"
                   + (f" and {len(uncertain)} unsure rule(s)." if uncertain else "."))
        try:
            judgement = judge_findings(self.master, findings=items, uncertain=uncertain, ruleset=self.ruleset,
                                       head_lines=self.head_lines, brief=self.brief, pull=self.pull, passed=passed)
        except LLMError as err:
            if err.code == "cancelled":
                raise PipelineError("cancelled", "The review was cancelled.", 499)
            tracer.note(f"The findings could not be double-checked ({_reason(err.code)}); low-confidence "
                        "ones are marked for your check.")
            for f in ai_only:
                if f.confidence == "low":
                    f.status, f.review_note = "needs_review", "Not double-checked by the lead model."
            return
        tracer.llm(judgement.results)
        self.ai_summary = judgement.summary
        rejected = 0
        for fid, f, _ in items:
            decision, why = judgement.decisions.get(fid, ("", ""))
            if decision == "reject":
                rejected += 1
                self.findings.remove(f)
                self.dropped.append({"rule_id": f.rule_id, "path": f.path, "line": f.line, "quote": f.quote[:200],
                                     "source": f.source, "reason": "judge_rejected",
                                     "reason_text": DROP_REASONS["judge_rejected"], "detail": why})
            elif decision == "unsure":
                f.status, f.review_note = "needs_review", why or "The lead model was not sure about this one."
            elif decision == "confirm":
                f.review_note = why
            elif f.confidence == "low":
                f.status, f.review_note = "needs_review", "The lead model did not give an opinion on this one."
        if rejected:
            tracer.say(f"The lead model rejected {rejected} finding(s) as false alarms.")
        self._recheck(judgement.rechecks)

    def _recheck(self, rechecks: List[Dict[str, str]]) -> None:
        for i, item in enumerate(rechecks, start=1):
            rid = item["rule_id"]
            if self.stop_code() or rid not in (self.plan.checks if self.plan else {}):
                continue
            task = Task(f"R{i}", [rid], self.plan.checks[rid])
            self.tracer.say(f"{task.id}: the lead model rechecks {rid}" + (f" ({item['why']})" if item["why"] else ""))
            outcome = run_task(self.master, task, toolbox=self.toolbox, ruleset=self.ruleset, brief=self.brief,
                               pull=self.pull, focus=self.plan.focus, context_files=self.plan.context_files,
                               max_tool_calls=self.settings.max_tool_calls, extra_note=item["why"],
                               should_stop=self.stop_code, on_tool=lambda c: self.tracer.tool(c, step="verify"))
            self.tracer.llm(outcome.llm_results)
            result = outcome.results.get(rid)
            if outcome.error_code or result is None:
                why = _reason(outcome.error_code) if outcome.error_code else "no answer"
                self.tracer.say(f"{task.id} could not finish: {why}.", "warn")
                continue
            self.rule_ai[rid] = {"status": result.status, "reason": result.reason, "findings": result.findings}
            gate = self._gate(result.findings)
            known = {f.fingerprint for f in self.findings}
            new = [f for f in gate.verified + gate.suppressed if f.fingerprint not in known]
            self.findings.extend(new)
            self.dropped.extend(gate.dropped)
            self.tracer.say(f"{task.id} finished: {rid} {_WORDS[result.status]}.")

    # ------------------------------------------------------------------ stage 5: verdict
    def rule_results(self) -> List[Dict[str, Any]]:
        """The per-rule checklist: failed / passed / not_applicable / uncertain / not_checked, with a reason."""
        out = []
        kept_rules = {f.rule_id for f in self.findings}
        for rule in self.ruleset.rules:
            rid = rule.id
            entry: Dict[str, Any] = {"rule_id": rid, "severity": rule.severity, "rule": rule.rule, "files": [],
                                     "status": "", "reason": "", "checked_by": ""}
            out.append(entry)
            if rid not in self.applicable:
                matching = [f for f in self.file_ctxs if rid in f.rule_ids]
                gaps = [f for f in matching if any(g in f.skip_reason for g in GAP_REASONS)]
                entry["files"] = [f.path for f in matching]
                if not matching:
                    entry.update(status="not_applicable", reason="No changed file is covered by this rule.")
                elif gaps:
                    entry.update(status="not_checked", error_code="file_unreadable",
                                 reason="Could not read " + ", ".join(f"{f.path} ({f.skip_reason})" for f in gaps))
                else:
                    entry.update(status="not_applicable", reason="The matching files have nothing to check ("
                                 + "; ".join(sorted({f.skip_reason for f in matching})) + ").")
                continue
            entry["files"] = list(self.applicable[rid])
            state = self.rule_ai.get(rid)
            error = self.rule_errors.get(rid)
            entry["checked_by"] = "+".join(([ "check"] if rule.deterministic else []) + (["ai"] if state else []))
            if self.plan and rid in self.plan.not_applicable:
                entry.update(status="not_applicable", reason=self.plan.not_applicable[rid], checked_by="plan")
            elif rid in kept_rules:
                entry.update(status="failed", reason=(state or {}).get("reason") or
                             "The owner's automatic check flagged the lines below.")
            elif state and error and not rule.deterministic:
                entry.update(status="not_checked", error_code=error[0],
                             reason=f"Only part of the files were checked ({_reason(error[0])}).")
            elif state and state["status"] == "fail":
                entry.update(self._unconfirmed_failure(rid))
            elif state:
                entry.update(status={"pass": "passed"}.get(state["status"], state["status"]),
                             reason=state["reason"])
            elif rule.deterministic:
                entry.update(status="passed", reason="The owner's automatic check found nothing"
                             + ("; the AI check could not run." if error else "."))
            elif error:
                entry.update(status="not_checked", error_code=error[0], reason=f"{_title(error[0])}.")
            elif rid in self.overflow:
                entry.update(status="not_checked", error_code="too_many_checks", reason=f"{_title('too_many_checks')}.")
            elif not self.ai_ready:
                entry.update(status="not_checked", error_code="no_llm",
                             reason="AI is not set up and this rule has no automatic check.")
            else:
                entry.update(status="not_checked", error_code="agent_no_answer", reason=f"{_title('agent_no_answer')}.")
        return out

    # Drops that prove the AI's problem is not this PR's: the rule passes. Anything else needs a person.
    _HARMLESS_DROPS = {"rule_not_for_path": "the rule does not cover that file",
                       "not_introduced": "the code already existed before this PR",
                       "unknown_rule": "it named a rule that does not exist",
                       "duplicate": "it repeated another finding"}

    @classmethod
    def _harmless(cls, drop: Dict[str, Any]) -> Optional[str]:
        if drop.get("reason") == "line_not_added" and drop.get("unchanged"):
            return "the code it quoted is existing code this PR did not change"
        return cls._HARMLESS_DROPS.get(drop.get("reason", ""))

    def _unconfirmed_failure(self, rid: str) -> Dict[str, Any]:
        """The AI said the rule fails, but none of its findings survived. That is only a pass when every finding
        was shown to be out of scope; when the evidence check could not place a finding on the diff, or the lead
        model rejected it, a person has to look (the rule is 'uncertain', never silently 'passed')."""
        drops = [d for d in self.dropped if d.get("rule_id") == rid]
        harmless = [self._harmless(d) for d in drops]
        if drops and all(harmless):
            return {"status": "passed", "reason": "The possible problem the AI found is not part of this PR ("
                                                  + "; ".join(sorted(set(harmless))) + ")."}
        if not drops:
            return {"status": "uncertain", "reason": "The AI said this rule fails but did not point to a line "
                                                     "that could be checked. Please check it yourself."}
        rejected = [d for d in drops if d.get("reason") == "judge_rejected"]
        unplaced = [d for d, ok in zip(drops, harmless) if not ok and d.get("reason") != "judge_rejected"]
        parts = []
        if unplaced:
            parts.append(f"{len(unplaced)} could not be matched to the changed lines")
        if rejected:
            parts.append(f"{len(rejected)} {'was' if len(rejected) == 1 else 'were'} rejected by the lead model")
        first = (unplaced or rejected)[0]
        where = f"{first.get('path')}:{first.get('line')}"
        why = first.get("detail") or first.get("reason_text") or ""
        return {"status": "uncertain",
                "reason": f"The AI said this rule fails, but its finding(s) were not confirmed ({' and '.join(parts)}"
                          f"; e.g. {where}{' - ' + why if why else ''}). Please check it yourself."}

    def review_errors(self, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Why some rules were not checked, grouped by cause (one card per cause in the UI)."""
        groups: Dict[str, Dict[str, Any]] = {}
        for entry in results:
            if entry["status"] != "not_checked":
                continue
            code = entry.get("error_code") or "internal_error"
            detail = self.rule_errors.get(entry["rule_id"], ("", ""))[1]
            if code == "file_unreadable":
                detail = entry["reason"]
            group = groups.setdefault(code, describe(code, detail))
            group.setdefault("rules", []).append(entry["rule_id"])
        return list(groups.values())

    def finish(self) -> int:
        tracer = self.tracer
        with tracer.step("verdict"):
            summary = self._wait_summary()
            ruleset = self.ruleset
            results = self.rule_results() if ruleset else []
            errors = self.review_errors(results)
            complete = not errors
            result: Dict[str, Any] = {
                "repo": self.repo,
                "pr": {k: self.pull.get(k) for k in ("number", "title", "author", "html_url", "head_ref", "base_ref",
                                                     "head_sha", "draft", "created_at", "updated_at", "labels")},
                "merge_base": self.merge_base,
                "has_rules": ruleset is not None,
                "rules_status": self.rules_status,
                "rules_errors": self.rules_errors,
                "rules_warnings": ruleset.warnings if ruleset else [],
                "rules_hash": self.r_hash,
                "rules": [r.to_dict() for r in ruleset.rules] if ruleset else [],
                "pr_edits_rules": any("RULES.yaml" in (f["path"], f.get("previous_path")) for f in self.files),
                "summary": summary,
                "brief_source": self.brief_source,
                "all_findings": [f.to_dict() for f in self.findings],
                "dropped": self.dropped,
                "reanchored": self.reanchored,
                "counts": {"raw": sum(self.raw_counts.values()), "check_raw": self.raw_counts["check"],
                           "ai_raw": self.raw_counts["ai"], "dropped": len(self.dropped)},
                "rule_results": results,
                "review_errors": errors,
                "ai_summary": self.ai_summary,
                "plan": {"source": self.plan.source if self.plan else "none",
                         "thought": self.plan.thought if self.plan else "",
                         "notes": self.plan.notes if self.plan else [],
                         "tasks": [{"id": t.id, "rules": t.rule_ids, "files": t.files} for t in self.tasks],
                         "retried": self.retried},
                "switches": self.switches[:50],
                "ai_ready": self.ai_ready,
                "config_sig": self.sig,
                "complete": complete,
            }
            final = finalize(result, self.store.dismissals(self.repo, self.deps.owner))
            tracer.detail(final["verdict"]["label"])
            tracer.say(f"Verdict: {final['verdict']['label']}.")
            result["trace"] = tracer.snapshot()
            review_id = self.store.save_review(self.repo, self.number, self.head_sha, self.r_hash, "done", result,
                                               profile_id=self.deps.owner)
            if review_id is None:   # the account was deleted while the review ran: nothing may be kept
                raise PipelineError("cancelled", "The review was cancelled.", 499)
        result["trace"] = tracer.snapshot()
        self.store.update_review_result(review_id, result)
        return review_id

    # ------------------------------------------------------------------ driver
    def run(self) -> int:
        reused = self.read()
        if reused is not None:
            return reused
        try:
            self._check_cancel()
            if self.ruleset is None:
                reason = ("no RULES.yaml on the base branch" if self.rules_status == "missing"
                          else "RULES.yaml is invalid")
                for name in ("plan", "check", "verify"):
                    self.tracer.skip(name, reason)
            else:
                self.file_ctxs = build_file_contexts(self.files, self.ruleset, self.settings)
                self.make_plan()
                self._check_cancel()
                self.check()
                self._check_cancel()
                if self.stop_code() == "review_deadline":
                    self.tracer.note("The review hit its time limit; unfinished rules are marked as not checked.")
                self.verify()
                self._check_cancel()
            return self.finish()
        finally:
            if self._summary_exec is not None:
                self._summary_exec.shutdown(wait=False)


def run_review(deps: Deps, repo: str, number: int, tracer: Tracer, *, force: bool = False,
               on_partial: Optional[Callable[[Dict[str, Any]], None]] = None,
               should_stop: Optional[Callable[[], Optional[str]]] = None) -> int:
    """Run one review and return the stored review id. Raises PipelineError (GitHub trouble, cancelled)."""
    return _Review(deps, repo, number, tracer, force, on_partial, should_stop).run()
