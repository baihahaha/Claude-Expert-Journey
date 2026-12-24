"""testing.py - M01.9 test doubles for code that calls the Claude API.

Two kinds of double, both plugged in at the HTTP transport, so everything above it
(typed errors, retries, middleware, streaming parser) is the real SDK:

* **Fakes** (``fake_client``, ``error_response``, ``message_response``): you write
  the server's answer by hand. For failure modes you can't (or shouldn't) trigger
  live: 529, spend cap, refusals, timeouts.
* **Recordings** (``recorded_client``): a real exchange captured once to a JSON
  *cassette*, then replayed offline, deterministically, for free. Replay also
  checks that the request your code sends has not drifted from the recording.

Cassettes store only the request method/path/body and an allow-list of response
headers. Request headers (``x-api-key``, ``authorization``) are never written.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Union

import anthropic
import httpx2

# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

def error_response(status: int, error_type: str, error_code: Optional[str] = None,
                   headers: Optional[dict] = None) -> httpx2.Response:
    err: dict[str, Any] = {"type": error_type, "message": f"fake {error_type}"}
    if error_code:
        err["details"] = {"error_code": error_code}
    rid = f"req_fake_{status}"
    return httpx2.Response(status, headers={"request-id": rid, **(headers or {})},
                           json={"type": "error", "error": err, "request_id": rid})


def message_response(text: str = "ok", *, model: str = "claude-haiku-5-5",
                     stop_reason: str = "end_turn", content: Optional[list] = None,
                     stop_details: Optional[dict] = None, input_tokens: int = 10,
                     output_tokens: int = 2, headers: Optional[dict] = None) -> httpx2.Response:
    if content is None:
        content = [] if stop_reason == "refusal" else [{"type": "text", "text": text}]
    body: dict[str, Any] = {
        "id": "msg_fake", "type": "message", "role": "assistant", "model": model,
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens}}
    if stop_details:
        body["stop_details"] = stop_details
    return httpx2.Response(200, headers={"request-id": "req_fake_ok", **(headers or {})}, json=body)


Handler = Callable[[httpx2.Request], httpx2.Response]


def fake_client(responses: Union[Handler, Iterable[httpx2.Response]], *,
                max_retries: int = 0, **kwargs) -> anthropic.Anthropic:
    """Client whose 'server' is a handler function or a fixed sequence of responses.

    ``max_retries`` defaults to 0 so a test sees exactly what it scripted; pass a
    higher value to exercise the SDK's retry engine.
    """
    if callable(responses):
        handler = responses
    else:
        it = iter(responses)

        def handler(request: httpx2.Request) -> httpx2.Response:
            try:
                return next(it)
            except StopIteration:
                raise AssertionError(f"fake_client: unscripted request {request.method} {request.url.path}")
    return anthropic.Anthropic(api_key="sk-ant-fake", max_retries=max_retries,
                               http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
                               **kwargs)


# --------------------------------------------------------------------------- #
# Record / replay
# --------------------------------------------------------------------------- #

KEEP_RESPONSE_HEADERS = ("content-type", "request-id", "retry-after", "retry-after-ms",
                         "x-should-retry")
KEEP_RESPONSE_PREFIXES = ("anthropic-ratelimit-",)
_DROP_ON_REPLAY = ("content-encoding", "content-length", "transfer-encoding")


class CassetteMismatch(AssertionError):
    """The request sent during replay differs from the recorded one.

    The SDK wraps any transport exception in ``anthropic.APIConnectionError``, so
    callers see a "connection error"; use ``drift_of(exc)`` to get this back.
    """


def drift_of(exc: BaseException) -> Optional[CassetteMismatch]:
    """The CassetteMismatch behind an SDK exception, if that is what it was."""
    seen = exc
    while seen is not None:
        if isinstance(seen, CassetteMismatch):
            return seen
        seen = seen.__cause__ or seen.__context__
    return None


def _request_record(request: httpx2.Request) -> dict:
    raw = request.content or b""
    try:
        body: Any = json.loads(raw) if raw else None
    except ValueError:
        body = raw.decode("utf-8", "replace")
    return {"method": request.method, "path": request.url.path, "body": body}


def _keep(name: str) -> bool:
    n = name.lower()
    return n in KEEP_RESPONSE_HEADERS or n.startswith(KEEP_RESPONSE_PREFIXES)


class RecordingTransport(httpx2.BaseTransport):
    """Forwards to the real API and appends each exchange to a cassette file."""

    def __init__(self, path: Union[str, Path], inner: Optional[httpx2.BaseTransport] = None):
        self.path = Path(path)
        self.inner = inner or httpx2.HTTPTransport()
        self.exchanges: list[dict] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        resp = self.inner.handle_request(request)
        content = resp.read()                       # decoded bytes
        ctype = resp.headers.get("content-type", "")
        rec_body: Any
        if "json" in ctype:
            rec_body = {"json": json.loads(content)}
        else:                                       # e.g. text/event-stream
            rec_body = {"text": content.decode("utf-8")}
        self.exchanges.append({
            "request": _request_record(request),
            "response": {"status": resp.status_code,
                         "headers": {k: v for k, v in resp.headers.items() if _keep(k)},
                         **rec_body}})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"version": 1, "exchanges": self.exchanges}, indent=1))
        headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in _DROP_ON_REPLAY]
        return httpx2.Response(resp.status_code, headers=headers, content=content)


class ReplayTransport(httpx2.BaseTransport):
    """Serves a cassette in order. ``strict`` compares method, path and body."""

    def __init__(self, path: Union[str, Path], strict: bool = True,
                 ignore_body_keys: Iterable[str] = ()):
        data = json.loads(Path(path).read_text())
        self.exchanges = data["exchanges"]
        self.strict = strict
        self.ignore = set(ignore_body_keys)
        self.served = 0

    def _norm(self, body: Any) -> Any:
        if isinstance(body, dict):
            return {k: v for k, v in body.items() if k not in self.ignore}
        return body

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.served >= len(self.exchanges):
            raise CassetteMismatch(f"cassette exhausted after {self.served} exchanges "
                                   f"(unexpected {request.method} {request.url.path})")
        ex = self.exchanges[self.served]
        self.served += 1
        if self.strict:
            got, want = _request_record(request), ex["request"]
            for key in ("method", "path"):
                if got[key] != want[key]:
                    raise CassetteMismatch(f"{key}: sent {got[key]!r}, recorded {want[key]!r}")
            if self._norm(got["body"]) != self._norm(want["body"]):
                diff = sorted(k for k in set(got["body"] or {}) | set(want["body"] or {})
                              if (got["body"] or {}).get(k) != (want["body"] or {}).get(k))
                raise CassetteMismatch(f"request body drifted from recording; differing keys: {diff}")
        r = ex["response"]
        if "json" in r:
            return httpx2.Response(r["status"], headers=r["headers"], json=r["json"])
        return httpx2.Response(r["status"], headers=r["headers"], content=r["text"].encode())


def recorded_client(path: Union[str, Path], mode: str = "auto", *, strict: bool = True,
                    max_retries: int = 0, **kwargs) -> anthropic.Anthropic:
    """mode: 'replay' (offline, needs the file), 'record' (live, overwrites),
    'auto' (replay if the cassette exists, else record)."""
    path = Path(path)
    if mode == "auto":
        mode = "replay" if path.exists() else "record"
    if mode == "replay":
        transport: httpx2.BaseTransport = ReplayTransport(path, strict=strict)
        kwargs.setdefault("api_key", "sk-ant-replay")       # no real credential needed
    elif mode == "record":
        transport = RecordingTransport(path)
    else:
        raise ValueError(f"mode must be auto/replay/record, not {mode!r}")
    return anthropic.Anthropic(max_retries=max_retries,
                               http_client=httpx2.Client(transport=transport), **kwargs)


def cassette_summary(path: Union[str, Path]) -> list[tuple]:
    data = json.loads(Path(path).read_text())
    out = []
    for ex in data["exchanges"]:
        req, resp = ex["request"], ex["response"]
        kind = "json" if "json" in resp else "stream"
        out.append((req["method"], req["path"], (req["body"] or {}).get("model"),
                    resp["status"], kind, resp["headers"].get("request-id")))
    return out


def self_test() -> str:
    import tempfile
    c = fake_client([error_response(529, "overloaded_error", headers={"retry-after-ms": "1"}),
                     message_response("hi")], max_retries=1)
    m = c.messages.create(model="m", max_tokens=5, messages=[{"role": "user", "content": "x"}])
    assert m.content[0].text == "hi"

    # replay a hand-made cassette, then detect drift
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "c.json"
        body = {"model": "m", "max_tokens": 5, "messages": [{"role": "user", "content": "x"}]}
        p.write_text(json.dumps({"version": 1, "exchanges": [{
            "request": {"method": "POST", "path": "/v1/messages", "body": body},
            "response": {"status": 200, "headers": {"request-id": "req_rec"},
                         "json": json.loads(message_response("recorded").content)}}]}))
        r = recorded_client(p, "replay").messages.create(**body)
        assert r.content[0].text == "recorded" and r._request_id == "req_rec"
        try:
            recorded_client(p, "replay").messages.create(**{**body, "max_tokens": 6})
            raise AssertionError("drift not detected")
        except anthropic.APIConnectionError as e:     # how the SDK surfaces it
            assert "max_tokens" in str(drift_of(e))
    return "testing self_test: OK"


if __name__ == "__main__":
    print(self_test())
