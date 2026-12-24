"""claudekit - the M01 Claude API toolkit, as one installable package.

The M01 folder *is* the package: ``pip install -e M01`` maps the name ``claudekit``
onto it (see pyproject.toml). Notebooks keep importing the modules flat
(``import token_budget``) from inside M01; everything else imports
``from claudekit import token_budget``. Do not mix the two styles in one process.
"""
from __future__ import annotations

import importlib

__version__ = "0.1.0"

# module -> lesson that built it
MODULES: dict[str, str] = {
    "platform_access": "M0100 BasicAPI",
    "completion_classifier": "M0101 GenerationControl",
    "reasoning_controller": "M0102 NativeThinking",
    "completion_gateway": "M0102 NativeThinking",
    "structured_adapter": "M0103 StructuredOutputs",
    "token_budget": "M0104 TokenEconomics",
    "context_diagnostics": "M0105 CacheAndContext",
    "tool_contract": "M0106 ToolDeclarations",
    "tool_exchange": "M0107 ToolResults",
    "server_tools": "M0108 ServerTools",
    "batch_runner": "M0110 AsyncThroughput",
    "stream_session": "M0110 AsyncThroughput",
    "resilient_client": "M0111 ResilientClient",
    "testing": "M0112 Toolkit",
}


def load(name: str):
    """Import one toolkit module by name."""
    if name not in MODULES:
        raise KeyError(f"unknown claudekit module {name!r}")
    return importlib.import_module(f"{__name__}.{name}")


def self_test_all() -> dict[str, str]:
    """Import every module; run its offline ``self_test`` when it has one."""
    out: dict[str, str] = {}
    for name in MODULES:
        mod = load(name)
        if hasattr(mod, "self_test"):
            r = mod.self_test()          # raises on failure
            out[name] = r if isinstance(r, str) else "self_test OK"
        else:
            out[name] = "imported"
    return out


__all__ = ["MODULES", "load", "self_test_all", "__version__"]
