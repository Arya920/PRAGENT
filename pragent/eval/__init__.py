"""Evaluation harness: run golden PRs through the real pipeline and score precision, recall and hallucination rate.

Hallucination rate = findings dropped by the verification gate / raw findings (spec section 11).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yaml

from ..pipeline import Deps, PipelineError, run_review
from ..trace import Tracer
from ..verdict import finalize

GOLDEN_FILE = Path(__file__).resolve().parent / "golden.yaml"


@dataclass
class Case:
    name: str
    repo: str
    pr: Optional[int]
    expected: List[str]
    expected_clean: bool
    skip: str = ""


@dataclass
class CaseResult:
    case: Case
    status: str = "ok"                       # ok | skipped | error
    error: str = ""
    found: List[str] = field(default_factory=list)
    tp: int = 0
    fp: int = 0
    fn: int = 0
    raw: int = 0
    dropped: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: float = 0.0
    verdict: str = ""
    incomplete: bool = False

    @property
    def precision(self) -> Optional[float]:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else None

    @property
    def recall(self) -> Optional[float]:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else None

    @property
    def hallucination_rate(self) -> Optional[float]:
        return self.dropped / self.raw if self.raw else None

    @property
    def passed(self) -> bool:
        if self.status != "ok":
            return False
        return not self.found if self.case.expected_clean else (self.fn == 0 and self.fp == 0)


def load_golden(path: Path = GOLDEN_FILE) -> List[Case]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cases = []
    for item in data.get("cases") or []:
        pr = item.get("pr")
        cases.append(Case(
            name=str(item.get("name") or f"{item['repo']}#{pr}"),
            repo=str(item["repo"]),
            pr=int(pr) if pr is not None else None,
            expected=[str(r) for r in item.get("expected_findings") or []],
            expected_clean=bool(item.get("expected_clean", False)),
            skip=str(item.get("skip") or ("no PR number" if pr is None else "")),
        ))
    return cases


def score(case: Case, result: Dict[str, Any]) -> CaseResult:
    final = finalize(result, {})
    found = sorted({f["rule_id"] for f in final["findings"]})
    expected = set(case.expected)
    trace = result.get("trace") or {}
    counts = result.get("counts") or {}
    return CaseResult(
        case=case, found=found,
        tp=len(expected & set(found)), fp=len(set(found) - expected), fn=len(expected - set(found)),
        raw=int(counts.get("raw") or 0), dropped=int(counts.get("dropped") or 0),
        tokens_in=int(trace.get("tokens_in") or 0), tokens_out=int(trace.get("tokens_out") or 0),
        seconds=float(trace.get("seconds") or 0.0),
        verdict=final["verdict"]["label"], incomplete=bool((result.get("coverage") or {}).get("incomplete")),
    )


def run_eval(cases: List[Case], deps_factory: Callable[[Case], Deps]) -> List[CaseResult]:
    out: List[CaseResult] = []
    for case in cases:
        if case.skip or case.pr is None:
            out.append(CaseResult(case=case, status="skipped", error=case.skip))
            continue
        deps = deps_factory(case)
        model = deps.llm.model if deps.llm else "none"
        tracer = Tracer(f"eval-{uuid.uuid4().hex[:8]}", deps.store, model=model,
                        provider=getattr(deps.llm, "provider", "none") if deps.llm else "none")
        try:
            review_id = run_review(deps, case.repo, case.pr, tracer, force=True)
        except PipelineError as exc:
            out.append(CaseResult(case=case, status="error", error=f"{exc.code}: {exc.message}"))
            continue
        out.append(score(case, deps.store.get_review(review_id)["result"]))
    return out


def summarize(results: List[CaseResult]) -> Dict[str, Any]:
    ran = [r for r in results if r.status == "ok"]
    tp = sum(r.tp for r in ran)
    fp = sum(r.fp for r in ran)
    fn = sum(r.fn for r in ran)
    raw = sum(r.raw for r in ran)
    dropped = sum(r.dropped for r in ran)
    return {
        "cases_run": len(ran), "cases_skipped": sum(1 for r in results if r.status == "skipped"),
        "cases_failed": sum(1 for r in results if r.status == "error"),
        "cases_passed": sum(1 for r in ran if r.passed),
        "precision": tp / (tp + fp) if (tp + fp) else None,
        "recall": tp / (tp + fn) if (tp + fn) else None,
        "hallucination_rate": dropped / raw if raw else None,
        "raw": raw, "dropped": dropped,
        "tokens": sum(r.tokens_in + r.tokens_out for r in ran),
        "seconds": round(sum(r.seconds for r in ran), 2),
    }


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def format_report(results: List[CaseResult], header: str = "") -> str:
    rows = [("Case", "PR", "Expected", "Found", "Prec.", "Recall", "Halluc.", "Tokens", "Secs", "Result")]
    for r in results:
        if r.status != "ok":
            rows.append((r.case.name, str(r.case.pr or "-"), ",".join(r.case.expected) or "(clean)", "-", "-", "-",
                         "-", "-", "-", r.status.upper()))
            continue
        rows.append((r.case.name, str(r.case.pr), ",".join(r.case.expected) or "(clean)", ",".join(r.found) or "-",
                     _pct(r.precision), _pct(r.recall), f"{r.dropped}/{r.raw}", str(r.tokens_in + r.tokens_out),
                     f"{r.seconds:.1f}", "PASS" if r.passed else "FAIL"))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = [header] if header else []
    for i, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(widths[j]) for j, cell in enumerate(row)).rstrip())
        if i == 0:
            lines.append("  ".join("-" * w for w in widths))
    s = summarize(results)
    lines.append("")
    lines.append(f"Overall: precision {_pct(s['precision'])}, recall {_pct(s['recall'])}, hallucination rate "
                 f"{_pct(s['hallucination_rate'])} ({s['dropped']} of {s['raw']} raw findings dropped by the gate), "
                 f"{s['tokens']} tokens, {s['seconds']}s; {s['cases_passed']}/{s['cases_run']} cases passed, "
                 f"{s['cases_skipped']} skipped, {s['cases_failed']} failed.")
    notes = [f"- {r.case.name}: {r.error}" for r in results if r.error]
    notes += [f"- {r.case.name}: review was marked incomplete" for r in results if r.status == "ok" and r.incomplete]
    if notes:
        lines.append("Notes:")
        lines.extend(notes)
    return "\n".join(lines)
