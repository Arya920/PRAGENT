"""Verdict, per-rule checklist and GitHub review comment. Built from verified data only; the AI never decides
structure, ids, paths or lines."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .models import Finding
from .rules import SEVERITIES, SEVERITY_RANK

VERDICT_LABELS = {
    "changes_requested": "Changes needed",
    "incomplete": "Partly checked",
    "needs_review": "Needs your check",
    "comments_only": "Minor issues",
    "clean": "Follows the rules",
    "no_rules": "No rules to check",
}
DECISION_LABELS = {"request_changes": "Request changes", "comment": "Comment"}
RULE_STATUS_WORDS = {"failed": "failed", "needs_review": "need your check", "uncertain": "unsure",
                     "not_checked": "not checked", "passed": "passed", "not_applicable": "not relevant"}
_STATUS_ORDER = ["failed", "needs_review", "uncertain", "not_checked", "passed", "not_applicable"]
DISCLAIMER = ("PRAgent checks the repository's written rules, not overall correctness. Code that follows every "
              "rule can still be broken; rely on tests and CI for that. The verdict is advisory and a human decides.")
_LANGS = {"py": "python", "js": "javascript", "jsx": "jsx", "ts": "typescript", "tsx": "tsx", "java": "java",
          "go": "go", "rb": "ruby", "php": "php", "cs": "csharp", "rs": "rust", "kt": "kotlin", "sql": "sql",
          "sh": "bash", "ps1": "powershell", "yml": "yaml", "yaml": "yaml", "json": "json", "html": "html",
          "css": "css", "cpp": "cpp", "c": "c", "h": "c", "swift": "swift", "scala": "scala", "md": "markdown"}


def sort_findings(findings: List[Finding]) -> List[Finding]:
    return sorted(findings, key=lambda f: (f.status != "confirmed", SEVERITY_RANK.get(f.severity, 9), f.path,
                                           f.line or 0, f.rule_id))


def severity_counts(findings: List[Finding]) -> Dict[str, int]:
    return {s: sum(1 for f in findings if f.severity == s) for s in SEVERITIES}


def _legacy_rule_results(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Checklist for reviews stored before per-rule results existed (they only have a coverage summary)."""
    coverage = result.get("coverage") or {}
    checked = set(coverage.get("rules_checked") or [])
    not_checked = {i["rule_id"]: i["reason"] for i in coverage.get("not_checked_rules") or []}
    failing = {d.get("rule_id") for d in result.get("all_findings") or []}
    out = []
    for rule in result.get("rules") or []:
        rid = rule.get("id")
        entry = {"rule_id": rid, "severity": rule.get("severity", ""), "rule": rule.get("rule", ""), "files": [],
                 "checked_by": "", "status": "passed", "reason": ""}
        if rid in failing:
            entry["status"] = "failed"
        elif rid in not_checked:
            reason = not_checked[rid]
            entry.update(status="not_applicable" if reason.startswith("not applicable") else "not_checked",
                         reason=reason)
        elif rid not in checked:
            entry.update(status="not_applicable", reason="No changed file is covered by this rule.")
        out.append(entry)
    return out


def build_checklist(result: Dict[str, Any], active: List[Finding], suppressed: List[Finding]) -> List[Dict[str, Any]]:
    """Per-rule results with the current dismissals applied: a rule whose findings were all dismissed passes; a
    rule whose remaining findings all need a human look is 'needs_review'."""
    base = result.get("rule_results")
    if base is None:
        base = _legacy_rule_results(result)
    out = []
    for item in base:
        entry = dict(item)
        rid = entry["rule_id"]
        mine = [f for f in active if f.rule_id == rid]
        gone = [f for f in suppressed if f.rule_id == rid]
        entry["findings"] = len(mine)
        if entry["status"] == "failed" or mine:
            if not mine and gone:
                entry.update(status="passed", reason="Dismissed by you: " + (gone[0].dismiss_reason or "not an issue"))
            elif mine and all(f.status == "needs_review" for f in mine):
                entry["status"] = "needs_review"
            elif mine:
                entry["status"] = "failed"
        out.append(entry)
    return sorted(out, key=lambda e: (_STATUS_ORDER.index(e["status"]) if e["status"] in _STATUS_ORDER else 9,
                                      SEVERITY_RANK.get(e.get("severity", ""), 9), e["rule_id"]))


def counts_line(checklist: List[Dict[str, Any]]) -> str:
    if not checklist:
        return ""
    parts = []
    for status in _STATUS_ORDER:
        n = sum(1 for e in checklist if e["status"] == status)
        if n:
            parts.append(f"{n} {RULE_STATUS_WORDS[status]}")
    noun = "rule" if len(checklist) == 1 else "rules"
    return f"{len(checklist)} {noun}: " + ", ".join(parts)


def compute_verdict(active: List[Finding], checklist: List[Dict[str, Any]], has_rules: bool,
                    errors: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Order: no rules > confirmed blocking problem > something not checked > needs a human look > minor
    confirmed problems > follows the rules. `base_code` is the verdict ignoring what could not be checked."""
    confirmed = [f for f in active if f.status != "needs_review"]
    counts = severity_counts(active)
    blocking = any(f.severity in ("critical", "high") for f in confirmed)
    review = any(f.status == "needs_review" for f in active) or any(e["status"] == "uncertain" for e in checklist)
    not_checked = [e for e in checklist if e["status"] == "not_checked"]
    if not has_rules:
        base = "no_rules"
    elif blocking:
        base = "changes_requested"
    elif review:
        base = "needs_review"
    elif confirmed:
        base = "comments_only"
    else:
        base = "clean"
    code = "incomplete" if not_checked and base not in ("no_rules", "changes_requested") else base
    decision = "request_changes" if blocking else "comment"
    reasons = []
    for err in errors or []:
        rules = err.get("rules") or []
        reasons.append(f"{err.get('title', 'Not checked')}: {', '.join(rules)}" if rules else err.get("title", ""))
    if not_checked and not reasons:
        reasons = [f"{e['rule_id']}: {e.get('reason', '')}" for e in not_checked]
    return {
        "code": code,
        "label": VERDICT_LABELS[code],
        "base_code": base,
        "base_label": VERDICT_LABELS[base],
        "blocking": blocking,
        "counts": counts,
        "total": len(active),
        "confirmed": len(confirmed),
        "needs_review": len(active) - len(confirmed),
        "not_checked": len(not_checked),
        "incomplete_reasons": reasons if not_checked else [],
        "counts_line": counts_line(checklist),
        "suggested_decision": decision,
        "suggested_decision_label": DECISION_LABELS[decision],
    }


def _fence(text: str) -> str:
    longest = max([len(m) for m in re.findall(r"`+", text)] + [0])
    return "`" * max(3, longest + 1)


def _lang(path: str) -> str:
    return _LANGS.get(path.rsplit(".", 1)[-1].lower(), "") if "." in path else ""


def build_comment(result: Dict[str, Any], active: List[Finding], verdict: Dict[str, Any],
                  checklist: Optional[List[Dict[str, Any]]] = None) -> str:
    pr = result.get("pr") or {}
    checklist = checklist if checklist is not None else result.get("checklist") or []
    head = (pr.get("head_sha") or "")[:7]
    base_ref = pr.get("base_ref") or "base"
    lines: List[str] = [f"## PRAgent review: {verdict['label']}", ""]
    if verdict["code"] == "no_rules" or not result.get("has_rules"):
        lines.append(f"This repository has no usable `RULES.yaml` on `{base_ref}`, so no rules were checked.")
        lines += ["", f"<sub>{DISCLAIMER}</sub>"]
        return "\n".join(lines)
    if verdict.get("ai_summary"):
        lines += [verdict["ai_summary"], ""]
    counts = verdict["counts"]
    if active:
        parts = [f"{counts[s]} {s}" for s in SEVERITIES if counts[s]]
        noun = "finding" if len(active) == 1 else "findings"
        lines.append(f"**{len(active)} {noun}** ({', '.join(parts)}) against `RULES.yaml` on `{base_ref}`, "
                     f"PR head `{head}`.")
    else:
        lines.append(f"No rule violations found against `RULES.yaml` on `{base_ref}`, PR head `{head}`.")
    if verdict["code"] == "incomplete" or verdict.get("not_checked"):
        lines += ["", "> **Partly checked.** " + "; ".join(verdict.get("incomplete_reasons") or [])]
    if result.get("pr_edits_rules"):
        lines += ["", "> **Note:** this PR modifies `RULES.yaml`. Rules were read from the base branch, not the PR."]
    for severity in SEVERITIES:
        group = [f for f in active if f.severity == severity]
        if not group:
            continue
        lines += ["", f"### {severity.capitalize()}"]
        for f in group:
            location = f"{f.path}:{f.line}" if f.line else f.path
            fence = _fence(f.quote)
            tag = " · _needs a human check_" if f.status == "needs_review" else ""
            lines += ["", f"**`{location}`** · {f.rule_id}: {f.rule_text}{tag}", "", f"{fence}{_lang(f.path)}",
                      f.quote, fence]
            if f.problem:
                lines.append(f"- **Problem:** {f.problem}")
            if f.suggestion:
                lines.append(f"- **Suggestion:** {f.suggestion}")
            if f.status == "needs_review" and f.review_note:
                lines.append(f"- **Why a human should check:** {f.review_note}")
    if checklist:
        lines += ["", "### Rules", "", "| Rule | Result | Why |", "|---|---|---|"]
        for e in checklist:
            why = (e.get("reason") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {e['rule_id']} | {RULE_STATUS_WORDS.get(e['status'], e['status'])} | {why} |")
    lines += ["", "---"]
    if verdict.get("counts_line"):
        lines.append(f"{verdict['counts_line']}.")
    lines.append(f"Suggested decision: **{verdict['suggested_decision_label']}** (advisory; a human decides).")
    lines += ["", f"<sub>Generated by PRAgent. {DISCLAIMER}</sub>"]
    return "\n".join(lines)


def finalize(result: Dict[str, Any], dismissed: Dict[Tuple[str, str], str]) -> Dict[str, Any]:
    """Apply the current dismissal memory and (re)build checklist, verdict, counts and comment."""
    findings = [Finding.from_dict(d) for d in result.get("all_findings") or []]
    for f in findings:
        key = (f.rule_id, f.quote_hash)
        f.dismissed = key in dismissed
        f.dismiss_reason = dismissed.get(key, "") if f.dismissed else ""
    active = sort_findings([f for f in findings if not f.dismissed])
    suppressed = sort_findings([f for f in findings if f.dismissed])
    has_rules = bool(result.get("has_rules"))
    checklist = build_checklist(result, active, suppressed) if has_rules else []
    verdict = compute_verdict(active, checklist, has_rules, result.get("review_errors"))
    # The lead model wrote its summary before any dismissals, so it may describe problems that are now hidden.
    verdict["ai_summary"] = "" if suppressed else result.get("ai_summary") or ""
    out = dict(result)
    out["findings"] = [f.to_dict() for f in active]
    out["suppressed"] = [f.to_dict() for f in suppressed]
    out["checklist"] = checklist
    out["verdict"] = verdict
    counts = dict(out.get("counts") or {})
    counts.update({"verified": len(active), "suppressed": len(suppressed)})
    out["counts"] = counts
    out["comment"] = build_comment(out, active, verdict, checklist)
    out["disclaimer"] = DISCLAIMER
    return out
