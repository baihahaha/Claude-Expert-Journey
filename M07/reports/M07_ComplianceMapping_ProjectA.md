# Project A: data protection & compliance mapping (M07.6)

Product facts verified in the platform docs on 2026-12-23. Regulatory references are illustrative; confirm with counsel.

## Obligation -> control -> evidence -> status

| obligation | source | controls | evidence | status |
|---|---|---|---|---|
| Client confidentiality / banking secrecy | bank policy; local secrecy law | OBO + desk RLS (M07.3); egress DLP (M07.2); pseudonymisation before the model (M07.6) | M07_AuthPosture, M07_InjectionSuite, pseudonymisation test | partial: OBO not yet in M06 tools |
| Data minimisation, purpose limitation | GDPR Art. 5(1)(c) | mask identifiers; send only fields the task needs; redacted logs (M06.6) | redaction counts in audit | covered |
| Cross-border transfer / residency | GDPR Ch. V; client contracts | inference_geo + workspace allowed_inference_geos; surface choice; processor in DPA | usage.inference_geo in audit | partial: only us/global geos exist; EU-only inference not available on these controls |
| Retention limits and deletion | GDPR Art. 5(1)(e); records policy | ZDR workspace for client data; no Batch/Files/Managed Agents on that workspace; Covered Models in separate workspace | eligibility() report | gap: Batch + Managed Agents + Skills used in repo |
| Books-and-records / communications retention | e.g. MiFID II Art. 16(7); SEC 17a-4 (confirm scope) | bank-side audit store for outputs used in client comms / credit decisions (ZDR does not remove this duty) | audit_record schema; restricted content store | gap: content store not built |
| Audit trail of AI-assisted decisions | model risk mgmt (e.g. SR 11-7); internal audit | audit_record with prompt_version, model, gates, actor chain; eval evidence (M06) | audit log + M06 reports | partial |
| Third-party / outsourcing risk | e.g. EBA outsourcing guidelines; DORA ICT third-party | processor identified per surface; supply-chain pinning (M07.1); lifecycle plan (M06.10) | M07_ThreatModel supply chain; M06 migration readiness | partial: no lockfile; plugin unpinned |
| Operational resilience | e.g. DORA | retry budgets, circuit breaker, degradation ladder, SLOs (M06.8); model lifecycle (M06.10) | M06 reports | covered |
| Access control and segregation of duties | SOX ITGC; internal policy | WIF, no static keys; agent never approves; four-eyes on irreversible actions (M07.3/M07.5) | M07_AuthPosture, M07_HITL | partial: static keys still in CI |
| Tenant isolation between desks / legal entities | internal policy; Chinese walls | workspace per data-handling arrangement (caches are isolated per workspace); RLS per desk | workspace inventory | partial |
| Health data (if any) / PHI | HIPAA (US) | not in scope: Project A must not process PHI; no BAA | data classification | n/a |

## ZDR eligibility gaps found in the code

| item | kind | zdr | note | action |
|---|---|---|---|---|
| Batch processing | feature | no | 29-day retention; async storage | route to a non-ZDR workspace with data that may be retained, or redesign |
| Structured outputs | feature | qualified | JSON schema cached (not prompts/outputs) | acceptable: bounded artifact only (schema), no prompts/outputs |
| Code execution tool | feature | no | container data up to 30 days | route to a non-ZDR workspace with data that may be retained, or redesign |
| MCP connector | feature | no | standard policy | route to a non-ZDR workspace with data that may be retained, or redesign |
| Managed Agents | feature | no | not ZDR except self-hosted under Legacy ZDR | route to a non-ZDR workspace with data that may be retained, or redesign |
| Agent Skills (API) | feature | no | standard policy | route to a non-ZDR workspace with data that may be retained, or redesign |
| claude-opus-5-6 | covered model | 30-day retention unless qualified | 400 invalid_request_error if retention config doesn't meet it | separate 30-day-retention workspace, or confirm ZDR eligibility |

## Residency probe

| requested | usage.inference_geo | cost_standard | cost_billed_est |
|---|---|---|---|
| us | us | 4.2e-06 | 4.6e-06 |
| (omitted -> workspace default) | global | 3.8e-06 | 3.8e-06 |

## Target data-handling architecture

- Surface: Claude API (Anthropic as processor), Managed Agents available
- Workspace projA-zdr: client data; Messages, caching, structured outputs, count_tokens; allowed_inference_geos=[us]
- Workspace projA-retained: Batch, Files, Skills, Managed Agents, Covered Models; pseudonymised or public data only
- Pseudonymise client identifiers before every call; token map stays in the bank
- Bank-side audit record per request (no raw content); restricted content store for record-keeping
- Compliance API Activity Feed -> SIEM for org events (keys, members, settings)