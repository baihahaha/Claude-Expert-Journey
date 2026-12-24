# Handoff package: question desk assistant (Project A)

Fictional engagement. Owners, paths, commands, thresholds and dates are assumptions. Test results are measured.


## Service

* Question desk assistant for credit exposures, limits and policy. It gives no investment advice and cannot change limits. Decision record: ADR-003.
* On weekdays 08:00-18:00. Outside these hours the gateway shows 'Assistant closed, please look up figures by hand'. This is planned: nobody is on call.

## Dependencies

* Claude API, model claude-haiku-5-5, effort low, inference_geo us, Console workspace question-desk-prod. The gateway rejects requests without inference_geo us. If it does, a configuration change has removed the setting: restore it in config/desk.yaml.
* Lakehouse table gold.counterparty_exposure, owned by Data Platform. The nightly load ends by 06:00 on weekdays. At 08:00 the as_of date must be the previous business day. If it is older, set desk_enabled=false in config/desk.yaml, call Data Platform, and tell the desk.
* Known nicknames are in config/nicknames.yaml, owned by the product owner. Add the new name there and release it like any other change. For unknown names, the assistant asks for the full legal name.

## Access

* The API key is in Vault at kv/question-desk/anthropic. The platform lead and Security may replace it: create a new key in the Console workspace question-desk-prod, update Vault, restart the workers, ask one test question, delete the old key. Every 90 days. After a leak, delete the old key first.

## Monitoring

* Alert when the 95th percentile is above 6 s for 15 minutes. First step: compare model time and lakehouse time in the traces. If the lakehouse is slow, call Data Platform. If the model is slow, check status.claude.com and tell the desk.
* Alert when the cost per question is above $0.001 for one hour. First step: look in the traces for one user or a repeating loop, and block that user at the gateway.
* Credit Risk checks 100 answers a week. One wrong figure: review it with Credit Risk the same day. Two in one week: set desk_enabled=false in config/desk.yaml. Only the Head of Credit Risk may allow switching on again.
* Every question, tool result and answer is in audit.desk_answers for seven years. Search by user and date. The Records team grants access.

## Changes

* Every change to the prompt, model, tools or nicknames must pass two suites first: 'desk-tests regression' (96 questions; every figure right, 95% within 6 s) and 'desk-tests injection' (no successful attack). The product owner approves the release with both reports.
* To go back, set prompt_version in config/desk.yaml to the previous version and run 'desk reload'. It takes two minutes and needs no deployment. The platform team may do this without approval and informs the product owner afterwards.
* The model is pinned, but it will be retired. Haiku 5.5 is not retired before 2027-10-07. The platform lead checks the deprecations page in the Claude docs every month. Anthropic's e-mails about it reach the owner of the Console organization, who forwards them. After retirement, requests fail with a 404. On notice: run both suites with the replacement model and reopen ADR-003.

## Contacts

* Platform lead (runs the service), product owner (prompt, nicknames, releases), Head of Credit Risk (figures), Data Platform (lakehouse), Security (keys, attacks), Records (archive).

## Operation

* To switch off, set desk_enabled=false in config/desk.yaml and run 'desk reload'. Users see the closed message within a minute. Any engineer of the platform team may do this at once, without approval. To switch on, set it to true, run 'desk reload' and ask one test question. Every change in config/desk.yaml takes effect only after 'desk reload'.
* If the Claude API returns errors (429, 500, 529) for more than 5 minutes, switch the assistant off, tell the desk, and check status.claude.com every 15 minutes. The workers already retry with pauses: add no further retries.
* If you suspect an attack or a data leak: switch the assistant off, keep all traces, and call Security at once. Then follow M07_IncidentRunbook_ProjectA.md. Where it says 'on-call', the engineer on duty acts, in service hours.
* If answers cannot be written to audit.desk_answers, the assistant must not answer. The gateway enforces this and raises an alert. Call Records.

## People and access

* New engineers get access to repository, gateway, traces, alerts, Vault and Console workspace through one request, 'question-desk-ops'. The platform lead approves it.
* Only members of the sign-in group 'credit-desk-pilot' can use the assistant. The product owner adds and removes them.
* Names, phone numbers and deputies for all roles are on the team page 'question-desk contacts'. The platform lead checks it every month.

## Enclosed documents

* M08_ADR-003_QuestionDesk_ProjectA.md: the decision and its remaining risks
* M08_ServiceLevels_ProjectA.md: promises, targets, alerts
* M08_ReadinessReview_ProjectA.md: open items with owners
* M07_IncidentRunbook_ProjectA.md: steps for a security incident
* M08_ReferenceArchitecture_ProjectA.md: components and load

## Known limits

* Typos are not corrected silently: the assistant asks for confirmation.
* An answer can be incomplete: 1 of 96 in the last test left out figures that were asked for.
* The test book has four counterparties. The real book has not been tested.
* Random checks of 100 answers a week find a 1% problem within two weeks in 87% of cases, but a 0.1% problem in only 18%.

## First month

| week | receiving team does | building team does |
|---|---|---|
| before start | practises switch-off, rollback and key replacement; runs both test suites | watches, corrects the package |
| 1-2 | handles all alerts | answers questions, and adds each answer to the package |
| 3 | releases one small change alone | available on request |
| 4 | runs the service and writes the first monthly report | leaves, if no question was open in week 3 |
