import pytest

from pragent.models import Finding
from pragent.pipeline import build_file_contexts
from pragent.verify import GateInput, quote_hash_for, verify
from tests.conftest import make_settings

ROUTE = '    @app.delete("/tickets/<int:ticket_id>")'
DEF = "    def delete_ticket(ticket_id):"
PRINT = '        print("deleting", ticket_id)'


def f(rule_id="SEC-003", path="backend/app.py", line=49, quote="def delete_ticket(ticket_id):", **kw):
    return Finding(rule_id=rule_id, path=path, line=line, quote=quote, problem="p", suggestion="s", **kw)


def gate(spec_rules, ctxs, **kw):
    return GateInput(spec_rules, ctxs, **kw)


def run(spec_rules, ctxs, *findings, **kw):
    return verify(list(findings), gate(spec_rules, ctxs, **kw))


def reasons(result):
    return [d["reason"] for d in result.dropped]


def test_valid_finding_passes_and_is_enriched(spec_rules, pr1_ctxs):
    result = run(spec_rules, pr1_ctxs, f())
    assert reasons(result) == []
    (finding,) = result.verified
    assert (finding.severity, finding.quote, finding.fingerprint != "") == ("high", DEF.strip(), True)


@pytest.mark.parametrize("finding, reason", [
    (f(rule_id="SEC-999"), "unknown_rule"),
    (f(path="backend/repository.py"), "file_not_changed"),
    (f(rule_id="ARCH-002"), "rule_not_for_path"),
    (f(line=65, quote="this text is not on any added line"), "line_not_added"),
    (f(quote="something else entirely"), "quote_mismatch"),
    (f(quote="def"), "quote_mismatch"),                                   # too short to be a substring
])
def test_drop_reasons(spec_rules, pr1_ctxs, finding, reason):
    assert reasons(run(spec_rules, pr1_ctxs, finding)) == [reason]


def test_line_not_in_head(spec_rules, pr1_ctxs):
    head = ["x"] * 80
    assert reasons(run(spec_rules, pr1_ctxs, f(), head_lines={"backend/app.py": head})) == ["line_not_in_head"]
    head[48] = DEF
    assert reasons(run(spec_rules, pr1_ctxs, f(), head_lines={"backend/app.py": head})) == []


def test_not_introduced_when_line_already_exists_at_merge_base(spec_rules, pr1_ctxs):
    head = ["x"] * 80
    head[49] = PRINT
    base = ["y"] * 60 + [PRINT]
    finding = f(rule_id="OBS-001", line=50, quote='print("deleting", ticket_id)')
    result = run(spec_rules, pr1_ctxs, finding, head_lines={"backend/app.py": head},
                 base_lines={"backend/app.py": base})
    assert reasons(result) == ["not_introduced"]


def test_moved_line_is_not_introduced_without_base_contents(spec_rules):
    patch = "@@ -1,3 +1,3 @@\n-print('x')\n def a():\n+print('x')\n     pass"
    ctxs = build_file_contexts([{"path": "backend/x.py", "status": "modified", "patch": patch}], spec_rules,
                               make_settings())
    result = run(spec_rules, ctxs, f(rule_id="OBS-001", path="backend/x.py", line=2, quote="print('x')"))
    assert reasons(result) == ["not_introduced"]


def test_reanchor_then_duplicate(spec_rules, pr1_ctxs):
    result = run(spec_rules, pr1_ctxs, f(), f(line=90))
    assert reasons(result) == ["duplicate"]
    assert result.reanchored == [{"rule_id": "SEC-003", "path": "backend/app.py", "from": 90, "to": 49}]


def test_ambiguous_reanchor_is_dropped(spec_rules):
    patch = "@@ -0,0 +1,2 @@\n+print(1)\n+print(1)"
    ctxs = build_file_contexts([{"path": "backend/x.py", "status": "added", "patch": patch}], spec_rules,
                               make_settings())
    result = run(spec_rules, ctxs, f(rule_id="OBS-001", path="backend/x.py", line=9, quote="print(1)"))
    assert reasons(result) == ["line_not_added"]
    assert "several" in result.dropped[0]["detail"]


def test_whitespace_only_line_cannot_carry_a_finding(spec_rules, pr1_ctxs):
    result = run(spec_rules, pr1_ctxs, f(rule_id="API-001", line=65, quote="create_app"))
    assert reasons(result) == ["line_not_added"]
    assert result.dropped[0]["unchanged"] is True and "did not change" in result.dropped[0]["detail"]


def test_quote_not_in_the_pr_at_all_is_not_called_unchanged_code(spec_rules, pr1_ctxs):
    result = run(spec_rules, pr1_ctxs, f(line=65, quote="this text is not on any added line"))
    assert reasons(result) == ["line_not_added"] and "unchanged" not in result.dropped[0]


def test_quote_of_existing_code_is_marked_unchanged_from_the_head_file(spec_rules, pr1_ctxs):
    head = ["x"] * 80
    head[48] = DEF
    head[9] = "SECRET_KEY = 'dev-only-key'"
    result = run(spec_rules, pr1_ctxs, f(line=10, quote="SECRET_KEY = 'dev-only-key'"),
                 head_lines={"backend/app.py": head})
    assert reasons(result) == ["line_not_added"]
    assert result.dropped[0]["unchanged"] is True and "(line 10)" in result.dropped[0]["detail"]


def test_multi_line_quote_matches_the_line_it_points_to(spec_rules, pr1_ctxs):
    result = run(spec_rules, pr1_ctxs, f(quote=ROUTE.strip() + "\n" + DEF.strip()))
    assert reasons(result) == []
    assert [(v.line, v.quote) for v in result.verified] == [(49, DEF.strip())]


def test_line_number_off_by_one_inside_the_added_block_is_corrected(spec_rules, pr1_ctxs):
    result = run(spec_rules, pr1_ctxs, f(line=50))                   # line 50 is added too, but holds other code
    assert reasons(result) == [] and [v.line for v in result.verified] == [49]
    assert result.reanchored == [{"rule_id": "SEC-003", "path": "backend/app.py", "from": 50, "to": 49}]


@pytest.mark.parametrize("path", ["./backend/app.py", "/backend/app.py", "backend\\app.py", "b/backend/app.py"])
def test_path_spellings_of_a_changed_file_are_accepted(spec_rules, pr1_ctxs, path):
    result = run(spec_rules, pr1_ctxs, f(path=path))
    assert reasons(result) == [] and [v.path for v in result.verified] == ["backend/app.py"]


def test_renamed_file_accepts_previous_path(spec_rules):
    patch = "@@ -1,1 +1,2 @@\n x = 1\n+print(x)"
    ctxs = build_file_contexts([{"path": "backend/new.py", "previous_path": "backend/old.py", "status": "renamed",
                                 "patch": patch, "changes": 1}], spec_rules, make_settings())
    result = run(spec_rules, ctxs, f(rule_id="OBS-001", path="backend/old.py", line=2, quote="print(x)"))
    assert [v.path for v in result.verified] == ["backend/new.py"]


def test_dismissed_findings_are_suppressed(spec_rules, pr1_ctxs):
    dismissed = {("SEC-003", quote_hash_for(DEF)): "accepted risk"}
    result = run(spec_rules, pr1_ctxs, f(), dismissed=dismissed)
    assert (len(result.verified), len(result.suppressed)) == (0, 1)
    assert result.suppressed[0].dismissed
