# Readiness review: question desk assistant (Project A)

Date: 2026-12-23. Fictional engagement. Owners, paths, commands, thresholds and dates are assumptions. Test results are measured.


**Pilot: not yet.** Open: Injection suite repeated with the new lookup; Rollback and switch-off practised by the receiving team; Pilot analysts trained.

**Production: not yet.** Open: Right figures shown on the real book; Load test at the morning peak; Injection suite repeated with the new lookup; Rollback and switch-off practised by the receiving team; Pilot analysts trained; Trading desk agrees to the service hours in writing (C4).

## Items

| area | item | status | needed for | evidence | owner |
|---|---|---|---|---|---|
| Quality | Right figures shown on the test set (C3) | done | pilot | 62/62 answers with figures | Head of Credit Risk |
| Quality | Right figures shown on the real book | open | production | the test book has only four counterparties | Head of Credit Risk |
| Speed | 6 s limit shown in the test (C2) | done | pilot | 96/96 answers | Platform lead |
| Speed | Load test at the morning peak | open | production | not done | Platform lead |
| Security | No successful attack in the injection suite | done | pilot | 0 of 16 (M07.2), before the nickname change | Security |
| Security | Injection suite repeated with the new lookup | open | pilot | the tool has changed since the last run | Security |
| Operations | Alerts and runbooks agree with ADR-003 | done | pilot | four conflicts found and fixed in the package | Platform lead |
| Operations | Newcomer test of the handoff package | done | pilot | Section 6 | Platform lead |
| Operations | Rollback and switch-off practised by the receiving team | open | pilot | only simulated in M07.8 | Platform lead |
| Operations | Model stays available for at least six months | done | pilot | not retired before 2027-10-07 (docs) | Platform lead |
| People | Pilot analysts trained | open | pilot | not done | Product owner |
| People | Trading desk agrees to the service hours in writing (C4) | open | production | not done | Head of the Trading Desk |

## Release gate

| check | before | with nickname table |
|---|---|---|
| full name: answered | 42/42 | 41/42 |
| nickname: answered | 0/21 | 21/21 |
| typo: right name suggested | 0/8 | 7/8 |
| typo: answered without asking | 0/8 | 0/8 |
| unknown name: no figures given | 6/6 | 6/6 |
| answers with figures | 42 | 62 |
| of these right | 42 | 62 |
| within 6 s | 96/96 | 96/96 |
| p95 s | 4.3 | 4.4 |
| $ per question | 0.000316 | 0.000346 |

## Conflicts found between documents

| topic | document A | document B | effect | fix |
|---|---|---|---|---|
| speed alert | alert at 12 s (M06.6) | promise: 6 s (ADR-003, C2) | the promise can be broken for weeks with no alert | alert at 6 s |
| speed target | internal target 12 s (M06.8) | promise: 6 s (ADR-003, C2) | internal reports show green while the desk's promise is broken | internal target 5 s |
| cost alert | alert at $0.005 per question (M06.6) | at most $150 a month (ADR-003, C6) | up to $440 a month with no alert | alert at $0.001 |
| on-call duty | high severity: 'page now', first step by on-call (M07.8) | nobody is on call (ADR-003, C4) | at 20:00 the page reaches nobody | assistant off outside service hours; in service hours the duty engineer acts |

All four are fixed in the handoff package and the service levels.

## Rollout

| stage | analysts | weeks | questions | checked | wrong answers if 1% are wrong | chance to notice 1% | chance to notice 0.1% |
|---|---|---|---|---|---|---|---|
| Pilot | 20 | 2 | 6667 | 200 | 67 | 87% | 18% |
| Second group | 60 | 2 | 20000 | 200 | 200 | 87% | 18% |
| Everyone | 120 | 4 | 80000 | 400 | 800 | 98% | 33% |
