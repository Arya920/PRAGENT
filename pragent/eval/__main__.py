"""CLI: python -m pragent.eval [--offline] [--golden FILE] [--case NAME]

--offline replays recorded GitHub responses with a scripted LLM and the spec's RULES.yaml variant. It checks the
pipeline, gate and scoring end to end without network or API keys; it does not measure a real model.
Without --offline the configured GitHub token and LLM (pragent/llm_provider.py + .env) are used live.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..config import enable_system_certificates, load_settings
from ..github_client import GitHubClient
from ..llm import build_pools
from ..pipeline import Deps
from ..store import Store
from . import GOLDEN_FILE, format_report, load_golden, run_eval


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pragent.eval", description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true", help="replay recorded GitHub data with a scripted LLM")
    parser.add_argument("--golden", type=Path, default=GOLDEN_FILE, help="golden set YAML file")
    parser.add_argument("--case", action="append", default=[], help="only run cases whose name contains this text")
    args = parser.parse_args(argv)

    cases = load_golden(args.golden)
    if args.case:
        cases = [c for c in cases if any(sel.lower() in c.name.lower() for sel in args.case)]
    settings = load_settings()
    store = Store(":memory:")

    if args.offline:
        try:
            from tests.fixtures.ticketdesk import replay_github, ticketdesk_llm
        except ImportError:
            print("Offline mode needs the tests/ folder; run from the project root.", file=sys.stderr)
            return 2

        def factory(case):
            return Deps(replay_github(spec_rules=True), ticketdesk_llm(), store, settings)

        header = "Offline evaluation (recorded GitHub data, scripted LLM, spec RULES.yaml with check hints)"
    else:
        enable_system_certificates()
        pools = build_pools(settings, cache=store)
        if pools.master is None:
            missing = " or ".join(settings.missing_keys()) or "models in pragent/llm_provider.py"
            print(f"No AI model is ready (add {missing} to .env). Set it, or run with --offline.", file=sys.stderr)
            return 2
        gh = GitHubClient(token=settings.github_token)

        def factory(case):
            return Deps(gh, pools.master, store, settings, workers=pools.workers)

        header = (f"Live evaluation: master {', '.join(pools.master.labels)}; "
                  f"workers {', '.join(pools.workers.labels if pools.workers else pools.master.labels)}")

    results = run_eval(cases, factory)
    print(format_report(results, header))
    return 0 if all(r.passed or r.status == "skipped" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
