"""Offline TicketDesk scenario: replayed GitHub responses, the spec's RULES.yaml variant and a scripted LLM.

The scripted LLM behaves like a reasonable reviewer on the two real PRs and, when `hallucinate=True`, also
emits deliberately wrong findings (unknown rule, wrong line, mismatched quote, duplicate) so the verification
gate has something to drop. It is a test double, not a measurement of any real model.
"""

from __future__ import annotations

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


def _file_lines(prompt: str) -> Dict[str, Dict[int, str]]:
    """path -> {line number: added code} from the 'FILE: path (status)' blocks of a worker task prompt."""
    out: Dict[str, Dict[int, str]] = {}
    blocks = re.split(r"^FILE: (\S+) \(\w+\)$", prompt, flags=re.M)
    for path, body in zip(blocks[1::2], blocks[2::2]):
        out[path] = {int(m.group(1)): m.group(2) for m in re.finditer(r"^L(\d+) \+ (.*)$", body, re.M)}
    return out


def _task_rules(prompt: str) -> List[str]:
    section = prompt.split("TASK ", 1)[-1].split("OWNER CHECK HITS", 1)[0]
    return re.findall(r"^- ([A-Za-z0-9_.-]+) \[\w+\]: ", section, re.M)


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
        everything = "\n".join(m["content"] for m in messages)
        bad_pr = '@app.delete("/tickets/' in everything
        if purpose.startswith("brief"):
            return BRIEF
        if purpose.startswith("summary"):
            return SUMMARY_BAD if bad_pr else SUMMARY_GOOD
        if purpose.startswith("plan"):
            listed = re.findall(r"^- ([A-Za-z0-9_.-]+) \[\w+\] files: ([^;\n]+)", messages[-1]["content"], re.M)
            checks = [{"rule_id": rid, "files": [p.strip() for p in files.split(",")], "focus": "added lines"}
                      for rid, files in listed if rid != "SEC-001"]
            skipped = [{"rule_id": rid, "reason": "The change adds no secrets or credentials."}
                       for rid, _ in listed if rid == "SEC-001"]
            return {"thought": "Check the backend rules against the new route.", "checks": checks,
                    "not_applicable": skipped, "context_files": ["tests/test_api.py", "does/not/exist.py"]}
        if purpose.startswith("judge"):
            ids = re.findall(r"^\[(F\d+)\]", messages[-1]["content"], re.M)
            return {"verdicts": [{"id": i, "decision": "confirm", "reason": "A real violation."} for i in ids],
                    "recheck": [], "summary": ("The new delete route breaks several rules: it has no API-key "
                                               "check, the wrong path, a print() and no test.") if ids else
                    "This PR follows the rules."}
        if not purpose.startswith("check"):
            return {}
        task_prompt = messages[1]["content"]
        rules = _task_rules(task_prompt)
        files = _file_lines(task_prompt)
        app_lines = files.get("backend/app.py", {})
        if use_tools and bad_pr and app_lines and "SEC-003" in rules and "tool result" not in everything:
            return {"thought": "Is require_api_key defined in the repository?", "tool": "search_code",
                    "args": {"query": "require_api_key"}}
        findings: Dict[str, List[Dict[str, Any]]] = {r: [] for r in rules}
        path = "backend/app.py"
        if bad_pr and app_lines:
            route_n, route_q = _find(app_lines, "@app.delete(")
            def_n, def_q = _find(app_lines, "def delete_ticket")
            print_n, print_q = _find(app_lines, "print(")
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
            for f in wanted:
                if f["rule_id"] in findings:
                    findings[f["rule_id"]].append(f)
            if hallucinate:
                if "API-001" in findings:                                                         # line_not_added
                    findings["API-001"].append(_finding("API-001", path, 65, "create_app().run(port=5000)",
                                                        "Errors are not handled.", "Use error_response."))
                if "SEC-003" in findings:                                                         # re-anchor, then duplicate
                    findings["SEC-003"].append(_finding("SEC-003", path, (def_n or 0) + 40, def_q,
                                                        "Missing auth (repeat).", "Add @require_api_key."))
        elif hallucinate and not bad_pr and "backend/repository.py" in files and "SEC-002" in findings:
            n, _ = _find(files["backend/repository.py"], "DELETE FROM tickets")
            findings["SEC-002"].append(_finding("SEC-002", "backend/repository.py", n,                   # quote_mismatch
                                                'f"DELETE FROM tickets WHERE id = {ticket_id}"',
                                                "SQL built with an f-string.", "Use parameters."))
        results = [{"rule_id": rid, "status": "fail" if found else "pass",
                    "reason": "Violations found." if found else "The added code follows this rule.",
                    "findings": found} for rid, found in findings.items()]
        if hallucinate and bad_pr:
            results.append({"rule_id": "SEC-999", "status": "fail", "reason": "Made-up rule.", "findings": []})
        return {"thought": "Checked the added lines.", "tool": "finish", "args": {"results": results}}

    return FakeLLM(handler)
