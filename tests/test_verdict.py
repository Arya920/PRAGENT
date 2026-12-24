from pragent.models import Finding
from pragent.verdict import compute_verdict, finalize


def finding(severity, rule_id="R-1", quote="x = 1", line=3, status="confirmed", note=""):
    out = Finding(rule_id=rule_id, path="src/a.py", line=line, quote=quote, problem="Problem.", suggestion="Fix.",
                  severity=severity, rule_text="Rule text.", status=status, review_note=note)
    out.finalize_identity()
    return out


def rule(rid, status, severity="medium", reason=""):
    return {"rule_id": rid, "severity": severity, "rule": "Rule text.", "files": ["src/a.py"], "status": status,
            "reason": reason, "checked_by": "ai"}


PASSED = [rule("R-1", "passed"), rule("R-2", "passed")]


def test_verdict_codes():
    assert compute_verdict([finding("high")], PASSED, True)["code"] == "changes_requested"
    assert compute_verdict([finding("critical")], PASSED, True)["suggested_decision"] == "request_changes"
    v = compute_verdict([finding("medium"), finding("low")], PASSED, True)
    assert (v["code"], v["suggested_decision_label"]) == ("comments_only", "Comment")
    assert compute_verdict([], PASSED, True)["code"] == "clean"
    assert compute_verdict([], [], False)["code"] == "no_rules"


def test_unsure_high_finding_needs_a_human_not_changes():
    v = compute_verdict([finding("high", status="needs_review")], PASSED, True)
    assert (v["code"], v["label"], v["blocking"], v["needs_review"]) == ("needs_review", "Needs your check", False, 1)
    assert compute_verdict([], PASSED + [rule("R-3", "uncertain")], True)["code"] == "needs_review"


def test_not_checked_rules_make_it_partly_checked_with_grouped_reasons():
    checklist = PASSED + [rule("R-8", "not_checked"), rule("R-9", "not_checked")]
    errors = [{"code": "llm_rate_limited", "title": "The AI models hit their rate limit", "rules": ["R-8", "R-9"]}]
    v = compute_verdict([finding("low")], checklist, True, errors)
    assert (v["code"], v["base_code"], v["label"]) == ("incomplete", "comments_only", "Partly checked")
    assert v["incomplete_reasons"] == ["The AI models hit their rate limit: R-8, R-9"]
    assert v["counts_line"] == "4 rules: 2 not checked, 2 passed"
    assert compute_verdict([finding("high")], checklist, True, errors)["code"] == "changes_requested"


def result_with(findings, rule_results, **extra):
    return dict({"has_rules": True, "pr": {"head_sha": "abcdef1234", "base_ref": "main"},
                 "all_findings": [x.to_dict() for x in findings], "rule_results": rule_results,
                 "counts": {"raw": len(findings)}}, **extra)


def test_comment_is_structured_and_never_says_approved():
    findings = [finding("high", "SEC-003"), finding("low", "OBS-001", line=9),
                finding("medium", "API-001", line=11, status="needs_review", note="The reviewers disagreed.")]
    rules = [rule("SEC-003", "failed", "high"), rule("OBS-001", "failed", "low"), rule("API-001", "failed"),
             rule("R-9", "not_checked", reason="The AI models hit their rate limit.")]
    out = finalize(result_with(findings, rules, ai_summary="Two rules are broken."), {})
    comment = out["comment"]
    assert comment.startswith("## PRAgent review: Changes needed")
    assert "Two rules are broken." in comment
    assert comment.index("### High") < comment.index("### Low")
    assert "**`src/a.py:3`** · SEC-003: Rule text." in comment
    assert "_needs a human check_" in comment and "The reviewers disagreed." in comment
    assert "| R-9 | not checked | The AI models hit their rate limit. |" in comment
    assert "Suggested decision: **Request changes**" in comment
    assert "approved" not in comment.lower()
    assert {c["rule_id"]: c["status"] for c in out["checklist"]}["API-001"] == "needs_review"


def test_code_fence_survives_backticks_in_quote():
    comment = finalize(result_with([finding("medium", quote="x = ```danger```")], [rule("R-1", "failed")]),
                       {})["comment"]
    assert "````python\nx = ```danger```\n````" in comment


def test_finalize_applies_dismissals_to_findings_and_checklist():
    high = finding("high", "SEC-003")
    out = finalize(result_with([high, finding("low", "OBS-001", quote="print(1)")],
                               [rule("SEC-003", "failed", "high"), rule("OBS-001", "failed", "low")],
                               ai_summary="SEC-003 and OBS-001 are broken."),
                   {("SEC-003", high.quote_hash): "accepted"})
    assert [f["rule_id"] for f in out["findings"]] == ["OBS-001"]
    assert out["suppressed"][0]["dismiss_reason"] == "accepted"
    assert out["verdict"]["code"] == "comments_only"
    assert out["verdict"]["ai_summary"] == "" and "SEC-003 and OBS-001" not in out["comment"]
    assert (out["counts"]["verified"], out["counts"]["suppressed"]) == (1, 1)
    sec = next(c for c in out["checklist"] if c["rule_id"] == "SEC-003")
    assert sec["status"] == "passed" and sec["reason"] == "Dismissed by you: accepted"


def test_old_reviews_without_rule_results_still_render():
    old = {"has_rules": True, "pr": {}, "all_findings": [finding("low", "OBS-001").to_dict()],
           "rules": [{"id": "OBS-001", "severity": "low", "rule": "r"}, {"id": "SEC-001", "severity": "high", "rule": "r"}],
           "coverage": {"rules_checked": ["OBS-001"], "not_checked_rules": [{"rule_id": "SEC-001",
                                                                             "reason": "LLM not configured"}]}}
    out = finalize(old, {})
    assert {c["rule_id"]: c["status"] for c in out["checklist"]} == {"OBS-001": "failed", "SEC-001": "not_checked"}
    assert out["verdict"]["code"] == "incomplete"
