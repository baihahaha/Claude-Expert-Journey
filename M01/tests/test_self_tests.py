"""Layer 1: every module's built-in offline self_test still passes."""
import pytest

import claudekit

WITH_SELF_TEST = [m for m in claudekit.MODULES if hasattr(claudekit.load(m), "self_test")]


@pytest.mark.parametrize("name", WITH_SELF_TEST)
def test_module_self_test(name):
    claudekit.load(name).self_test()          # raises AssertionError on failure


def test_every_module_imports_as_package():
    for name in claudekit.MODULES:
        assert claudekit.load(name).__name__ == f"claudekit.{name}"
