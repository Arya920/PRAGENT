"""Unified-diff parsing: hunks, new-file line numbers, added-line map, whitespace-only detection."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def normalize_ws(text: str) -> str:
    return " ".join((text or "").split())


@dataclass
class DiffLine:
    kind: str  # "+", "-" or " "
    text: str
    old_no: Optional[int]
    new_no: Optional[int]
    no_newline: bool = False
    ws_only: bool = False  # part of a whitespace-only change (or a blank added line): ignored


@dataclass
class Hunk:
    header: str
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    lines: List[DiffLine] = field(default_factory=list)


@dataclass
class ParsedPatch:
    hunks: List[Hunk]

    def iter_lines(self):
        for hunk in self.hunks:
            yield from hunk.lines

    @property
    def added_lines(self) -> Dict[int, str]:
        """Meaningful added lines keyed by new-file line number (whitespace-only changes excluded)."""
        return {ln.new_no: ln.text for ln in self.iter_lines() if ln.kind == "+" and not ln.ws_only}

    @property
    def removed_texts(self) -> List[str]:
        return [ln.text for ln in self.iter_lines() if ln.kind == "-"]

    @property
    def additions(self) -> int:
        return sum(1 for ln in self.iter_lines() if ln.kind == "+" and not ln.ws_only)

    @property
    def deletions(self) -> int:
        return sum(1 for ln in self.iter_lines() if ln.kind == "-" and not ln.ws_only)

    @property
    def whitespace_only(self) -> bool:
        return not any(not ln.ws_only for ln in self.iter_lines() if ln.kind in "+-")

    def numbered(self, hunks: Optional[List[Hunk]] = None) -> str:
        """Diff text for prompts with an explicit new-file line number on every added and context line."""
        out: List[str] = []
        for hunk in hunks if hunks is not None else self.hunks:
            out.append(hunk.header)
            for ln in hunk.lines:
                if ln.kind == "+" and not ln.ws_only:
                    out.append(f"L{ln.new_no} + {ln.text}")
                elif ln.kind == "-":
                    if not ln.ws_only:
                        out.append(f"     - {ln.text}")
                else:
                    out.append(f"L{ln.new_no}   {ln.text}")
        return "\n".join(out)

    def chunks(self, max_chars: int) -> List[List[Hunk]]:
        """Group hunks into chunks whose numbered text fits max_chars; oversized hunks are split."""
        pieces: List[Hunk] = []
        for hunk in self.hunks:
            if len(self.numbered([hunk])) <= max_chars:
                pieces.append(hunk)
                continue
            current: List[DiffLine] = []
            size = 0
            for ln in hunk.lines:
                line_len = len(ln.text) + 12
                if current and size + line_len > max_chars:
                    pieces.append(_sub_hunk(hunk, current))
                    current, size = [], 0
                current.append(ln)
                size += line_len
            if current:
                pieces.append(_sub_hunk(hunk, current))
        groups: List[List[Hunk]] = []
        current_group: List[Hunk] = []
        for piece in pieces:
            candidate = current_group + [piece]
            if current_group and len(self.numbered(candidate)) > max_chars:
                groups.append(current_group)
                current_group = [piece]
            else:
                current_group = candidate
        if current_group:
            groups.append(current_group)
        return groups


def _sub_hunk(hunk: Hunk, lines: List[DiffLine]) -> Hunk:
    first_new = next((ln.new_no for ln in lines if ln.new_no), hunk.new_start)
    first_old = next((ln.old_no for ln in lines if ln.old_no), hunk.old_start)
    header = f"@@ (part of hunk) -{first_old} +{first_new} @@"
    return Hunk(header, first_old, 0, first_new, 0, list(lines))


def parse_patch(patch: Optional[str]) -> ParsedPatch:
    hunks: List[Hunk] = []
    if not patch:
        return ParsedPatch(hunks)
    current: Optional[Hunk] = None
    old_no = new_no = 0
    old_left = new_left = 0
    for raw in patch.split("\n"):
        raw = raw[:-1] if raw.endswith("\r") else raw
        match = HUNK_RE.match(raw)
        if match:
            old_start, new_start = int(match.group(1)), int(match.group(3))
            old_len = int(match.group(2)) if match.group(2) is not None else 1
            new_len = int(match.group(4)) if match.group(4) is not None else 1
            current = Hunk(raw, old_start, old_len, new_start, new_len)
            hunks.append(current)
            old_no, new_no = old_start, new_start
            old_left, new_left = old_len, new_len
            continue
        if current is None:
            continue  # file headers ("diff --git", "---", "+++") or noise before the first hunk
        if raw.startswith("\\"):
            if current.lines:
                current.lines[-1].no_newline = True
            continue
        if raw == "" and old_left <= 0 and new_left <= 0:
            continue  # trailing newline of the patch text itself
        kind = raw[:1] if raw[:1] in ("+", "-", " ") else " "
        text = raw[1:] if raw[:1] in ("+", "-", " ") else raw
        if kind == "+":
            current.lines.append(DiffLine("+", text, None, new_no))
            new_no += 1
            new_left -= 1
        elif kind == "-":
            current.lines.append(DiffLine("-", text, old_no, None))
            old_no += 1
            old_left -= 1
        else:
            current.lines.append(DiffLine(" ", text, old_no, new_no))
            old_no += 1
            new_no += 1
            old_left -= 1
            new_left -= 1
    for hunk in hunks:
        _mark_whitespace_only(hunk)
    return ParsedPatch(hunks)


def _mark_whitespace_only(hunk: Hunk) -> None:
    """Within each block of consecutive -/+ lines, pair removed and added lines that are equal after
    whitespace normalization (this covers re-indentation and 'no newline at end of file' changes)."""
    block: List[DiffLine] = []

    def flush() -> None:
        removed = Counter(normalize_ws(ln.text) for ln in block if ln.kind == "-")
        paired_removed: Counter = Counter()
        for ln in block:
            if ln.kind != "+":
                continue
            key = normalize_ws(ln.text)
            if not key:
                ln.ws_only = True
            elif removed[key] > 0:
                removed[key] -= 1
                paired_removed[key] += 1
                ln.ws_only = True
        for ln in block:
            if ln.kind != "-":
                continue
            key = normalize_ws(ln.text)
            if not key:
                ln.ws_only = True
            elif paired_removed[key] > 0:
                paired_removed[key] -= 1
                ln.ws_only = True
        block.clear()

    for ln in hunk.lines:
        if ln.kind in "+-":
            block.append(ln)
        else:
            flush()
    flush()
