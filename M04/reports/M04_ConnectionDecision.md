# Project A: connection mechanism and discovery decision

Produced by `M04/M0405_ConnectionDiscovery.ipynb`. Model `claude-haiku-5-5`, effort low.

## Decisions

| Capability | Mechanism | Why | Controls |
|---|---|---|---|
| Filings + exposures reads (research agent, analysts' Claude Code, MA screener) | **MCP server** | 3 consumers: one contract, discovered at runtime, instead of N integrations; per-user OAuth, scopes and audience-bound tokens are specified by MCP authorization | OAuth 2.1 + per-tool scopes (M04.4); pin + drift checks for third-party servers (M04.3); structured errors + idempotency (M04.1) |
| Credit-limit change request (write) | **MCP server** | per-user OAuth, scopes and audience-bound tokens are specified by MCP authorization; writes need confirmation (MRTR/elicitation), idempotency and per-tool scopes | OAuth 2.1 + per-tool scopes (M04.4); pin + drift checks for third-party servers (M04.3); structured errors + idempotency (M04.1) |
| Nightly exposure snapshot to the risk mart | **direct API call (no model in the loop)** | your code decides when to call it: a model-facing protocol adds latency and nothing else | service credentials in the workflow, never in the prompt |
| Deep borrower research across filings, updates and exposures | **agent-to-agent handoff** | the callee must reason with its own context, tools and state: that is an agent, not a tool | pin the callee agent version; least-privilege tools for the callee; shared sandbox/vault on Managed Agents: the callee inherits credentials, scope them; structured result contract back to the caller |
| Developer exploration of the filings mart inside a sandboxed Claude Code session | **CLI in the agent's shell** | read-only, single consumer, agent already has a shell: a vetted CLI costs no protocol work | allowlist the command (PreToolUse hook / permissions); no secrets in the shell environment; read-only commands only |
| FX rate lookup inside the host's report formatter | **client tool (direct, in your host)** | single host, read-only, model-invoked: a function in your process is the least machinery; latency budget 20 ms rules out a network hop | tool contract + structured errors (M04.1) |

## Evidence: per-call latency of the same read (exposures by desk)

| Connection | Median ms | p95 ms | n |
|---|---|---|---|
| direct (client tool) | 0.058 | 0.062 | 200 |
| MCP, in-memory | 0.171 | 0.194 | 100 |
| MCP, Streamable HTTP (localhost) | 5.812 | 7.534 | 50 |
| CLI (process per call) | 878.049 | 926.174 | 10 |

## Evidence: discovery strategy at estate scale

| Catalog | Tool-definition tokens loaded up front |
|---|---|
| 5 tools | 2,199 |
| 30 tools | 4,846 |
| 100 tools | 12,301 |
| 200 tools | 22,944 |

| Strategy | Accuracy | Mean input tokens | Searches | Misses |
|---|---|---|---|---|
| all-30 | 4/7 | 5,004 | 0 | covenant_cert->docs_search, lc->crm_search_accounts, lineage->docs_search |
| all-200 | 7/7 | 23,102 | 0 | - |
| bm25-200 hot3 | 6/7 | 3,225 | 3 | lc->filings_list_companies |
| regex-200 hot3 | 5/7 | 3,393 | 3 | lc->filings_list_companies, lineage->datacat_get_lineage_record |
| bm25-200 cold | 7/7 | 2,278 | 6 | - |

## Notes

- Agent SDK, same question: MCP 3 turns / 2 tool calls / 5.5s vs CLI 7 turns / 6 tool calls / 12.3s (1 command(s) denied by the allowlist).
- 200-tool estate: 22,944 definition tokens up front vs 1,888 with bm25 search + 3 hot tools.
- Discovery strategy for the estate: bm25 tool search. Keep non-deferred only the tools that traffic shows most requests need, and verify with this eval (hot tools save a search on the common path but can pull other tasks' first move toward themselves). Namespaced names, task words in descriptions, tool categories in the system prompt.
- accuracy by strategy (this run): all-30 4/7 at ~5,004 tok; all-200 7/7 at ~23,102 tok; bm25-200 hot3 6/7 at ~3,225 tok; regex-200 hot3 5/7 at ~3,393 tok; bm25-200 cold 7/7 at ~2,278 tok.
- The screening method is a skill (M04.5), not a connection; its data comes over MCP.
- Managed Agents handoff: agents in one session share sandbox, filesystem and vault credentials: scope tools per agent.
- Re-run before relying on any single number: each cell here is one sample.
