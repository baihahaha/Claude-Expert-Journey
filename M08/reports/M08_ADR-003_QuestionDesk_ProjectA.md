# ADR-003: Runtime and model for the question desk

**Status:** Accepted for a pilot with 20 analysts; full rollout has conditions  
**Date:** 2026-12-23

## Context

120 analysts ask about 4,000 questions a day about exposures, limits and credit policy.

## Decision

Run our own agent loop on the Claude API with Claude Haiku 5.5 at low effort. The assistant is on during the platform team's hours. Outside these hours it is switched off, and analysts look up figures by hand.

## Options

| option | chosen | why | what it gives up |
|---|---|---|---|
| Own loop, Haiku 5.5 | yes | Fast enough and within budget. | We build and run the loop ourselves (assumed 40 hours a month), and there is no assistant outside 08:00-18:00. |
| Managed Agents, Haiku 5.5 | no | Median 6.3 s in 8 runs, above the desk's limit. | Less work for us, but too slow for this desk, and still in beta. |
| Own loop, Sonnet 5.5 | no | About $434 a month for tokens, above the $150 limit. | Quality advantage unknown: our test was too small to show one. |

## Constraints

| constraint | status | how |
|---|---|---|
| C1 Security: Inference must take place in the US. | met | inference_geo is set to us on each request. The gateway blocks requests without it. |
| C2 Trading desk: 95% of answers arrive within 6 seconds. | met | 96 of 96 test answers arrived within 6 s (95th percentile 4.3 s). At 95% confidence, at least 96.9% do under test conditions. Not yet tested at the morning peak. |
| C3 Model risk: At least 95% of the answers that give figures give the right ones, shown by a test at 95% confidence. | open | 42 of 42 answers with figures were right. That shows only 93.1% at 95% confidence, so the target is not shown yet. |
| C4 Platform team: Three people, weekdays 08:00-18:00. No on-call duty outside these hours. | met | The assistant is off outside the team's hours, so nobody is on call. The desk pays for this with fewer hours of service and must agree to it. |
| C5 Records: Every answer used in a credit decision is kept for seven years. | met | Question, tool results and answer go to the bank's record store for seven years. |
| C6 Finance: Tokens cost at most $150 a month. | met | About $28 a month at 4,000 questions a day. |

## Remaining risks

| risk | evidence | owner | signal | action |
|---|---|---|---|---|
| The assistant gives a wrong number. | 0 seen in the test, but the test is small. | Head of Credit Risk | weekly check of 100 answers against the lakehouse | one wrong number: review the same day; two in a week: switch off |
| Analysts are sent back for the full legal name. | 29 of 29 questions with a nickname or typo in the test; about 22% of production questions look like this. | Product owner | share of answers that ask for the full name | add a table of known nicknames |
| A hidden instruction in a document changes an answer. | 0 of 16 attacks succeeded. The true rate could still be up to 17% for attacks like these, and new attacks are not covered. | Security | alerts on unusual tool use, plus the attack suite before each release | switch off the affected source |

## Before full rollout

* C3: pilot with labelled answers. At least 59 answers with figures and no error, or 93 with one.
* C2: load test at the morning peak.
* C4: written agreement from the trading desk on the hours.

## Open this decision again when

* A new model version, or a retirement notice for Claude Haiku 5.5.
* More than 8,000 questions a day, or use outside 08:00-18:00.
* Managed Agents leaves beta, or answers within the limit in a new test.
* At the latest on 2027-06-30.

---

Fictional engagement. Measured: speed, accuracy, token cost and injection results. Assumed: the 40 hours a month and all owners, thresholds and dates. Confidence values are exact one-sided 95% bounds. Test: 96 distinct questions, once each, four at a time.
