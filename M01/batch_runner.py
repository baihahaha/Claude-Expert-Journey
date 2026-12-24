"""batch_runner.py: M01.7 toolkit module.

A production wrapper around the Message Batches API:

    build_requests()   item keys -> valid custom_ids, local validation of what the
                       API would only reject at the END of the batch
    chunk()            respect 100,000 requests / 256 MB per batch
    preflight()        one synchronous dry run of a request shape
    submit() / wait()  create and poll, with a JSON manifest so a job is resumable
    classify()         sort results: succeeded / needs review / retryable / failed
    resubmission()     build the retry batch for the retryable custom_ids only
    latest_submit_interval()   submission cadence that still meets an SLA
    batch_cost()       standard vs batch price for the same usage

The pure functions run offline (self_test()); only preflight/submit/wait/fetch
call the API.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

# ---------------------------------------------------------------------------
# Documented limits
# ---------------------------------------------------------------------------
CUSTOM_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
MAX_REQUESTS = 100_000
MAX_BYTES = 256 * 1024 * 1024
MAX_PROCESSING_HOURS = 24          # requests not done by then come back `expired`
RESULTS_RETENTION_DAYS = 29        # counted from created_at, not ended_at
UNSUPPORTED_PARAMS = {"stream", "speed", "fallbacks"}   # + max_tokens: 0, async tools

# Error types that will fail again if resubmitted unchanged
PERMANENT_ERRORS = {"invalid_request_error", "not_found_error", "authentication_error",
                    "permission_error", "request_too_large"}


class BatchValidationError(ValueError):
    pass


# ---------------------------------------------------------------------------
# 1. Building requests
# ---------------------------------------------------------------------------
def safe_custom_id(key: str) -> str:
    """Turn any business key into a valid, stable custom_id.

    Valid keys are kept as they are. Anything else is sanitised and suffixed with a
    short hash of the original key, so two different keys never collide.
    """
    if CUSTOM_ID_RE.match(key):
        return key
    digest = hashlib.sha1(key.encode()).hexdigest()[:10]
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", key).strip("-")[: 64 - 11] or "item"
    return f"{stem}-{digest}"


def check_params(params: Mapping[str, Any]) -> list:
    """Problems the API would report only when the whole batch has ended."""
    problems = [f"`{p}` is not supported in batch requests" for p in UNSUPPORTED_PARAMS if p in params]
    if params.get("max_tokens", 1) < 1:
        problems.append("max_tokens must be >= 1 in a batch (no cache pre-warming)")
    for tool in params.get("tools") or []:
        if isinstance(tool, Mapping) and str(tool.get("type", "")).startswith("wait_"):
            problems.append("async tools are not available in batch requests")
    return problems


def build_requests(items: Mapping[str, Mapping[str, Any]]) -> tuple[list, dict]:
    """items: {business_key: params}.  Returns (requests, custom_id -> business_key)."""
    requests, id_map, errors = [], {}, []
    for key, params in items.items():
        cid = safe_custom_id(key)
        if cid in id_map:
            errors.append(f"{key!r} and {id_map[cid]!r} map to the same custom_id {cid!r}")
        errors += [f"{key}: {p}" for p in check_params(params)]
        id_map[cid] = key
        requests.append({"custom_id": cid, "params": dict(params)})
    if errors:
        raise BatchValidationError("; ".join(errors))
    return requests, id_map


def chunk(requests: list, max_requests: int = MAX_REQUESTS, max_bytes: int = MAX_BYTES) -> list:
    """Split requests into batches under both limits (size measured as JSON)."""
    batches, current, size = [], [], 0
    for r in requests:
        n = len(json.dumps(r, separators=(",", ":")).encode())
        if n > max_bytes:
            raise BatchValidationError(f"request {r['custom_id']} alone exceeds {max_bytes} bytes")
        if current and (len(current) >= max_requests or size + n > max_bytes):
            batches.append(current)
            current, size = [], 0
        current.append(r)
        size += n
    if current:
        batches.append(current)
    return batches


# ---------------------------------------------------------------------------
# 2. API calls
# ---------------------------------------------------------------------------
def preflight(client, params: Mapping[str, Any], max_tokens: Optional[int] = None):
    """Send one request shape synchronously, so shape errors surface in seconds,
    not when a 24-hour batch ends. Returns the Message."""
    p = dict(params)
    if max_tokens is not None:
        p["max_tokens"] = max_tokens
    return client.messages.create(**p)


@dataclass
class Manifest:
    """What you must persist to resume a batch job after your process dies."""
    path: Path
    id_map: dict = field(default_factory=dict)        # custom_id -> business key
    batches: list = field(default_factory=list)       # [{"id":..., "custom_ids":[...], "round":n}]

    def save(self) -> None:
        self.path.write_text(json.dumps({"id_map": self.id_map, "batches": self.batches}, indent=1))

    @classmethod
    def load(cls, path) -> "Manifest":
        path = Path(path)
        d = json.loads(path.read_text())
        return cls(path, d["id_map"], d["batches"])


def submit(client, requests: list, manifest: Optional[Manifest] = None, round_no: int = 0) -> list:
    """Create one batch per chunk. Returns batch ids (and records them in the manifest)."""
    ids = []
    for part in chunk(requests):
        b = client.messages.batches.create(requests=part)
        ids.append(b.id)
        if manifest is not None:
            manifest.batches.append({"id": b.id, "round": round_no,
                                     "custom_ids": [r["custom_id"] for r in part]})
            manifest.save()
    return ids


def wait(client, batch_id: str, poll_s: float = 30, timeout_s: Optional[float] = None,
         on_poll: Optional[Callable] = None):
    """Poll until processing_status == 'ended'. Returns the final batch object."""
    start = time.monotonic()
    while True:
        b = client.messages.batches.retrieve(batch_id)
        if on_poll:
            on_poll(b)
        if b.processing_status == "ended":
            return b
        if timeout_s is not None and time.monotonic() - start > timeout_s:
            raise TimeoutError(f"{batch_id} still {b.processing_status}; resume later with wait()")
        time.sleep(poll_s)


def fetch(client, batch_id: str) -> Iterable:
    """Stream results (any order). Key them by custom_id, never by position."""
    return client.messages.batches.results(batch_id)


# ---------------------------------------------------------------------------
# 3. Classifying results
# ---------------------------------------------------------------------------
def _get(obj, name, default=None):
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass
class Outcome:
    succeeded: dict = field(default_factory=dict)      # custom_id -> Message, ready to use
    review: dict = field(default_factory=dict)         # custom_id -> reason (200 but not done)
    retryable: dict = field(default_factory=dict)      # custom_id -> reason (resubmit as is)
    failed: dict = field(default_factory=dict)         # custom_id -> reason (fix first)

    def summary(self) -> dict:
        return {k: len(getattr(self, k)) for k in ("succeeded", "review", "retryable", "failed")}


def classify(results: Iterable) -> Outcome:
    """Sort batch results into four buckets.

    * succeeded  - type succeeded and stop_reason end_turn / stop_sequence
    * review     - type succeeded but not usable as is: max_tokens (truncated),
                   refusal, tool_use (Claude wants a client tool: needs another
                   round), pause_turn (server loop paused: continue it)
    * retryable  - errored with a transient error, expired, or canceled (not billed)
    * failed     - errored with a request error: resubmitting unchanged fails again
    """
    out = Outcome()
    for r in results:
        cid = _get(r, "custom_id")
        res = _get(r, "result")
        kind = _get(res, "type")
        if kind == "succeeded":
            msg = _get(res, "message")
            stop = _get(msg, "stop_reason")
            if stop in ("end_turn", "stop_sequence"):
                out.succeeded[cid] = msg
            else:
                out.review[cid] = stop
        elif kind == "errored":
            err = _get(_get(res, "error"), "error")
            etype = _get(err, "type")
            reason = f"{etype}: {_get(err, 'message')}"
            (out.failed if etype in PERMANENT_ERRORS else out.retryable)[cid] = reason
        elif kind in ("expired", "canceled"):
            out.retryable[cid] = kind
        else:                                   # unknown future result type: don't drop it
            out.review[cid] = f"unknown result type {kind!r}"
    return out


def resubmission(outcome: Outcome, requests: list) -> list:
    """The requests to send again: only the retryable custom_ids, params unchanged."""
    by_id = {r["custom_id"]: r for r in requests}
    return [copy.deepcopy(by_id[c]) for c in outcome.retryable if c in by_id]


# ---------------------------------------------------------------------------
# 4. Planning: SLA and cost
# ---------------------------------------------------------------------------
def latest_submit_interval(sla_hours: float, retry_rounds: int = 0,
                           processing_hours: float = MAX_PROCESSING_HOURS) -> Optional[float]:
    """Longest gap allowed between batch submissions so that every item still
    meets its SLA in the worst case.

    An item arriving just after a submission waits one interval, then each round
    (first try + retry_rounds) can take up to `processing_hours`.
    Returns None when batching cannot guarantee the SLA (use the synchronous API).
    """
    budget = sla_hours - processing_hours * (1 + retry_rounds)
    return budget if budget > 0 else None


def batch_cost(usages: Iterable, input_price: float, output_price: float) -> dict:
    """Standard vs batch cost (USD) for the same usage. Prices per million tokens.
    Cache pricing is ignored here (M01.4 covers it); the 50% applies to all tokens."""
    tin = tout = 0
    for u in usages:
        tin += (_get(u, "input_tokens") or 0) + (_get(u, "cache_creation_input_tokens") or 0) \
               + (_get(u, "cache_read_input_tokens") or 0)
        tout += _get(u, "output_tokens") or 0
    standard = (tin * input_price + tout * output_price) / 1e6
    return {"input_tokens": tin, "output_tokens": tout,
            "standard_usd": round(standard, 6), "batch_usd": round(standard / 2, 6),
            "saved_usd": round(standard / 2, 6)}


# ---------------------------------------------------------------------------
# Offline tests
# ---------------------------------------------------------------------------
def self_test() -> None:
    base = {"model": "m", "max_tokens": 64, "messages": [{"role": "user", "content": "x"}]}

    # custom ids
    assert safe_custom_id("order-123") == "order-123"
    sid = safe_custom_id("s3://lake/sales/2026/12/part 0001.parquet")
    assert CUSTOM_ID_RE.match(sid) and sid != safe_custom_id("s3://lake/sales/2026/12/part 0002.parquet")
    assert CUSTOM_ID_RE.match(safe_custom_id("x" * 200))

    # validation
    reqs, id_map = build_requests({"a": base, "b/c": base})
    assert [r["custom_id"] for r in reqs][0] == "a" and id_map[reqs[1]["custom_id"]] == "b/c"
    for bad in ({**base, "stream": True}, {**base, "speed": "fast"}, {**base, "max_tokens": 0},
                {**base, "tools": [{"type": "wait_20261101", "name": "wait"}]}):
        try:
            build_requests({"k": bad}); raise AssertionError("should fail")
        except BatchValidationError:
            pass

    # chunking
    many = [{"custom_id": f"r{i}", "params": base} for i in range(25)]
    assert [len(c) for c in chunk(many, max_requests=10)] == [10, 10, 5]
    one = len(json.dumps(many[0], separators=(",", ":")).encode())
    assert all(len(c) <= 3 for c in chunk(many, max_bytes=one * 3))

    # classification
    def ok(cid, stop):
        return {"custom_id": cid, "result": {"type": "succeeded", "message": {"stop_reason": stop}}}
    def err(cid, etype):
        return {"custom_id": cid, "result": {"type": "errored", "error": {"error": {"type": etype, "message": "m"}}}}
    results = [ok("a", "end_turn"), ok("b", "max_tokens"), ok("c", "tool_use"), ok("d", "refusal"),
               err("e", "overloaded_error"), err("f", "invalid_request_error"),
               {"custom_id": "g", "result": {"type": "expired"}},
               {"custom_id": "h", "result": {"type": "canceled"}},
               {"custom_id": "i", "result": {"type": "something_new"}}]
    o = classify(results)
    assert o.summary() == {"succeeded": 1, "review": 4, "retryable": 3, "failed": 1}, o.summary()
    assert set(o.retryable) == {"e", "g", "h"} and set(o.failed) == {"f"}
    again = resubmission(o, [{"custom_id": c, "params": base} for c in "abcdefghi"])
    assert [r["custom_id"] for r in again] == ["e", "g", "h"]

    # planning
    assert latest_submit_interval(36) == 12
    assert latest_submit_interval(48, retry_rounds=1) is None
    assert latest_submit_interval(60, retry_rounds=1) == 12
    assert latest_submit_interval(8) is None
    c = batch_cost([{"input_tokens": 1_000_000, "output_tokens": 200_000}], 0.10, 0.50)
    assert c["standard_usd"] == 0.2 and c["batch_usd"] == 0.1
    print("batch_runner self_test: all checks passed")


if __name__ == "__main__":
    self_test()
