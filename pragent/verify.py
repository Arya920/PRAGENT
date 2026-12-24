"""Verification gate: every finding must be provably about an added line of this PR, or it is dropped."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .diff import normalize_ws
from .models import FileCtx, Finding, short_hash
from .rules import RuleSet

MIN_QUOTE_CHARS = 6
_QUOTE_PREFIX = re.compile(r"^\s*(?:L\d+\s*)?[+]\s?")

DROP_REASONS = {
    "unknown_rule": "Rule id is not in RULES.yaml",
    "file_not_changed": "File is not changed in this PR",
    "rule_not_for_path": "Rule's paths do not cover this file",
    "line_not_added": "Line is not an added line of this PR",
    "line_not_in_head": "Line does not match the file at the PR head",
    "quote_mismatch": "Quoted code does not match the line",
    "not_introduced": "Same code already exists before this PR (moved or unchanged)",
    "duplicate": "Duplicate of another finding",
    "judge_rejected": "The lead reviewer rejected it on a second look",
}


@dataclass
class GateInput:
    ruleset: RuleSet
    files: List[FileCtx]
    head_lines: Dict[str, Optional[List[str]]] = field(default_factory=dict)  # current path -> lines at head
    base_lines: Dict[str, Optional[List[str]]] = field(default_factory=dict)  # current path -> lines at merge base
    dismissed: Set[Tuple[str, str]] = field(default_factory=set)  # (rule_id, quote_hash)


@dataclass
class GateResult:
    verified: List[Finding]
    suppressed: List[Finding]
    dropped: List[Dict]
    reanchored: List[Dict]


def _clean_quote(quote: str) -> str:
    return normalize_ws(_QUOTE_PREFIX.sub("", quote or "", count=1))


def _quote_matches(quote_norm: str, line_norm: str) -> bool:
    if not quote_norm or not line_norm:
        return False
    return quote_norm == line_norm or (len(quote_norm) >= MIN_QUOTE_CHARS and quote_norm in line_norm)


def verify(findings: List[Finding], gate: GateInput) -> GateResult:
    by_path = {f.path: f for f in gate.files}
    by_previous = {f.previous_path: f for f in gate.files if f.previous_path}
    verified: List[Finding] = []
    suppressed: List[Finding] = []
    dropped: List[Dict] = []
    reanchored: List[Dict] = []
    seen: Set[Tuple[str, str, str]] = set()

    def drop(f: Finding, reason: str, detail: str = "") -> None:
        dropped.append({
            "rule_id": f.rule_id, "path": f.path, "line": f.line, "quote": (f.quote or "")[:200],
            "source": f.source, "reason": reason, "reason_text": DROP_REASONS[reason], "detail": detail,
        })

    for f in findings:
        rule = gate.ruleset.get(f.rule_id)
        if rule is None:                                                     # 1
            drop(f, "unknown_rule")
            continue
        file = by_path.get(f.path) or by_previous.get(f.path)               # 2
        if file is None:
            drop(f, "file_not_changed")
            continue
        f.path = file.path
        if not rule.applies_to(file.path):                                   # 3
            drop(f, "rule_not_for_path", f"paths: {', '.join(rule.paths)}")
            continue
        added = file.parsed.added_lines if file.reviewable else {}
        quote_norm = _clean_quote(f.quote)
        if f.line not in added:                                              # 4 (+ deterministic re-anchor)
            hits = [n for n, text in added.items() if _quote_matches(quote_norm, normalize_ws(text))]
            if len(hits) == 1:
                reanchored.append({"rule_id": f.rule_id, "path": f.path, "from": f.line, "to": hits[0]})
                f.note = f"Line corrected from {f.line} to {hits[0]} by matching the quoted code."
                f.line = hits[0]
            else:
                drop(f, "line_not_added", "quote matches several added lines" if hits else "")
                continue
        line_text = added[f.line]
        line_norm = normalize_ws(line_text)
        head = gate.head_lines.get(file.path)
        if head is not None:
            if f.line > len(head) or normalize_ws(head[f.line - 1]) != line_norm:
                drop(f, "line_not_in_head")
                continue
        if not _quote_matches(quote_norm, line_norm):                         # 5
            drop(f, "quote_mismatch", f"line {f.line} is: {line_text.strip()[:120]}")
            continue
        base = gate.base_lines.get(file.path)                                # 6
        if base:
            head_count = (sum(1 for ln in head if normalize_ws(ln) == line_norm) if head is not None
                          else sum(1 for t in added.values() if normalize_ws(t) == line_norm))
            base_count = sum(1 for ln in base if normalize_ws(ln) == line_norm)
            if base_count >= head_count:
                drop(f, "not_introduced")
                continue
        else:
            removed = [normalize_ws(t) for t in file.parsed.removed_texts]
            if line_norm in removed:
                drop(f, "not_introduced", "the same line is removed elsewhere in this diff (moved)")
                continue
        key = (f.rule_id, f.path, line_norm)                                 # 7
        if key in seen:
            drop(f, "duplicate")
            continue
        seen.add(key)
        f.quote = line_text.strip()
        f.severity = rule.severity
        f.rule_text = rule.rule
        f.finalize_identity()
        if (f.rule_id, f.quote_hash) in gate.dismissed:                      # 8
            f.dismissed = True
            suppressed.append(f)
            continue
        verified.append(f)
    return GateResult(verified, suppressed, dropped, reanchored)


def quote_hash_for(text: str) -> str:
    return short_hash(normalize_ws(text))
