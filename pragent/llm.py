"""LLM access: one OpenAI-compatible client per model, and a failover pool over several models.

Everything here is deterministic plumbing: caching, rate-limit gates, retries, error classification, model
health (circuit breaker) and failover. The models are only asked for judgment and prose.
"""

from __future__ import annotations

import bisect
import copy
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests

Messages = List[Dict[str, str]]
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)
_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")

STOP_CODES = ("cancelled", "review_deadline")
_MODEL_GONE = ("model not found", "model_not_found", "does not exist", "decommissioned", "not a valid model",
               "unknown model", "no endpoints found", "invalid model", "model is not available", "not found for account",
               "no such model", "is not supported")
_TOO_LARGE = ("context length", "context_length", "maximum context", "too many tokens", "request too large",
              "reduce the length", "prompt is too long", "input is too long", "context window")


class LLMError(Exception):
    def __init__(self, code: str, message: str, *, retry_at: Optional[float] = None,
                 attempts: Optional[List[Dict[str, str]]] = None, model: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_at = retry_at          # epoch seconds
        self.attempts = attempts or []
        self.model = model


class RateLimitError(LLMError):
    def __init__(self, message: str, retry_at: Optional[float] = None, model: str = ""):
        super().__init__("llm_rate_limited", message, retry_at=retry_at, model=model)


class LLMJSONError(LLMError):
    def __init__(self, message: str, raw: str = ""):
        super().__init__("llm_bad_json", message)
        self.raw = raw


@dataclass
class LLMResult:
    text: str
    tokens_in: int
    tokens_out: int
    cached: bool
    model: str
    seconds: float
    purpose: str = ""
    provider: str = ""


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def messages_tokens(messages: Messages) -> int:
    return estimate_tokens("".join(m.get("content") or "" for m in messages))


def strip_reasoning(text: str) -> str:
    text = _THINK_RE.sub("", text or "")
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    return text.strip()


def extract_json(text: str) -> Any:
    """Find the first JSON object in a model reply (handles fences, prose around it, think tags)."""
    cleaned = strip_reasoning(text)
    candidates = [m.group(1) for m in _FENCE_RE.finditer(cleaned)] + [cleaned]
    for candidate in candidates:
        candidate = candidate.strip()
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
        for start in [i for i, ch in enumerate(candidate) if ch == "{"][:20]:
            end = _balanced_end(candidate, start)
            if end is None:
                continue
            try:
                value = json.loads(candidate[start:end + 1])
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise LLMJSONError("The model reply did not contain a valid JSON object.", raw=(text or "")[:500])


def _balanced_end(text: str, start: int) -> Optional[int]:
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return None


def parse_wait_seconds(headers: Dict[str, str], now: Optional[datetime] = None) -> Optional[float]:
    """Seconds to wait, from Retry-After (seconds or HTTP date), Groq's x-ratelimit-reset-* ("2m3.5s") or
    OpenRouter's X-RateLimit-Reset (epoch milliseconds)."""
    lower = {k.lower(): v for k, v in (headers or {}).items()}
    value = (lower.get("retry-after") or "").strip()
    if value:
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
                current = now or datetime.now(when.tzinfo)
                return max(0.0, (when - current).total_seconds())
            except (TypeError, ValueError):
                pass
    reset = (lower.get("x-ratelimit-reset") or "").strip()
    if reset:
        try:
            number = float(reset)
            current = (now.timestamp() if now else time.time())
            if number > 1e11:
                return max(0.0, number / 1000.0 - current)
            if number > 1e9:
                return max(0.0, number - current)
            return max(0.0, number)
        except ValueError:
            pass
    waits = []
    for key in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        raw = lower.get(key)
        if raw:
            waits.append(sum(float(a) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[u]
                             for a, u in _DURATION_RE.findall(raw)))
    return max(waits) if waits else None


def classify_http(status: int, detail: str, label: str) -> LLMError:
    """Turn a provider's HTTP error into one of a few error codes with a plain message."""
    text = (detail or "").lower()
    short = (detail or "").strip()[:160]
    if status == 404 or (status in (400, 422) and any(k in text for k in _MODEL_GONE)):
        return LLMError("llm_model_unavailable", f"{label} is not available on this account (HTTP {status}).",
                        model=label)
    if status == 413 or (status in (400, 422) and any(k in text for k in _TOO_LARGE)):
        return LLMError("llm_prompt_too_large", f"{label} could not take a prompt this large (HTTP {status}).",
                        model=label)
    if status == 402:
        return LLMError("llm_quota", f"{label}: the provider says the account has no credit or quota left.",
                        model=label)
    if status in (401, 403) and not any(k in text for k in ("moderation", "flagged")):
        return LLMError("llm_auth", f"{label}: the provider rejected the API key (HTTP {status}).", model=label)
    if status == 408:
        return LLMError("llm_timeout", f"{label} timed out on the provider side (HTTP 408).", model=label)
    if status >= 500:
        return LLMError("llm_server_error", f"{label}: the provider had a server error (HTTP {status}).",
                        model=label)
    return LLMError("llm_bad_request", f"{label} refused the request (HTTP {status}){': ' + short if short else ''}.",
                    model=label)


def _error_text(resp) -> str:
    try:
        data = resp.json()
    except ValueError:
        return (getattr(resp, "text", "") or "")[:300]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
            raw = meta.get("raw") if isinstance(meta.get("raw"), str) else ""
            return (str(err.get("message", "")) + (" " + raw if raw else ""))[:300]
        if isinstance(err, str):
            return err[:300]
        return str(data.get("detail") or data.get("message") or "")[:300]
    return str(data)[:300]


def _clock_text(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M")


class RateGate:
    """Client-side sliding-window limiter (requests and tokens per minute), shared by every user of one budget."""

    def __init__(self, rpm: int = 0, tpm: int = 0, clock: Callable[[], float] = time.time):
        self.rpm = int(rpm or 0)
        self.tpm = int(tpm or 0)
        self._clock = clock
        self._window: List[Tuple[float, int]] = []
        self._lock = threading.Lock()

    def _wait(self, now: float, tokens: int) -> float:
        self._window = [(t, n) for t, n in self._window if now - t < 60]
        wait = 0.0
        if self.rpm and len(self._window) >= self.rpm:
            wait = 60 - (now - self._window[len(self._window) - self.rpm][0])
        if self.tpm and self._window:
            used = sum(n for _, n in self._window)
            if used + tokens > self.tpm:
                need, freed = used + tokens - self.tpm, 0
                for ts, n in self._window:
                    freed += n
                    if freed >= need:
                        wait = max(wait, 60 - (now - ts))
                        break
        return max(0.0, wait)

    def wait_time(self, tokens: int) -> float:
        if not (self.rpm or self.tpm):
            return 0.0
        with self._lock:
            return self._wait(self._clock(), tokens)

    def acquire(self, tokens: int, max_wait: float, sleep: Callable[[float], None] = time.sleep,
                label: str = "") -> None:
        if not (self.rpm or self.tpm):
            return
        while True:
            with self._lock:
                now = self._clock()
                wait = self._wait(now, tokens)
                if wait <= 0:
                    bisect.insort(self._window, (now, tokens))
                    return
            if wait > max_wait:
                raise RateLimitError(f"{label or 'The model'} reached its per-minute limit; free again at "
                                     f"{_clock_text(self._clock() + wait)}.", self._clock() + wait, model=label)
            sleep(wait + 0.05)


class LLMClient:
    """Interface: complete() returns text; complete_json() returns a parsed object (one repair retry)."""

    model = "unknown"
    provider = "unknown"
    input_tokens_per_call = 12000
    limit_scope = "model"
    gate: Optional[RateGate] = None

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    def send(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None,
             timeout: Optional[float] = None, use_cache: bool = True) -> LLMResult:
        """One request, no client-side rate gate (the pool manages gates)."""
        return self.complete(messages, purpose=purpose, max_tokens=max_tokens)

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        raise NotImplementedError

    def complete_json(self, messages: Messages, *, purpose: str = "",
                      max_tokens: Optional[int] = None) -> Tuple[Dict[str, Any], List[LLMResult]]:
        results = [self.complete(messages, purpose=purpose, max_tokens=max_tokens)]
        try:
            return extract_json(results[0].text), results
        except LLMJSONError:
            results.append(self.complete(repair_messages(messages, results[0].text), purpose=purpose + ":repair",
                                         max_tokens=max_tokens))
            return extract_json(results[-1].text), results


def repair_messages(messages: Messages, bad_reply: str) -> Messages:
    return list(messages) + [
        {"role": "assistant", "content": (bad_reply or "")[:3000]},
        {"role": "user", "content": "That reply was not a valid JSON object. Reply again with exactly one JSON "
                                    "object and nothing else: no prose, no code fences."},
    ]


class OpenAICompatibleClient(LLMClient):
    def __init__(self, *, base_url: str, api_key: Optional[str], model: str, provider: str = "openai-compatible",
                 limits: Optional[Dict[str, Any]] = None, cache: Any = None, session: Any = None,
                 wait_cap: float = 20.0, max_tokens: int = 4096, timeout: float = 120.0,
                 gate: Optional[RateGate] = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.provider = provider
        limits = limits or {}
        self.input_tokens_per_call = int(limits.get("input_tokens_per_call") or 12000)
        self.limit_scope = str(limits.get("limit_scope") or "model")
        self.gate = gate or RateGate(int(limits.get("rpm") or 0), int(limits.get("tpm") or 0), clock)
        self.cache = cache
        self._session = session
        self._local = threading.local()
        self.wait_cap = wait_cap
        self.max_tokens = max_tokens
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock

    @property
    def session(self):
        if self._session is not None:
            return self._session
        if getattr(self._local, "session", None) is None:
            self._local.session = requests.Session()
        return self._local.session

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if self.provider == "openrouter":
            headers["X-Title"] = "PRAgent"
        return headers

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        tokens = messages_tokens(messages) + min(int(max_tokens or self.max_tokens), 1024)
        self.gate.acquire(tokens, self.wait_cap, self._sleep, self.label)
        return self.send(messages, purpose=purpose, max_tokens=max_tokens)

    def send(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None,
             timeout: Optional[float] = None, use_cache: bool = True) -> LLMResult:
        body = {"model": self.model, "messages": messages, "temperature": 0,
                "max_tokens": int(max_tokens or self.max_tokens)}
        key = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
        if self.cache is not None and use_cache:
            hit = self.cache.cache_get(key)
            if hit:
                return LLMResult(hit["text"], hit.get("tokens_in", 0), hit.get("tokens_out", 0), True,
                                 self.model, 0.0, purpose, self.provider)
        read_timeout = max(5.0, float(timeout or self.timeout))
        started = time.time()
        for attempt in range(3):
            try:
                resp = self.session.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers(),
                                         timeout=(10, read_timeout))
            except requests.exceptions.Timeout:
                raise LLMError("llm_timeout", f"{self.label} did not answer within {int(read_timeout)} seconds.",
                               model=self.label)
            except requests.exceptions.RequestException as exc:
                raise LLMError("llm_unreachable", f"Could not reach {self.provider} ({type(exc).__name__}).",
                               model=self.label)
            status = resp.status_code
            if status == 429:
                wait = parse_wait_seconds(dict(resp.headers))
                if wait is not None and wait <= min(self.wait_cap, 10.0) and attempt < 2:
                    self._sleep(wait)
                    continue
                raise self._rate_limited(wait, _error_text(resp))
            if status >= 500 and attempt == 0:
                self._sleep(2.0)
                continue
            if status >= 400:
                raise classify_http(status, _error_text(resp), self.label)
            try:
                data = resp.json()
            except ValueError:
                raise LLMError("llm_server_error", f"{self.label} sent a reply that is not JSON.", model=self.label)
            if isinstance(data, dict) and data.get("error") and not data.get("choices"):
                err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
                code = err.get("code")
                code = int(code) if isinstance(code, int) or (isinstance(code, str) and code.isdigit()) else 502
                if code == 429:
                    raise self._rate_limited(None, str(err.get("message", "")))
                raise classify_http(code, str(err.get("message", "")), self.label)
            choice = ((data or {}).get("choices") or [{}])[0] or {}
            text = strip_reasoning(((choice.get("message") or {}).get("content")) or "")
            if not text:
                why = " (it spent all its output tokens thinking)" if choice.get("finish_reason") == "length" else ""
                raise LLMError("llm_empty", f"{self.label} returned an empty answer{why}.", model=self.label)
            usage = data.get("usage") or {}
            result = LLMResult(text=text,
                               tokens_in=int(usage.get("prompt_tokens") or messages_tokens(messages)),
                               tokens_out=int(usage.get("completion_tokens") or estimate_tokens(text)),
                               cached=False, model=self.model, seconds=round(time.time() - started, 2),
                               purpose=purpose, provider=self.provider)
            if self.cache is not None:
                self.cache.cache_put(key, {"text": text, "tokens_in": result.tokens_in,
                                           "tokens_out": result.tokens_out})
            return result
        raise LLMError("llm_server_error", f"{self.label}: the provider kept failing.", model=self.label)

    def _rate_limited(self, wait: Optional[float], detail: str) -> RateLimitError:
        low = (detail or "").lower()
        daily = (wait or 0) > 3600 or any(k in low for k in ("per day", "per-day", "daily", "rpd", "tpd"))
        if wait is None:
            wait = 3600.0 if daily else 30.0
        retry_at = self._clock() + wait
        what = "used up its daily free limit" if daily else "is rate-limited"
        return RateLimitError(f"{self.label} {what}; free again at {_clock_text(retry_at)}.", retry_at,
                              model=self.label)


class FakeLLM(LLMClient):
    """Scripted LLM for tests. `handler(messages, purpose)` returns reply text, a dict to JSON-encode, or an
    exception to raise."""

    def __init__(self, handler: Callable[[Messages, str], Any], input_tokens_per_call: int = 12000,
                 model: str = "fake-llm", provider: str = "fake"):
        self.handler = handler
        self.calls: List[Tuple[str, Messages]] = []
        self.input_tokens_per_call = input_tokens_per_call
        self.model = model
        self.provider = provider
        self._lock = threading.Lock()

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        with self._lock:
            self.calls.append((purpose, messages))
        reply = self.handler(messages, purpose)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return LLMResult(text, messages_tokens(messages), estimate_tokens(text), False, self.model, 0.0, purpose,
                         self.provider)


# --------------------------------------------------------------------------------------------- health + pool

@dataclass
class _State:
    calls: int = 0
    ok: int = 0
    failures: int = 0
    strikes: int = 0
    seconds: float = 0.0
    cool_until: float = 0.0
    disabled_until: float = 0.0
    reason: str = ""
    code: str = ""
    last_ok: float = 0.0


class Health:
    """Shared, thread-safe record of how each model and provider is doing (a simple circuit breaker)."""

    STRIKE_COOLDOWN = 90.0
    DISABLE_SECONDS = 3600.0

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._models: Dict[str, _State] = {}
        self._providers: Dict[str, _State] = {}

    def _m(self, label: str) -> _State:
        return self._models.setdefault(label, _State())

    def _p(self, provider: str) -> _State:
        return self._providers.setdefault(provider, _State())

    def reset(self) -> None:
        with self._lock:
            self._models.clear()
            self._providers.clear()

    def check(self, client: LLMClient) -> Tuple[str, float, str]:
        """("ok"|"cooling"|"disabled", seconds until usable, reason)."""
        now = self._clock()
        with self._lock:
            for state in (self._p(client.provider), self._m(client.label)):
                if state.disabled_until > now:
                    return "disabled", state.disabled_until - now, state.reason
            wait, reason = 0.0, ""
            for state in (self._p(client.provider), self._m(client.label)):
                if state.cool_until - now > wait:
                    wait, reason = state.cool_until - now, state.reason
            return ("cooling", wait, reason) if wait > 0 else ("ok", 0.0, "")

    def success(self, client: LLMClient, seconds: float) -> None:
        with self._lock:
            state = self._m(client.label)
            state.calls += 1
            state.ok += 1
            state.strikes = 0
            state.seconds += seconds
            state.last_ok = self._clock()
            state.reason = state.code = ""
            provider = self._p(client.provider)
            if provider.cool_until <= self._clock():
                provider.reason = provider.code = ""

    def failure(self, client: LLMClient, err: LLMError) -> None:
        now = self._clock()
        with self._lock:
            state = self._m(client.label)
            state.calls += 1
            state.failures += 1
            state.reason, state.code = err.message, err.code
            if err.code == "llm_model_unavailable":
                state.disabled_until = now + self.DISABLE_SECONDS
            elif err.code in ("llm_auth", "llm_quota"):
                provider = self._p(client.provider)
                provider.disabled_until = now + self.DISABLE_SECONDS
                provider.reason, provider.code = err.message, err.code
            elif err.code == "llm_rate_limited":
                until = err.retry_at or now + 30
                target = self._p(client.provider) if client.limit_scope == "account" else state
                target.cool_until = max(target.cool_until, until)
                target.reason, target.code = err.message, err.code
            elif err.code == "llm_unreachable":
                provider = self._p(client.provider)
                provider.cool_until = max(provider.cool_until, now + 60)
                provider.reason, provider.code = err.message, err.code
            elif err.code in ("llm_timeout", "llm_server_error", "llm_empty", "llm_bad_json", "llm_bad_request"):
                state.strikes += 1
                if state.strikes >= 2:
                    state.strikes = 0
                    state.cool_until = max(state.cool_until, now + self.STRIKE_COOLDOWN)

    def describe(self, client: LLMClient) -> Dict[str, Any]:
        status, wait, reason = self.check(client)
        with self._lock:
            state = self._m(client.label)
            info = {"calls": state.calls, "ok": state.ok, "failures": state.failures,
                    "avg_seconds": round(state.seconds / state.ok, 1) if state.ok else None,
                    "last_error": state.reason if state.code else "", "last_code": state.code}
        if status == "disabled":
            info.update(state="unavailable", reason=reason, until=_clock_text(self._clock() + wait))
        elif status == "cooling":
            info.update(state="cooling", reason=reason, until=_clock_text(self._clock() + wait))
        elif info["last_code"] and info["failures"] and not info["ok"]:
            info.update(state="failing", reason=info["last_error"], until="")
        else:
            info.update(state="ready", reason="", until="")
        return info


@dataclass
class _Candidate:
    client: LLMClient
    tier: str


class ModelPool(LLMClient):
    """Try models in order; skip the ones that are down, rate-limited or not on the account; fail over on errors.

    `bind()` returns a per-review view that reports events ("switched from A to B because ...") and honours a
    stop check (cancel / deadline). Health is shared, so what one review learns helps the next.
    """

    def __init__(self, clients: Sequence[LLMClient], health: Optional[Health] = None, *, name: str = "models",
                 wait_cap: float = 20.0, pool_wait_cap: float = 90.0, timeout: float = 120.0,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        if not clients:
            raise ValueError("a model pool needs at least one model")
        self.clients = list(clients)
        self.health = health or Health(clock)
        self.name = name
        self.wait_cap = wait_cap
        self.pool_wait_cap = pool_wait_cap
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock
        self._on_event: Optional[Callable[[str, str], None]] = None
        self._should_stop: Optional[Callable[[], Optional[str]]] = None
        self._deadline: Optional[float] = None

    def bind(self, on_event: Optional[Callable[[str, str], None]] = None,
             should_stop: Optional[Callable[[], Optional[str]]] = None,
             deadline: Optional[float] = None, rotate: int = 0) -> "ModelPool":
        """A per-review view. `rotate` starts the failover order at another model, so parallel workers spread
        their load over several models instead of all queueing on the first one."""
        view = copy.copy(self)
        view._on_event, view._should_stop, view._deadline = on_event, should_stop, deadline
        if rotate and len(self.clients) > 1:
            k = rotate % len(self.clients)
            view.clients = self.clients[k:] + self.clients[:k]
        return view

    # The pool presents itself as its first usable model.
    def _primary(self) -> LLMClient:
        for client in self.clients:
            if self.health.check(client)[0] == "ok":
                return client
        return self.clients[0]

    @property
    def model(self) -> str:  # type: ignore[override]
        return self._primary().model

    @property
    def provider(self) -> str:  # type: ignore[override]
        return self._primary().provider

    @property
    def input_tokens_per_call(self) -> int:  # type: ignore[override]
        return int(self._primary().input_tokens_per_call)

    @property
    def labels(self) -> List[str]:
        return [c.label for c in self.clients]

    def _emit(self, kind: str, text: str) -> None:
        if self._on_event:
            try:
                self._on_event(kind, text)
            except Exception:  # noqa: BLE001 - reporting must never break a call
                pass

    def _stop_check(self) -> None:
        code = self._should_stop() if self._should_stop else None
        if code:
            raise LLMError(code, "The review was cancelled." if code == "cancelled" else
                           "The review ran out of time.")
        if self._deadline is not None and self._clock() >= self._deadline:
            raise LLMError("review_deadline", "The review ran out of time.")

    def _pause(self, seconds: float) -> None:
        end = self._clock() + seconds
        while True:
            self._stop_check()
            left = end - self._clock()
            if left <= 0:
                return
            self._sleep(min(left, 1.0))

    def _pick(self, tokens: int, excluded: Dict[str, str]) -> Tuple[Optional[LLMClient], Optional[float]]:
        waits: List[Tuple[float, int, LLMClient]] = []
        oversize: List[LLMClient] = []
        for index, client in enumerate(self.clients):
            if client.label in excluded:
                continue
            status, wait, _ = self.health.check(client)
            if status == "disabled":
                continue
            if tokens > client.input_tokens_per_call * 1.15:
                oversize.append(client)
                continue
            gate_wait = client.gate.wait_time(tokens) if client.gate else 0.0
            wait = max(wait, gate_wait)
            if wait <= 2.0:
                return client, wait
            waits.append((wait, index, client))
        if waits:
            wait, _, client = min(waits, key=lambda w: (w[0], w[1]))
            return client, wait
        if oversize:
            return oversize[0], 0.0
        return None, None

    def _call(self, client: LLMClient, messages: Messages, purpose: str, max_tokens: Optional[int]) -> LLMResult:
        timeout = self.timeout
        if self._deadline is not None:
            left = self._deadline - self._clock()
            if left < 5:
                raise LLMError("review_deadline", "The review ran out of time.")
            timeout = min(timeout, left)
        if client.gate is not None:
            tokens = messages_tokens(messages) + min(int(max_tokens or 1024), 1024)
            client.gate.acquire(tokens, min(self.wait_cap, 5.0), self._sleep, client.label)
        return client.send(messages, purpose=purpose, max_tokens=max_tokens, timeout=timeout)

    def _run(self, messages: Messages, purpose: str, max_tokens: Optional[int], want_json: bool):
        tokens = messages_tokens(messages)
        excluded: Dict[str, str] = {}
        attempts: List[Dict[str, str]] = []
        results: List[LLMResult] = []
        waited = 0.0
        last_failed: Optional[Tuple[str, str]] = None
        while True:
            self._stop_check()
            client, wait = self._pick(tokens, excluded)
            if client is None:
                raise self._all_failed(attempts)
            if wait and wait > 2.0:
                if waited + wait > self.pool_wait_cap:
                    raise self._all_failed(attempts, busy_until=self._clock() + wait)
                self._emit("wait", f"All {self.name} models are busy (rate limits); waiting {int(wait)}s.")
                self._pause(wait)
                waited += wait
                continue
            if wait:
                self._pause(wait)
            if last_failed:
                self._emit("switch", f"Switched from {last_failed[0]} to {client.label}: {last_failed[1]}")
                last_failed = None
            try:
                started = self._clock()
                result = self._call(client, messages, purpose, max_tokens)
                results.append(result)
                if not want_json:
                    self.health.success(client, self._clock() - started)
                    return result, results
                try:
                    data = extract_json(result.text)
                except LLMJSONError:
                    repair = self._call(client, repair_messages(messages, result.text), purpose + ":repair",
                                        max_tokens)
                    results.append(repair)
                    try:
                        data = extract_json(repair.text)
                    except LLMJSONError:
                        raise LLMError("llm_bad_json", f"{client.label} did not answer in the required JSON format.",
                                       model=client.label)
                self.health.success(client, self._clock() - started)
                return data, results
            except LLMError as err:
                if err.code in STOP_CODES:
                    raise
                self.health.failure(client, err)
                excluded[client.label] = err.code
                attempts.append({"model": client.label, "code": err.code, "message": err.message})
                last_failed = (client.label, err.message)

    def _all_failed(self, attempts: List[Dict[str, str]], busy_until: Optional[float] = None) -> LLMError:
        if not attempts and busy_until is None:
            notes = [f"{c.label}: {self.health.check(c)[2] or 'unavailable'}" for c in self.clients]
            return LLMError("llm_unavailable", f"No {self.name} model is usable right now. " + " ".join(notes[:4]),
                            attempts=[{"model": c.label, "code": "unavailable", "message": n}
                                      for c, n in zip(self.clients, notes)])
        if busy_until is not None and not attempts:
            return RateLimitError(f"Every {self.name} model is rate-limited; free again around "
                                  f"{_clock_text(busy_until)}.", busy_until)
        codes = {a["code"] for a in attempts}
        code = codes.pop() if len(codes) == 1 else "llm_unavailable"
        tried = "; ".join(a["message"] for a in attempts[:4])
        err = LLMError(code, f"No {self.name} model could answer ({len(attempts)} tried). {tried}",
                       attempts=attempts, retry_at=busy_until)
        return err

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        return self._run(messages, purpose, max_tokens, want_json=False)[0]

    def send(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None,
             timeout: Optional[float] = None, use_cache: bool = True) -> LLMResult:
        return self.complete(messages, purpose=purpose, max_tokens=max_tokens)

    def complete_json(self, messages: Messages, *, purpose: str = "",
                      max_tokens: Optional[int] = None) -> Tuple[Dict[str, Any], List[LLMResult]]:
        return self._run(messages, purpose, max_tokens, want_json=True)


@dataclass
class Pools:
    master: Optional[ModelPool]
    workers: Optional[ModelPool]
    health: Health
    clients: Dict[str, LLMClient] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.master is not None


def _client_for(spec, settings, cache, gates: Dict[str, RateGate]) -> OpenAICompatibleClient:
    limits = dict(spec.limits or {})
    scope = str(limits.get("limit_scope") or "model")
    gate_key = spec.provider if scope == "account" else spec.label
    if gate_key not in gates:
        gates[gate_key] = RateGate(int(limits.get("rpm") or 0), int(limits.get("tpm") or 0))
    return OpenAICompatibleClient(base_url=spec.base_url, api_key=spec.api_key, model=spec.model,
                                  provider=spec.provider, limits=limits, cache=cache, gate=gates[gate_key],
                                  wait_cap=settings.llm_wait_cap_seconds, max_tokens=settings.llm_max_output_tokens,
                                  timeout=settings.llm_timeout_seconds)


def build_pools(settings, cache: Any = None, health: Optional[Health] = None) -> Pools:
    """Master and worker pools from the configured model lists. Models without a key are left out; when one
    list has no usable model the other list stands in for it."""
    health = health or Health()
    gates: Dict[str, RateGate] = {}
    clients: Dict[str, LLMClient] = {}
    for spec in list(settings.master_models) + list(settings.worker_models):
        if spec.ready and spec.label not in clients:
            clients[spec.label] = _client_for(spec, settings, cache, gates)
    master = [clients[s.label] for s in settings.master_models if s.label in clients]
    workers = [clients[s.label] for s in settings.worker_models if s.label in clients]
    master, workers = master or workers, workers or master
    kw = dict(wait_cap=settings.llm_wait_cap_seconds, pool_wait_cap=settings.pool_wait_cap_seconds,
              timeout=settings.llm_timeout_seconds)
    return Pools(master=ModelPool(master, health, name="master", **kw) if master else None,
                 workers=ModelPool(workers, health, name="worker", **kw) if workers else None,
                 health=health, clients=clients)


def build_llm(settings, cache: Any = None) -> Optional[ModelPool]:
    """The master pool, or None when no model has a key (AI steps are then skipped honestly)."""
    return build_pools(settings, cache).master


def list_remote_models(client: OpenAICompatibleClient, timeout: float = 15.0) -> List[str]:
    """Model ids the provider says this key can use (GET /models). Raises LLMError on failure."""
    try:
        resp = client.session.get(f"{client.base_url}/models", headers=client._headers(), timeout=(10, timeout))
    except requests.exceptions.RequestException as exc:
        raise LLMError("llm_unreachable", f"Could not reach {client.provider} ({type(exc).__name__}).")
    if resp.status_code >= 400:
        raise classify_http(resp.status_code, _error_text(resp), client.provider)
    try:
        data = resp.json()
    except ValueError:
        return []
    items = data.get("data") if isinstance(data, dict) else data
    return sorted({str(i.get("id")) for i in (items or []) if isinstance(i, dict) and i.get("id")})


def ping(client: LLMClient, timeout: float = 60.0) -> Dict[str, Any]:
    """A tiny real request (never cached) to see whether a model answers on this account."""
    started = time.time()
    try:
        client.send([{"role": "user", "content": "Reply with the single word OK."}], purpose="ping",
                    max_tokens=400, timeout=timeout, use_cache=False)
        return {"ok": True, "code": "", "message": "Answered.", "seconds": round(time.time() - started, 1)}
    except LLMError as err:
        if err.code == "llm_empty":
            return {"ok": True, "code": "", "message": "Answered (reasoning only).",
                    "seconds": round(time.time() - started, 1)}
        return {"ok": False, "code": err.code, "message": err.message, "seconds": round(time.time() - started, 1)}
