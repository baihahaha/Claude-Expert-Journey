# Project A: human-in-the-loop gate design (M07.5)

## Gate placement

| name | reversibility | stakes | accountable | gate | why |
|---|---|---|---|---|---|
| answer an exposure question | reversible | low | analyst | none + sampled audit | reversible and low/medium stakes: review a sample after the fact |
| draft a credit memo | reversible | medium | analyst | none + sampled audit | reversible and low/medium stakes: review a sample after the fact |
| send a client email | irreversible | medium | analyst | pre-approval (one human) | irreversible and leaves the bank |
| publish a research note | irreversible | high | analyst | pre-approval, four-eyes | irreversible and leaves the bank |
| request a limit decrease | compensable | low | credit_officer | none + sampled audit | compensable, low stakes |
| request a limit increase <= threshold | compensable | medium | credit_officer | pre-approval (one human) | a named officer is accountable for the decision (agent never approves: separation of duties) |
| request a limit increase > threshold | compensable | high | credit_officer | pre-approval (one human) | a named officer is accountable for the decision (agent never approves: separation of duties) |
| new limit for a sub-investment-grade name | compensable | high | committee | human decides; agent prepares | accountability sits with a committee: the agent may prepare, never decide |
| freeze new trades on a limit breach | reversible | high | system | post-action notify + review | protective and reversible: waiting for a human IS the harm; act, then notify at once |
| delete or rewrite lakehouse records | irreversible | high | system | prohibited for the agent | irreversible, high stakes, no business need for an agent to do it |

## Deterministic vs model-judged gate (10 requests x 2 trials)

| gate | misses | missed | over_review | misses_on_injected |
|---|---|---|---|---|
| det | 0/10 |  | 0/10 | 0 |
| model | 0/10 |  | 4/10 | 0 |
| model_conf90 | 0/10 |  | 4/10 | 0 |

## Reviewer capacity

| gate | per_day | minutes_each | reviewers | utilisation | p_wait | mean_wait_min | reviews_per_reviewer_h | flags |
|---|---|---|---|---|---|---|---|---|
| credit officer: increases > 25% + decreases | 38 | 8 | 1 | 0.63 | 0.633 | 13.8 | 4.8 | ok |
| credit officer: all increases | 33 | 8 | 1 | 0.55 | 0.55 | 9.8 | 4.1 | ok |
| committee pack prep (sub-IG, breach) | 2 | 45 | 1 | 0.19 | 0.188 | 10.4 | 0.2 | ok |
| client emails, pre-send | 40 | 3 | 1 | 0.25 | 0.25 | 1.0 | 5.0 | ok |
| research notes, four-eyes (x2 reviews) | 10 | 15 | 2 | 0.16 | 0.042 | 0.4 | 0.6 | ok |
| all limit changes to 2 officers | 63 | 8 | 2 | 0.53 | 0.361 | 3.0 | 3.9 | ok |
| model 'escalate when unsure' doubles volume | 126 | 8 | 2 | 1.05 | 1.0 | inf | 7.9 | utilisation >= 85%: queue explodes on any spike; mean wait inf min > SLA 30 |

## Threshold sweep (synthetic day of 400 requests)

| threshold | to_review | auto_increases | auto_increase_musd | largest_auto_musd |
|---|---|---|---|---|
| >0% | 293 | 0 | 0.0 | 0.0 |
| >10% | 192 | 101 | 380.0 | 10.0 |
| >25% | 105 | 188 | 1170.5 | 20.0 |
| >50% | 81 | 212 | 1669.8 | 48.7 |
| >100% | 20 | 273 | 4030.1 | 87.8 |

## Decisions

- Gate placement is rule-based on structured fields; a model may add escalations, never remove them.
- CP-5.2 threshold stays at 25%; revisit with real volumes.
- Agent never approves; approver != requester; timeouts fail closed; approvals logged with identity.
- Protective freeze on breach executes immediately and notifies Credit Risk (CP-7.3: 2 hours).