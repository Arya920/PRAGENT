"""Shared data structures for the review pipeline."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from .diff import ParsedPatch, normalize_ws


def short_hash(text: str, length: int = 16) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


@dataclass
class Finding:
    rule_id: str
    path: str
    line: Optional[int]
    quote: str
    problem: str = ""
    suggestion: str = ""
    severity: str = "medium"
    confidence: str = "high"
    source: str = "ai"  # "check" (owner's automatic check), "ai", or "check+ai" (both agree)
    kind: str = "violation"  # "violation" or "missing" (e.g. a missing test)
    rule_text: str = ""
    fingerprint: str = ""
    quote_hash: str = ""
    dismissed: bool = False
    dismiss_reason: str = ""
    note: str = ""
    status: str = "confirmed"  # "confirmed" or "needs_review" (the agents disagreed or were unsure)
    review_note: str = ""      # why it needs a human look, or what the lead reviewer said

    def finalize_identity(self) -> None:
        norm = normalize_ws(self.quote)
        self.quote_hash = short_hash(norm)
        self.fingerprint = short_hash(f"{self.rule_id}|{self.path}|{norm}")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Finding":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


@dataclass
class FileCtx:
    path: str
    status: str
    previous_path: Optional[str]
    additions: int
    deletions: int
    patch: Optional[str]
    parsed: ParsedPatch
    reviewable: bool = True
    skip_reason: str = ""
    category: str = "code"
    rule_ids: List[str] = field(default_factory=list)

    @property
    def base_path(self) -> str:
        return self.previous_path or self.path
