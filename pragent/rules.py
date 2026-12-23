"""RULES.yaml loading, validation, glob routing and hashing."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

SEVERITIES = ("critical", "high", "medium", "low")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}
CHECK_TYPES = ("regex", "requires_changed_file")
_KNOWN_RULE_KEYS = {"id", "rule", "severity", "paths", "check"}


class RulesError(ValueError):
    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Rule:
    id: str
    rule: str
    severity: str = "medium"
    paths: Tuple[str, ...] = ("**",)
    check: Optional[Dict[str, Any]] = None

    @property
    def deterministic(self) -> bool:
        return self.check is not None

    def applies_to(self, path: str) -> bool:
        return any(glob_match(path, pattern) for pattern in self.paths)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "rule": self.rule,
            "severity": self.severity,
            "paths": list(self.paths),
            "deterministic": self.deterministic,
            "check_type": (self.check or {}).get("type"),
        }


@dataclass
class RuleSet:
    rules: List[Rule]
    hash: str
    version: Any = 1
    warnings: List[str] = field(default_factory=list)

    def get(self, rule_id: str) -> Optional[Rule]:
        return next((r for r in self.rules if r.id == rule_id), None)

    @property
    def ids(self) -> List[str]:
        return [r.id for r in self.rules]


def rules_hash(text: str) -> str:
    normalized = text.replace("\r\n", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _compile(pattern: Any, where: str, errors: List[str]) -> None:
    if not isinstance(pattern, str) or not pattern:
        errors.append(f"{where} must be a non-empty regex string.")
        return
    try:
        re.compile(pattern)
    except re.error as exc:
        errors.append(f"{where} is not a valid regex: {exc}.")


def parse_rules(text: str) -> RuleSet:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        raise RulesError([f"RULES.yaml is not valid YAML{where}: {problem}."])
    if not isinstance(data, dict):
        raise RulesError(["RULES.yaml must be a mapping with a 'rules' list at the top level."])
    raw_rules = data.get("rules")
    if raw_rules is None:
        raise RulesError(["RULES.yaml has no 'rules' list."])
    if not isinstance(raw_rules, list) or not raw_rules:
        raise RulesError(["'rules' in RULES.yaml must be a non-empty list."])

    errors: List[str] = []
    warnings: List[str] = []
    rules: List[Rule] = []
    seen: Dict[str, int] = {}
    for index, item in enumerate(raw_rules, start=1):
        if not isinstance(item, dict):
            errors.append(f"Rule #{index} must be a mapping with at least 'id' and 'rule'.")
            continue
        rule_id = item.get("id")
        label = f"Rule #{index}"
        if rule_id is None or str(rule_id).strip() == "":
            errors.append(f"{label} is missing 'id'.")
            continue
        rule_id = str(rule_id).strip()
        label = f"Rule {rule_id}"
        if rule_id in seen:
            errors.append(f"Duplicate rule id '{rule_id}' (rules #{seen[rule_id]} and #{index}).")
            continue
        seen[rule_id] = index
        text_value = item.get("rule")
        if not isinstance(text_value, str) or not text_value.strip():
            errors.append(f"{label} is missing 'rule' text.")
            continue
        severity = str(item.get("severity", "medium")).strip().lower()
        if severity not in SEVERITIES:
            errors.append(f"{label} has invalid severity '{item.get('severity')}' (use critical, high, medium or low).")
            continue
        paths = item.get("paths", ["**"])
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            errors.append(f"{label}: 'paths' must be a list of glob strings.")
            continue
        check = item.get("check")
        if check is not None:
            check = _validate_check(check, label, errors)
            if check is None:
                continue
        unknown = sorted(set(item) - _KNOWN_RULE_KEYS)
        if unknown:
            warnings.append(f"{label}: ignored unknown key(s) {', '.join(unknown)}.")
        rules.append(Rule(rule_id, text_value.strip(), severity, tuple(p.strip() for p in paths), check))
    if errors:
        raise RulesError(errors)
    return RuleSet(rules=rules, hash=rules_hash(text), version=data.get("version", 1), warnings=warnings)


def _validate_check(check: Any, label: str, errors: List[str]) -> Optional[Dict[str, Any]]:
    if not isinstance(check, dict):
        errors.append(f"{label}: 'check' must be a mapping with a 'type'.")
        return None
    ctype = check.get("type")
    if ctype not in CHECK_TYPES:
        errors.append(f"{label}: check type '{ctype}' is not supported (use regex or requires_changed_file).")
        return None
    before = len(errors)
    if ctype == "regex":
        _compile(check.get("pattern"), f"{label}: check.pattern", errors)
    else:
        if check.get("trigger_pattern") is not None:
            _compile(check.get("trigger_pattern"), f"{label}: check.trigger_pattern", errors)
        required = check.get("require_changed")
        if isinstance(required, str):
            required = [required]
        if not isinstance(required, list) or not required or not all(isinstance(g, str) and g for g in required):
            errors.append(f"{label}: check.require_changed must be a non-empty list of globs.")
        else:
            check = dict(check, require_changed=required)
    return dict(check) if len(errors) == before else None


@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> "re.Pattern[str]":
    pattern = pattern.strip().replace("\\", "/").lstrip("/")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    out: List[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("(?:/.*)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def normalize_path(path: str) -> str:
    path = (path or "").replace("\\", "/").lstrip("/")
    return path[2:] if path.startswith("./") else path


def glob_match(path: str, pattern: str) -> bool:
    return _glob_regex(pattern).fullmatch(normalize_path(path)) is not None


def route_rules(paths: Iterable[str], ruleset: RuleSet) -> Dict[str, List[str]]:
    """file path -> ids of rules whose `paths` globs match it."""
    return {p: [r.id for r in ruleset.rules if r.applies_to(p)] for p in paths}
