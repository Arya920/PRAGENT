"""Offline TicketDesk scenario: replayed GitHub responses, the spec's RULES.yaml variant and a scripted LLM.

The scripted LLM behaves like a reasonable reviewer on the two real PRs and, when `hallucinate=True`, also
emits deliberately wrong findings (unknown rule, wrong line, mismatched quote, duplicate) so the verification
gate has something to drop. It is a test double, not a measurement of any real model.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from pragent.github_client import GitHubClient
from pragent.llm import FakeLLM

from .record_github import REPO, FakeResponse, ReplaySession, load_recordings

RULES_KEY = f"https://api.github.com/repos/{REPO}/contents/RULES.yaml?ref=main"

SPEC_RULES_YAML = r"""version: 1
rules:
  - {id: SEC-001, severity: critical, paths: ["**/*.py"], rule: "No hardcoded secrets, tokens or passwords. Read them from environment variables. Test dummies in tests/ are allowed."}
  - {id: SEC-002, severity: critical, paths: ["backend/**"], rule: "SQL must be parameterised. No f-strings, concatenation or format() in queries."}
  - {id: SEC-003, severity: high, paths: ["backend/**"], rule: "Every POST, PUT, PATCH and DELETE route uses @require_api_key."}
  - {id: ARCH-001, severity: high, paths: ["backend/app.py"], rule: "Routes never touch the database directly. Use backend/repository.py."}
  - {id: ARCH-002, severity: medium, paths: ["frontend/**"], rule: "Frontend talks to the backend over HTTP only; no backend imports."}
  - {id: API-001, severity: medium, paths: ["backend/**"], rule: "All errors are returned through error_response(code, message, status). Never expose exception text."}
  - {id: API-002, severity: medium, paths: ["backend/**"], rule: "All routes start with /api/v1/.", check: {type: regex, pattern: "@app\\.\\w+\\(\\s*[\"'](?!/api/v1/)"}}
  - {id: OBS-001, severity: low, paths: ["backend/**"], rule: "No print(). Use the ticketdesk logger.", check: {type: regex, pattern: "\\bprint\\s*\\("}}
  - {id: OBS-002, severity: high, paths: ["**/*.py"], rule: "No bare except and no silently swallowed exceptions."}
  - {id: TEST-001, severity: medium, paths: ["backend/**", "tests/**"], rule: "A new route ships with a test in the same PR.", check: {type: requires_changed_file, trigger_pattern: "@app\\.(get|post|put|patch|delete|route)\\(", require_changed: ["tests/**"]}}
"""


def replay_session(spec_rules: bool = False) -> ReplaySession:
    session = ReplaySession(load_recordings())
    if spec_rules:
        session.overrides[RULES_KEY] = FakeResponse(200, text=SPEC_RULES_YAML,
                                                    headers={"Content-Type": "application/vnd.github.raw+json"})
    return session


def replay_github(spec_rules: bool = False) -> GitHubClient:
    return GitHubClient(token=None, session=replay_session(spec_rules))


def _added_lines(prompt: str) -> Dict[int, str]:
    return {int(m.group(1)): m.group(2) for m in re.finditer(r"^L(\d+) \+ (.*)$", prompt, re.M)}


def _rules_to_check(prompt: str) -> List[str]:
    section = prompt.split("RULES TO CHECK FOR THIS FILE:", 1)[-1].split("ALREADY REPORTED", 1)[0]
    return re.findall(r"^- ([A-Za-z0-9_.-]+) \[", section, re.M)


def _find(lines: Dict[int, str], needle: str):
    for n, text in lines.items():
        if needle in text:
            return n, text.strip()
    return None, None


def _finding(rule_id: str, path: str, line, quote: str, problem: str, suggestion: str) -> Dict[str, Any]:
    return {"rule_id": rule_id, "path": path, "line": line, "quote": quote, "problem": problem,
            "suggestion": suggestion, "confidence": "high"}


BRIEF = ("Purpose: TicketDesk is a small Flask API with a Streamlit UI for support tickets.\n"
         "Main folders and files:\n- backend/app.py - Flask routes\n- backend/repository.py - SQLite access\n"
         "- frontend/app.py - Streamlit UI\n- tests/test_api.py - API tests\n"
         "Conventions:\n- Routes live under /api/v1/ and write routes use @require_api_key\n"
         "- Errors go through error_response(); logging via the ticketdesk logger\n"
         "Important helpers:\n- require_api_key, error_response, TicketRepository")

SUMMARY_BAD = {
    "headline": "Adds an endpoint that deletes a ticket by its id.",
    "overview": "The PR adds a DELETE /tickets/<id> route in backend/app.py that prints a message and returns 204. "
                "It does not delete anything in the database yet. The last line of the file only loses its "
                "trailing newline.",
    "change_type": "feature",
    "adds": ["A DELETE /tickets/<ticket_id> endpoint in the Flask app"],
    "removes": [],
    "changes": ["The final line of backend/app.py (formatting only: trailing newline)"],
    "files": [{"path": "backend/app.py", "summary": "New delete_ticket route; formatting change at end of file."},
              {"path": "backend/not_in_pr.py", "summary": "invented file (must be ignored)"}],
    "attention": ["The new route changes data but has no API-key protection", "No test was added"],
}
SUMMARY_GOOD = {
    "headline": "Adds a protected API endpoint to delete tickets, with storage support and a test.",
    "overview": "Adds DELETE /api/v1/tickets/<id> guarded by the API key, a TicketRepository.delete() method using a "
                "parameterised SQL query, and a test covering 401, 204 and 404 responses.",
    "change_type": "feature",
    "adds": ["DELETE /api/v1/tickets/<id> endpoint (requires API key)", "TicketRepository.delete() method",
             "test_delete covering auth, success and not-found"],
    "removes": [],
    "changes": [],
    "files": [{"path": "backend/app.py", "summary": "New delete_ticket route with logging and 404 handling."},
              {"path": "backend/repository.py", "summary": "New delete() method with a parameterised query."},
              {"path": "tests/test_api.py", "summary": "New test_delete test."}],
    "attention": [],
}


def ticketdesk_llm(hallucinate: bool = True, use_tools: bool = True) -> FakeLLM:
    def handler(messages, purpose):
        prompt = messages[-1]["content"]
        everything = "\n".join(m["content"] for m in messages)
        bad_pr = '@app.delete("/tickets/' in everything
        if purpose.startswith("brief"):
            return BRIEF
        if purpose.startswith("summary"):
            return SUMMARY_BAD if bad_pr else SUMMARY_GOOD
        if purpose.startswith("plan"):
            return {"files": {}, "context_files": ["tests/test_api.py", "does/not/exist.py"]}
        if not purpose.startswith("review"):
            return {}
        first = messages[1]["content"]
        path = re.search(r"FILE UNDER REVIEW: (\S+)", first).group(1)
        rules = _rules_to_check(first)
        lines = _added_lines(first)
        if use_tools and bad_pr and path == "backend/app.py" and "tool result" not in everything:
            return json.dumps({"action": "search_repo", "query": "require_api_key"})
        findings: List[Dict[str, Any]] = []
        if bad_pr and path == "backend/app.py":
            route_n, route_q = _find(lines, "@app.delete(")
            def_n, def_q = _find(lines, "def delete_ticket")
            print_n, print_q = _find(lines, "print(")
            wanted = [
                _finding("SEC-003", path, def_n, def_q, "The DELETE route has no @require_api_key decorator.",
                         "Add @require_api_key above def delete_ticket."),
                _finding("API-002", path, route_n, route_q, "The route path does not start with /api/v1/.",
                         'Use "/api/v1/tickets/<int:ticket_id>".'),
                _finding("OBS-001", path, print_n, print_q, "print() is used instead of the logger.",
                         "Use logger.info(...)."),
                _finding("TEST-001", path, route_n, route_q, "The new route has no test in this PR.",
                         "Add a test in tests/test_api.py."),
            ]
            findings += [f for f in wanted if f["rule_id"] in rules]
            if hallucinate:
                findings += [
                    _finding("SEC-999", path, def_n, def_q, "Made-up rule.", "n/a"),                      # unknown_rule
                    _finding("API-001", path, 65, "create_app().run(port=5000)",                          # line_not_added
                             "Errors are not handled.", "Use error_response."),
                ]
                if "SEC-003" in rules:                                                                    # re-anchor, then duplicate
                    findings.append(_finding("SEC-003", path, (def_n or 0) + 40, def_q, "Missing auth (repeat).",
                                             "Add @require_api_key."))
        elif hallucinate and not bad_pr and path == "backend/repository.py":
            n, _ = _find(lines, "DELETE FROM tickets")
            findings.append(_finding("SEC-002", path, n, 'f"DELETE FROM tickets WHERE id = {ticket_id}"',  # quote_mismatch
                                     "SQL built with an f-string.", "Use parameters."))
        return {"action": "final", "findings": findings, "checked_rules": rules}

    return FakeLLM(handler)
