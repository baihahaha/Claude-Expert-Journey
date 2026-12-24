"""Layer 2: real API responses, recorded once, replayed offline and deterministically."""
import anthropic
import pytest
from record_fixtures import REQUESTS, STREAM

from claudekit.completion_classifier import Status, classify
from claudekit.resilient_client import classify_error
from claudekit.stream_session import record_events
from claudekit.testing import drift_of


def test_message_ok(cassette):
    msg = cassette("message_ok").messages.create(**REQUESTS["message_ok"])
    r = classify(msg)
    assert r.status is Status.COMPLETE and "catalog" in r.text.lower()
    assert msg._request_id.startswith("req_")


def test_truncation_is_detected(cassette):
    msg = cassette("truncated").messages.create(**REQUESTS["truncated"])
    assert classify(msg).status is Status.TRUNCATED


def test_tool_use_turn(cassette):
    msg = cassette("tool_use").messages.create(**REQUESTS["tool_use"])
    calls = [b for b in msg.content if b.type == "tool_use"]
    assert msg.stop_reason == "tool_use" and calls[0].name == "get_row_count"
    assert "orders" in calls[0].input["table"]


def test_not_found_is_callers_fault(cassette):
    with pytest.raises(anthropic.NotFoundError) as ei:
        cassette("not_found").messages.create(**REQUESTS["not_found"])
    v = classify_error(ei.value)
    assert v.kind == "not_found" and not v.retryable and v.request_id


def test_stream_replays_through_real_sse_parser(cassette):
    with cassette("stream_ok").messages.stream(**STREAM) as s:
        text = "".join(s.text_stream)
        final = s.get_final_message()
    assert final.stop_reason == "end_turn" and len(text) > 20


def test_stream_event_grammar(cassette):
    raw = cassette("stream_ok").messages.create(**STREAM, stream=True)
    stats = record_events(raw)
    assert stats.stop_reason == "end_turn" and stats.unknown == []


def test_request_drift_is_caught(cassette):
    drifted = {**REQUESTS["message_ok"], "max_tokens": 999}
    with pytest.raises(anthropic.APIConnectionError) as ei:
        cassette("message_ok").messages.create(**drifted)
    assert "max_tokens" in str(drift_of(ei.value))
