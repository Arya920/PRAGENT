from __future__ import annotations

import json
from typing import Dict, List

import pytest

from pragent.config import Settings
from pragent.pipeline import build_file_contexts
from pragent.rules import parse_rules
from tests.fixtures.record_github import REPO, load_recordings
from tests.fixtures.ticketdesk import SPEC_RULES_YAML


def make_settings(tmp_path=None, **overrides) -> Settings:
    values = dict(github_token=None, llm_provider="fake", llm_base_url="", llm_model="fake-llm",
                  llm_api_key_env="", llm_api_key=None, llm_limits={})
    if tmp_path is not None:
        values["db_path"] = tmp_path / "pragent.db"
    values.update(overrides)
    return Settings(**values)


def pr_files(number: int) -> List[Dict]:
    """Normalized PR files (same shape as GitHubClient.list_pull_files) from the recorded fixture."""
    raw = json.loads(load_recordings()[f"https://api.github.com/repos/{REPO}/pulls/{number}/files?per_page=100"]["text"])
    return [{"path": f["filename"], "status": f["status"], "previous_path": f.get("previous_filename"),
             "additions": f["additions"], "deletions": f["deletions"], "changes": f["changes"],
             "patch": f.get("patch")} for f in raw]


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def spec_rules():
    return parse_rules(SPEC_RULES_YAML)


@pytest.fixture
def pr1_ctxs(spec_rules, settings):
    return build_file_contexts(pr_files(1), spec_rules, settings)


@pytest.fixture
def pr2_ctxs(spec_rules, settings):
    return build_file_contexts(pr_files(2), spec_rules, settings)
