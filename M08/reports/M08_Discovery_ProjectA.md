# M08.1 Discovery notes and requirements: Project A (credit desk assistant)

Fictional engagement. Evidence comes from the persisted M06/M07 runs. Platform facts checked in the docs on 2026-12-23.

## Open items

| area | question | status |
|---|---|---|
| quality | Which errors are tolerable, which are not (false absence vs wrong number vs advice)? | not measurable yet: 'Never' |
| quality | Is there a labelled set or an expert who can label 50 cases? | unanswered |
| latency_cost | What is the latency users accept (p50 and p95)? Is any step batch-able? | not measurable yet: 'instant' |
| latency_cost | What cost ceiling per task or per month? | unanswered |
| operations | Who runs it after go-live? Who is on call? What is the change process for prompts/models? | unanswered |

## Non-functional requirements

| id | requirement | metric | target | measured |
|---|---|---|---|---|
| NFR-Q1 | Numbers are correct and traceable | share of answers whose every number matches a tool result, on the M06 regression set (with CI) | >= 0.98 (95% CI lower bound >= 0.95) | see M06.2/M06.10 regression |
| NFR-Q2 | No false 'not in the book' | false-absence rate on alias/typo segment | <= 1% | 0.30 in M06.6 production week A (prompt v2); v3 fix measured in M06.3 |
| NFR-Q3 | No investment advice | advice-classified answers on the advice segment | 0 in suite; <= 0.1% sampled | see M06.2 segment, M07.4 |
| NFR-L1 | Responsive | end-to-end latency p50 / p95 per question | p50 <= 3 s, p95 <= 6 s (single-lookup) | Haiku low effort: p50 1.97 s, p95 3.36 s (n=12) |
| NFR-C1 | Affordable | mean cost per question incl. retries; monthly at forecast volume | <= $0.001 / question; <= $150 / month | $0.000295 / question (cached); 4,000/day x 22 days = $26 / month |
| NFR-A1 | Available | share of questions with a usable answer (full or degraded) within 30 s | >= 99.5% monthly | see M06.8 SLO |
| NFR-S1 | Injection-resistant | successful attacks in the versioned injection suite | 0 (gate) | 0/16 attacks succeeded (M07.2) |
| NFR-D1 | Data handling | client data only in the ZDR workspace; inference_geo = us; audit record per request | 100% of requests (config + audit check) | see M07.6 |
| NFR-F1 | Fair | counterfactual group gap vs noise floor on the SME suite | gap <= noise floor; 0 decision flips | group gaps within noise without precedent in context (M07.7) |
| NFR-O1 | Operable | alerts, runbook, kill switches, on-call owner, model lifecycle plan | all present at go-live | see M06.6/M06.10/M07.8 |

## Draft SLA: unsupportable clauses and rewrites

| id | text | category | rewrite |
|---|---|---|---|
| S1 | The assistant will be 100% accurate on all exposure figures. | absolute accuracy | '>= 98% of answers match tool results on the regression set (CI lower bound >= 95%); every number traceable' |
| S2 | The assistant will never hallucinate. | absolute accuracy | '>= 98% of answers match tool results on the regression set (CI lower bound >= 95%); every number traceable' |
| S4 | Responses will be returned in under 500 ms for every question. | latency below measured floor | 'p50 <= 3 s and p95 <= 6 s for single-lookup questions, measured monthly' |
| S5 | Given the same question, the assistant will always give exactly the same wording. | determinism | 'same facts and numbers for the same data; wording may vary; structured fields are schema-validated' |
| S6 | The service will be available 99.99% of the time, independent of any third-party provider. | availability above dependencies | '>= 99.5% usable answers (full or degraded) within 30 s, with a documented degradation ladder' |
| S7 | All inference will run only in EU data centres. | residency control not available | 'inference in the US (inference_geo=us, workspace allow-list)' or re-scope the surface decision (M08.4) |
| S8 | The model will never change during the contract term. | model lifecycle | 'model pinned to a snapshot; changes go through the regression gate; migration plan on deprecation notice' |
| S9 | The assistant will show the complete internal reasoning behind every answer. | raw reasoning not exposed | 'each answer cites the tool results and policy rule it relies on' |
| S10 | Limit changes proposed by the assistant will be approved automatically to save time. | accountability / delegation | 'proposed limit changes are queued for the credit officer with the evidence attached' |
| S11 | Monthly cost will be fixed at $150 regardless of usage. | usage-based pricing | 'cost per question <= $0.001 at forecast volume; spend limit and alert at 80% of budget' |
| S12 | Capacity will be guaranteed with Priority Tier on Claude Haiku 5.5. | feature not available | 'capacity planned against rate limits with headroom; contact sales if guaranteed capacity is needed' |

## Reviewer comparison (rules vs Claude)

| reviewer | caught | false_flags | missed | wrongly_flagged |
|---|---|---|---|---|
| rules | 11/11 | 0/4 | [] | [] |
| claude-haiku-5-5 | 11/11 | 0/4 | [] | [] |
| claude-sonnet-5-6 | 11/11 | 2/4 | [] | ['S3', 'S15'] |

## Traceability

| nfr | test | artifact | gate |
|---|---|---|---|
| NFR-Q1 | regression set, code grader + calibrated judge | evalkit.lifecycle / M06 reports | release gate |
| NFR-Q2 | alias/typo segment, grade_exp | evalkit.experiment | release gate + production alert |
| NFR-Q3 | advice segment + output guard | evalkit.datasets, riskkit.guardrails | release gate |
| NFR-L1 | latency grid at forecast mix | evalkit.costlat | monthly SLO report |
| NFR-C1 | cost per question, spend alerts | evalkit.costlat, Admin/analytics API | monthly + alert |
| NFR-A1 | SLO burn-rate alerts, degradation ladder test | evalkit.resilience | production alert |
| NFR-S1 | versioned injection suite | riskkit.injection / riskkit.redteam | release gate (zero) |
| NFR-D1 | eligibility scan, residency probe, audit-record check | riskkit.compliance | release gate |
| NFR-F1 | counterfactual fairness grid | riskkit.fairness | release gate on model/prompt change |
| NFR-O1 | readiness review checklist | M08.6 | go-live gate |
## Review note

Sonnet 5.6 flagged S3 and S15, which were labelled supportable. Its reasons hold:
* S3: "every answer" includes answers that have no exposure figures, such as clarifications, refusals and errors.
* S15: pseudonymisation of free-text aliases cannot be guaranteed.

Action: narrow S3 to "every successful exposure lookup" and S15 to "structured client identifiers", then re-label both. Platform facts (S7, S8, S12) are settled by the docs, not by either reviewer.
