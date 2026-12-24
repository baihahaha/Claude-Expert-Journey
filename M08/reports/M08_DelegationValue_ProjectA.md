# M08.2 Delegation map and value case: Project A (annual credit-limit review)

Fictional engagement. Only the draft defect rate, the token costs, the question desk's p95 and the caching saving are measured. All other values are planning assumptions, to be replaced by pilot data.

## Delegation map

| id | step | who | why |
|---|---|---|---|
| T1 | Pull exposure and limit from the lakehouse | CODE | exact inputs and an exact rule: a model adds cost and variance |
| T2 | Compute utilisation and headroom | CODE | exact inputs and an exact rule: a model adds cost and variance |
| T3 | Sort incoming documents by type | CLAUDE | reversible, limited stakes, errors cheap to detect: audit a sample |
| T4 | Extract key figures from the filing, with citations | CLAUDE | reversible, limited stakes, errors cheap to detect: audit a sample |
| T5 | Summarise what changed since last year | CLAUDE | reversible, limited stakes, errors cheap to detect: audit a sample |
| T6 | Draft the review note | TOGETHER | errors are hard to spot: an expert edits the draft |
| T7 | Assess management quality and outlook | TOGETHER | stakes: Claude gathers evidence and options, a person judges |
| T8 | Propose the new limit | TOGETHER | stakes: Claude gathers evidence and options, a person judges |
| T9 | Approve the new limit | HUMAN | accountability: a named person must answer for this decision |
| T10 | Grant a policy exception | HUMAN | accountability: a named person must answer for this decision |
| T11 | Email the client about the new limit | TOGETHER | reversibility: cannot be undone, so Claude prepares and a person releases it |
| T12 | Negotiate terms with the client | HUMAN | relies on trust and context that is not written down |
| T13 | Book the approved limit in the system | CODE | exact inputs and an exact rule: a model adds cost and variance |
| T14 | Answer analysts' follow-up questions | CLAUDE | reversible, limited stakes, errors cheap to detect: audit a sample |

## Draft quality (step T6)

0 of 12 drafts had a defect (95% CI 0% to 24%); $0.00013 per draft.

## Monthly value of step T6 ($)

| item | measured rate | CI upper end | CI upper end, rushed review |
|---|---|---|---|
| headline | 20250.0 | 20250.0 | 20250.0 |
| review | -5400.0 | -5400.0 | -5400.0 |
| rework | -0.0 | -1964.0 | -1091.0 |
| escaped_errors | -0.0 | -3638.0 | -18188.0 |
| tokens | -0.0 | -0.0 | -0.0 |
| run_cost | -1500.0 | -1500.0 | -1500.0 |
| net | 13350.0 | 7748.0 | -5929.0 |
| net_hours_freed | 165.0 | 143.0 | 153.0 |

## Feature screening

| id | name | pillar | value | value_low | cost | eligible | why_not |
|---|---|---|---|---|---|---|---|
| F1 | Co-draft review notes | efficiency | 130.0 | 75.0 | 60 | True |  |
| F2 | Analyst question desk | productivity | 140.0 | 100.0 | 40 | True |  |
| F3 | Auto-approve limit changes | efficiency | 320.0 | 200.0 | 70 | False | takes a decision that a named person must own |
| F4 | Live voice agent on the trading floor | transformation | 260.0 | 90.0 | 110 | False | p95 9.0 s is above the 6.0 s SLA |
| F5 | Nightly early-warning scan of all filings | transformation | 230.0 | 60.0 | 90 | True |  |
| F6 | Move every request to a larger model | performance SLA | 10.0 | 0.0 | 45 | False | costs more than it returns |
| F7 | Prompt caching on the question desk | solution cost | 0.1 | 0.1 | 3 | False | costs more than it returns |
| F8 | Filing extraction service | efficiency | 60.0 | 40.0 | 35 | True |  |

## Best portfolio by budget ($k)

| budget | estimate | pick | value | cost | net |
|---|---|---|---|---|---|
| 100 | value | F1+F2 | 270 | 100 | 170 |
| 100 | value_low | F1+F2 | 175 | 100 | 75 |
| 160 | value | F1+F2+F8 | 330 | 135 | 195 |
| 160 | value_low | F1+F2+F8 | 215 | 135 | 80 |
| 190 | value | F2+F5+F8 | 430 | 165 | 265 |
| 190 | value_low | F1+F2+F8 | 215 | 135 | 80 |
| 225 | value | F1+F2+F5+F8 | 560 | 225 | 335 |
| 225 | value_low | F1+F2+F8 | 215 | 135 | 80 |

## Recommendation

* **Delegation:** approvals, policy exceptions and client negotiation stay with people. Claude drafts the review note, and the credit officer edits and signs it.
* **Portfolio:** build F1, F2 and F8 ($135k). Run a proof of concept for F5 before funding it: its value ranges from $60k to $230k.
* **Pilot measurements:** time to write a note by hand, review time per draft, share of defects reviewers catch, and the human error rate.

## Limits of the evidence

* The draft test used 12 simple cases, so a defect rate of up to 24% is still possible.
* Reading the notes showed internal wording in two of them (D04 "returned as null", D12 "breach flag is set to true"). The automatic checks do not cover this.
