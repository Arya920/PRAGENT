from pragent.eval import Case, format_report, load_golden, run_eval, summarize
from pragent.eval.__main__ import main
from pragent.pipeline import Deps
from pragent.store import Store
from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm


def test_golden_set_loads_with_the_spec_cases():
    cases = {c.name: c for c in load_golden()}
    assert cases["bad delete route"].expected == ["SEC-003", "API-002", "OBS-001", "TEST-001"]
    assert cases["correct delete route"].expected_clean
    assert cases["sloppy count route"].skip


def test_scores_offline(settings):
    store = Store(":memory:")
    results = run_eval(load_golden(), lambda case: Deps(replay_github(spec_rules=True), ticketdesk_llm(), store,
                                                         settings))
    summary = summarize(results)
    assert (summary["precision"], summary["recall"]) == (1.0, 1.0)
    assert (summary["dropped"], summary["raw"]) == (3, 10)
    assert (summary["cases_passed"], summary["cases_skipped"]) == (2, 1)
    assert "hallucination rate 30%" in format_report(results)


def test_false_positive_lowers_precision(settings):
    case = Case("clean expected", "Arya920/ticketdesk", 1, [], True)
    (result,) = run_eval([case], lambda c: Deps(replay_github(spec_rules=True), ticketdesk_llm(), Store(":memory:"),
                                                settings))
    assert result.precision == 0.0 and not result.passed


def test_cli_offline(capsys):
    assert main(["--offline"]) == 0
    assert "precision 100%" in capsys.readouterr().out
