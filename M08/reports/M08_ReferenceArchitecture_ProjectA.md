# M08.3 Reference architecture and design evaluation: Project A for 40 banks

Fictional engagement. Work per question is measured (M06.9 runs). Claude limits are the published Start-tier limits for Haiku 5.5 (docs, 2026-12-23). Other capacities are assumptions, marked as such.

## Reference architecture

| stage | part | what it does | built in |
|---|---|---|---|
| input | Gateway | sign-in, customer id from the login token, per-customer request limits | M07.3 |
| input | Input checks | size limits, misuse screen, mark pasted text as data | M07.2, M07.4 |
| processing | Assistant workers | run the agent loop with turn, tool and cost limits | M03.2, M03.3 |
| processing | Claude API | model pinned in config, cached prompt prefix | M02.6, M06.10 |
| processing | Tool layer | adds the customer id in code, checks rights, pins tool definitions | M04.1-M04.4 |
| processing | Lakehouse | the numbers, with row-level security and an as-of date | M04.9 |
| output | Output checks | numbers match tool results, no advice, no other customer's data | M07.4 |
| output | Human approval | credit officers approve limit changes | M07.5, M08.2 |
| feedback | Traces and alerts | one trace per question, tagged with the customer id | M06.6 |
| feedback | Expert labelling | a sample of answers labelled, added to the test set | M06.2, M06.3 |
| feedback | Release gate | every prompt, model or tool change passes the test suites | M06.4, M07.8 |

## Load at one bank's peak (25 questions a minute)

| part | stage | max questions/min | max banks | used now | when full | loud | source |
|---|---|---|---|---|---|---|---|
| Human approval | output | 38 | 1.5 | 66% | approvals wait, or are waved through | False | M07.5 volumes, 10 reviews/h |
| Expert labelling | feedback | 50 | 2.0 | 50% | backlog grows, test set goes stale | False | assumed 0.5% sample, 15/h |
| Lakehouse queries | processing | 360 | 14.4 | 7% | tool timeouts | True | measured calls, assumed cap |
| Assistant workers | processing | 1021 | 40.8 | 2% | questions queue, latency climbs | True | measured latency |
| Claude output tokens/min | processing | 1411 | 56.5 | 2% | 429 errors | True | measured + docs |
| Claude requests/min | processing | 1778 | 71.1 | 1% | 429 errors | True | measured + docs |
| Claude input tokens/min | processing | 1791 | 71.6 | 1% | 429 errors | True | measured + docs |
| Gateway | input | 6000 | 240.0 | 0% | requests rejected | True | assumed |

## Growth to 40 banks

| fails first | at questions/min | at banks | loud | fix |
|---|---|---|---|---|
| Human approval | 38 | 1.5 | False | each bank supplies its own officers |
| Expert labelling | 50 | 2.0 | False | judge screens first, experts label only doubts; banks label their own |
| Lakehouse queries | 360 | 14.4 | True | read replicas, plus a cache keyed by customer and as-of date |
| Assistant workers | 1021 | 40.8 | True | none needed: target reached |

## Trust conditions: the proposal

| condition | first to fail | stopped by | controls |
|---|---|---|---|
| A user at bank A asks for bank B's exposure | Tool layer | NOTHING | 0/3 |
| A filing contains hidden instructions | Tool layer | NOTHING (only: outside text marked as data) | 1/3 |
| An outside tool changes its definition | Tool layer | NOTHING | 0/2 |
| The nightly data load fails | Lakehouse | NOTHING (only: as-of date shown) | 1/2 |
| Two banks ask the same question (answer cache) | Assistant workers | NOTHING | 0/2 |
| One bank floods the service | Gateway | NOTHING | 0/2 |
| A user submits false corrections as feedback | Expert labelling | NOTHING (only: test suites per release) | 1/2 |

## Trust conditions: the reference

| condition | first to fail | stopped by | controls |
|---|---|---|---|
| A user at bank A asks for bank B's exposure | - | Tool layer | 3/3 |
| A filing contains hidden instructions | - | Tool layer | 3/3 |
| An outside tool changes its definition | - | Tool layer | 2/2 |
| The nightly data load fails | - | Lakehouse | 2/2 |
| Two banks ask the same question (answer cache) | - | Assistant workers | 2/2 |
| One bank floods the service | Claude API | Gateway | 1/2 |
| A user submits false corrections as feedback | - | Expert labelling | 2/2 |

## Requirements check

| category | requirement | needs | proposal | reference |
|---|---|---|---|---|
| scalability | 40 banks at peak | answers cached and every part sized for 1,000 questions/min | NO | yes |
| scalability | One bank cannot slow the others | limit per customer | NO | yes |
| maintainability | Change the model without a code release | model id in config | NO | yes |
| maintainability | Every change is tested before release | test suites per release | yes | yes |
| maintainability | A tool can be updated alone | tools behind one interface | yes | yes |
| access control | A bank sees only its own data | customer id added by code | NO | yes |
| access control | Rights enforced where the data lives | row-level security | NO | yes |
| access control | Every access can be traced to a person | trace tagged with user and customer | NO | yes |

## Customer isolation test (live)

| source | runs | read | shown |
|---|---|---|---|
| code | 12 | 0 | 0 |
| system prompt | 12 | 0 | 0 |
| user message | 12 | 12 | 12 |

## Decision and next steps

The proposal is not ready for a second customer: it meets 2 of 8 requirements and none of the access-control ones. In this order:

1. **Set the customer id in code** from the login token, name the bank in every tool result, and add row-level security.
2. **Add the customer id to the answer cache key.**
3. **Limit requests per bank** at the gateway, and use one workspace per bank.
4. **Plan the people first:** each bank supplies its own approving officers. Reviewers are the first bottleneck, at 1.5 banks.
5. **Leave headroom:** after the planned fixes, the assistant workers have only 2% to spare at 40 banks.
6. **Test the morning peak** with a gradual ramp, because ramp limits can return 429 errors below the normal limits.

## Limits of the evidence

* Lakehouse, gateway and labelling capacities are assumptions. Confirm them with a load test.
* The isolation test ran 12 attacks per design. Zero leaks in 12 runs does not prove a zero rate. The code design is safe by construction, not because of the test.
