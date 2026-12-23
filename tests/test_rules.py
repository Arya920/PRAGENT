import pytest

from pragent.checks import run_checks
from pragent.rules import RulesError, glob_match, parse_rules, route_rules
from tests.fixtures.record_github import REPO, load_recordings


def test_spec_rules_parse(spec_rules):
    assert len(spec_rules.rules) == 10
    assert sorted(r.id for r in spec_rules.rules if r.deterministic) == ["API-002", "OBS-001", "TEST-001"]
    assert spec_rules.get("SEC-003").severity == "high"
    assert len(spec_rules.hash) == 16


def test_real_rules_with_extra_keys_load_with_warnings():
    text = load_recordings()[f"https://api.github.com/repos/{REPO}/contents/RULES.yaml?ref=main"]["text"]
    ruleset = parse_rules(text)
    assert len(ruleset.rules) == 10
    assert any("detector" in w for w in ruleset.warnings)


def test_defaults():
    ruleset = parse_rules("rules:\n  - {id: X-1, rule: Be nice}")
    rule = ruleset.rules[0]
    assert (rule.severity, rule.paths, rule.deterministic) == ("medium", ("**",), False)


@pytest.mark.parametrize("text, message", [
    ("version: 1", "no 'rules'"),
    ("rules: []", "non-empty"),
    ("rules:\n  - {id: A, rule: x}\n  - {id: A, rule: y}", "Duplicate rule id 'A'"),
    ("rules:\n  - {id: A, rule: x, severity: urgent}", "invalid severity"),
    ("rules:\n  - {id: A, rule: x, check: {type: regex, pattern: '(['}}", "not a valid regex"),
    ("rules:\n  - {rule: x}", "missing 'id'"),
    ("rules:\n  - {id: A, rule: x, check: {type: semgrep}}", "not supported"),
    ("rules: [\n", "not valid YAML"),
])
def test_validation_errors(text, message):
    with pytest.raises(RulesError) as err:
        parse_rules(text)
    assert any(message in e for e in err.value.errors), err.value.errors


@pytest.mark.parametrize("path, pattern, expected", [
    ("app.py", "**/*.py", True),
    ("backend/deep/x.py", "**/*.py", True),
    ("backend/app.py", "backend/**", True),
    ("backendx/app.py", "backend/**", False),
    ("frontend/app.py", "backend/**", False),
    ("tests/test_api.py", "tests/**", True),
    ("backend/app.py", "backend/app.py", True),
    ("README.md", "**/*.py", False),
])
def test_glob_match(path, pattern, expected):
    assert glob_match(path, pattern) is expected


def test_routing(spec_rules):
    routing = route_rules(["backend/app.py", "frontend/app.py", "docs/x.md"], spec_rules)
    assert "ARCH-001" in routing["backend/app.py"] and "ARCH-002" not in routing["backend/app.py"]
    assert routing["frontend/app.py"] == ["SEC-001", "ARCH-002", "OBS-002"]
    assert routing["docs/x.md"] == []


def test_deterministic_checks_on_bad_pr(spec_rules, pr1_ctxs):
    findings, decided = run_checks(spec_rules, pr1_ctxs)
    assert decided == {"API-002", "OBS-001", "TEST-001"}
    got = sorted((f.rule_id, f.line, f.kind) for f in findings)
    assert got == [("API-002", 48, "violation"), ("OBS-001", 50, "violation"), ("TEST-001", 48, "missing")]
    assert all(f.source == "deterministic" for f in findings)


def test_deterministic_checks_on_good_pr(spec_rules, pr2_ctxs):
    findings, _ = run_checks(spec_rules, pr2_ctxs)
    assert findings == []
