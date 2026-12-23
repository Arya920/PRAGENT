from datetime import datetime, timezone

import pytest

from pragent.llm import (FakeLLM, LLMError, LLMJSONError, OpenAICompatibleClient, RateLimitError, extract_json,
                         parse_wait_seconds)
from pragent.store import Store
from tests.fixtures.record_github import FakeResponse


@pytest.mark.parametrize("text", [
    '{"a": 1}',
    'Sure! Here it is:\n```json\n{"a": 1}\n```\nThanks',
    '<think>maybe {"a": 2}?</think>{"a": 1}',
    'prefix {"a": 1, "s": "brace } inside"} suffix',
])
def test_extract_json(text):
    assert extract_json(text)["a"] == 1


def test_extract_json_rejects_non_objects():
    with pytest.raises(LLMJSONError):
        extract_json("no json here [1, 2]")


def test_llm_config_message_names_the_missing_piece():
    from tests.conftest import make_settings
    missing_key = make_settings(llm_base_url="https://x/v1", llm_api_key_env="NVIDIA_API_KEY").messages()
    assert any(m.startswith("NVIDIA_API_KEY is not set") for m in missing_key)
    no_provider = make_settings().messages()
    assert any("BASE_URL / MODEL in pragent/llm_provider.py" in m for m in no_provider)
    assert not any(m.startswith(" is not set") for m in no_provider)


def test_complete_json_repairs_once():
    replies = iter(["I think there are no findings.", '{"action": "final", "findings": []}'])
    llm = FakeLLM(lambda messages, purpose: next(replies))
    data, results = llm.complete_json([{"role": "user", "content": "x"}], purpose="review")
    assert data["action"] == "final"
    assert [r.purpose for r in results] == ["review", "review:repair"]


def test_parse_wait_seconds():
    assert parse_wait_seconds({"Retry-After": "7"}) == 7
    now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert parse_wait_seconds({"retry-after": "Mon, 01 Jan 2024 12:00:30 GMT"}, now=now) == 30
    assert parse_wait_seconds({"x-ratelimit-reset-tokens": "2m3.5s", "x-ratelimit-reset-requests": "150ms"}) == 123.5
    assert parse_wait_seconds({}) is None


class FakePost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls += 1
        return self.responses.pop(0)


def ok(text="hello", usage=None):
    return FakeResponse(200, {"choices": [{"message": {"content": text}}],
                              "usage": usage or {"prompt_tokens": 11, "completion_tokens": 3}})


def make_client(responses, **kw):
    sleeps = []
    session = FakePost(responses)
    client = OpenAICompatibleClient(base_url="https://x/v1", api_key="k", model="m", session=session,
                                    sleep=sleeps.append, **kw)
    return client, session, sleeps


def test_retry_after_then_success_and_token_accounting():
    client, session, sleeps = make_client([FakeResponse(429, {}, headers={"Retry-After": "3"}), ok()])
    result = client.complete([{"role": "user", "content": "hi"}])
    assert (result.text, result.tokens_in, result.tokens_out, result.cached) == ("hello", 11, 3, False)
    assert sleeps == [3.0] and session.calls == 2


def test_wait_over_cap_stops_with_retry_time():
    client, _, sleeps = make_client([FakeResponse(429, {}, headers={"Retry-After": "3600"})], wait_cap=120)
    with pytest.raises(RateLimitError) as err:
        client.complete([{"role": "user", "content": "hi"}])
    assert err.value.retry_at is not None and "retry at" in err.value.message
    assert sleeps == []


def test_cache_hit_skips_the_provider():
    store = Store(":memory:")
    client, session, _ = make_client([ok("cached answer")], cache=store)
    messages = [{"role": "user", "content": "same prompt"}]
    first = client.complete(messages)
    second = client.complete(messages)
    assert (first.cached, second.cached, second.text) == (False, True, "cached answer")
    assert session.calls == 1


def test_reasoning_is_stripped_and_auth_errors_are_clear():
    client, _, _ = make_client([ok("<think>hmm</think>answer"), FakeResponse(401, {"error": {"message": "bad"}})])
    assert client.complete([{"role": "user", "content": "a"}]).text == "answer"
    with pytest.raises(LLMError) as err:
        client.complete([{"role": "user", "content": "b"}])
    assert err.value.code == "llm_auth"


def test_client_side_rpm_guard_refuses_long_waits():
    client, _, _ = make_client([ok(), ok()], limits={"rpm": 1}, wait_cap=10)
    client._clock = lambda: 1000.0
    client.complete([{"role": "user", "content": "a"}])
    with pytest.raises(RateLimitError):
        client.complete([{"role": "user", "content": "b"}])
