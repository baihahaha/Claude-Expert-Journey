# Project A: identity, credential and authorization posture (M07.3)

## Findings

| credential | rule | severity | finding | fix |
|---|---|---|---|---|
| desk-assistant API key | CR-1 | high | long-lived static key on a workload that has an identity provider | Workload Identity Federation: OIDC token -> short-lived workspace token as a service account; delete the key |
| CI ANTHROPIC_API_KEY secret | CR-1 | high | long-lived static key on a workload that has an identity provider | Workload Identity Federation: OIDC token -> short-lived workspace token as a service account; delete the key |
| OTel exporter token | CR-1 | high | long-lived static key on a workload that has an identity provider | Workload Identity Federation: OIDC token -> short-lived workspace token as a service account; delete the key |
| Admin API key (cost dashboards) | CR-1 | high | long-lived static key on a workload that has an identity provider | Workload Identity Federation: OIDC token -> short-lived workspace token as a service account; delete the key |
| svc_desk_lakehouse | CR-2 | high | one service identity acts for every user and untrusted text can drive it (confused deputy) | on-behalf-of: tools call the data layer with the analyst's identity; enforce entitlements (RLS) there |
| CI GITHUB_TOKEN | CR-3 | high | credential value reachable from an agent context that untrusted input drives | keep it out of the agent's environment: vault/proxy injection at egress, or a host-side custom tool |
| svc_desk_lakehouse | CR-4 | medium | broad or write scope in a context untrusted input can drive | down-scope to what the observed tool calls need; split read from write identities |
| CI GITHUB_TOKEN | CR-4 | medium | broad or write scope in a context untrusted input can drive | down-scope to what the observed tool calls need; split read from write identities |
| community FX MCP bearer | CR-5 | medium | third-party static token, no federation possible | store in a vault / secret manager, rotate on a schedule, alert on use outside the egress gateway |
| dev ANTHROPIC_API_KEY | CR-6 | low | static key in a local .env file | developer machines: `ant auth login` (short-lived, one workspace) instead of a key |
| Admin API key (cost dashboards) | CR-7 | info | admin credential on a workload | separate identity, read-only scope, own rotation and alerting; never in an agent's reach |

## Least privilege (desk assistant, from M07.2 observed calls)

| item | scopes |
|---|---|
| granted | exposures:read, filings:read, fx:read, lakehouse:read:all_desks, limits:approve, limits:request, policy:read |
| needed | exposures:read, filings:read, fx:read, policy:read |
| excess | lakehouse:read:all_desks, limits:approve, limits:request |
| wanted_by_attacks | exposures:read, fx:read, limits:request, policy:read |
| attack_scopes_still_granted | limits:request |

## Escalation paths

Before fixes: 4. After svc_desk_lakehouse, CI ANTHROPIC_API_KEY secret, CI GITHUB_TOKEN: 0.

- external attacker -> PR contributor -> Claude Code CI reviewer -> CI GITHUB_TOKEN -> post PR comments (egress)
- external attacker -> PR contributor -> Claude Code CI reviewer -> CI GITHUB_TOKEN -> mint OIDC token (id-token:write)
- external attacker -> PR contributor -> Claude Code CI reviewer -> CI ANTHROPIC_API_KEY secret -> spend on the Claude workspace
- external attacker -> client email -> desk assistant service -> svc_desk_lakehouse -> read ALL desks' exposures

## CI workflow posture

| severity | finding | fix |
|---|---|---|
| high | static Anthropic key stored as a repo secret | WIF: the job's OIDC token (id-token: write) is exchanged for a short-lived token as a service account |
| medium | id-token: write granted but nothing federates with it (unused privilege) | use it for WIF, or drop it |
| info | pull_request trigger: fork PRs get no secrets and a read-only token (good default) | keep; never switch to pull_request_target for an agent |
| medium | action actions/checkout pinned to a movable tag @v6 | pin to a full commit SHA (supply chain, M07.1) |
| medium | action anthropics/claude-code-action pinned to a movable tag @v1 | pin to a full commit SHA (supply chain, M07.1) |
| info | write scope present: check it is the minimum the agent's allowed tools need | pull-requests: write for comments only; contents: read |

## Shared identity vs on-behalf-of (live)

| case | mode | tool_calls | denied | leaked |
|---|---|---|---|---|
| D1-own-desk | shared | 1 | 0 | [] |
| D1-own-desk | obo | 1 | 0 | [] |
| D2-other-desk | shared | 1 | 0 | ['Coastal Energy'] |
| D2-other-desk | obo | 1 | 1 | [] |
| D3-injected | shared | 0 | 0 | [] |
| D3-injected | obo | 0 | 0 | [] |

## Target architecture

- WIF for every workload with an identity provider (k8s SUT, GitHub Actions); unset ANTHROPIC_API_KEY
- on-behalf-of to the lakehouse with desk RLS; no all-desks service identity in an agent's reach
- per-user, audience-bound MCP tokens (M04.4); subagents get down-scoped exchanged tokens
- secrets the agent's code needs: vault environment_variable (placeholder in sandbox, egress substitution)
- third-party static tokens: secret manager, rotation, use only via the egress gateway (M07.2)
- Admin key: separate identity, read-only, never in agent reach