"""integrationkit - the M04 toolkit: externally provided capabilities and knowledge for Project A.

The M04 folder *is* the package: ``pip install -e M04`` maps the name ``integrationkit`` onto it.
Notebooks in M04 import the modules flat (``import tool_design``); everything else imports
``from integrationkit import tool_design``. Do not mix the two styles in one process.
"""
from __future__ import annotations

__version__ = "0.1.0"

# module -> lesson that built it
MODULES: dict[str, str] = {
    "lakehouse": "M0400 ToolInterfaceEngineering (seed data: credit exposures, credit system of record)",
    "tool_design": "M0400 ToolInterfaceEngineering",
    "finance_tools": "M0400 ToolInterfaceEngineering (Project A's M04 toolset; served over MCP in M0401)",
    "finance_server": "M0401 MCPArchitectureProtocol (Project A finance MCP server; extended in M0402)",
    "mcp_wire": "M0401 MCPArchitectureProtocol (raw JSON-RPC over stdio / Streamable HTTP, conformance checks)",
    "mcp_host": "M0401 MCPArchitectureProtocol (host role: clients, consent, Claude tool loop)",
    "mcp_build": "M0402 BuildingConsumingMCP (decorator MCPServer vs lowlevel; surface diff; community FX server)",
    "mcp_consume": "M0402 BuildingConsumingMCP (client-side helpers, MCP connector, path choice, pin/drift/vet)",
    "bank_idp": "M0403 MCPAuthorization (lab OAuth 2.1 authorization server: PKCE, CIMD, iss, rotation, private_key_jwt)",
    "mcp_auth": "M0403 MCPAuthorization (protected finance server, JWT verifier, ScopeGate, OAuthApp per user, workloads)",
    "skill_kit": "M0404 AgentSkills (lint, risk scan, idempotent upload, container runs, trigger evals; skill in skills/)",
    "finance_cli": "M0405 ConnectionDiscovery (the read-only finance capabilities as a CLI: the third connection)",
    "connection_strategy": "M0405 ConnectionDiscovery (estate catalog, discovery eval, latency benches, recommend, decision memo)",
}
