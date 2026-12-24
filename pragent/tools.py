"""Read-only tools the review agents may call. Every tool validates its arguments, is capped in size, never
raises (errors come back as "ERROR: ..." observations) and is safe to call from several worker threads."""

from __future__ import annotations

import re
import threading
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .github_client import GitHubClient, GitHubError
from .models import FileCtx, Finding
from .rules import RuleSet, glob_match

READ_LINES_DEFAULT = 120
READ_LINES_MAX = 250
READ_CHARS_MAX = 8000
DIFF_PART_CHARS = 9000
SEARCH_MAX_FILES = 40
SEARCH_MAX_RESULTS = 25
_TEXT_EXT = re.compile(
    r"\.(py|js|jsx|ts|tsx|java|kt|go|rb|php|cs|cpp|cc|c|h|hpp|rs|swift|scala|sql|sh|ps1|yaml|yml|toml|json|md|html|"
    r"css|vue|svelte|ini|cfg|txt)$", re.I)

# name -> (description, {arg: (type, required, description)})
TOOL_SPECS: Dict[str, Tuple[str, Dict[str, Tuple[type, bool, str]]]] = {
    "get_file_diff": ("The numbered diff of one changed file ('L<n> + code' = added line n).",
                      {"path": (str, True, "a changed file"), "part": (int, False, "part number for long diffs")}),
    "read_file": ("Lines of any repository file, numbered (use it to see code around a change).",
                  {"path": (str, True, "file path"), "start_line": (int, False, "default 1"),
                   "end_line": (int, False, f"default start+{READ_LINES_DEFAULT}"),
                   "ref": (str, False, "'head' (PR version, default) or 'base' (before the PR)")}),
    "search_code": ("Case-insensitive text search in the repository at the PR head (capped).",
                    {"query": (str, True, "at least 3 characters"),
                     "path_glob": (str, False, "optional glob such as 'tests/**'")}),
    "list_changed_files": ("All files changed by the PR with their status.", {}),
    "run_rule_check": ("Run the repository owner's automatic check for a rule on this PR, if it has one.",
                       {"rule_id": (str, True, "rule id")}),
    "finish": ("Give your final answer for every rule in the task.", {"results": (list, True, "see format")}),
}


def describe_tools() -> str:
    lines = []
    for name, (desc, args) in TOOL_SPECS.items():
        if name == "finish":
            continue
        arg_text = ", ".join(f"{a}{'' if req else '?'}: {typ.__name__}" for a, (typ, req, _) in args.items())
        lines.append(f"- {name}({arg_text}): {desc}")
    return "\n".join(lines)


def validate_args(name: str, args: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """(clean args, "") or (None, error text)."""
    spec = TOOL_SPECS.get(name)
    if spec is None:
        return None, f"unknown tool '{name}'. Available: {', '.join(TOOL_SPECS)}."
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, f"arguments for {name} must be a JSON object."
    clean: Dict[str, Any] = {}
    for arg, (typ, required, _) in spec[1].items():
        value = args.get(arg)
        if value is None or value == "":
            if required:
                return None, f"{name} needs '{arg}'."
            continue
        if typ is int:
            try:
                value = int(value)
            except (TypeError, ValueError):
                return None, f"'{arg}' must be a whole number."
        elif typ is str:
            value = str(value).strip()
        elif typ is list and not isinstance(value, list):
            return None, f"'{arg}' must be a list."
        clean[arg] = value
    return clean, ""


class ToolBox:
    def __init__(self, gh: Optional[GitHubClient], repo: str, head_sha: str, base_sha: str, files: List[FileCtx],
                 tree_paths: List[str], ruleset: Optional[RuleSet] = None,
                 owner_hits: Optional[Dict[str, List[Finding]]] = None):
        self.gh = gh
        self.repo = repo
        self.head_sha = head_sha
        self.base_sha = base_sha
        self.files = files
        self.by_path = {f.path: f for f in files}
        self.tree_paths = list(tree_paths)
        self.ruleset = ruleset
        self.owner_hits = owner_hits or {}
        self._cache: Dict[Tuple[str, str], Optional[str]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ plumbing
    def run(self, name: str, args: Any) -> str:
        clean, error = validate_args(name, args)
        if clean is None:
            return f"ERROR: {error}"
        handler: Optional[Callable[..., str]] = {
            "get_file_diff": self.get_file_diff, "read_file": self.read_file, "search_code": self.search_code,
            "list_changed_files": self.list_changed_files, "run_rule_check": self.run_rule_check,
        }.get(name)
        if handler is None:
            return f"ERROR: {name} cannot be called as a tool."
        try:
            return handler(**clean)
        except GitHubError as exc:
            return f"ERROR: GitHub: {exc.message}"
        except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
            return f"ERROR: the tool failed ({type(exc).__name__})."

    def _text(self, path: str, ref: str) -> Optional[str]:
        sha = self.base_sha if ref == "base" else self.head_sha
        key = (path, sha)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        text = self.gh.get_file(self.repo, path, sha) if self.gh else None
        with self._lock:
            self._cache[key] = text
        return text

    # ------------------------------------------------------------------ tools
    def list_changed_files(self) -> str:
        return "\n".join(f"{f.status}: {f.path} (+{f.parsed.additions} -{f.parsed.deletions})"
                         + (f" renamed from {f.previous_path}" if f.previous_path else "")
                         + ("" if f.reviewable else f" [not reviewable: {f.skip_reason}]")
                         for f in self.files) or "(no changed files)"

    def diff_parts(self, path: str) -> List[str]:
        f = self.by_path.get(path)
        if f is None:
            return []
        return [f.parsed.numbered(h) for h in f.parsed.chunks(DIFF_PART_CHARS)] or [f.parsed.numbered()]

    def get_file_diff(self, path: str, part: int = 1) -> str:
        f = self.by_path.get(path)
        if f is None:
            return f"ERROR: {path} is not changed in this PR. Use list_changed_files."
        if not f.reviewable:
            return f"(no diff to show: {f.skip_reason})"
        parts = self.diff_parts(path)
        part = max(1, min(part, len(parts)))
        more = f"\n... part {part} of {len(parts)}; call get_file_diff with part={part + 1} for more." \
            if part < len(parts) else ""
        return f"{path} ({f.status}) part {part} of {len(parts)}:\n{parts[part - 1]}{more}"

    def read_file(self, path: str, start_line: int = 1, end_line: Optional[int] = None, ref: str = "head") -> str:
        if self.gh is None:
            return "ERROR: repository access is not available."
        ref = "base" if ref == "base" else "head"
        if ref == "base" and path in self.by_path:
            path = self.by_path[path].base_path
        text = self._text(path, ref)
        if text is None:
            return f"(file {path} does not exist at {ref})"
        lines = text.split("\n")
        start = max(1, start_line)
        end = min(len(lines), end_line or start + READ_LINES_DEFAULT, start + READ_LINES_MAX)
        if start > len(lines):
            return f"(file {path} has only {len(lines)} lines)"
        body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
        if len(body) > READ_CHARS_MAX:
            body = body[:READ_CHARS_MAX] + "\n... (cut)"
        tail = f"\n... ({len(lines)} lines in total)" if end < len(lines) else ""
        return f"{path} at {ref}, lines {start}-{end}:\n{body}{tail}"

    def search_code(self, query: str, path_glob: str = "") -> str:
        if len(query) < 3:
            return "ERROR: the search query must be at least 3 characters."
        needle = query.lower()
        changed = [f.path for f in self.files if f.status != "removed"]
        dirs = {p.rsplit("/", 1)[0] for p in changed if "/" in p}
        ordered = changed + [p for p in self.tree_paths if p.rsplit("/", 1)[0] in dirs] + self.tree_paths
        matches = [f"path match: {p}" for p in self.tree_paths if needle in p.lower()][:5]
        seen: Set[str] = set()
        searched = 0
        for path in ordered:
            if path in seen or not _TEXT_EXT.search(path) or (path_glob and not glob_match(path, path_glob)):
                continue
            seen.add(path)
            if searched >= SEARCH_MAX_FILES or len(matches) >= SEARCH_MAX_RESULTS:
                break
            searched += 1
            try:
                text = self._text(path, "head")
            except GitHubError:
                text = None
            for i, line in enumerate((text or "").split("\n"), start=1):
                if needle in line.lower():
                    matches.append(f"{path}:{i}: {line.strip()[:160]}")
                    if len(matches) >= SEARCH_MAX_RESULTS:
                        break
        if not matches:
            return f"No matches for '{query}' in {searched} files searched (search is capped at {SEARCH_MAX_FILES})."
        return "\n".join(matches)

    def run_rule_check(self, rule_id: str) -> str:
        rule = self.ruleset.get(rule_id) if self.ruleset else None
        if rule is None:
            return f"ERROR: there is no rule {rule_id}."
        if not rule.deterministic:
            return f"{rule_id} has no automatic check; judge it from the code."
        hits = self.owner_hits.get(rule_id) or []
        if not hits:
            return f"The owner's automatic check for {rule_id} found nothing in this PR."
        return f"The owner's automatic check for {rule_id} flagged:\n" + "\n".join(
            f"- {h.path} line {h.line}: {h.quote} ({h.problem})" for h in hits[:15])
