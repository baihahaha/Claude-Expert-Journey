"""Layer 1: pure logic against hand-written fakes (no network, no key)."""
import anthropic
import pytest

from claudekit.completion_classifier import Status, classify
from claudekit.resilient_client import ResilientCaller, classify_error
from claudekit.testing import error_response, fake_client, message_response
from claudekit.token_budget import UsageRecord, price

P = dict(model="claude-haiku-5-5", max_tokens=5, messages=[{"role": "user", "content": "x"}])


@pytest.mark.parametrize("stop, status", [("end_turn", Status.COMPLETE),
                                          ("max_tokens", Status.TRUNCATED),
                                          ("refusal", Status.REFUSED)])
def test_classify_stop_reasons(stop, status):
    msg = fake_client([message_response("some text", stop_reason=stop)]).messages.create(**P)
    assert classify(msg).status is status


@pytest.mark.parametrize("status, etype, code, kind, retryable", [
    (400, "invalid_request_error", None, "invalid_request", False),
    (429, "rate_limit_error", None, "rate_limit", True),
    (429, "rate_limit_error", "enforced_spend_limit_reached", "spend_cap", False),
    (529, "overloaded_error", None, "overloaded", True),
])
def test_error_taxonomy(status, etype, code, kind, retryable):
    with pytest.raises(anthropic.APIStatusError) as ei:
        fake_client([error_response(status, etype, code)]).messages.create(**P)
    v = classify_error(ei.value)
    assert (v.kind, v.retryable) == (kind, retryable)


def test_sdk_retries_overload_then_succeeds():
    c = fake_client([error_response(529, "overloaded_error", headers={"retry-after-ms": "1"}),
                     message_response("ok")], max_retries=1)
    rep = ResilientCaller(c, max_retries=1).create(**P)
    assert rep.ok and [a.status for a in rep.attempts] == [529, 200]


def _usage(prompt, output):
    return UsageRecord(model="claude-haiku-5-5", input_uncached=prompt, cache_write_5m=0,
                       cache_write_1h=0, cache_read=0, output=output, thinking=None)


def test_price_haiku_standard_tier():
    c = price(_usage(50_000, 1_000_000))          # $0.10 in / $0.50 out per MTok
    assert c.tier == "standard" and round(c.total, 4) == 0.505


def test_price_haiku_long_context_tier():
    c = price(_usage(1_000_000, 1_000_000))       # prompt > 100k: $0.50 / $2.50
    assert c.tier == "long_context" and round(c.total, 4) == 3.0
