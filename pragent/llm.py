"""LLM access: one OpenAI-compatible client per model, and a failover pool over several models.

Everything here is deterministic plumbing: caching, rate-limit gates, retries, error classification, model
health (circuit breaker) and failover. The models are only asked for judgment and prose.
"""

from __future__ import annotations

import bisect
import copy
import hashlib
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests

log = logging.getLogger("pragent.llm")
Messages = List[Dict[str, str]]
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)
_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")

STOP_CODES = ("cancelled", "review_deadline")
_MODEL_GONE = ("model not found", "model_not_found", "does not exist", "decommissioned", "not a valid model",
               "unknown model", "no endpoints found", "invalid model", "model is not available", "not found for account",
               "no such model", "is not supported", "model_not_free", "not on the free list")
_TOO_LARGE = ("context length", "context_length", "maximum context", "too many tokens", "request too large",
              "reduce the length", "prompt is too long", "input is too long", "context window")
_POLICY = ("data policy", "settings/privacy", "privacy settings", "guardrail restrictions")
_BAD_KEY = ("api key", "api_key", "apikey", "unauthori", "authenticat", "invalid token", "expired", "credential",
            "authorization failed")
# Long ids, uuids and the value after "account"/"org" are cut from provider messages before they are shown.
_SECRET_BITS = [(re.compile(r"\b(account|organi[sz]ation|org|user|project|key)\b(\s*[:=]?\s*)(['\"]?)[\w.\-]+\3",
                            re.I), r"\1\2\3…\3"),
                (re.compile(r"['\"][\w.\-]{12,}['\"]"), "'…'"),
                (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "…"),
                (re.compile(r"\b(?:sk|nvapi|gsk|fai)[-_][\w\-]{8,}", re.I), "[key]")]
# Gateways such as FreeAI name their errors instead of numbering them, also inside a streamed reply.
_CODE_STATUS = {"task_limit": 429, "rate_limit_exceeded": 429, "unauthenticated": 401, "invalid_api_key": 401,
                "model_access_denied": 403, "model_not_free": 404, "model_not_found": 404,
                "context_length_exceeded": 413, "output_limit_exceeded": 413, "request_too_large": 413,
                "upstream_timeout": 504, "time_limit": 504, "upstream_error": 502, "no_free_candidates": 503,
                "server_error": 500}
TASK_LIMIT_WAIT = 5.0   # FreeAI "task_limit": both parallel slots of the account are busy (e.g. another app)


class LLMError(Exception):
    def __init__(self, code: str, message: str, *, retry_at: Optional[float] = None,
                 attempts: Optional[List[Dict[str, str]]] = None, model: str = "", started: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_at = retry_at          # epoch seconds
        self.attempts = attempts or []
        self.model = model
        self.started = started            # the model had begun answering (slow, not stuck)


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
    first_seconds: Optional[float] = None   # time until the model started answering (streamed replies)
    served_model: str = ""                  # the model that really answered, when a router picked another one

    @property
    def label(self) -> str:
        """'provider:model', plus '→ served-model' when a router such as FreeAI's auto/... picked the model."""
        base = f"{self.provider}:{self.model}" if self.provider else self.model
        return f"{base} → {self.served_model}" if self.served_model else base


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
            waits.append(_reset_seconds(raw, now))
    # Daily budgets (SambaNova): only when that budget is actually used up.
    for what in ("requests-day", "tokens-day"):
        raw = lower.get(f"x-ratelimit-reset-{what}")
        if raw and (lower.get(f"x-ratelimit-remaining-{what}") or "").strip() == "0":
            waits.append(_reset_seconds(raw, now))
    waits = [w for w in waits if w is not None]
    return max(waits) if waits else None


def _reset_seconds(raw: str, now: Optional[datetime] = None) -> Optional[float]:
    """"2m3.5s" / "150ms" durations, plain seconds, or an epoch time (seconds or milliseconds)."""
    raw = raw.strip()
    parts = _DURATION_RE.findall(raw)
    if parts:
        return sum(float(a) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[u] for a, u in parts)
    try:
        number = float(raw)
    except ValueError:
        return None
    current = now.timestamp() if now else time.time()
    if number > 1e11:
        return max(0.0, number / 1000.0 - current)
    if number > 1e9:
        return max(0.0, number - current)
    return max(0.0, number)


def clean_detail(detail: str, limit: int = 180) -> str:
    """A provider's error text, safe to show: ids and keys removed, one line, short."""
    text = " ".join(str(detail or "").split())
    for pattern, repl in _SECRET_BITS:
        text = pattern.sub(repl, text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _unavailable_reason(provider: str, text: str) -> str:
    low = text.lower()
    if "not found for account" in low or low.startswith("function"):
        return "the provider has no hosted endpoint of this model for your account"
    if "no endpoints found" in low:
        return "the provider has no endpoint for this model ID (renamed, removed or no longer free)"
    if any(k in low for k in ("model not found", "model_not_found", "does not exist", "unknown model",
                              "no such model", "invalid model", "not a valid model")):
        return "the provider does not know this model ID"
    if "decommissioned" in low:
        return "the provider has retired this model"
    if "model_not_free" in low or "not on the free list" in low:
        return "this model is not on the provider's free list"
    return clean_detail(text) or "the provider does not offer this model to your account"


def classify_http(status: int, detail: str, label: str) -> LLMError:
    """Turn a provider's HTTP error into one of a few error codes with a plain message that keeps the
    provider's own reason (cleaned of ids)."""
    text = (detail or "").lower()
    reason = clean_detail(detail)
    tail = f": {reason}" if reason else ""
    provider = label.split(":", 1)[0]
    if status in (403, 404) and any(k in text for k in _POLICY):
        return LLMError("llm_policy_blocked", f"{label} is blocked by your {provider} account settings "
                                              f"(HTTP {status}){tail}", model=label)
    if status == 404 or (status in (400, 422) and any(k in text for k in _MODEL_GONE)):
        return LLMError("llm_model_unavailable", f"{label} is not usable: {_unavailable_reason(provider, detail)} "
                                                 f"(HTTP {status}).", model=label)
    if status == 413 or (status in (400, 422) and any(k in text for k in _TOO_LARGE)):
        return LLMError("llm_prompt_too_large", f"{label} could not take a prompt this large (HTTP {status}).",
                        model=label)
    if status == 402:
        return LLMError("llm_quota", f"{label}: the provider says the account has no credit or quota left "
                                     f"(HTTP 402){tail}", model=label)
    if status == 401 or (status == 403 and any(k in text for k in _BAD_KEY) and "model" not in text):
        return LLMError("llm_auth", f"{label}: the provider rejected the API key (HTTP {status}){tail}",
                        model=label)
    if status == 403 and not any(k in text for k in ("moderation", "flagged")):
        return LLMError("llm_model_unavailable", f"{label} is not usable: the provider does not allow this model "
                                                 f"for your account or tier (HTTP 403){tail}", model=label)
    if status == 408:
        return LLMError("llm_timeout", f"{label} timed out on the provider side (HTTP 408).", model=label)
    if status >= 500:
        return LLMError("llm_server_error", f"{label}: the provider had a server error (HTTP {status}){tail}",
                        model=label)
    return LLMError("llm_bad_request", f"{label} refused the request (HTTP {status}){tail}", model=label)


def _code_note(err: Dict[str, Any]) -> str:
    """' (no_free_candidates: models_on_cooldown)' when a gateway names its error (FreeAI), else ''."""
    bits = [str(err[k]) for k in ("code", "reason") if isinstance(err.get(k), str) and err[k] and not err[k].isdigit()]
    return f" ({': '.join(bits)})" if bits else ""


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
            return (str(err.get("message", "")) + (" " + raw if raw else "") + _code_note(err))[:300]
        if isinstance(err, str):
            return err[:300]
        return str(data.get("detail") or data.get("message") or "")[:300]
    return str(data)[:300]


def _clock_text(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M")


def _host(url: str) -> str:
    return urlparse(url).netloc or url


def _served_by(requested: str, served: str) -> str:
    """The answering model's name when a router (FreeAI auto/...) picked a different one than requested."""
    def norm(name: str) -> str:
        return name.strip().lower().rsplit("/", 1)[-1].split(":", 1)[0]
    return served.strip() if served and served.strip() and norm(served) != norm(requested) else ""


def _close(resp: Any) -> None:
    close = getattr(resp, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - closing a finished response must never fail a call
            pass


def _is_event_stream(resp: Any) -> bool:
    headers = getattr(resp, "headers", None) or {}
    kind = str(headers.get("Content-Type") or headers.get("content-type") or "").lower()
    return "text/event-stream" in kind and hasattr(resp, "iter_lines")


class RateGate:
    """Client-side limits shared by every user of one budget: a sliding window of requests and tokens per minute,
    and, for providers that cap parallel requests (FreeAI), how many requests may be in flight at once."""

    def __init__(self, rpm: int = 0, tpm: int = 0, clock: Callable[[], float] = time.time, concurrent: int = 0):
        self.rpm = int(rpm or 0)
        self.tpm = int(tpm or 0)
        self.concurrent = int(concurrent or 0)
        self._clock = clock
        self._window: List[Tuple[float, int]] = []
        self._lock = threading.Lock()
        self._freed = threading.Condition(self._lock)
        self._active = 0

    @property
    def full(self) -> bool:
        """Every parallel slot is taken, so a new request would have to queue."""
        return bool(self.concurrent) and self._active >= self.concurrent

    @contextmanager
    def slot(self, max_wait: float, should_stop: Optional[Callable[[], Optional[str]]] = None, label: str = ""):
        """Hold one parallel slot for the length of a request; waits (stoppable) while all slots are taken."""
        if not self.concurrent:
            yield
            return
        end = time.monotonic() + max(0.0, max_wait)
        with self._freed:
            while self._active >= self.concurrent:
                code = should_stop() if should_stop else None
                if code:
                    raise LLMError(code, "The review was cancelled." if code == "cancelled" else
                                   "The review ran out of time.")
                left = end - time.monotonic()
                if left <= 0:
                    raise RateLimitError(f"{label or 'The provider'} is already answering {self.concurrent} "
                                         "requests (its limit at one time).", self._clock() + TASK_LIMIT_WAIT,
                                         model=label)
                self._freed.wait(min(left, 1.0))
            self._active += 1
        try:
            yield
        finally:
            with self._freed:
                self._active -= 1
                self._freed.notify()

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
             timeout: Optional[float] = None, use_cache: bool = True, first_token_timeout: Optional[float] = None,
             should_stop: Optional[Callable[[], Optional[str]]] = None) -> LLMResult:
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
    """One model at one provider. Replies are streamed, so a model that is stuck in the provider's queue is
    told apart from one that is slowly writing: no first word within `first_token_timeout` -> fail over."""

    def __init__(self, *, base_url: str, api_key: Optional[str], model: str, provider: str = "openai-compatible",
                 limits: Optional[Dict[str, Any]] = None, cache: Any = None, session: Any = None,
                 wait_cap: float = 20.0, max_tokens: int = 4096, timeout: float = 120.0,
                 first_token_timeout: float = 45.0, gate: Optional[RateGate] = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.provider = provider
        limits = limits or {}
        self.input_tokens_per_call = int(limits.get("input_tokens_per_call") or 12000)
        self.limit_scope = str(limits.get("limit_scope") or "model")
        self.stream = bool(limits.get("stream", True))
        self.gate = gate or RateGate(int(limits.get("rpm") or 0), int(limits.get("tpm") or 0), clock,
                                     int(limits.get("max_concurrent") or 0))
        self.cache = cache
        self._session = session
        self._local = threading.local()
        self.wait_cap = wait_cap
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.first_token_timeout = float(limits.get("first_token_seconds") or first_token_timeout)
        # Thinking models spend part of max_tokens on reasoning before the answer; this is extra room for it.
        self.thinking_tokens = int(limits.get("thinking_tokens") or 0)
        self.request_seconds = float(limits.get("request_seconds") or 0)   # overrides the pool's per-call limit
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
             timeout: Optional[float] = None, use_cache: bool = True, first_token_timeout: Optional[float] = None,
             should_stop: Optional[Callable[[], Optional[str]]] = None) -> LLMResult:
        body = {"model": self.model, "messages": messages, "temperature": 0,
                "max_tokens": int(max_tokens or self.max_tokens) + self.thinking_tokens}
        key = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
        if self.cache is not None and use_cache:
            hit = self.cache.cache_get(key)
            if hit:
                return LLMResult(hit["text"], hit.get("tokens_in", 0), hit.get("tokens_out", 0), True,
                                 self.model, 0.0, purpose, self.provider)
        total = max(5.0, float(timeout or self.timeout))
        first = min(total, max(5.0, float(first_token_timeout or self.first_token_timeout)))
        with self.gate.slot(total, should_stop, self.label):
            result = self._post(body, messages, purpose, total, first, should_stop)
        if self.cache is not None:
            self.cache.cache_put(key, {"text": result.text, "tokens_in": result.tokens_in,
                                       "tokens_out": result.tokens_out})
        return result

    def _post(self, body: Dict[str, Any], messages: Messages, purpose: str, total: float, first: float,
              should_stop: Optional[Callable[[], Optional[str]]]) -> LLMResult:
        payload = dict(body, stream=True) if self.stream else body
        started = self._clock()
        for attempt in range(3):
            try:
                resp = self.session.post(f"{self.base_url}/chat/completions", json=payload, headers=self._headers(),
                                         timeout=(10, first if self.stream else total), stream=self.stream)
            except requests.exceptions.ConnectTimeout:
                raise LLMError("llm_unreachable", f"Could not connect to {self.provider} ({_host(self.base_url)}) "
                                                  "within 10 seconds: a firewall or proxy may block it.",
                               model=self.label)
            except requests.exceptions.Timeout:
                raise self._no_start(first if self.stream else total)
            except requests.exceptions.RequestException as exc:
                raise LLMError("llm_unreachable", f"Could not reach {self.provider} ({_host(self.base_url)}): "
                                                  f"{type(exc).__name__}.", model=self.label)
            status = resp.status_code
            if status == 429:
                wait = parse_wait_seconds(dict(resp.headers))
                detail = _error_text(resp)
                if wait is None and "task_limit" in detail.lower():
                    wait = TASK_LIMIT_WAIT
                if wait is not None and wait <= min(self.wait_cap, 10.0) and attempt < 2:
                    self._sleep(wait)
                    continue
                raise self._rate_limited(wait, detail)
            if status >= 500 and attempt == 0:
                _close(resp)
                self._sleep(2.0)
                continue
            if status >= 400:
                raise classify_http(status, _error_text(resp), self.label)
            if status == 202:
                _close(resp)
                raise LLMError("llm_timeout", f"{self.label}: the provider queued the request instead of answering "
                                              "(HTTP 202), so it is busy right now.", model=self.label)
            if _is_event_stream(resp):
                lines: Any = resp.iter_lines()
            else:
                raw_text = getattr(resp, "text", "") or ""
                lines = raw_text.splitlines() if raw_text.lstrip().startswith("data:") else None
            if lines is not None:
                try:
                    text, usage, finish, first_at, served = self._read_events(lines, resp, started, first, total,
                                                                              should_stop)
                except LLMError as err:
                    # A router (FreeAI) reports a failed upstream model inside the stream: worth one more try.
                    if err.code == "llm_server_error" and not err.started and attempt == 0:
                        self._sleep(2.0)
                        continue
                    raise
            else:
                try:
                    data = resp.json()
                except ValueError:
                    raise LLMError("llm_server_error", f"{self.label} sent a reply that is not JSON.",
                                   model=self.label)
                if isinstance(data, dict) and data.get("error") and not data.get("choices"):
                    raise self._body_error(data["error"])
                choice = ((data or {}).get("choices") or [{}])[0] or {}
                text = ((choice.get("message") or {}).get("content")) or ""
                usage = (data.get("usage") if isinstance(data, dict) else None) or {}
                finish, first_at = choice.get("finish_reason") or "", None
                served = str(data.get("model") or "") if isinstance(data, dict) else ""
            text = strip_reasoning(text)
            if not text:
                why = " (it spent all its output tokens thinking)" if finish == "length" else ""
                raise LLMError("llm_empty", f"{self.label} returned an empty answer{why}.", model=self.label)
            return LLMResult(text=text,
                             tokens_in=int(usage.get("prompt_tokens") or messages_tokens(messages)),
                             tokens_out=int(usage.get("completion_tokens") or estimate_tokens(text)),
                             cached=False, model=self.model, seconds=round(self._clock() - started, 2),
                             purpose=purpose, provider=self.provider,
                             first_seconds=round(first_at - started, 2) if first_at else None,
                             served_model=_served_by(self.model, served))
        raise LLMError("llm_server_error", f"{self.label}: the provider kept failing.", model=self.label)

    def _no_start(self, seconds: float) -> LLMError:
        return LLMError("llm_timeout", f"{self.label} did not start answering within {int(seconds)} seconds: the "
                                       "provider is probably overloaded or queuing this model.", model=self.label)

    def _read_events(self, lines: Any, resp: Any, started: float, first: float, total: float,
                     should_stop: Optional[Callable[[], Optional[str]]]
                     ) -> Tuple[str, Dict[str, Any], str, Optional[float], str]:
        """Read a server-sent-events reply: (text, usage, finish_reason, time of the first word, served model)."""
        parts: List[str] = []
        usage: Dict[str, Any] = {}
        finish = ""
        served = ""
        first_at: Optional[float] = None
        try:
            for raw in lines:
                now = self._clock()
                code = should_stop() if should_stop else None
                if code:
                    raise LLMError(code, "The review was cancelled." if code == "cancelled" else
                                   "The review ran out of time.")
                if first_at is None and now - started > first:
                    raise self._no_start(first)
                if now - started > total:
                    raise LLMError("llm_timeout", f"{self.label} started answering but did not finish within "
                                                  f"{int(total)} seconds.", model=self.label, started=True)
                line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
                if not line.startswith("data:"):
                    continue                      # blank lines and ": keep-alive" comments
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise self._body_error(chunk["error"])
                served = str(chunk.get("model") or served)
                usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage") or usage
                for choice in chunk.get("choices") or []:
                    delta = (choice or {}).get("delta") or (choice or {}).get("message") or {}
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        parts.append(piece)
                    if first_at is None and (piece or delta.get("reasoning_content") or delta.get("reasoning")):
                        first_at = now
                    finish = (choice or {}).get("finish_reason") or finish
        except requests.exceptions.RequestException as exc:
            if first_at is None and "timed out" in str(exc).lower():
                raise self._no_start(first)
            raise LLMError("llm_timeout" if "timed out" in str(exc).lower() else "llm_server_error",
                           f"{self.label} stopped sending its answer part-way ({type(exc).__name__}).",
                           model=self.label, started=first_at is not None)
        finally:
            _close(resp)
        return "".join(parts), usage, finish, first_at, served

    def _body_error(self, error: Any) -> LLMError:
        """An error object inside a 200 reply or a stream (OpenRouter and FreeAI do this)."""
        err = error if isinstance(error, dict) else {"message": str(error)}
        code = err.get("code")
        if isinstance(code, int) or (isinstance(code, str) and code.isdigit()):
            code = int(code)
        else:
            code = _CODE_STATUS.get(str(code or "").lower(), 502)
        meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
        raw = meta.get("raw") if isinstance(meta.get("raw"), str) else ""
        message = (str(err.get("message", "")) + (" " + raw if raw else "") + _code_note(err))[:300]
        if code == 429:
            return self._rate_limited(None, message)
        return classify_http(code, message, self.label)

    def _rate_limited(self, wait: Optional[float], detail: str) -> RateLimitError:
        low = (detail or "").lower()
        daily = (wait or 0) > 3600 or any(k in low for k in ("per day", "per-day", "daily", "rpd", "tpd"))
        if wait is None:
            wait = 3600.0 if daily else TASK_LIMIT_WAIT if "task_limit" in low else 30.0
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

    def __init__(self, clock: Callable[[], float] = time.time,
                 on_auth_failure: Optional[Callable[[str, str], None]] = None):
        self._clock = clock
        self._lock = threading.Lock()
        self._models: Dict[str, _State] = {}
        self._providers: Dict[str, _State] = {}
        self._on_auth_failure = on_auth_failure   # (provider, message): the provider rejected the user's key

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
            if err.code in ("llm_model_unavailable", "llm_policy_blocked"):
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
        if err.code == "llm_auth" and self._on_auth_failure is not None:
            try:
                self._on_auth_failure(client.provider, err.message)
            except Exception:  # bookkeeping must never break a review
                log.exception("Recording a rejected %s key failed", client.provider)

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
        self._use_cache = True

    def bind(self, on_event: Optional[Callable[[str, str], None]] = None,
             should_stop: Optional[Callable[[], Optional[str]]] = None,
             deadline: Optional[float] = None, rotate: int = 0, use_cache: bool = True) -> "ModelPool":
        """A per-review view. `rotate` starts the failover order at another model, so parallel workers spread
        their load over several models instead of all queueing on the first one. use_cache=False (a forced re-run)
        asks every model again; the fresh answers still replace the cached ones."""
        view = copy.copy(self)
        view._on_event, view._should_stop, view._deadline = on_event, should_stop, deadline
        view._use_cache = use_cache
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

    def _stop_reason(self) -> Optional[str]:
        code = self._should_stop() if self._should_stop else None
        if code:
            return code
        if self._deadline is not None and self._clock() >= self._deadline:
            return "review_deadline"
        return None

    def _stop_check(self) -> None:
        code = self._stop_reason()
        if code:
            raise LLMError(code, "The review was cancelled." if code == "cancelled" else
                           "The review ran out of time.")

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
        queued: List[LLMClient] = []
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
            if wait <= 2.0 and client.gate is not None and client.gate.full:
                queued.append(client)       # all its parallel slots are busy: use it only if nothing else is free
                continue
            if wait <= 2.0:
                return client, wait
            waits.append((wait, index, client))
        if queued:
            return queued[0], 0.0
        if waits:
            wait, _, client = min(waits, key=lambda w: (w[0], w[1]))
            return client, wait
        if oversize:
            return oversize[0], 0.0
        return None, None

    def _call(self, client: LLMClient, messages: Messages, purpose: str, max_tokens: Optional[int]) -> LLMResult:
        timeout = float(getattr(client, "request_seconds", 0) or self.timeout)
        if self._deadline is not None:
            left = self._deadline - self._clock()
            if left < 5:
                raise LLMError("review_deadline", "The review ran out of time.")
            timeout = min(timeout, left)
        if client.gate is not None:
            tokens = messages_tokens(messages) + min(int(max_tokens or 1024), 1024)
            client.gate.acquire(tokens, min(self.wait_cap, 5.0), self._sleep, client.label)
        return client.send(messages, purpose=purpose, max_tokens=max_tokens, timeout=timeout,
                           use_cache=self._use_cache,
                           should_stop=self._stop_reason if (self._should_stop or self._deadline) else None)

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
             timeout: Optional[float] = None, use_cache: bool = True, first_token_timeout: Optional[float] = None,
             should_stop: Optional[Callable[[], Optional[str]]] = None) -> LLMResult:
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


def make_client(spec, settings, cache: Any = None, gates: Optional[Dict[str, RateGate]] = None
                ) -> OpenAICompatibleClient:
    """A client for one configured model. `gates` shares rate budgets between models of one account."""
    gates = gates if gates is not None else {}
    limits = dict(spec.limits or {})
    scope = str(limits.get("limit_scope") or "model")
    gate_key = spec.provider if scope == "account" else spec.label
    if gate_key not in gates:
        gates[gate_key] = RateGate(int(limits.get("rpm") or 0), int(limits.get("tpm") or 0),
                                   concurrent=int(limits.get("max_concurrent") or 0))
    return OpenAICompatibleClient(base_url=spec.base_url, api_key=spec.api_key, model=spec.model,
                                  provider=spec.provider, limits=limits, cache=cache, gate=gates[gate_key],
                                  wait_cap=settings.llm_wait_cap_seconds, max_tokens=settings.llm_max_output_tokens,
                                  timeout=settings.llm_timeout_seconds,
                                  first_token_timeout=getattr(settings, "llm_first_token_seconds", 45.0))


def build_pools(settings, cache: Any = None, health: Optional[Health] = None,
                keys: Optional[Mapping[str, str]] = None) -> Pools:
    """Master and worker pools from the configured model lists, using one user's `keys` (provider -> key; when
    None the specs' own keys are used). Models without a key are left out; when one list has no usable model the
    other list stands in for it."""
    health = health or Health()
    gates: Dict[str, RateGate] = {}
    clients: Dict[str, LLMClient] = {}
    if keys is None:
        master_specs, worker_specs = list(settings.master_models), list(settings.worker_models)
    else:
        master_specs, worker_specs = settings.lineup(keys)
    for spec in master_specs + worker_specs:
        if spec.ready and spec.label not in clients:
            clients[spec.label] = make_client(spec, settings, cache, gates)
    master = [clients[s.label] for s in master_specs if s.label in clients]
    workers = [clients[s.label] for s in worker_specs if s.label in clients]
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
        raise LLMError("llm_unreachable", f"Could not reach {client.provider} ({_host(client.base_url)}): "
                                          f"{type(exc).__name__}.")
    if resp.status_code >= 400:
        raise classify_http(resp.status_code, _error_text(resp), client.provider)
    try:
        data = resp.json()
    except ValueError:
        return []
    items = data.get("data") if isinstance(data, dict) else data
    return sorted({str(i.get("id")) for i in (items or []) if isinstance(i, dict) and i.get("id")})


def ping(client: LLMClient, timeout: float = 60.0, first_token: float = 40.0) -> Dict[str, Any]:
    """A tiny real request (never cached) to see whether a model answers on this account, and how fast."""
    started = time.time()

    def out(ok: bool, code: str, message: str, **extra: Any) -> Dict[str, Any]:
        return dict({"ok": ok, "code": code, "message": message, "seconds": round(time.time() - started, 1),
                     "slow": False, "first_seconds": None}, **extra)

    try:
        result = client.send([{"role": "user", "content": "Reply with the single word OK."}], purpose="ping",
                             max_tokens=400, timeout=timeout, use_cache=False, first_token_timeout=first_token)
        first = result.first_seconds
        wait = f" (first word after {first:.1f}s)" if first is not None and first >= 1 else ""
        return out(True, "", f"Answered in {time.time() - started:.1f}s{wait}.", first_seconds=first)
    except LLMError as err:
        if err.code == "llm_empty":
            return out(True, "", "Answered, but only with its reasoning (a thinking model).")
        if err.code == "llm_timeout" and err.started:
            return out(True, "", f"Answers, but slowly: still writing after {int(timeout)} seconds.", slow=True)
        return out(False, err.code, err.message)


# Model ids that are not chat models (embeddings, guards, speech, vision-only tools ...).
_NOT_CHAT = re.compile(r"embed|rerank|retriev|guard|safety|reward|clip|whisper|tts|speech|audio|transcri|translat|"
                       r"detector|pii|decision|decider|calibrat|parse|ocr|image|video|cosmos|starcoder|bge|\be5-|"
                       r"gliner|moderation|flux|diffusion|toolcall", re.I)
_FAMILIES = ("gpt-oss", "coder", "qwen", "glm", "kimi", "deepseek", "nemotron", "minimax", "llama", "gemma",
             "mistral", "step", "inkling", "laguna")
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)b\b", re.I)


def chat_candidates(provider: str, ids: Sequence[str], skip: Sequence[str] = (), limit: int = 8) -> List[str]:
    """Catalog ids worth trying as review models: chat models only (free ones on OpenRouter), known strong
    families first, very small models last."""
    skipped = {s.lower() for s in skip}
    found = []
    for mid in ids:
        low = mid.lower()
        if low in skipped or _NOT_CHAT.search(low):
            continue
        if provider == "openrouter" and not low.endswith(":free"):
            continue
        found.append(mid)

    def rank(mid: str) -> Tuple[int, int, int, str]:
        low = mid.lower()
        size = _SIZE_RE.search(low.split("/")[-1])
        small = 1 if size and float(size.group(1)) < 14 else 0
        family = next((i for i, f in enumerate(_FAMILIES) if f in low), len(_FAMILIES))
        return 0 if low.startswith("auto/") else 1, small, family, low   # routers that pick a free model first

    return sorted(found, key=rank)[:limit]
