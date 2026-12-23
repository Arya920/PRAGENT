"""Deterministic verdict and GitHub review comment. The LLM never decides structure, ids, paths or lines."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from .models import Finding
from .rules import SEVERITIES, SEVERITY_RANK

VERDICT_LABELS = {
    "changes_requested": "Changes requested",
    "comments_only": "Comments only",
    "clean": "No rule violations found",
    "incomplete": "Incomplete review",
    "no_rules": "Rules not checked",
}
DECISION_LABELS = {"request_changes": "Request changes", "comment": "Comment"}
DISCLAIMER = ("PRAgent checks the repository's written rules, not overall correctness. Code that follows every "
              "rule can still be broken; rely on tests and CI for that. The verdict is advisory and a human decides.")
_LANGS = {"py": "python", "js": "javascript", "jsx": "jsx", "ts": "typescript", "tsx": "tsx", "java": "java",
          "go": "go", "rb": "ruby", "php": "php", "cs": "csharp", "rs": "rust", "kt": "kotlin", "sql": "sql",
          "sh": "bash", "ps1": "powershell", "yml": "yaml", "yaml": "yaml", "json": "json", "html": "html",
          "css": "css", "cpp": "cpp", "c": "c", "h": "c", "swift": "swift", "scala": "scala", "md": "markdown"}


def sort_findings(findings: List[Finding]) -> List[Finding]:
    return sorted(findings, key=lambda f: (SEVERITY_RANK.get(f.severity, 9), f.path, f.line or 0, f.rule_id))


def severity_counts(findings: List[Finding]) -> Dict[str, int]:
    return {s: sum(1 for f in findings if f.severity == s) for s in SEVERITIES}


def compute_verdict(active: List[Finding], coverage: Dict[str, Any], has_rules: bool) -> Dict[str, Any]:
    counts = severity_counts(active)
    blocking = counts["critical"] + counts["high"] > 0
    if not has_rules:
        base = "no_rules"
    elif blocking:
        base = "changes_requested"
    elif active:
        base = "comments_only"
    else:
        base = "clean"
    incomplete = bool(coverage.get("incomplete")) and has_rules
    code = "incomplete" if incomplete else base
    decision = "request_changes" if blocking else "comment"
    return {
        "code": code,
        "label": VERDICT_LABELS[code],
        "base_code": base,
        "base_label": VERDICT_LABELS[base],
        "blocking": blocking,
        "counts": counts,
        "total": len(active),
        "incomplete_reasons": list(coverage.get("incomplete_reasons") or []) if incomplete else [],
        "coverage_line": coverage.get("line", ""),
        "suggested_decision": decision,
        "suggested_decision_label": DECISION_LABELS[decision],
    }


def _fence(text: str) -> str:
    longest = max([len(m) for m in re.findall(r"`+", text)] + [0])
    return "`" * max(3, longest + 1)


def _lang(path: str) -> str:
    return _LANGS.get(path.rsplit(".", 1)[-1].lower(), "") if "." in path else ""


def build_comment(result: Dict[str, Any], active: List[Finding], verdict: Dict[str, Any]) -> str:
    pr = result.get("pr") or {}
    coverage = result.get("coverage") or {}
    head = (pr.get("head_sha") or "")[:7]
    base_ref = pr.get("base_ref") or "base"
    lines: List[str] = [f"## PRAgent review: {verdict['label']}", ""]
    if verdict["code"] == "no_rules" or not result.get("has_rules"):
        lines.append(f"This repository has no usable `RULES.yaml` on `{base_ref}`, so no rules were checked.")
        lines += ["", f"<sub>{DISCLAIMER}</sub>"]
        return "\n".join(lines)
    counts = verdict["counts"]
    if active:
        parts = [f"{counts[s]} {s}" for s in SEVERITIES if counts[s]]
        noun = "finding" if len(active) == 1 else "findings"
        lines.append(f"**{len(active)} {noun}** ({', '.join(parts)}) against `RULES.yaml` on `{base_ref}`, "
                     f"PR head `{head}`.")
    else:
        lines.append(f"No rule violations found against `RULES.yaml` on `{base_ref}`, PR head `{head}`.")
    if verdict["code"] == "incomplete":
        lines += ["", "> **Incomplete review.** " + " ".join(verdict.get("incomplete_reasons") or [])]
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
            lines += [
                "",
                f"**`{location}`** · {f.rule_id}: {f.rule_text}",
                "",
                f"{fence}{_lang(f.path)}",
                f.quote,
                fence,
            ]
            if f.problem:
                lines.append(f"- **Problem:** {f.problem}")
            if f.suggestion:
                lines.append(f"- **Suggestion:** {f.suggestion}")
    not_rules = coverage.get("not_checked_rules") or []
    not_files = coverage.get("not_checked_files") or []
    if not_rules or not_files:
        lines += ["", "### Not checked"]
        for item in not_rules:
            lines.append(f"- Rule {item['rule_id']}: {item['reason']}")
        for item in not_files:
            lines.append(f"- File `{item['path']}`: {item['reason']}")
    lines += ["", "---"]
    if coverage.get("line"):
        lines.append(f"Coverage: {coverage['line']}.")
    lines.append(f"Suggested decision: **{verdict['suggested_decision_label']}** (advisory; a human decides).")
    lines += ["", f"<sub>Generated by PRAgent. {DISCLAIMER}</sub>"]
    return "\n".join(lines)


def finalize(result: Dict[str, Any], dismissed: Dict[Tuple[str, str], str]) -> Dict[str, Any]:
    """Apply the current dismissal memory and (re)build verdict, counts and comment from verified data."""
    findings = [Finding.from_dict(d) for d in result.get("all_findings") or []]
    for f in findings:
        key = (f.rule_id, f.quote_hash)
        f.dismissed = key in dismissed
        f.dismiss_reason = dismissed.get(key, "") if f.dismissed else ""
    active = sort_findings([f for f in findings if not f.dismissed])
    suppressed = sort_findings([f for f in findings if f.dismissed])
    verdict = compute_verdict(active, result.get("coverage") or {}, bool(result.get("has_rules")))
    out = dict(result)
    out["findings"] = [f.to_dict() for f in active]
    out["suppressed"] = [f.to_dict() for f in suppressed]
    out["verdict"] = verdict
    counts = dict(out.get("counts") or {})
    counts.update({"verified": len(active), "suppressed": len(suppressed)})
    out["counts"] = counts
    out["comment"] = build_comment(out, active, verdict)
    out["disclaimer"] = DISCLAIMER
    return out
