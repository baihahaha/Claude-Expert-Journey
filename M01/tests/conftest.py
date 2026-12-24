import os
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_collection_modifyitems(config, items):
    if os.getenv("CLAUDEKIT_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live API test: set CLAUDEKIT_LIVE=1 to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def cassette():
    """cassette('message_ok') -> a replaying client for tests/fixtures/message_ok.json"""
    from claudekit.testing import recorded_client

    def _open(name: str, **kw):
        return recorded_client(FIXTURES / f"{name}.json", "replay", **kw)
    return _open
