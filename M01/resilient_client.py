"""resilient_client.py - M01.8 operational client layer.

What it gives you (all reusable outside the notebook):

* ``classify_error(exc)``      -> ErrorVerdict: what failed, who fixes it, retry or not.
* ``RateLimitSnapshot``         -> parsed ``anthropic-ratelimit-*`` headers.
* ``sdk_backoff(n)``            -> the SDK's documented backoff window for retry n.
* ``AttemptLog``                -> SDK middleware that records every HTTP attempt
                                   (status, request-id, retry-after, latency). Never
                                   records headers with secrets or bodies.
* ``refusal_info(msg)``         -> category / explanation of a ``refusal`` stop.
* ``ResilientCaller``           -> one call = SDK retries + timeout + attempt log +
                                   optional client-side refusal fallback + a CallReport.
* ``SURFACES`` / ``model_id_for`` -> API-level differences between the 5 surfaces.

System-level routing (circuit breakers, multi-region, queueing) is M06; tool-side
idempotency is M04. This module stays at one API call.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import anthropic
from anthropic import Middleware

# --------------------------------------------------------------------------- #
# 1. Error taxonomy
# --------------------------------------------------------------------------- #

# kind -> (who fixes it, retryable?, action)
TAXONOMY: dict[str, tuple[str, bool, str]] = {
    "invalid_request": ("caller", False, "Fix the request (params, model rules, context size). Never retry unchanged."),
    "authentication":  ("operator", False, "Fix credentials (key revoked/missing, token in wrong header)."),
    "billing":         ("operator", False, "Fix billing / payment in the Console."),
    "permission":      ("operator", False, "Credential/workspace not allowed (region, verification, access grant)."),
    "not_found":       ("caller", False, "Wrong model ID or endpoint, or model not available to the org."),
    "conflict":        ("platform", True, "Resource state conflict; the SDK retries 409."),
    "too_large":       ("caller", False, "Body over the size limit: shrink, chunk, or use the Files API."),
    "spend_cap":       ("operator", False, "Monthly spend cap reached: raise tier or wait. Retrying is useless."),
    "rate_limit":      ("platform", True, "Over RPM/ITPM/OTPM: honour retry-after, slow down, or raise limits."),
    "server":          ("platform", True, "Transient Anthropic error: retry with backoff."),
    "gateway_timeout": ("platform", True, "Server-side timeout: retry; stream long requests."),
    "overloaded":      ("platform", True, "Capacity: retry with backoff; then shed load or use another model."),
    "timeout":         ("caller", True, "Client timeout: retried by the SDK; raise timeout or stream."),
    "connection":      ("network", True, "No HTTP response: retried by the SDK; check network/proxy."),
    "unknown":         ("caller", False, "Unclassified: log the request-id and inspect."),
}

_TYPE_TO_KIND = {
    "invalid_request_error": "invalid_request",
    "authentication_error": "authentication",
    "billing_error": "billing",
    "permission_error": "permission",
    "not_found_error": "not_found",
    "conflict_error": "conflict",
    "request_too_large": "too_large",
    "rate_limit_error": "rate_limit",
    "api_error": "server",
    "timeout_error": "gateway_timeout",
    "overloaded_error": "overloaded",
}
_STATUS_TO_KIND = {400: "invalid_request", 401: "authentication", 402: "billing",
                   403: "permission", 404: "not_found", 409: "conflict",
                   413: "too_large", 429: "rate_limit", 504: "gateway_timeout",
                   529: "overloaded"}

# error_code values that override the type (stable strings, branch on these)
_CODE_TO_KIND = {"enforced_spend_limit_reached": "spend_cap"}


@dataclass
class ErrorVerdict:
    kind: str
    status: Optional[int]
    error_type: Optional[str]
    error_code: Optional[str]
    request_id: Optional[str]
    owner: str
    retryable: bool
    action: str
    in_stream: bool = False

    def __str__(self) -> str:
        where = " (mid-stream)" if self.in_stream else ""
        return (f"{self.kind}{where}: status={self.status} type={self.error_type} "
                f"code={self.error_code} retryable={self.retryable} owner={self.owner} "
                f"request_id={self.request_id}")


def classify_error(exc: BaseException) -> ErrorVerdict:
    """Map an SDK exception to a decision. Branch order: error_code > type > status.

    Never parses ``exc.message`` (human text, may change).
    """
    status = getattr(exc, "status_code", None)
    etype = getattr(exc, "type", None)
    code = getattr(exc, "error_code", None)
    rid = getattr(exc, "request_id", None)
    in_stream = False

    if isinstance(exc, anthropic.APITimeoutError):          # subclass of APIConnectionError
        kind = "timeout"
    elif isinstance(exc, anthropic.APIConnectionError):
        kind = "connection"
    elif isinstance(exc, anthropic.APIStatusError):
        in_stream = status == 200                            # SSE `error` event inside a 200
        if code in _CODE_TO_KIND:
            kind = _CODE_TO_KIND[code]
        elif etype in _TYPE_TO_KIND:
            kind = _TYPE_TO_KIND[etype]
        elif status in _STATUS_TO_KIND:
            kind = _STATUS_TO_KIND[status]
        elif status is not None and status >= 500:
            kind = "server"
        else:
            kind = "unknown"
    else:
        kind = "unknown"

    owner, retryable, action = TAXONOMY[kind]
    if in_stream:   # the SDK never retries a stream error event: the caller must
        action += " Stream errors are NOT retried by the SDK: resume/retry yourself."
    return ErrorVerdict(kind, status, etype, code, rid, owner, retryable, action, in_stream)


# --------------------------------------------------------------------------- #
# 2. SDK retry engine (documented behaviour, for planning and teaching)
# --------------------------------------------------------------------------- #

SDK_RETRY_STATUSES = "408, 409, 429, >=500 (+ x-should-retry: true/false overrides)"
INITIAL_RETRY_DELAY = 0.5
MAX_RETRY_DELAY = 8.0


def sdk_backoff(retry_no: int, retry_after: Optional[float] = None) -> tuple[float, float]:
    """(min, max) seconds the SDK waits before retry ``retry_no`` (0-based).

    A positive retry-after / retry-after-ms from the server wins outright.
    Otherwise: min(0.5 * 2**n, 8) with jitter factor in (0.75, 1].
    """
    if retry_after is not None and retry_after > 0:
        return (retry_after, retry_after)
    base = min(INITIAL_RETRY_DELAY * 2.0 ** retry_no, MAX_RETRY_DELAY)
    return (round(base * 0.75, 3), base)


def worst_case_seconds(max_retries: int, read_timeout: float) -> float:
    """Upper bound of one SDK call when every attempt hangs until the read timeout."""
    waits = sum(sdk_backoff(n)[1] for n in range(max_retries))
    return (max_retries + 1) * read_timeout + waits


# --------------------------------------------------------------------------- #
# 3. Rate-limit headers
# --------------------------------------------------------------------------- #

_RL_BUCKETS = ("requests", "tokens", "input-tokens", "output-tokens")


@dataclass
class RateLimitSnapshot:
    buckets: dict[str, dict[str, Any]] = field(default_factory=dict)
    retry_after: Optional[float] = None

    @classmethod
    def from_headers(cls, headers: Any) -> "RateLimitSnapshot":
        b: dict[str, dict[str, Any]] = {}
        for name in _RL_BUCKETS:
            lim = headers.get(f"anthropic-ratelimit-{name}-limit")
            if lim is None:
                continue
            rem = headers.get(f"anthropic-ratelimit-{name}-remaining")
            b[name] = {"limit": int(lim),
                       "remaining": int(rem) if rem is not None else None,
                       "reset": headers.get(f"anthropic-ratelimit-{name}-reset")}
        ra = headers.get("retry-after")
        return cls(b, float(ra) if ra not in (None, "") else None)

    def used_pct(self, bucket: str) -> Optional[float]:
        x = self.buckets.get(bucket)
        if not x or x["remaining"] is None or not x["limit"]:
            return None
        return round(100 * (1 - x["remaining"] / x["limit"]), 2)

    def tightest(self) -> Optional[tuple[str, float]]:
        """The bucket closest to exhaustion -> (name, used %)."""
        pcts = [(n, self.used_pct(n)) for n in self.buckets]
        pcts = [p for p in pcts if p[1] is not None]
        return max(pcts, key=lambda p: p[1]) if pcts else None

    def rows(self) -> list[tuple]:
        return [(n, v["limit"], v["remaining"], self.used_pct(n), v["reset"])
                for n, v in self.buckets.items()]


# --------------------------------------------------------------------------- #
# 4. Middleware: one record per HTTP attempt
# --------------------------------------------------------------------------- #

@dataclass
class Attempt:
    n: int
    method: str
    path: str
    status: Optional[int]
    request_id: Optional[str]
    retry_after: Optional[str]
    latency_s: float
    requests_remaining: Optional[str]
    error: Optional[str] = None
    at_s: float = 0.0          # start time, seconds after the first attempt


class AttemptLog(Middleware):
    """Records each attempt the SDK makes (the chain runs once per attempt,
    inside the retry loop). Logs no secrets and no bodies."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter):
        self.attempts: list[Attempt] = []
        self._clock = clock
        self._t_first: Optional[float] = None

    def handle(self, request, call_next):
        n = len(self.attempts) + 1
        t0 = self._clock()
        if self._t_first is None:
            self._t_first = t0
        at = round(t0 - self._t_first, 3)
        try:
            resp = call_next(request)
        except Exception as e:  # connection failures have no response
            self.attempts.append(Attempt(n, request.method.upper(), _path(request.url), None,
                                         None, None, round(self._clock() - t0, 3), None,
                                         type(e).__name__, at))
            raise
        h = resp.headers
        self.attempts.append(Attempt(
            n, request.method.upper(), _path(request.url), resp.status_code,
            h.get("request-id"), h.get("retry-after-ms") or h.get("retry-after"),
            round(self._clock() - t0, 3), h.get("anthropic-ratelimit-requests-remaining"), None, at))
        return resp

    def reset(self) -> None:
        self.attempts.clear()
        self._t_first = None

    def rows(self) -> list[tuple]:
        """(n, status-or-error, request_id, retry_after, started_at_s, latency_s)"""
        return [(a.n, a.status or a.error, a.request_id, a.retry_after, a.at_s, a.latency_s)
                for a in self.attempts]


def _path(url: Any) -> str:
    from urllib.parse import urlsplit
    s = str(url)
    return urlsplit(s).path if "://" in s else s


# --------------------------------------------------------------------------- #
# 5. Refusals
# --------------------------------------------------------------------------- #

def refusal_info(msg: Any) -> Optional[dict]:
    """None if not a refusal; else {category, explanation, served_by, fallback_ran}."""
    if getattr(msg, "stop_reason", None) != "refusal":
        return None
    sd = getattr(msg, "stop_details", None)
    iters = getattr(getattr(msg, "usage", None), "iterations", None) or []
    return {"category": getattr(sd, "category", None),
            "explanation": getattr(sd, "explanation", None),
            "served_by": getattr(msg, "model", None),
            "fallback_ran": any(getattr(i, "type", "") == "fallback_message" for i in iters)}


# --------------------------------------------------------------------------- #
# 6. ResilientCaller
# --------------------------------------------------------------------------- #

class CallFailed(Exception):
    def __init__(self, verdict: ErrorVerdict, attempts: list[Attempt]):
        super().__init__(str(verdict))
        self.verdict, self.attempts = verdict, attempts


@dataclass
class CallReport:
    message: Any
    attempts: list[Attempt]
    models_tried: list[str]
    served_by: Optional[str]
    refusal: Optional[dict]
    ratelimit: Optional[RateLimitSnapshot]
    elapsed_s: float

    @property
    def ok(self) -> bool:
        return self.message is not None and self.refusal is None

    def summary(self) -> str:
        return (f"ok={self.ok} served_by={self.served_by} models_tried={self.models_tried} "
                f"attempts={len(self.attempts)} statuses={[a.status or a.error for a in self.attempts]} "
                f"refusal={self.refusal and self.refusal['category']} elapsed={self.elapsed_s:.2f}s")


class ResilientCaller:
    """One Messages call with: SDK retries (no extra loop), an explicit timeout,
    per-attempt logging, rate-limit snapshot, and an optional *client-side*
    refusal fallback (the floor pattern; prefer server-side ``fallbacks`` or the
    SDK's BetaRefusalFallbackMiddleware where available).

    Errors are never retried here a second time: the SDK already did. A failure
    raises ``CallFailed`` carrying the verdict and the attempt log.
    """

    def __init__(self, client: anthropic.Anthropic, *, max_retries: int = 2,
                 timeout: float = 60.0, refusal_fallbacks: tuple[str, ...] = ()):
        self.log = AttemptLog()
        self.client = client.with_options(max_retries=max_retries, timeout=timeout,
                                          middleware=[self.log])
        self.refusal_fallbacks = tuple(refusal_fallbacks)

    def create(self, **params) -> CallReport:
        self.log.reset()
        t0 = time.perf_counter()
        models = [params["model"], *self.refusal_fallbacks]
        tried: list[str] = []
        msg = rl = info = None
        for model in models:
            tried.append(model)
            try:
                raw = self.client.messages.with_raw_response.create(**{**params, "model": model})
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                raise CallFailed(classify_error(e), list(self.log.attempts)) from e
            msg, rl = raw.parse(), RateLimitSnapshot.from_headers(raw.headers)
            info = refusal_info(msg)
            if info is None:            # done (any non-refusal stop is the caller's job)
                break
            # refusal: re-send the same conversation on the next model, unchanged
        return CallReport(msg, list(self.log.attempts), tried,
                          getattr(msg, "model", None), info, rl,
                          time.perf_counter() - t0)


# --------------------------------------------------------------------------- #
# 7. Surface differences (API level). Source: platform docs, Dec 2026.
# --------------------------------------------------------------------------- #

SURFACES: dict[str, dict[str, Any]] = {
    "claude_api": {
        "operator": "Anthropic", "python_client": "Anthropic",
        "auth": "API key / OAuth profile / WIF", "model_id": "{model}",
        "batches": True, "files_api": True, "models_api": True,
        "server_fallbacks": True, "inference_geo": True},
    "claude_platform_aws": {
        "operator": "Anthropic", "python_client": "AnthropicAWS",
        "auth": "AWS SigV4 (IAM)", "model_id": "{model}",
        "batches": True, "files_api": True, "models_api": True,
        "server_fallbacks": None,  # not documented: use the SDK middleware
        "inference_geo": True},
    "google_cloud_anthropic": {
        "operator": "Anthropic", "python_client": "AnthropicGoogleCloud",
        "auth": "Google credentials (IAM)", "model_id": "{model}",
        "batches": True, "files_api": True, "models_api": True,  # follows the Claude API column
        "server_fallbacks": True, "inference_geo": True},
    "bedrock": {
        "operator": "AWS", "python_client": "AnthropicBedrockMantle",
        "auth": "AWS credentials (IAM)", "model_id": "anthropic.{model}",
        "batches": False, "files_api": False, "models_api": False,
        "server_fallbacks": False, "inference_geo": False},
    "vertex": {
        "operator": "Google", "python_client": "AnthropicVertex",
        "auth": "Google credentials (IAM)", "model_id": "{model}  (older dated IDs use '@', e.g. claude-opus-4-1@20250805)",
        "batches": False, "files_api": False, "models_api": False,
        "server_fallbacks": False, "inference_geo": False},
    "foundry": {
        "operator": "Microsoft", "python_client": "AnthropicFoundry",
        "auth": "Azure key / Entra ID", "model_id": "{deployment}  (fast mode = separate '-fast' deployment)",
        "batches": False, "files_api": "Anthropic-hosted deployments only", "models_api": False,
        "server_fallbacks": False, "inference_geo": False},
}


def model_id_for(surface: str, model: str) -> str:
    """Translate a first-party model ID for a surface (Foundry: deployment name)."""
    if surface == "bedrock":
        return f"anthropic.{model}"
    return model  # bare first-party ID (Foundry: name your deployment the same)


def refusal_fallback_mechanism(surface: str) -> str:
    sf = SURFACES[surface]["server_fallbacks"]
    if sf:
        return "server-side `fallbacks` (beta server-side-fallback-2026-07-01)"
    return "SDK BetaRefusalFallbackMiddleware (client-side) or your own retry"


# --------------------------------------------------------------------------- #
# self-test (offline, no network, no key)
# --------------------------------------------------------------------------- #

def _mock_client(handler, max_retries=2):
    import httpx2
    return anthropic.Anthropic(api_key="test-key",
                               http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
                               max_retries=max_retries)


def _err(status, etype, code=None, headers=None):
    import httpx2
    err = {"type": etype, "message": "mock"}
    if code:
        err["details"] = {"error_code": code}
    h = {"request-id": f"req_mock_{status}", "retry-after-ms": "1", **(headers or {})}
    return httpx2.Response(status, headers=h, json={"type": "error", "error": err})


def _ok(model="claude-haiku-5-5", stop="end_turn", text="ok", stop_details=None):
    import httpx2
    body = {"id": "msg_mock", "type": "message", "role": "assistant", "model": model,
            "content": [] if stop == "refusal" else [{"type": "text", "text": text}],
            "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 5, "output_tokens": 1}}
    if stop_details:
        body["stop_details"] = stop_details
    return httpx2.Response(200, headers={"request-id": "req_mock_ok",
                                         "anthropic-ratelimit-requests-limit": "100",
                                         "anthropic-ratelimit-requests-remaining": "75",
                                         "anthropic-ratelimit-requests-reset": "2026-12-21T00:00:00Z"},
                           json=body)


def self_test() -> str:
    P = dict(model="claude-haiku-5-5", max_tokens=5, messages=[{"role": "user", "content": "hi"}])

    # taxonomy on real SDK exceptions
    for status, etype, code, kind, retry in [
        (400, "invalid_request_error", None, "invalid_request", False),
        (401, "authentication_error", None, "authentication", False),
        (404, "not_found_error", None, "not_found", False),
        (413, "request_too_large", None, "too_large", False),
        (429, "rate_limit_error", None, "rate_limit", True),
        (429, "rate_limit_error", "enforced_spend_limit_reached", "spend_cap", False),
        (500, "api_error", None, "server", True),
        (529, "overloaded_error", None, "overloaded", True),
    ]:
        c = _mock_client(lambda r, s=status, t=etype, k=code: _err(s, t, k), max_retries=0)
        try:
            c.messages.create(**P)
            raise AssertionError("expected error")
        except anthropic.APIStatusError as e:
            v = classify_error(e)
            assert (v.kind, v.retryable) == (kind, retry), (status, v)
            assert v.request_id == f"req_mock_{status}"

    # SDK retries 529 twice then succeeds: 3 attempts logged
    seq = iter([_err(529, "overloaded_error"), _err(529, "overloaded_error"), _ok()])
    rc = ResilientCaller(_mock_client(lambda r: next(seq)), max_retries=2, timeout=5)
    rep = rc.create(**P)
    assert rep.ok and [a.status for a in rep.attempts] == [529, 529, 200], rep.summary()
    assert rep.ratelimit.used_pct("requests") == 25.0

    # 400 is not retried: 1 attempt, CallFailed
    rc = ResilientCaller(_mock_client(lambda r: _err(400, "invalid_request_error")), max_retries=2)
    try:
        rc.create(**P)
        raise AssertionError("expected CallFailed")
    except CallFailed as f:
        assert f.verdict.kind == "invalid_request" and len(f.attempts) == 1

    # refusal -> client-side fallback to the next model
    def refuse_then_ok(req):
        import json as _j
        model = _j.loads(req.content)["model"]
        if model == "model-a":
            return _ok(model, "refusal", stop_details={"type": "refusal", "category": "cyber",
                                                         "explanation": "mock"})
        return _ok(model, text="fine")
    rc = ResilientCaller(_mock_client(refuse_then_ok), refusal_fallbacks=("model-b",))
    rep = rc.create(**{**P, "model": "model-a"})
    assert rep.ok and rep.models_tried == ["model-a", "model-b"] and rep.served_by == "model-b"

    # backoff and surfaces
    assert sdk_backoff(0) == (0.375, 0.5) and sdk_backoff(10)[1] == 8.0 and sdk_backoff(1, 3.0) == (3.0, 3.0)
    assert model_id_for("bedrock", "claude-opus-5-5") == "anthropic.claude-opus-5-5"
    assert model_id_for("claude_platform_aws", "claude-opus-5-5") == "claude-opus-5-5"
    return "resilient_client self_test: OK"


if __name__ == "__main__":
    print(self_test())
