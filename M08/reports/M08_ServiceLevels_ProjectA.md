# Service levels: question desk assistant (Project A)

Fictional engagement. Owners, paths, commands, thresholds and dates are assumptions. Test results are measured.


Service hours: weekdays, 08:00-18:00. Measured per calendar month, during service hours only.

## Promises, targets and alerts

| what | promise to the desk (SLA) | internal target (SLO) | alert | measured so far |
|---|---|---|---|---|
| Speed | 95% of answers within 6 s, per month | 95% within 5 s | 95th percentile above 6 s for 15 minutes | test: 95th percentile about 4 s; peak not tested |
| Answers available | 99.5% of questions answered within 30 s, in service hours | 99.7% | more than 2% errors for 5 minutes | not measured yet; the pilot will show it |
| Right figures | weekly check of 100 answers, results shared with the desk | no wrong figure | any wrong figure | test: no wrong figure |
| Up-to-date data | each answer shows the date of its data | data from the previous business day at 08:00 | older data at 08:00 | not measured yet |
| Cost | no promise to the desk | at most $0.001 per question | above $0.001 for one hour | test: about $0.0003 |

## Error budget at 99.5%

| analysts | questions a month | may fail | same as a full outage of (minutes) |
|---|---|---|---|
| 20 | 14667 | 73 | 66 |
| 60 | 44000 | 220 | 66 |
| 120 | 88000 | 440 | 66 |

When the budget is used up, only fixes are released until the end of the month.

## What we do not promise

* **A percentage of right answers.** We promise the weekly check and share its results.
* **The same wording each time.** The facts are the same; the words can differ.
* **That the model never changes.** It is pinned, tested before each change, and replaced before it is retired.
* **Service outside 08:00-18:00.**

## Before this goes into a contract

* Confirm 99.5% availability with pilot data.
* Confirm the 6 s limit with a load test at the morning peak.
