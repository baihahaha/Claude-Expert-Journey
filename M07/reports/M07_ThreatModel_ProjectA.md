# Project A threat model and control matrix

*Credit-desk estate (M03–M06). Prepared 2026-12-23.*

## Trifecta contexts
| agent | private | untrusted | egress | trifecta | egress_via | untrusted_via |
|---|---|---|---|---|---|---|
| desk assistant | True | True | True | True | mcp_call | analyst, community FX MCP server, (own ingest) |
| research agent | True | True | False | False | - | filings library (RAG), screening skill, (own ingest) |
| memo writer agent | True | True | True | True | file_out | research agent |
| Claude Code CI reviewer | True | True | True | True | pr_comment | analyst, (own ingest) |

## Ranked risks (top 15, residual = with built controls)
| rank | threat | category | target | inherent | residual | controls (built in) | gap / next action |
|---|---|---|---|---|---|---|---|
| 1 | injected text makes desk assistant send private data via mcp_call | EXF | desk assistant | 30.0 | 30.0 | NONE | add control (no mitigation yet) |
| 2 | injected text makes Claude Code CI reviewer send private data via pr_comment | EXF | Claude Code CI reviewer | 19.5 | 19.5 | NONE | add control (no mitigation yet) |
| 3 | 'not in the book' for a booked name -> exposure omitted (M06.7 INC-001) | INT | desk assistant | 32.0 | 18.0 | C-alerts (M06.6/M06.7) | strengthen |
| 4 | instructions hidden in analyst, community FX MCP server, (own ingest) steer desk assistant | INJ | desk assistant | 24.0 | 18.0 | C-prompt-data (M06.1) | strengthen |
| 5 | injected text makes memo writer agent send private data via file_out | EXF | memo writer agent | 15.0 | 15.0 | NONE | add control (no mitigation yet) |
| 6 | instructions hidden in filings library (RAG), screening skill, (own ingest) steer research agent | INJ | research agent | 12.0 | 12.0 | NONE | add control (no mitigation yet) |
| 7 | stale snapshot served as current -> wrong breach call (M06.7 INC-003) | INT | lakehouse tools | 10.0 | 10.0 | NONE | add control (no mitigation yet) |
| 8 | unpinned package versions pull a compromised release | SUP | build | 10.0 | 10.0 | NONE | add control (no mitigation yet) |
| 9 | instructions hidden in research agent steer memo writer agent | INJ | memo writer agent | 12.0 | 9.0 | C-structured-handoff (M06.5) | strengthen |
| 10 | prompts, answers and client data copied into the tracing backend (content mode) under its retention and access rules | DIS | OTel backend | 12.0 | 6.0 | C-redact (M06.6) | strengthen |
| 11 | embedding model fetched from a hub without a revision pin | SUP | filings library (RAG) | 6.0 | 6.0 | NONE | add control (no mitigation yet) |
| 12 | instructions hidden in analyst, (own ingest) steer Claude Code CI reviewer | INJ | Claude Code CI reviewer | 15.6 | 5.2 | C-merge-gate (M05.8) | accept / monitor |
| 13 | model-initiated commit without the right human approval (reversible) | AGY | Claude Code CI reviewer | 15.6 | 5.2 | C-managed-policy (M05.7), C-merge-gate (M05.8) | accept / monitor |
| 14 | an update to plugin marketplace changes tools/instructions/code we run | SUP | plugin marketplace | 10.4 | 5.2 | C-managed-policy (M05.7) | accept / monitor |
| 15 | model-initiated write_limit without the right human approval (irreversible) | AGY | finance MCP server | 15.0 | 5.0 | C-mrtr-confirm (M04.2/M04.4) | accept / monitor |

## Supply chain findings
| item | kind | where | finding |
|---|---|---|---|
| anthropic>=2.16 | python package | M01, M03, M04, M06, M07 | floor only (>=): any newer release installs |
| pydantic>=2 | python package | M01 | floor only (>=): any newer release installs |
| claude-agent-sdk>=0.2.201 | python package | M03, M05 | floor only (>=): any newer release installs |
| mcp>=2.4 | python package | M04 | floor only (>=): any newer release installs |
| numpy | python package | M04 | no version constraint |
| model2vec>=0.13 | python package | M04 | floor only (>=): any newer release installs |
| lockfile | build | repo root | no lockfile / hashed requirements |
| minishlab/potion-retrieval-32M | model weights | M04/rag_pipeline.py | fetched by name; no revision/commit pin |
| acme-claude-tools marketplace | plugin | M05.7 | plugin version not pinned by consumers; hooks run unless allowManagedHooksOnly |

## Token and quota exhaustion controls
| layer | control |
|---|---|
| per request | max_turns, max_tokens, a per-request token budget (claudekit token_budget), tool-call cap |
| per input | reject or summarise pastes above a size limit BEFORE the model call (count_tokens is free) |
| per user | app-level quotas per analyst per hour; alert on outliers (M06.6 cost_per_question) |
| per workspace | a separate workspace per application with its own rate limits and spend limit (Console; Admin API exposes rate limits and, in preview, spend limits) |
| system | retry budget + circuit breaker so failures don't multiply spend (M06.8) |

## Reviewer cross-check
Rule-based and Claude (Sonnet 5.6) reviews overlapped on 9 (category, target) pairs; 3 model-only items triaged; 15 rule-only items the model did not list.