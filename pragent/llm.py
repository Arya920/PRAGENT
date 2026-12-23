"""LLM access behind one small interface. Provider details live in llm_provider.py / config.

Everything here is deterministic plumbing: caching, rate-limit guard, retries, JSON extraction,
token accounting. The model is only asked for judgment and prose.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import requests

Messages = List[Dict[str, str]]
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)
_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


class LLMError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class RateLimitError(LLMError):
    def __init__(self, message: str, retry_at: Optional[datetime] = None):
        super().__init__("llm_rate_limited", message)
        self.retry_at = retry_at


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


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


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
    raise LLMJSONError("The model reply did not contain a valid JSON object.", raw=text[:500])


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
    """Seconds to wait from Retry-After (seconds or HTTP date) or Groq-style x-ratelimit-reset-* ("2m3.5s")."""
    lower = {k.lower(): v for k, v in (headers or {}).items()}
    value = lower.get("retry-after")
    if value:
        value = value.strip()
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
                current = now or datetime.now(when.tzinfo)
                return max(0.0, (when - current).total_seconds())
            except (TypeError, ValueError):
                pass
    waits = []
    for key in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        raw = lower.get(key)
        if raw:
            total = 0.0
            for amount, unit in _DURATION_RE.findall(raw):
                total += float(amount) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
            waits.append(total)
    return max(waits) if waits else None


class LLMClient:
    """Interface: complete() returns text; complete_json() returns a parsed object (one repair retry)."""

    model = "unknown"
    provider = "unknown"
    input_tokens_per_call = 12000

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        raise NotImplementedError

    def complete_json(self, messages: Messages, *, purpose: str = "",
                      max_tokens: Optional[int] = None) -> Tuple[Dict[str, Any], List[LLMResult]]:
        results = [self.complete(messages, purpose=purpose, max_tokens=max_tokens)]
        try:
            return extract_json(results[0].text), results
        except LLMJSONError:
            repair = list(messages) + [
                {"role": "assistant", "content": results[0].text[:4000]},
                {"role": "user", "content": "That reply was not a valid JSON object. Reply again with exactly one "
                                            "JSON object and nothing else: no prose, no code fences."},
            ]
            results.append(self.complete(repair, purpose=purpose + ":repair", max_tokens=max_tokens))
            return extract_json(results[-1].text), results


class OpenAICompatibleClient(LLMClient):
    def __init__(self, *, base_url: str, api_key: Optional[str], model: str, provider: str = "openai-compatible",
                 limits: Optional[Dict[str, int]] = None, cache: Any = None, session: Any = None,
                 wait_cap: float = 120.0, max_tokens: int = 4096, timeout: float = 180.0,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.provider = provider
        limits = limits or {}
        self.rpm = int(limits.get("rpm") or 0)
        self.tpm = int(limits.get("tpm") or 0)
        self.input_tokens_per_call = int(limits.get("input_tokens_per_call") or 12000)
        self.cache = cache
        self.session = session or requests.Session()
        self.wait_cap = wait_cap
        self.max_tokens = max_tokens
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock
        self._window: Deque[Tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def _cache_key(self, body: Dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()

    def _retry_at(self, seconds: float) -> datetime:
        return datetime.now() + timedelta(seconds=seconds)

    def _guard(self, est_tokens: int) -> None:
        """Client-side sliding-window limiter so we rarely hit 429 at all."""
        if not (self.rpm or self.tpm):
            return
        with self._lock:
            while True:
                now = self._clock()
                while self._window and now - self._window[0][0] >= 60:
                    self._window.popleft()
                wait = 0.0
                if self.rpm and len(self._window) >= self.rpm:
                    wait = 60 - (now - self._window[0][0])
                if self.tpm and self._window:
                    used = sum(t for _, t in self._window)
                    if used + est_tokens > self.tpm:
                        need = used + est_tokens - self.tpm
                        freed = 0
                        for ts, tokens in self._window:
                            freed += tokens
                            if freed >= need:
                                wait = max(wait, 60 - (now - ts))
                                break
                if wait <= 0:
                    self._window.append((now, est_tokens))
                    return
                if wait > self.wait_cap:
                    raise RateLimitError(
                        f"Per-minute LLM limit reached; retry at {self._retry_at(wait):%H:%M}.", self._retry_at(wait))
                self._sleep(wait + 0.05)

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        body = {"model": self.model, "messages": messages, "temperature": 0,
                "max_tokens": int(max_tokens or self.max_tokens)}
        key = self._cache_key(body)
        if self.cache is not None:
            hit = self.cache.cache_get(key)
            if hit:
                return LLMResult(hit["text"], hit.get("tokens_in", 0), hit.get("tokens_out", 0), True,
                                 self.model, 0.0, purpose)
        prompt_chars = sum(len(m.get("content") or "") for m in messages)
        self._guard(max(1, prompt_chars // 4) + min(body["max_tokens"], 1024))
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        started = time.time()
        last_wait = 0.0
        for attempt in range(4):
            try:
                resp = self.session.post(f"{self.base_url}/chat/completions", json=body, headers=headers,
                                         timeout=self.timeout)
            except requests.exceptions.Timeout:
                raise LLMError("llm_timeout", f"The LLM provider did not answer within {int(self.timeout)} seconds.")
            except requests.exceptions.RequestException as exc:
                raise LLMError("llm_unreachable", f"Could not reach the LLM provider ({type(exc).__name__}).")
            status = resp.status_code
            if status == 429 or status >= 500:
                wait = parse_wait_seconds(dict(resp.headers))
                if wait is None:
                    wait = 2.0 * (2 ** attempt)
                last_wait = wait
                if wait > self.wait_cap:
                    retry_at = self._retry_at(wait)
                    raise RateLimitError(
                        f"Daily or per-minute LLM limit reached; retry at {retry_at:%H:%M}.", retry_at)
                if attempt < 3:
                    self._sleep(wait)
                    continue
                break
            if status in (401, 403):
                raise LLMError("llm_auth", "The LLM provider rejected the API key (HTTP %d). Check the key in .env "
                                           "and the model name in pragent/llm_provider.py." % status)
            if status >= 400:
                raise LLMError("llm_bad_request", f"The LLM provider returned HTTP {status}: {_error_text(resp)}")
            data = resp.json()
            choice = (data.get("choices") or [{}])[0]
            text = strip_reasoning(((choice.get("message") or {}).get("content")) or "")
            if not text:
                raise LLMError("llm_empty", "The model returned an empty answer (it may have used all output tokens "
                                            "on reasoning). Try again or choose another model.")
            usage = data.get("usage") or {}
            result = LLMResult(
                text=text,
                tokens_in=int(usage.get("prompt_tokens") or max(1, prompt_chars // 4)),
                tokens_out=int(usage.get("completion_tokens") or estimate_tokens(text)),
                cached=False, model=self.model, seconds=round(time.time() - started, 2), purpose=purpose,
            )
            if self.cache is not None:
                self.cache.cache_put(key, {"text": text, "tokens_in": result.tokens_in,
                                           "tokens_out": result.tokens_out})
            return result
        retry_at = self._retry_at(last_wait or 60)
        raise RateLimitError(f"The LLM provider kept refusing requests; retry at {retry_at:%H:%M}.", retry_at)


def _error_text(resp) -> str:
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            return str(err.get("message", ""))[:200]
        if isinstance(err, str):
            return err[:200]
        return str(data.get("detail") or data.get("message") or "")[:200]
    except ValueError:
        return (resp.text or "")[:200]


class FakeLLM(LLMClient):
    """Scripted LLM for tests. `handler(messages, purpose)` returns reply text (or a dict to JSON-encode)."""

    model = "fake-llm"
    provider = "fake"

    def __init__(self, handler: Callable[[Messages, str], Any], input_tokens_per_call: int = 12000):
        self.handler = handler
        self.calls: List[Tuple[str, Messages]] = []
        self.input_tokens_per_call = input_tokens_per_call

    def complete(self, messages: Messages, *, purpose: str = "", max_tokens: Optional[int] = None) -> LLMResult:
        self.calls.append((purpose, messages))
        reply = self.handler(messages, purpose)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        prompt = "".join(m.get("content") or "" for m in messages)
        return LLMResult(text, estimate_tokens(prompt), estimate_tokens(text), False, self.model, 0.0, purpose)


def build_llm(settings, cache: Any = None) -> Optional[LLMClient]:
    """The configured client, or None when no key is set (LLM steps are then skipped honestly)."""
    if not settings.llm_ready:
        return None
    return OpenAICompatibleClient(
        base_url=settings.llm_base_url, api_key=settings.llm_api_key, model=settings.llm_model,
        provider=settings.llm_provider, limits=settings.llm_limits, cache=cache,
        wait_cap=settings.llm_wait_cap_seconds, max_tokens=settings.llm_max_output_tokens,
        timeout=settings.llm_timeout_seconds,
    )
