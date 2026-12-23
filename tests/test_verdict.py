from pragent.models import Finding
from pragent.verdict import build_comment, compute_verdict, finalize

COVERAGE = {"line": "3 rules checked on 1 file(s); 0 rules and 0 file(s) not checked", "incomplete": False}


def finding(severity, rule_id="R-1", quote="x = 1", line=3):
    out = Finding(rule_id=rule_id, path="src/a.py", line=line, quote=quote, problem="Problem.", suggestion="Fix.",
                  severity=severity, rule_text="Rule text.")
    out.finalize_identity()
    return out


def test_verdict_codes():
    assert compute_verdict([finding("high")], COVERAGE, True)["code"] == "changes_requested"
    assert compute_verdict([finding("critical")], COVERAGE, True)["suggested_decision"] == "request_changes"
    v = compute_verdict([finding("medium"), finding("low")], COVERAGE, True)
    assert (v["code"], v["suggested_decision_label"]) == ("comments_only", "Comment")
    assert compute_verdict([], COVERAGE, True)["code"] == "clean"
    assert compute_verdict([], COVERAGE, False)["code"] == "no_rules"
    inc = compute_verdict([finding("high")], dict(COVERAGE, incomplete=True, incomplete_reasons=["rate limit"]), True)
    assert (inc["code"], inc["base_code"], inc["incomplete_reasons"]) == ("incomplete", "changes_requested",
                                                                         ["rate limit"])


def result_with(findings, **extra):
    return dict({"has_rules": True, "pr": {"head_sha": "abcdef1234", "base_ref": "main"},
                 "coverage": dict(COVERAGE, not_checked_rules=[{"rule_id": "R-9", "reason": "LLM not configured"}]),
                 "all_findings": [x.to_dict() for x in findings], "counts": {"raw": len(findings)}}, **extra)


def test_comment_is_structured_and_never_says_approved():
    out = finalize(result_with([finding("high", "SEC-003"), finding("low", "OBS-001", line=9)]), {})
    comment = out["comment"]
    assert comment.startswith("## PRAgent review: Changes requested")
    assert comment.index("### High") < comment.index("### Low")
    assert "**`src/a.py:3`** · SEC-003: Rule text." in comment
    assert "### Not checked" in comment and "Rule R-9: LLM not configured" in comment
    assert "Suggested decision: **Request changes**" in comment
    assert "approved" not in comment.lower()


def test_code_fence_survives_backticks_in_quote():
    comment = finalize(result_with([finding("medium", quote="x = ```danger```")]), {})["comment"]
    assert "````python\nx = ```danger```\n````" in comment


def test_finalize_applies_dismissals():
    high = finding("high", "SEC-003")
    out = finalize(result_with([high, finding("low", "OBS-001", quote="print(1)")]),
                   {("SEC-003", high.quote_hash): "accepted"})
    assert [f["rule_id"] for f in out["findings"]] == ["OBS-001"]
    assert out["suppressed"][0]["dismiss_reason"] == "accepted"
    assert out["verdict"]["code"] == "comments_only"
    assert (out["counts"]["verified"], out["counts"]["suppressed"]) == (1, 1)
