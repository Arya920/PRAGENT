"""CLI: python -m pragent.eval [--offline] [--golden FILE] [--case NAME]

--offline replays recorded GitHub responses with a scripted LLM and the spec's RULES.yaml variant. It checks the
pipeline, gate and scoring end to end without network or API keys; it does not measure a real model.
Without --offline the models in pragent/llm_provider.py are used live, with keys from the developer's environment
(FREEAI_API_KEY, GROQ_API_KEY, ... see `dev_env` in llm_provider.py) and GITHUB_TOKEN. This is a developer tool:
the web app never reads credentials from the environment.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..config import dev_env_keys, enable_system_certificates, load_settings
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
        pools = build_pools(settings, cache=store, keys=dev_env_keys(settings))
        if pools.master is None:
            wanted = sorted({str((settings.providers.get(s.provider) or {}).get("dev_env") or s.provider)
                             for s in settings.master_models + settings.worker_models if s.needs_key})
            print(f"No AI model is ready: set {' or '.join(wanted) or 'a provider key'} in your environment, or run "
                  "with --offline.", file=sys.stderr)
            return 2
        gh = GitHubClient(token=os.environ.get("GITHUB_TOKEN", "").strip() or None)

        def factory(case):
            return Deps(gh, pools.master, store, settings, workers=pools.workers)

        header = (f"Live evaluation: master {', '.join(pools.master.labels)}; "
                  f"workers {', '.join(pools.workers.labels if pools.workers else pools.master.labels)}")

    results = run_eval(cases, factory)
    print(format_report(results, header))
    return 0 if all(r.passed or r.status == "skipped" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
