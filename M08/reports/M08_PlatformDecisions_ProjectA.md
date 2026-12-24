# M08.4 Platform and runtime decisions: Project A

Fictional engagement. Platform facts were read from the docs on 2026-12-23. Check them again before acting on this document.

## Decision 1: platform

* **US bank (first customer):** Claude API with `inference_geo: "us"`. If the bank wants to buy through AWS, Claude Platform on AWS offers the same setting.
* **EU banks (later):** Amazon Bedrock with an EU inference profile, or Google Cloud (Google managed) with the `eu` endpoint. These are the only two options with EU-only inference. Confirm that the chosen model is offered in the chosen region.
* **Consequence:** the question desk uses only features offered on both platforms: caching, structured outputs, citations and tool search. The nightly scan uses the Batch API, so it needs another solution for EU banks.
* **Changes the decision:** EU inference on the Claude API, or a customer who requires AWS as the only data processor.

## Decision 2: runtime

* **Question desk:** own loop on the Messages API. Turns are short, and the 6 s p95 limit rules out Managed Agents, which took 6.3 s at the median in M03.8.
* **Filing research:** Managed Agents, if keeping the session history at the provider is acceptable. If zero data retention is required, use the Agent SDK, or ask for access to self-hosted Managed Agents.
* **Remaining risk:** Managed Agents is in beta, so its behaviour and interface can change.

## Feature table

| feature | Claude API | Claude Platform on AWS | Amazon Bedrock | Google Cloud (Anthropic managed) | Google Cloud (Google managed) | Foundry (hosted on Azure) | Foundry (hosted on Anthropic) |
|---|---|---|---|---|---|---|---|
| Prompt caching | stable | stable | stable | stable | stable | stable | stable |
| Structured outputs | stable | stable | stable | stable | stable | stable | stable |
| Citations | stable | stable | stable | stable | stable | stable | stable |
| Tool search | stable | stable | stable | stable | stable | stable | stable |
| Message Batches | stable | stable | - | stable | - | - | - |
| Files API | stable | stable | - | stable | - | - | stable |
| Agent Skills | stable | stable | - | stable | - | - | stable |
| MCP connector | beta | beta | - | beta | - | beta | beta |
| Code execution | stable | stable | - | stable | - | - | stable |
| Web search | stable | stable | - | stable | stable | stable | stable |
| Web fetch | stable | stable | - | stable | - | stable | stable |
| inference_geo setting | stable | stable | - | stable | - | - | - |
| Server-side fallback | beta | - | - | beta | - | - | - |
| Managed Agents | beta | beta | beta | beta | - | - | - |
| Self-hosted sandboxes | beta | beta | - | beta | - | - | - |

## Platform fit by situation

| platform | A. US bank, question desk | B. AWS must be the only data processor | C. EU bank, inference only in the EU | D. Nightly scan with the Batch API | E. Managed Agents, bought through AWS | F. Managed Agents, EU inference, Google Cloud |
|---|---|---|---|---|---|---|
| Claude API | fits | data processor is Anthropic | no EU-only inference | fits | not bought through AWS | no EU-only inference; not bought through Google |
| Claude Platform on AWS | fits | data processor is Anthropic | no EU-only inference | fits | fits | no EU-only inference; not bought through Google |
| Amazon Bedrock | fits | fits | fits | no Message Batches | fits | not bought through Google |
| Google Cloud (Anthropic managed) | fits | data processor is Anthropic | no EU-only inference | fits | not bought through AWS | no EU-only inference |
| Google Cloud (Google managed) | fits | data processor is Google | fits | no Message Batches | not bought through AWS; no Managed Agents | no Managed Agents |
| Foundry (hosted on Azure) | fits | data processor is Anthropic | no EU-only inference | no Message Batches | not bought through AWS; no Managed Agents | no EU-only inference; not bought through Google; no Managed Agents |
| Foundry (hosted on Anthropic) | no US-only inference | data processor is Anthropic | no EU-only inference | no Message Batches | not bought through AWS; no Managed Agents | no EU-only inference; not bought through Google; no Managed Agents |

## Capacity plan

| banks | questions/min | tier | tightest limit | used |
|---|---|---|---|---|
| 1 | 25.0 | Start | output tokens/min | 2% |
| 10 | 250.0 | Start | output tokens/min | 18% |
| 40 | 1000.0 | Build | output tokens/min | 28% |
| 100 | 2500.0 | Scale | requests/min | 43% |

## Monthly cost of the question desk ($)

| item | 1 bank(s), own loop | 1 bank(s), Managed Agents | 40 bank(s), own loop | 40 bank(s), Managed Agents |
|---|---|---|---|---|
| tokens | 29 | 29 | 1142 | 1142 |
| session time | 0 | 12 | 0 | 493 |
| infrastructure | 600 | 100 | 600 | 100 |
| running it (people) | 4400 | 1980 | 4400 | 1980 |
| build, spread over 3 years | 1467 | 611 | 1467 | 611 |
| total per month | 6495 | 2732 | 7609 | 4326 |

Measured: token cost and session time per question. From the docs: session-hour price and US-only factor. Everything else is an assumption.
