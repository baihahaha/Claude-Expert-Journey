"""Layer 3: live smoke test. Skipped unless CLAUDEKIT_LIVE=1 (costs a fraction of a cent)."""
import pytest

pytestmark = pytest.mark.live


def test_live_smoke():
    import anthropic
    from dotenv import find_dotenv, load_dotenv

    from claudekit.completion_classifier import Status, classify
    from claudekit.resilient_client import ResilientCaller
    load_dotenv(find_dotenv(usecwd=True))
    rep = ResilientCaller(anthropic.Anthropic(), timeout=30).create(
        model="claude-haiku-5-5", max_tokens=50, output_config={"effort": "low"},
        messages=[{"role": "user", "content": "Reply with the word ok."}])
    assert rep.ok and classify(rep.message).status is Status.COMPLETE
