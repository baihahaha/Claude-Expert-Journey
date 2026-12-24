# M09.1 CCAR-F audit (guide v1.1, checked 2026-12-23)

The curriculum listed all 30 task statements as covered. Checked against the notebooks, 94 of 119 points are covered, 16 are thin and 9 are missing.
Section 2 of `M0900_CCARF_Audit.ipynb` has a short note for each of these gaps.

## Coverage by task statement

| task | title | covered points | notebooks |
|---|---|---|---|
| 1.1 | Agentic loops | 4/4 | M0301 |
| 1.2 | Coordinator and subagents | 3/4 | M0303 |
| 1.3 | Spawning subagents and passing context | 3/4 | M0303, M0305 |
| 1.4 | Enforcement and handoff | 3/4 | M0302 |
| 1.5 | Hooks | 4/4 | M0302, M0305 |
| 1.6 | Task decomposition | 2/3 | M0300, M0303 |
| 1.7 | Sessions: resume and fork | 4/4 | M0304, M0504 |
| 2.1 | Tool descriptions and boundaries | 3/4 | M0106, M0400 |
| 2.2 | Structured tool errors | 4/4 | M0400, M0402 |
| 2.3 | Tools per agent, tool_choice | 3/4 | M0106, M0400, M0303 |
| 2.4 | MCP servers in Claude Code and agents | 4/5 | M0402, M0502, M0405 |
| 2.5 | Built-in tools | 2/4 | M0502, M0504, M0500 |
| 3.1 | CLAUDE.md hierarchy | 5/5 | M0501 |
| 3.2 | Commands and skills | 5/5 | M0502, M0404 |
| 3.3 | Path-specific rules | 2/3 | M0501 |
| 3.4 | Plan mode or direct execution | 3/3 | M0504, M0503 |
| 3.5 | Iterative refinement | 3/4 | M0504, M0202 |
| 3.6 | Claude Code in CI/CD | 4/4 | M0505 |
| 4.1 | Explicit criteria | 1/4 | M0202, M0505 |
| 4.2 | Few-shot examples | 1/3 | M0202 |
| 4.3 | Structured output | 4/4 | M0103, M0106, M0203 |
| 4.4 | Validation and retry | 4/4 | M0203 |
| 4.5 | Batch processing | 5/5 | M0110 |
| 4.6 | Multi-pass and independent review | 2/3 | M0303, M0505, M0507 |
| 5.1 | Keep critical facts | 4/4 | M0204, M0206 |
| 5.2 | Escalation and ambiguity | 0/4 | M0302 |
| 5.3 | Error propagation | 3/4 | M0304, M0303 |
| 5.4 | Large codebases | 4/4 | M0504, M0206, M0304 |
| 5.5 | Human review and calibration | 2/4 | M0605, M0704, M0203 |
| 5.6 | Provenance and uncertainty | 3/4 | M0303 |

## Gaps found

| task | point | result |
|---|---|---|
| 1.4 | split a request with several concerns | missing |
| 1.6 | per-file pass plus cross-file pass | missing |
| 2.3 | small cross-role tool (verify_fact) | missing |
| 2.5 | Grep first, then Read along the imports | missing |
| 3.3 | rules instead of many directory files | missing |
| 3.5 | all issues at once, or one by one | missing |
| 4.1 | false positives cost trust | missing |
| 4.1 | switch off noisy categories | missing |
| 4.6 | local passes plus integration pass | missing |
| 1.2 | check for gaps, then delegate again | thin |
| 1.3 | several spawn calls in one response = parallel | thin |
| 2.1 | system prompt wording can override | thin |
| 2.4 | existing server before own server | thin |
| 2.5 | fallback Read + Write | thin |
| 4.1 | severity levels with examples | thin |
| 4.2 | examples for varied document formats | thin |
| 4.2 | show the reasoning for a choice | thin |
| 5.2 | mood and self-rated confidence are poor signals | thin |
| 5.2 | policy gap: escalate | thin |
| 5.2 | request for a person: at once | thin |
| 5.2 | several matches: ask | thin |
| 5.3 | recover locally first | thin |
| 5.5 | averages hide weak segments | thin |
| 5.5 | field-level confidence | thin |
| 5.6 | established vs contested in the report | thin |

## Method and limits

* Method: text search, a second opinion by Claude Haiku with checked quotes, then reading of the weak points.
* The points are a summary of the guide's bullets. Passages that both checks found strong were not all read.
