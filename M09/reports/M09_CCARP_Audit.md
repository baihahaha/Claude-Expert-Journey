# M09.2 CCAR-P audit (guide v1.1, effective 2026-12-07, checked 2026-12-23)

175 of 185 points are covered, 8 are thin and 2 are missing. 30 of 39 objectives have no gap.
Section 4 of `M0901_CCARP_Audit.ipynb` has a note for each gap.

## Coverage by objective

| objective | title | covered points | lessons |
|---|---|---|---|
| 1.1 | Delegation between Claude and people | 3/3 | M0801, M0704 |
| 1.2 | End-to-end architecture evaluation | 4/4 | M0802, M0800 |
| 1.3 | Architectural pattern selection | 4/4 | M0300, M0404 |
| 1.4 | Orchestrator and subagent decomposition | 4/5 | M0303, M0304, M0604 |
| 1.5 | Value-based decisions | 2/4 | M0801, M0608 |
| 1.6 | Deployment surface and runtime | 4/5 | M0803, M0705, M0307 |
| 2.1 | Model tier selection | 4/4 | M0200, M0608 |
| 2.2 | System prompt diagnosis | 4/4 | M0201, M0207 |
| 2.3 | Prompting technique selection | 5/5 | M0202, M0203, M0102 |
| 2.4 | Context composition and token economics | 4/4 | M0204, M0104 |
| 2.5 | Cache breakpoints and packaging | 5/5 | M0205, M0105 |
| 2.6 | Effort and context lifecycle | 5/5 | M0206, M0102 |
| 3.1 | Least-privilege tools | 4/4 | M0400, M0702, M0405 |
| 3.2 | Authentication and authorization posture | 5/5 | M0702, M0403 |
| 3.3 | Relieving the binding constraint | 3/4 | M0608, M0407, M0406 |
| 3.4 | Instrumentation and monitoring gaps | 5/5 | M0605, M0606 |
| 3.5 | Retrieval architecture selection | 6/6 | M0406, M0407 |
| 3.6 | Connection mechanism selection | 4/4 | M0405, M0402 |
| 3.7 | Progressive discovery versus loading everything | 4/4 | M0405, M0404 |
| 3.8 | Production reliability controls | 5/5 | M0400, M0111, M0607 |
| 4.1 | Evaluation coverage gaps | 4/4 | M0600, M0606 |
| 4.2 | Evaluations from business processes | 4/4 | M0600, M0601 |
| 4.3 | LLM-as-judge design and bias | 5/6 | M0602, M0609 |
| 4.4 | Experimental design | 6/6 | M0603 |
| 4.5 | Root cause from logs and traces | 4/5 | M0606, M0207 |
| 4.6 | Cost and latency optimization | 5/5 | M0608, M0205, M0604 |
| 4.7 | Model version migration | 4/5 | M0609 |
| 5.1 | Guardrail placement | 4/4 | M0703, M0701 |
| 5.2 | Prompt injection | 5/5 | M0701, M0404, M0700 |
| 5.3 | Risk assessment and ranking | 4/4 | M0700, M0707 |
| 5.4 | Human-in-the-loop checkpoints | 5/6 | M0704, M0302 |
| 5.5 | Controls for compliance obligations | 6/6 | M0705, M0803 |
| 5.6 | Bias source and mitigation | 4/5 | M0706 |
| 6.1 | Unsupportable commitments | 5/5 | M0800, M0805 |
| 6.2 | Architecture decision records | 5/5 | M0804 |
| 6.3 | Operational handoff | 4/4 | M0805, M0707 |
| 7.1 | Packaging Claude Code workflows | 6/6 | M0506, M0502 |
| 7.2 | Agent SDK and Claude Code configuration | 6/6 | M0503, M0305, M0505 |
| 7.3 | Accountability for AI-generated code | 5/5 | M0507, M0505 |

## Gaps found

| objective | point | result |
|---|---|---|
| 5.4 | the gate stops the one action, other work continues | missing |
| 5.6 | difference in results is not yet proof of bias: check legitimate factors | missing |
| 1.4 | one trace or correlation id across all agents | thin |
| 1.5 | compare features across value pillars such as efficiency, transformation, productivity, cost and SLA | thin |
| 1.5 | value counted as a measurable business outcome, not as usage or model quality | thin |
| 1.6 | zero data retention is about how long data is kept, not where it is processed | thin |
| 3.3 | a change that helps the other metric doesn't solve the problem | thin |
| 4.3 | correct the bias that the evidence shows, not all of them | thin |
| 4.5 | model mismatch: fails with correct context and prompt, a stronger model passes | thin |
| 4.7 | plan backwards from the retirement date | thin |

## Method and limits

* Claude Haiku read the complete lessons for each objective and quoted its evidence. Code checked the quotes. The weak points were then read again.
* Lessons, points and final verdict have the same author. This is not an independent audit.
* "Covered" means explained in a lesson. The learner's own level is measured by the self-test (`runs/m0901_my_score.json`, once it is complete).
