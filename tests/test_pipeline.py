from pragent.llm import FakeLLM, RateLimitError
from pragent.pipeline import Deps, run_review
from pragent.store import Store
from pragent.trace import Tracer
from pragent.verdict import finalize
from tests.fixtures.record_github import REPO
from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm


def review(settings, number, llm, store=None, force=False):
    store = store or Store(":memory:")
    deps = Deps(replay_github(spec_rules=True), llm, store, settings)
    tracer = Tracer("t", store, model=llm.model if llm else "none")
    review_id = run_review(deps, REPO, number, tracer, force=force)
    row = store.get_review(review_id)
    return review_id, finalize(row["result"], store.dismissals(REPO)), store


def test_bad_pr_end_to_end(settings):
    _, out, store = review(settings, 1, ticketdesk_llm())
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "SEC-003", "TEST-001"]
    assert all(f["line"] != 65 for f in out["findings"])
    assert sorted(d["reason"] for d in out["dropped"]) == ["duplicate", "line_not_added", "unknown_rule"]
    assert out["reanchored"][0]["rule_id"] == "SEC-003"
    assert out["counts"]["raw"] == 7 and out["counts"]["dropped"] == 3
    assert out["verdict"]["code"] == "changes_requested"
    assert out["summary"]["ai"]["headline"] and list(out["summary"]["ai"]["files"]) == ["backend/app.py"]
    assert out["summary"]["facts"]["additions"] == 6          # GitHub's own count (includes blank/newline-only lines)
    assert [s["status"] for s in out["trace"]["steps"]] == ["done"] * 9
    tool_calls = [c for s in out["trace"]["steps"] for c in s["tool_calls"]]
    assert tool_calls and tool_calls[0]["tool"] == "search_repo"
    assert store.events("t")


def test_good_pr_is_clean(settings):
    _, out, _ = review(settings, 2, ticketdesk_llm())
    assert out["findings"] == []
    assert [d["reason"] for d in out["dropped"]] == ["quote_mismatch"]
    assert out["verdict"]["code"] == "clean"
    assert "rules checked" in out["comment"]


def test_same_head_is_reused_unless_forced(settings):
    first, _, store = review(settings, 1, ticketdesk_llm())
    again, _, _ = review(settings, 1, ticketdesk_llm(), store=store)
    forced, _, _ = review(settings, 1, ticketdesk_llm(), store=store, force=True)
    assert again == first and forced != first


def test_without_llm_only_deterministic_findings_and_incomplete(settings):
    _, out, _ = review(settings, 1, None)
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "TEST-001"]
    assert out["verdict"]["code"] == "incomplete" and out["verdict"]["base_code"] == "comments_only"
    assert any("LLM not configured" in r["reason"] for r in out["coverage"]["not_checked_rules"])
    assert out["summary"]["ai"] is None and out["summary"]["note"]


def test_rate_limit_keeps_partial_results(settings):
    inner = ticketdesk_llm(use_tools=False)

    def handler(messages, purpose):
        if purpose.startswith("review"):
            return RateLimitError("Daily limit reached; retry at 23:00.")
        return inner.handler(messages, purpose)

    _, out, _ = review(settings, 1, FakeLLM(handler))
    assert out["llm_stopped"].startswith("LLM rate limit reached")
    assert out["verdict"]["code"] == "incomplete"
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "TEST-001"]
    assert any("retry at 23:00" in r for r in out["verdict"]["incomplete_reasons"])
