import pytest

from pragent.llm import FakeLLM, Health, LLMError, ModelPool, RateLimitError
from pragent.pipeline import Deps, PipelineError, run_review
from pragent.store import Store
from pragent.trace import Tracer
from pragent.verdict import finalize
from tests.fixtures.record_github import REPO
from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm


def review(settings, number, llm, store=None, force=False, workers=None, should_stop=None):
    store = store or Store(":memory:")
    deps = Deps(replay_github(spec_rules=True), llm, store, settings, workers=workers)
    tracer = Tracer("t", store, model=llm.label if llm else "none")
    review_id = run_review(deps, REPO, number, tracer, force=force, should_stop=should_stop)
    row = store.get_review(review_id)
    return review_id, finalize(row["result"], store.dismissals(REPO)), store


def statuses(out):
    return {c["rule_id"]: c["status"] for c in out["checklist"]}


def test_bad_pr_end_to_end(settings):
    _, out, store = review(settings, 1, ticketdesk_llm())
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "SEC-003", "TEST-001"]
    assert all(f["line"] != 65 for f in out["findings"])
    assert sorted(d["reason"] for d in out["dropped"]) == ["duplicate", "line_not_added"]
    assert out["reanchored"][0]["rule_id"] == "SEC-003"
    assert out["verdict"]["code"] == "changes_requested"
    assert out["verdict"]["ai_summary"].startswith("The new delete route")
    assert out["plan"]["source"] == "master" and out["plan"]["tasks"]
    assert statuses(out)["SEC-001"] == "not_applicable"
    assert out["review_errors"] == [] and out["complete"] is True
    assert out["summary"]["ai"]["headline"] and list(out["summary"]["ai"]["files"]) == ["backend/app.py"]
    assert out["summary"]["facts"]["additions"] == 6          # GitHub's own count (includes blank/newline-only lines)
    assert [s["status"] for s in out["trace"]["steps"]] == ["done"] * 5
    tools = [c["tool"] for s in out["trace"]["steps"] for c in s["tool_calls"]]
    assert "search_code" in tools
    assert any(a["kind"] == "tool" for a in out["trace"]["activity"])
    assert store.events("t")


def test_good_pr_with_an_unprovable_ai_claim_needs_a_check(settings):
    # The AI says SEC-002 fails but quotes code that is not in the PR. The claim is dropped, yet the rule must
    # not silently show as passed: it is "uncertain" and the verdict asks a person to check.
    _, out, _ = review(settings, 2, ticketdesk_llm())
    assert out["findings"] == []
    assert [d["reason"] for d in out["dropped"]] == ["quote_mismatch"]
    assert out["verdict"]["code"] == "needs_review"
    rules = statuses(out)
    assert rules.pop("SEC-002") == "uncertain"
    assert set(rules.values()) <= {"passed", "not_applicable"}
    sec2 = next(c for c in out["rule_results"] if c["rule_id"] == "SEC-002")
    assert "could not be matched to the changed lines" in sec2["reason"] and "backend/repository.py" in sec2["reason"]


def test_clean_pr_without_hallucinations_is_clean(settings):
    _, out, _ = review(settings, 2, ticketdesk_llm(hallucinate=False))
    assert out["findings"] == [] and out["dropped"] == []
    assert out["verdict"]["code"] == "clean"
    assert set(statuses(out).values()) <= {"passed", "not_applicable"}


def test_rule_with_a_claim_about_unchanged_code_still_passes(settings):
    # API-001's made-up finding quotes create_app().run(...), a line this PR only re-saved (whitespace).
    _, out, _ = review(settings, 1, ticketdesk_llm())
    api1 = next(c for c in out["rule_results"] if c["rule_id"] == "API-001")
    assert api1["status"] == "passed" and "did not change" in api1["reason"]


def test_judge_rejected_failure_is_not_shown_as_passed(settings):
    inner = ticketdesk_llm(use_tools=False)

    def handler(messages, purpose):
        if purpose.startswith("judge"):
            import re
            ids = re.findall(r"^\[(F\d+)\] (\S+)", messages[-1]["content"], re.M)
            return {"verdicts": [{"id": i, "decision": "reject" if rid == "SEC-003" else "confirm",
                                  "reason": "Looks fine to me." if rid == "SEC-003" else "Real."}
                                 for i, rid in ids], "recheck": [], "summary": "s"}
        return inner.handler(messages, purpose)

    _, out, _ = review(settings, 1, FakeLLM(handler))
    sec3 = next(c for c in out["rule_results"] if c["rule_id"] == "SEC-003")
    assert sec3["status"] == "uncertain" and "rejected by the lead model" in sec3["reason"]
    assert out["verdict"]["code"] == "needs_review"     # was "comments_only" with SEC-003 shown as passed


def test_same_head_is_reused_unless_forced(settings):
    first, _, store = review(settings, 1, ticketdesk_llm())
    again, _, _ = review(settings, 1, ticketdesk_llm(), store=store)
    forced, _, _ = review(settings, 1, ticketdesk_llm(), store=store, force=True)
    assert again == first and forced != first


def test_without_llm_only_owner_checks_and_partly_checked(settings):
    _, out, _ = review(settings, 1, None)
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "TEST-001"]
    assert out["verdict"]["code"] == "incomplete" and out["verdict"]["base_code"] == "comments_only"
    assert [e["code"] for e in out["review_errors"]] == ["no_llm"]
    assert "SEC-003" in out["review_errors"][0]["rules"]
    assert out["summary"]["ai"] is None and out["summary"]["note"]


def test_rate_limited_workers_leave_a_clear_error_and_keep_owner_hits(settings):
    inner = ticketdesk_llm(use_tools=False)

    def handler(messages, purpose):
        if purpose.startswith("check"):
            return RateLimitError("Daily limit reached; retry at 23:00.")
        return inner.handler(messages, purpose)

    _, out, _ = review(settings, 1, FakeLLM(handler))
    assert out["verdict"]["code"] == "incomplete"
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "TEST-001"]
    errors = out["review_errors"]
    assert len(errors) == 1 and errors[0]["code"] == "llm_rate_limited"
    assert errors[0]["title"] and errors[0]["message"] and "SEC-003" in errors[0]["rules"]
    assert statuses(out)["SEC-003"] == "not_checked"


def test_worker_failover_to_a_second_model(settings):
    good = ticketdesk_llm(use_tools=False)
    broken = FakeLLM(lambda m, p: LLMError("llm_model_unavailable", "Function 'abc' not found for account"),
                     model="gone", provider="nvidia")
    pool = ModelPool([broken, good], Health())
    _, out, _ = review(settings, 1, good, workers=pool)
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "SEC-003", "TEST-001"]
    assert out["review_errors"] == []
    assert any("nvidia:gone" in s for s in out["switches"])
    assert any(p.startswith("check") for p, _ in good.calls)


def test_tasks_fall_back_to_the_lead_model_when_every_worker_fails(settings):
    lead = ticketdesk_llm(use_tools=False)
    broken = FakeLLM(lambda m, p: LLMError("llm_model_unavailable", "Function 'abc' not found for account"),
                     model="gone", provider="groq")
    _, out, _ = review(settings, 1, lead, workers=ModelPool([broken], Health()))
    assert sorted(f["rule_id"] for f in out["findings"]) == ["API-002", "OBS-001", "SEC-003", "TEST-001"]
    assert out["review_errors"] == [] and out["complete"] is True
    assert any("on the lead model" in a["text"] for a in out["trace"]["activity"])
    assert out["plan"]["retried"]["on"] == "the lead model"
    assert out["summary"]["ai"] and out["brief_source"] == "llm"
    assert any(p.startswith("check") for p, _ in lead.calls)


def test_judge_rejection_drops_an_ai_finding(settings):
    inner = ticketdesk_llm(use_tools=False)

    def handler(messages, purpose):
        if purpose.startswith("judge"):
            import re
            ids = re.findall(r"^\[(F\d+)\] (\S+)", messages[-1]["content"], re.M)
            return {"verdicts": [{"id": i, "decision": "reject" if rid == "SEC-003" else "confirm",
                                  "reason": "The decorator is applied elsewhere." if rid == "SEC-003" else "Real."}
                                 for i, rid in ids], "recheck": [], "summary": "One false alarm removed."}
        return inner.handler(messages, purpose)

    _, out, _ = review(settings, 1, FakeLLM(handler))
    assert "SEC-003" not in {f["rule_id"] for f in out["findings"]}
    assert "judge_rejected" in {d["reason"] for d in out["dropped"]}


def test_cancel_stops_the_review(settings):
    with pytest.raises(PipelineError) as err:
        review(settings, 1, ticketdesk_llm(), should_stop=lambda: "cancelled")
    assert err.value.code == "cancelled"
