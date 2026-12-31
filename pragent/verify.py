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


def _quote_parts(quote: str) -> List[str]:
    """What to look for in the diff. A multi-line quote is matched line by line (its meaningful lines), because
    a single diff line can never contain several lines."""
    lines = [_clean_quote(ln) for ln in (quote or "").splitlines()]
    if len(lines) <= 1:
        return [_clean_quote(quote)]
    return [ln for ln in lines if len(ln) >= MIN_QUOTE_CHARS] or [ln for ln in lines if ln] or [""]


def _path_candidates(path: str) -> List[str]:
    """The path as the model wrote it, tolerating Windows slashes, './' or '/' in front and git's a/ b/ prefixes."""
    p = (path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    out = [p]
    if p[:2] in ("a/", "b/"):
        out.append(p[2:])
    return out


def _quote_matches(quote_norm: str, line_norm: str) -> bool:
    if not quote_norm or not line_norm:
        return False
    return quote_norm == line_norm or (len(quote_norm) >= MIN_QUOTE_CHARS and quote_norm in line_norm)


def _anchor(parts: List[str], added: Dict[int, str]) -> Tuple[Optional[int], bool]:
    """The one added line the quote points to: (line, False); (None, True) when it matches several lines."""
    ambiguous = False
    for part in parts:
        hits = [n for n, text in added.items() if _quote_matches(part, normalize_ws(text))]
        if len(hits) == 1:
            return hits[0], False
        ambiguous = ambiguous or bool(hits)
    return None, ambiguous


def _unchanged_line(parts: List[str], head: Optional[List[str]], file: FileCtx,
                    added: Dict[int, str]) -> Optional[int]:
    """A line the quote matches that this PR did not add (pre-existing code): from the file at the PR head, or,
    when that is unavailable, from the diff's context and whitespace-only lines."""
    if head is not None:
        known = {n: text for n, text in enumerate(head, start=1)}
    else:
        known = {ln.new_no: ln.text for ln in (file.parsed.iter_lines() if file.parsed else [])
                 if ln.new_no and (ln.kind == " " or (ln.kind == "+" and ln.ws_only))}
    for n, text in known.items():
        if n not in added and any(_quote_matches(p, normalize_ws(text)) for p in parts):
            return n
    return None


def verify(findings: List[Finding], gate: GateInput) -> GateResult:
    by_path = {f.path: f for f in gate.files}
    by_previous = {f.previous_path: f for f in gate.files if f.previous_path}
    verified: List[Finding] = []
    suppressed: List[Finding] = []
    dropped: List[Dict] = []
    reanchored: List[Dict] = []
    seen: Set[Tuple[str, str, str]] = set()

    def drop(f: Finding, reason: str, detail: str = "", **extra) -> None:
        dropped.append({
            "rule_id": f.rule_id, "path": f.path, "line": f.line, "quote": (f.quote or "")[:200],
            "source": f.source, "reason": reason, "reason_text": DROP_REASONS[reason], "detail": detail, **extra,
        })

    for f in findings:
        rule = gate.ruleset.get(f.rule_id)
        if rule is None:                                                     # 1
            drop(f, "unknown_rule")
            continue
        file = None
        for candidate in _path_candidates(f.path):                          # 2
            file = by_path.get(candidate) or by_previous.get(candidate)
            if file is not None:
                break
        if file is None:
            drop(f, "file_not_changed")
            continue
        f.path = file.path
        if not rule.applies_to(file.path):                                   # 3
            drop(f, "rule_not_for_path", f"paths: {', '.join(rule.paths)}")
            continue
        added = file.parsed.added_lines if file.reviewable else {}
        parts = _quote_parts(f.quote)
        on_added = f.line in added
        if not on_added or not any(_quote_matches(p, normalize_ws(added[f.line])) for p in parts):
            # 4-5: the line is not an added line, or its code is not what was quoted. The quote is the
            # evidence, the line number is the model's guess: move to the one added line the quote matches.
            hit, ambiguous = _anchor(parts, added)
            if hit is not None:
                reanchored.append({"rule_id": f.rule_id, "path": f.path, "from": f.line, "to": hit})
                f.note = f"Line corrected from {f.line} to {hit} by matching the quoted code."
                f.line = hit
            elif on_added:
                drop(f, "quote_mismatch", "quote matches several added lines" if ambiguous
                     else f"line {f.line} is: {added[f.line].strip()[:120]}")
                continue
            else:
                unchanged = None if ambiguous else _unchanged_line(parts, gate.head_lines.get(file.path), file,
                                                                   added)
                if unchanged:
                    drop(f, "line_not_added", f"the quoted code is existing code (line {unchanged}) that this PR "
                                              "did not change", unchanged=True)
                else:
                    drop(f, "line_not_added", "quote matches several added lines" if ambiguous else "")
                continue
        line_text = added[f.line]
        line_norm = normalize_ws(line_text)
        head = gate.head_lines.get(file.path)
        if head is not None:
            if f.line > len(head) or normalize_ws(head[f.line - 1]) != line_norm:
                drop(f, "line_not_in_head")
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
