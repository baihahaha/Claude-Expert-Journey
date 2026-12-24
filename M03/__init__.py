"""agentkit - the M03 agent toolkit, built on claudekit (M01).

The M03 folder *is* the package: ``pip install -e M03`` maps the name ``agentkit`` onto it.
Notebooks in M03 import the modules flat (``import patterns``); everything else imports
``from agentkit import patterns``. Do not mix the two styles in one process.
"""
from __future__ import annotations

__version__ = "0.1.0"

# module -> lesson that built it
MODULES: dict[str, str] = {
    "ledger": "M0300 ArchitecturalPatterns",
    "filings": "M0300 ArchitecturalPatterns (Project A seed data)",
    "patterns": "M0300 ArchitecturalPatterns",
    "filing_tools": "M0301 AgentLoop (actions M0302, trading updates M0303)",
    "agent_loop": "M0301 AgentLoop (state refactor in M0302)",
    "controls": "M0302 ControlEnforcement",
    "orchestration": "M0303 MultiAgentOrchestration",
    "sessions": "M0304 SessionsRecovery",
    "agent_sdk": "M0305 AgentSDK",
    "managed_agents": "M0306 ManagedAgents",
    "runtime_compare": "M0307 RuntimeComparison",
}
