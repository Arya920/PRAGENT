import json
import threading
from datetime import datetime, timezone

import pytest
import requests

from pragent.config import Settings, parse_model_specs, with_keys
from pragent.llm import (FakeLLM, Health, LLMError, LLMJSONError, ModelPool, OpenAICompatibleClient, RateGate,
                         RateLimitError, build_pools, chat_candidates, extract_json, parse_wait_seconds, ping)
from pragent.store import Store
from tests.fixtures.record_github import FakeResponse

PROVIDERS = {"nvidia": {"base_url": "https://n/v1", "needs_key": True, "rpm": 35, "limit_scope": "account"},
             "openrouter": {"base_url": "https://o/v1", "needs_key": True},
             "ollama": {"base_url": "http://localhost:11434/v1", "needs_key": False}}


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


def test_complete_json_repairs_once():
    replies = iter(["I think there are no findings.", '{"tool": "finish", "args": {"results": []}}'])
    llm = FakeLLM(lambda messages, purpose: next(replies))
    data, results = llm.complete_json([{"role": "user", "content": "x"}], purpose="check:T1")
    assert data["tool"] == "finish"
    assert [r.purpose for r in results] == ["check:T1", "check:T1:repair"]


def test_parse_wait_seconds():
    assert parse_wait_seconds({"Retry-After": "7"}) == 7
    now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert parse_wait_seconds({"retry-after": "Mon, 01 Jan 2024 12:00:30 GMT"}, now=now) == 30
    assert parse_wait_seconds({"x-ratelimit-reset-tokens": "2m3.5s", "x-ratelimit-reset-requests": "150ms"}) == 123.5
    assert parse_wait_seconds({"X-RateLimit-Reset": str(int((now.timestamp() + 45) * 1000))}, now=now) == 45
    assert parse_wait_seconds({}) is None


def test_daily_and_epoch_reset_headers():
    now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    day = {"x-ratelimit-reset-requests-day": "3600", "x-ratelimit-remaining-requests-day": "0"}
    assert parse_wait_seconds(day, now=now) == 3600
    assert parse_wait_seconds(dict(day, **{"x-ratelimit-remaining-requests-day": "4"}), now=now) is None
    assert parse_wait_seconds({"x-ratelimit-reset-requests": str(int(now.timestamp()) + 30)}, now=now) == 30


# --------------------------------------------------------------------------- one provider client
class FakePost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.sent = []

    def post(self, url, json=None, headers=None, timeout=None, **kw):
        self.calls += 1
        self.sent.append(dict(kw, json=json, timeout=timeout))
        reply = self.responses.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class FakeStream(FakeResponse):
    """A streamed (server-sent events) reply; each line moves `clock` on by `step` seconds."""

    def __init__(self, lines, clock=None, step=0.0):
        super().__init__(200, text="")
        self.headers = {"Content-Type": "text/event-stream; charset=utf-8"}
        self.lines, self.clock, self.step, self.closed = lines, clock, step, False

    def iter_lines(self):
        for line in self.lines:
            if self.clock is not None:
                self.clock.now += self.step
            yield line.encode("utf-8")

    def close(self):
        self.closed = True


def sse(obj):
    return "data: " + json.dumps(obj)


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


def test_long_rate_limit_fails_fast_with_free_again_time():
    client, _, sleeps = make_client([FakeResponse(429, {}, headers={"Retry-After": "3600"})], wait_cap=120)
    with pytest.raises(RateLimitError) as err:
        client.complete([{"role": "user", "content": "hi"}])
    assert err.value.retry_at is not None and "free again at" in err.value.message
    assert sleeps == []


def test_http_errors_become_plain_codes():
    gone = FakeResponse(404, {"error": {"message": "Function 'abc': Not found for account 'xyz'"}})
    client, _, _ = make_client([gone, FakeResponse(401, {"error": {"message": "bad"}}),
                                FakeResponse(200, {"error": {"code": 429, "message": "free-models-per-day"}})])
    codes = []
    for _ in range(3):
        with pytest.raises(LLMError) as err:
            client.complete([{"role": "user", "content": "x"}])
        codes.append(err.value.code)
        assert "xyz" not in err.value.message                       # account ids never reach the UI
    assert codes == ["llm_model_unavailable", "llm_auth", "llm_rate_limited"]


def test_cache_hit_skips_the_provider():
    store = Store(":memory:")
    client, session, _ = make_client([ok("cached answer")], cache=store)
    messages = [{"role": "user", "content": "same prompt"}]
    first = client.complete(messages)
    second = client.complete(messages)
    assert (first.cached, second.cached, second.text) == (False, True, "cached answer")
    assert session.calls == 1


def test_reasoning_is_stripped_and_empty_answers_are_errors():
    client, _, _ = make_client([ok("<think>hmm</think>answer"),
                                FakeResponse(200, {"choices": [{"message": {"content": "<think>x</think>"},
                                                                "finish_reason": "length"}]})])
    assert client.complete([{"role": "user", "content": "a"}]).text == "answer"
    with pytest.raises(LLMError) as err:
        client.complete([{"role": "user", "content": "b"}])
    assert err.value.code == "llm_empty" and "thinking" in err.value.message


def test_client_side_rpm_guard_refuses_long_waits():
    client, _, _ = make_client([ok(), ok()], limits={"rpm": 1}, wait_cap=10)
    client.complete([{"role": "user", "content": "a"}])
    with pytest.raises(RateLimitError):
        client.complete([{"role": "user", "content": "b"}])


def test_streamed_reply_is_read_with_usage_and_first_word_time():
    clock = Clock()
    reply = FakeStream([": keep-alive", "", sse({"choices": [{"delta": {"reasoning_content": "hmm"}}]}),
                        sse({"choices": [{"delta": {"content": "hel"}}]}),
                        sse({"choices": [{"delta": {"content": "lo"}, "finish_reason": "stop"}],
                             "x_groq": {"usage": {"prompt_tokens": 9, "completion_tokens": 2}}}),
                        "data: [DONE]", sse({"choices": [{"delta": {"content": "ignored"}}]})], clock, step=0.5)
    client, session, _ = make_client([reply], clock=clock)
    result = client.send([{"role": "user", "content": "hi"}])
    assert (result.text, result.tokens_in, result.tokens_out, result.first_seconds) == ("hello", 9, 2, 1.5)
    assert session.sent[0]["json"]["stream"] is True and session.sent[0]["stream"] is True and reply.closed


def test_queued_model_fails_on_first_word_deadline_and_blocked_connection_is_named():
    clock = Clock()
    queued = FakeStream([": OPENROUTER PROCESSING"] * 10, clock, step=10)
    client, _, _ = make_client([queued, requests.exceptions.ReadTimeout("Read timed out."),
                                requests.exceptions.ConnectTimeout("connect")], clock=clock, first_token_timeout=25)
    for _ in range(2):
        with pytest.raises(LLMError) as err:
            client.send([{"role": "user", "content": "x"}])
        assert err.value.code == "llm_timeout" and not err.value.started
        assert "did not start answering within 25 seconds" in err.value.message
    with pytest.raises(LLMError) as err:
        client.send([{"role": "user", "content": "x"}])
    assert err.value.code == "llm_unreachable" and "(x)" in err.value.message and "firewall" in err.value.message


def test_slow_but_answering_model_counts_as_working_in_a_ping():
    clock = Clock()
    words = [sse({"choices": [{"delta": {"content": "O"}}]})] * 20
    client, _, _ = make_client([FakeStream(words, clock, step=10), FakeStream(words, clock, step=10)], clock=clock)
    with pytest.raises(LLMError) as err:
        client.send([{"role": "user", "content": "x"}], timeout=60)
    assert err.value.code == "llm_timeout" and err.value.started and "did not finish within 60" in err.value.message
    out = ping(client, timeout=60, first_token=40)
    assert (out["ok"], out["slow"]) == (True, True) and "slowly" in out["message"]


def test_provider_reasons_are_kept_and_secrets_are_not():
    policy = FakeResponse(404, {"error": {"code": 404, "message": "No endpoints found matching your data policy "
                                          "(Free model publication). Configure: https://openrouter.ai/settings/privacy"}})
    tier = FakeResponse(403, {"error": {"message": "Model big-x is not available for your tier"}})
    bad_key = FakeResponse(403, {"error": {"message": "Invalid API key nvapi-" + "z" * 40}})
    in_stream = FakeStream([": OPENROUTER PROCESSING",
                            sse({"error": {"code": 404, "message": "No endpoints found for qwen/old:free."}})])
    client, _, _ = make_client([policy, tier, bad_key, in_stream], provider="openrouter")
    seen = []
    for _ in range(4):
        with pytest.raises(LLMError) as err:
            client.send([{"role": "user", "content": "x"}])
        seen.append((err.value.code, err.value.message))
    assert [code for code, _ in seen] == ["llm_policy_blocked", "llm_model_unavailable", "llm_auth",
                                          "llm_model_unavailable"]
    assert "openrouter.ai/settings/privacy" in seen[0][1] and "not available for your tier" in seen[1][1]
    assert "nvapi-" not in seen[2][1] and "no longer free" in seen[3][1]


def test_freeai_router_error_in_stream_is_retried_once_and_the_answering_model_is_kept():
    def no_model():
        return FakeStream([": keep-alive", sse({"error": {"code": "no_free_candidates", "reason": "models_on_cooldown",
                                                          "message": "No free model can take this right now."}})])
    answer = FakeStream([sse({"model": "nemotron-3.5-lightning-free", "choices": [{"delta": {"content": "ok"}}]}),
                         "data: [DONE]"])
    client, session, sleeps = make_client([no_model(), answer, no_model(), no_model()], provider="freeai")
    result = client.send([{"role": "user", "content": "a"}])
    assert (result.text, result.served_model, result.label) == ("ok", "nemotron-3.5-lightning-free",
                                                                "freeai:m → nemotron-3.5-lightning-free")
    assert sleeps == [2.0] and session.calls == 2
    with pytest.raises(LLMError) as err:
        client.send([{"role": "user", "content": "b"}])
    assert err.value.code == "llm_server_error" and "(no_free_candidates: models_on_cooldown)" in err.value.message
    assert session.calls == 4


def test_freeai_named_errors_task_limit_waits_and_model_not_free_is_unavailable():
    busy = FakeResponse(429, {"error": {"code": "task_limit", "message": "Too many active tasks."}})
    not_free = FakeResponse(400, {"error": {"code": "model_not_free", "message": "That model is not free."}})
    bad_key = FakeResponse(401, {"error": {"code": "unauthenticated", "message": "Bad key fai_" + "q" * 30}})
    client, session, sleeps = make_client([busy, ok(), not_free, bad_key], provider="freeai",
                                          limits={"first_token_seconds": 90, "thinking_tokens": 8000})
    assert client.first_token_timeout == 90
    assert client.send([{"role": "user", "content": "a"}], max_tokens=2000).text == "hello" and sleeps == [5.0]
    assert session.sent[0]["json"]["max_tokens"] == 10000          # room to think before the 2000-token answer
    codes = []
    for prompt in ("b", "c"):
        with pytest.raises(LLMError) as err:
            client.send([{"role": "user", "content": prompt}])
        codes.append(err.value.code)
        assert "fai_" not in err.value.message
    assert codes == ["llm_model_unavailable", "llm_auth"]


def test_parallel_slots_queue_extra_requests_and_the_pool_prefers_a_model_with_a_free_slot():
    gate = RateGate(concurrent=2)
    first, second = gate.slot(1), gate.slot(1)
    first.__enter__()
    second.__enter__()
    assert gate.full
    with pytest.raises(RateLimitError):
        with gate.slot(0):
            pass
    with pytest.raises(LLMError) as err:
        with gate.slot(5, should_stop=lambda: "cancelled"):
            pass
    assert err.value.code == "cancelled"

    busy = fake("busy", {"who": "busy"}, provider="freeai")
    busy.gate = gate
    free = fake("free", {"who": "free"}, provider="groq")
    assert pool_of([busy, free])[0].complete_json(MSG)[0]["who"] == "free"
    assert pool_of([busy])[0].complete_json(MSG)[0]["who"] == "busy"    # nothing else: queue for a slot

    entered = threading.Event()

    def third():
        with gate.slot(5):
            entered.set()

    waiter = threading.Thread(target=third)
    waiter.start()
    assert not entered.wait(0.2)
    second.__exit__(None, None, None)
    assert entered.wait(3)
    waiter.join(3)
    first.__exit__(None, None, None)
    assert not gate.full and gate._active == 0


def test_a_slow_thinking_provider_gets_its_own_answer_time_limit():
    clock = Clock()
    words = [sse({"choices": [{"delta": {"content": "x"}}]})] * 15         # 150 seconds of writing
    client, _, _ = make_client([FakeStream(words, clock, step=10)], clock=clock, limits={"request_seconds": 240})
    pool, _ = pool_of([client], clock=clock, timeout=120)
    assert pool.complete(MSG).text == "x" * 15


def test_chat_candidates_skip_non_chat_models_and_rank_small_ones_last():
    ids = ["nvidia/nv-embedqa-e5-v5", "meta/llama-guard-4-12b", "google/gemma-3-4b-it", "zzz/other-70b",
           "openai/whisper-large-v3", "qwen/qwen4-35b-a3b", "nvidia/nemotron-3-ultra-550b-a55b"]
    assert chat_candidates("nvidia", ids, skip=["nvidia/nemotron-3-ultra-550b-a55b"]) == \
        ["qwen/qwen4-35b-a3b", "zzz/other-70b", "google/gemma-3-4b-it"]
    assert chat_candidates("openrouter", ["openai/gpt-oss-120b", "openai/gpt-oss-120b:free",
                                          "x/text-embed:free"]) == ["openai/gpt-oss-120b:free"]
    assert chat_candidates("freeai", ["cheaperinference/toolcall", "cheaperinference/flint-v1.1",
                                      "auto/coding:free"]) == ["auto/coding:free", "cheaperinference/flint-v1.1"]


# --------------------------------------------------------------------------- pool: failover and health
class Clock:
    def __init__(self):
        self.now = 1_000_000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def fake(model, reply, provider="nvidia"):
    return FakeLLM(lambda m, p: reply() if callable(reply) else reply, model=model, provider=provider)


def pool_of(clients, clock=None, **kw):
    clock = clock or Clock()
    return ModelPool(clients, Health(clock), sleep=clock.sleep, clock=clock, **kw), clock


MSG = [{"role": "user", "content": "hi"}]


def test_pool_fails_over_and_remembers_a_missing_model():
    gone = fake("gone", LLMError("llm_model_unavailable", "nvidia:gone is not available on this account."))
    good = fake("good", {"ok": True}, provider="openrouter")
    pool, _ = pool_of([gone, good])
    events = []
    data, results = pool.bind(on_event=lambda k, t: events.append((k, t))).complete_json(MSG, purpose="plan")
    assert data == {"ok": True} and results[0].model == "good"
    assert events and events[0][0] == "switch" and "nvidia:gone" in events[0][1]
    pool.complete_json(MSG)
    assert len(gone.calls) == 1                                   # disabled: not tried again
    assert pool.health.describe(gone)["state"] == "unavailable"
    assert pool.model == "good"

    blocked = fake("blocked", LLMError("llm_policy_blocked", "openrouter:blocked is blocked by your settings."),
                   provider="openrouter")
    pool2, _ = pool_of([blocked, good])
    pool2.complete_json(MSG)
    assert pool2.health.check(blocked)[0] == "disabled"


def test_auth_failure_disables_every_model_of_that_provider():
    bad = fake("a", LLMError("llm_auth", "nvidia:a: the provider rejected the API key (HTTP 401)."))
    sibling = fake("b", {"ok": 1})
    other = fake("c", {"ok": 2}, provider="openrouter")
    pool, _ = pool_of([bad, sibling, other])
    assert pool.complete_json(MSG)[0] == {"ok": 2}
    assert sibling.calls == [] and pool.health.check(sibling)[0] == "disabled"


def test_short_cooldown_is_waited_out_and_long_one_fails_with_a_time():
    clock = Clock()
    replies = iter([RateLimitError("busy", retry_at=clock.now + 10), {"ok": True}])
    flaky = fake("flaky", lambda: next(replies))
    pool, _ = pool_of([flaky], clock)
    with pytest.raises(LLMError) as err:
        pool.complete_json(MSG)
    assert err.value.code == "llm_rate_limited"
    events = []
    assert pool.bind(on_event=lambda k, t: events.append(k)).complete_json(MSG)[0] == {"ok": True}
    assert "wait" in events and sum(clock.slept) >= 10

    daily = fake("daily", RateLimitError("used up its daily free limit", retry_at=clock.now + 7200))
    pool2, _ = pool_of([daily], clock)
    with pytest.raises(LLMError):
        pool2.complete_json(MSG)
    with pytest.raises(RateLimitError) as err:
        pool2.complete_json(MSG)
    assert "free again around" in err.value.message and len(daily.calls) == 1


def test_two_timeouts_cool_a_model_down():
    slow = fake("slow", LLMError("llm_timeout", "nvidia:slow did not answer within 120 seconds."))
    backup = fake("backup", {"ok": True}, provider="openrouter")
    pool, _ = pool_of([slow, backup])
    pool.complete_json(MSG)
    assert pool.health.check(slow)[0] == "ok"
    pool.complete_json(MSG)
    assert pool.health.check(slow)[0] == "cooling"
    pool.complete_json(MSG)
    assert len(slow.calls) == 2


def test_cancel_and_deadline_stop_without_blaming_the_model():
    model = fake("m", {"ok": True})
    pool, clock = pool_of([model])
    with pytest.raises(LLMError) as err:
        pool.bind(should_stop=lambda: "cancelled").complete_json(MSG)
    assert err.value.code == "cancelled"
    with pytest.raises(LLMError) as err:
        pool.bind(deadline=clock.now + 2).complete_json(MSG)
    assert err.value.code == "review_deadline"
    assert model.calls == [] and pool.health.describe(model)["failures"] == 0


def test_rotate_spreads_workers_over_models():
    a, b = fake("a", {"m": "a"}), fake("b", {"m": "b"})
    pool, _ = pool_of([a, b])
    assert pool.bind(rotate=1).complete_json(MSG)[0] == {"m": "b"}


def test_ping_reports_failures_as_data():
    assert ping(fake("ok", "OK"))["ok"] is True
    out = ping(fake("x", LLMError("llm_model_unavailable", "nvidia:x is not available on this account.")))
    assert (out["ok"], out["code"]) == (False, "llm_model_unavailable")


# --------------------------------------------------------------------------- config
def test_model_specs_keep_colons_skip_bad_entries_and_need_keys(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-from-env")          # the web app never reads keys from env
    errors = []
    specs = parse_model_specs(["nvidia:qwen/q", "openrouter:qwen/qwen3-coder:free", "nope:x", "nvidia:qwen/q",
                               "ollama:llama3"], PROVIDERS, errors)
    assert [s.label for s in specs] == ["nvidia:qwen/q", "openrouter:qwen/qwen3-coder:free", "ollama:llama3"]
    assert [s.ready for s in specs] == [False, False, True]            # no user key yet; ollama needs none
    assert len(errors) == 1 and "'nope:x'" in errors[0]
    keyed = with_keys(specs, {"nvidia": "nvapi-real"})
    assert [s.ready for s in keyed] == [True, False, True] and specs[0].api_key is None
    assert "nvapi-real" not in repr(keyed[0]) and "api_key" not in keyed[0].public()


def test_settings_messages_and_pools_from_one_users_keys():
    assert any("pragent/llm_provider.py" in m for m in Settings().messages())
    errors = []
    master = parse_model_specs(["openrouter:big"], PROVIDERS, errors)
    workers = parse_model_specs(["nvidia:small"], PROVIDERS, errors)
    settings = Settings(master_models=master, worker_models=workers)
    assert settings.messages() == [] and settings.lineup_providers() == ["openrouter", "nvidia"]
    pools = build_pools(settings, keys={"nvidia": "nvapi-real"})
    assert pools.master.labels == ["nvidia:small"] and pools.workers.labels == ["nvidia:small"]
    both = build_pools(settings, keys={"nvidia": "nvapi-real", "openrouter": "sk-or-real"})
    assert both.master.labels == ["openrouter:big"] and both.workers.labels == ["nvidia:small"]
    assert build_pools(settings, keys={}).master is None
    assert build_pools(Settings(master_models=master)).master is None   # specs carry no keys of their own
