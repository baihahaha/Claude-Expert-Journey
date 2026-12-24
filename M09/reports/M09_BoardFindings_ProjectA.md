# Board findings: question desk assistant (Project A)

Date: 2026-12-23. Fictional engagement, not validated in production. Contains the answers to the defence in M09.6: read it after your own defence.

**Result: the pilot stays "not yet". Three items are added to the three that were already open.**

Claude Sonnet 5.6 read the reports of M03 to M08 in four roles and asked 20 questions. Many overlap. All its quotes were found in the documents. The findings below were then checked by hand.

## Blocks the pilot

| # | finding | evidence | what must happen | owner (proposed) |
|---|---|---|---|---|
| 1 | The assistant reads the lakehouse with one identity that sees all desks. | M07_AuthPosture: in the live test, a question from another desk returned its client. M07_ComplianceMapping: on-behalf-of "not yet in M06 tools". Missing in ADR-003 and in the readiness review. | Calls run with the analyst's identity, the lakehouse checks rights by row, and the test from another desk is denied. | Platform lead, signed off by Security |
| 2 | "Answers are kept for seven years" (C5) is marked "met", but the store isn't built. | M07_ComplianceMapping: "gap: content store not built". No later document shows it. | Set C5 to "open". Build the store and find a test answer in it again. Confirm zero data retention for the workspace. | Records, Security |
| 3 | The alert that found incident INC-001 is missing in the handoff. | M06_Postmortem: "keep the false_absence page". M08_Handoff lists alerts for speed, cost and failed audit writes only. | Add the alert, and a release test with the rule "must be answered". | Platform lead |

Already open in the readiness review: injection suite with the new lookup, switch-off and rollback practised, analysts trained.

## Correct in the documents

| # | finding | correction |
|---|---|---|
| 4 | ADR-003 says C3 is open, the readiness review says done. | Both: "done for the test set, open for the real book". |
| 5 | ADR-003 rejects Managed Agents because of 6.3 s. This was measured with the filing research agent (8 runs, including session creation), not with this desk. | Say so. Give data retention as the main reason: client data requires zero data retention, and Managed Agents hosted by Anthropic is not eligible. Show the cost difference of about $3,763 a month, which is mostly assumed. |
| 6 | The threat model lists the assistant's way out through MCP tools with "no mitigation yet". The injection suite tested a version with controls. No document says which version the desk runs. | List the controls that are active in the desk assistant. |
| 7 | In the injection suite, the model was never fooled in the protected version (0 of 16). So the test doesn't show that the blocks behind it work. | Test the blocks alone: call them with forbidden data. |
| 8 | The discovery document counts a reduced answer as available. The runbook knows only "switch off". 99.5% allows about 66 minutes of outage a month. | Decide: build a reduced mode, or accept that each outage counts. |

## Decide with an owner

| # | finding | open question |
|---|---|---|
| 9 | The handoff still uses a long-lived API key. M07.3 recommended short-lived tokens instead. | Accept for the pilot with a date, or change it now? |
| 10 | A stolen key also works at night, when nobody is on duty. | Who can block the key outside service hours? |
| 11 | No document says what a wrong figure can cost, or how decisions already made are corrected. | Head of Credit Risk accepts the risk in writing, or asks for more control. |
| 12 | The cost table for 40 banks keeps people and infrastructure as for one bank. | Don't use it for a business case. |
| 13 | The old research assistant runs on a model that is retired on 2027-01-22. The team is named, but no person and no date for the change. | Who does it, and when? |

## What this review can't show

* It read documents, not the running system. A gap in a document can already be closed in the code, and the other way round.
* The M08 documents were not changed. They are the state before the board met.
