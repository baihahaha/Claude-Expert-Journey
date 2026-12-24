# Migration readiness: research assistant (legacy team)

*Prepared 2026-12-23. Current model `claude-opus-4-5-20251101`, owner markets research, ~300 requests/day.*

## Lifecycle
* State: **deprecated**; retires 2027-01-22 (30 days); recommended replacement: claude-opus-5-6 (or claude-opus-5-5)
* Urgency: P1: 30 days left (inside the notice window)

## Request changes
| level | item | action |
|---|---|---|
| BLOCKS | thinking.budget_tokens | manual extended thinking is not accepted on this model: use adaptive thinking and control depth with output_config.effort |
| BLOCKS | temperature | non-default sampling parameters return 400 on Claude 4.7+ (and on API version 2026-10-21 for every model): remove; steer with the prompt |
| TUNE | effort | not set: the target's default applies (medium on Haiku 5.5 / Opus 5.5+). Set it explicitly and choose it on the eval (M06.9) |
| TUNE | tokenizer / token budgets | re-count with count_tokens on the target; context and cost budgets move with the tokenizer |
| TUNE | prompts | re-run the regression suite; newer models follow instructions more literally |
| TUNE | price book / dashboards | add the model to cost telemetry before the first call (UnknownPrice) |

## Regression suite (same cases; pass rate after the documented grader corrections, pre-registered scores in the notebook)
| model | pass rate | cost / q | p50 latency s | errors |
|---|---|---|---|---|
| `claude-opus-5-6` | 1.00 | $0.0139 | 4.0 | 0 |
| `claude-opus-5-5` | 1.00 | $0.0152 | 3.5 | 0 |
| `claude-haiku-5-5` | 1.00 | $0.0004 | 1.9 | 0 |

## Decision
**migrate (re-baseline)**: meets the bar; current model is deprecated

**Alternative considered:** `claude-haiku-5-5` passed 1.00 at $0.0004/q vs Opus 5.6 $0.0139/q. The cheapest candidate meeting the bar is `claude-haiku-5-5`; a model-tier change is a product decision for the owner, so the report recommends the documented replacement and attaches the evidence for the cheaper option.
**Data retention:** Opus 5.6 has a data-retention requirement (see its migration guide); confirm the org meets it, else use Opus 5.5 (also evaluated above).

## Cutover plan
* Pin the new model id in config (never a moving alias); keep the old id as instant rollback until retirement.
* Canary 10% for 3 days with the M06.6 alerts (false absence, not-found, cost per question, p95); compare with the re-baselined thresholds.
* Re-run the regression suite nightly (Batch API) until retirement; re-calibrate any judge whose model changes.
* Remove the old id and its price-book entry after retirement; record the change in the model register.