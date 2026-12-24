# ClaudeExpert — Master Curriculum Review & Master Curriculum V2.0

**Review date:** 18 December 2026
**Baseline reviewed:** Master Curriculum V1.0
**Status:** Proposed for approval. Teaching continues from M01.5.3 once approved.

**Evidence markers used throughout**

| Marker | Meaning |
|---|---|
| **[V]** | Verified against an official source listed in §11 |
| **[J]** | Professional judgment (curriculum design, not a documented fact) |
| **[U]** | Could not be verified; treat as provisional |

---

## 1. Executive Assessment

### 1.1 Verdict

V1.0 is a **sound skeleton with the right ten modules in the right order**. It does not need redesign. It does need **targeted structural amendments**, enough to justify labelling the result **V2.0**:

1. Exam coverage was asserted at domain level only. The official guide defines **39 skill objectives** for CCAR-P and treats **30 CCAR-F task statements** as assumed knowledge [V]. V1.0 maps neither.
2. Several mechanisms have **two owners** in V1.0, for example context editing and compaction in both M01 and M02, and "system-level retries" in M06 against D3 "Production Reliability Controls". Several high-weight objectives have **no clear owner**: deployment-surface selection, human/Claude task delegation, LLM-judge bias, model deprecation migration, supply-chain risk.
3. The platform has moved on since V1.0 was written: Managed Agents resources, OpenTelemetry, data residency controls, EFS/ZDR eligibility, the subagent tool renamed from `Task` to `Agent`, and MCP spec 2026-07-28 [V]. V1.0 lists these as bullets or omits them.
4. The exam rewards **reasoning from artifacts** (logs, traces, configs, ADRs, handoff packages) [V]. The lab method builds components well but does not train artifact review.

### 1.2 Scorecard

| Dimension | V1.0 | V2.0 (target) | Basis |
|---|---|---|---|
| Certification alignment | Medium: domain weights correct, objectives unmapped | High: 39 + 30 objectives mapped | [V] guide text |
| Technical completeness | Medium-high | High | [V] platform docs, [J] |
| MECE quality | Medium: ~8 dual-owned topics | High: one owner per capability (§4) | [J] |
| Enterprise relevance | High | High | [J] |
| Engineering depth | High for M01 (verified from repo), unspecified later | Explicit per-module deliverables | Repo inspection, [J] |
| Learning efficiency | Medium: M08 carries generic EA content | Higher: generic content removed | [J] |
| Practical coverage | Good capstones, built too late | Capstones built incrementally from M03 | [J] |

### 1.3 Verified facts that drive the redesign

- **Domains and weights:** CCAR-P v1.1 (effective 7 Dec 2026) has 7 domains weighted 18/13/21/17/16/7/8. **Your baseline table is correct.** [V]
- **Format:** 70 items (60 scored), scenario-based, 120 min, cut score 720/1000. [V]
- **Superseded guide:** the earlier guide, also labelled "v1.1" but dated November 2026, had 63 items and weights 17/13/19/16/14/14/7. Several study sites still quote it. **Do not use it.** [V]
- **Foundations is assumed knowledge:** "the scope of that certification is assumed knowledge for this exam." [V] CCAR-F v1.1 has 5 domains and 30 task statements. [V]
- **Named technologies:** the guide names the Claude Developer Platform, Agent Skills, Claude Code, Agent SDK, MCP and Managed Agents. It also names four surfaces (Anthropic API, Bedrock, Vertex AI, Microsoft Foundry) and three runtimes (Messages API loop, self-hosted Agent SDK or headless Claude Code, Managed Agents). [V]
- **Recommended preparation:** "Design and deliver at least one end-to-end Claude solution in production, including model and deployment-surface selection, prompt and context engineering, retrieval or tool integration, an evaluation suite, observability, and layered guardrails." [V] Project A must satisfy this literally.

### 1.4 Completed work assessment

The M01 notebooks and modules in the repo were inspected. They are **above the depth the exam requires**: caching, cache diagnostics, context editing, compaction, preserved thinking, strict tools, server tools and programmatic tool calling. No M01 remediation is needed. Some M01 content belongs to topics V1.0 assigned to M02. V2.0 **re-labels** that content as M01-owned mechanism rather than asking you to repeat it. [J]

---

## 2. Identified Gaps and Structural Issues

| ID | Module | Issue | Evidence / rationale | Severity | Recommended action |
|---|---|---|---|---|---|
| G01 | All | Exam mapping exists only at domain level. 39 CCAR-P objectives and 30 CCAR-F task statements are unmapped. | Guide §5: "skills against which exam items are written". CCAR-F stated as assumed knowledge. [V] | **Critical** | Objective-level matrix (§5); M09 audits against it |
| G02 | M00, M08 | Deployment-surface selection is only conceptual. The guide expects decisions on data residency, feature lag, data processor and runtime availability. | D1 objective and Sample 1 [V]. Docs list 5 surfaces incl. **Claude Platform on AWS** [V] | **Major** | M08.4 owns the decision. M01.8 adds API-level surface differences. M00 delta note. |
| G03 | M03 | Managed Agents is a single bullet. It is a full resource model: agents, environments, sessions, events, vaults, permission policies, memory stores, outcomes, self-hosted sandboxes. It is **not ZDR-eligible** except self-hosted under Legacy ZDR. | Managed Agents docs [V]; D1 runtime objective [V] | **Major** | New chapter M03.7, plus runtime comparison M03.8 |
| G04 | M01, M02 | Dual ownership of prompt caching, context editing and compaction. M01 already teaches the mechanisms; V1.0 lists them again in M02. | Repo: `M0105_CacheAndContext.ipynb` §2–8 | **Major** | M01 owns mechanism. M02 owns strategy: placement, lifecycle choice, memory. |
| G05 | M01, M03, M04, M06 | Reliability is split without a rule. Exam D3 "Production Reliability Controls" (idempotency, backoff, fallback routing) sits under Integration. V1.0 puts "system-level retries" in M06. | Guide D3 + Sample 2 [V] | **Major** | Four-layer reliability ownership (§4 row R) |
| G06 | M06 | Observability is generic. The platform now has GA OpenTelemetry (SDK + API tracing), the Managed Agents session viewer and Claude Code OTel. Two objectives target instrumentation gaps and trace-based diagnosis. | Release notes 16 Dec 2026 [V]; D3/D4 objectives [V] | **Major** | M06.6 and M06.7 made concrete |
| G07 | M06 | Missing evaluation specifics: judge biases (position, verbosity, self-preference, drift), trials per case vs run-to-run variance, groundedness, segment-level accuracy, stratified sampling, confidence calibration, deprecation-driven migration. | D4 objectives [V]; CCAR-F 5.5 [V] | **Major** | M06.3, M06.4, M06.6, M06.10 |
| G08 | M07 | Missing security specifics: injection via **MCP responses and third-party Skills**, supply-chain risk, token/quota exhaustion as a risk category, inference geo vs workspace geo, ZDR/EFS/HIPAA-ready feature eligibility, Compliance API, tenant isolation. | D5 objectives [V]; data-retention docs [V] | **Major** | M07.1–M07.6 rebuilt around these |
| G09 | M03, M07, M08 | Human-in-the-loop has three owners and no boundary rule. Exam distinguishes design-time delegation (D1), gate placement (D5) and enforcement mechanics (CCAR-F 1.4/1.5). | [V] | **Major** | M08.2 delegation, M07.5 gate placement, M03.3 mechanics |
| G10 | All labs | No practice reasoning from artifacts produced by others. | Guide §6: "exam scenarios present such artifacts and expect you to reason from them" [V] | **Major** | 1–2 short artifact-review drills per module from M02; bank consolidated in M09.3 |
| G11 | M04 | Overloaded and internally unordered: tools, MCP, Skills, RAG and data integration share one flat list. | [J] | **Major** | Keep one module, split into Part A Capability Integration and Part B Knowledge Integration |
| G12 | M02 | Structured-output **application patterns** have no owner: nullable fields to stop fabrication, "other"+detail enums, validation-retry with error feedback, limits of retry, self-correction fields. M01 owns only the mechanism. | CCAR-F 4.3/4.4 [V] | **Major** | M02.4 |
| G13 | M03 | Multi-agent context passing, provenance (claim-source mapping), error propagation and crash-recovery manifests are unassigned. | CCAR-F 1.3, 5.3, 5.4, 5.6 [V] | **Major** | M03.4, M03.5 |
| G14 | M05 | Missing items: plugin **marketplace** distribution, central-vs-team controls, `auto`/`dontAsk` modes, `allowedProviders`, apps gateway, accountability for AI-generated code. | D7 objectives [V]; Claude Code docs [V] | **Major** | M05.4, M05.7, M05.8 |
| G15 | M00, M03, M05 | Terminology drift. "Agent Runtime/Harness" is used loosely. Docs call Managed Agents "a prebuilt agent harness". The subagent tool is now **`Agent`** (the exam still says `Task`). Vertex appears as "Claude Models on Google Cloud" or "Google Cloud's Agent Platform". "MCP lifecycle" reflects pre-2026-07-28 session semantics. | Agent SDK docs, platform docs, MCP spec [V] | **Minor** | Terminology table in M00 delta note; both names taught where the exam lags |
| G16 | M08 | Generic enterprise content (DR, capacity planning, generic multi-tenancy, change management) without the Claude-specific angle. | [J] | **Minor** | Reframe to rate-limit capacity, priority tier, workspace isolation, model deprecation lifecycle. Drop generic EA theory. |
| G17 | M03, M05 | Hooks, permissions and subagents appear in both M03 and M05 at the same level. The Agent SDK and Claude Code share one harness. | Agent SDK docs [V] | **Minor** | M03 owns harness semantics via the SDK. M05 owns file/settings configuration and team distribution. |
| G18 | Capstones | Projects are positioned at the end. The exam's preparation advice implies one system built and operated across the programme. | [V] guide §6 | **Minor** | Project A built incrementally from M03; Project B from M05 |
| G19 | M09 | No CCAR-F milestone. CCAR-F covers most of M01–M05 and validates the assumed knowledge cheaply. | [V] CCAR-F scope; [J] | **Optional** | Optional CCAR-F sitting after M05 |
| G20 | Various | Newer capabilities unplaced: advisor tool, task budgets, mid-conversation system messages, message threads, async tools, MCP tunnels, dynamic workflows, classifier refusals and fallback. | Features overview [V] | **Optional** | Placed at brief depth in §3; not exam-critical |

**Retained without change:** module numbering, layer structure, the M00→M09 sequence, the M01 toolkit method, and both capstone concepts.

---

## 3. Master Curriculum V2.0

**Legend for chapter status:** ✅ completed · ▶ in progress · ○ planned · ★ new or changed in V2.0

> **Assumption about M01 numbering.** I mapped your notebooks to chapters as below, with `M01.5.3` matching `M0108_ServerTools.ipynb`. If your approved M01 numbering differs, the content stays the same and only the labels change.

### Layer 1 — Claude Technical Foundations

---

#### M00 — Claude Ecosystem & Platform ✅ (retained)

| Attribute | Content |
|---|---|
| Primary responsibility | Conceptual map of Anthropic products, surfaces and their relationships. **What exists and why**, never how to call or configure it. |
| Learning objectives | Explain each product's role; place any capability on the map; state what each surface and runtime is for. |
| Chapters | Completed chapters retained unchanged. ★ **M00.D Delta note** (≈1 h reading, no lab): (1) five deployment surfaces and who is data processor on each; (2) Managed Agents resource model at concept level; (3) terminology table (`Task`→`Agent` tool, Google Cloud naming, "agent harness", Claude Platform); (4) Claude 5 model family positioning. |
| Included | Product taxonomy, surfaces, runtimes, ecosystem architecture, conceptual selection. |
| Excluded | Any API mechanics (M01), configuration (M03/M05), deployment decisions under constraints (M08). |
| Prerequisites | None. |
| Deliverables | Ecosystem map (existing) + delta note. |
| Exam mapping | Supports D1, D2; CCAR-F background. |
| Competency outcome | Can place any Claude capability in the ecosystem and explain its role. |

---

#### M01 — Claude API Engineering ▶

| Attribute | Content |
|---|---|
| Primary responsibility | The **wire-level contract** of the Claude API: requests, responses, protocols, mechanisms, failure semantics. One API interaction or one tool round trip at a time. |
| Learning objectives | Implement, inspect and troubleshoot any Messages API interaction without frameworks. Predict API behaviour, costs and failure modes from the request. |
| Prerequisites | M00. |
| Exam mapping | Primary for CCAR-F API knowledge (stop_reason, tool_choice, batches, structured output mechanics). Supports D2, D3, D4. |

**Chapters**

| Chapter | Scope | Status |
|---|---|---|
| M01.1 Platform access & client engineering | API keys, SDK client configuration, raw HTTP inspection, Models API capability discovery, versioning and beta headers, pagination | ✅ |
| M01.2 Messages contract & generation control | Roles, content blocks, conversation representation, `stop_reason` taxonomy, `max_tokens`, stop sequences, streaming event basics, truncation handling | ✅ |
| M01.3 Reasoning controls & structured outputs | Extended/adaptive thinking, effort, thinking blocks and signatures, preserved thinking; `output_config.format`, strict tools, constrained decoding limits, Pydantic contract | ✅ |
| M01.4 Token, cache & context mechanisms | Token counting API, `usage` decoding, price meters, prompt-caching mechanics (breakpoints, lookback, TTL, invalidation, diagnostics), context editing, compaction **mechanisms**, message threads | ✅ |
| M01.5 Tool-use protocol | .1 Declarations and `tool_choice` ✅ · .2 Client-side round trip, `tool_result` errors, ID correlation ✅ · .3 Server tools, `pause_turn`, code execution container, tool search, programmatic tool calling ▶ | ▶ |
| M01.6 Multimodal & document inputs | Images, PDFs, Files API, citations, extraction from documents | ✅ |
| ★ M01.7 Asynchronous & throughput APIs | Message Batches (`custom_id`, 24 h window, 50 % price, **no multi-turn tool use**, partial-failure resubmission); production streaming (SSE event grammar, reconnection, fine-grained tool streaming); service tiers / Priority Tier; fast mode | ○ |
| ★ M01.8 API failure semantics & operational client engineering | HTTP error taxonomy (400/401/403/404/413/429/500/529); SDK retries, backoff, timeouts; rate-limit headers (RPM/ITPM/OTPM) and `retry-after`; request IDs; `refusal` stop reason, classifier refusals and SDK/server fallback **mechanics**; SDK middleware; credential options (API key, Workload Identity Federation, cloud-provider credentials); **API-level surface differences** (client classes, model ID formats, feature availability per surface) | ○ |
| ★ M01.9 Toolkit consolidation | Package the M01 modules as an installable `claudekit` package (pyproject, pytest, offline fixtures, recorded responses); API troubleshooting playbook | ○ |

| Attribute | Content |
|---|---|
| Excluded | Agent loops beyond one round trip and SDK tool runner (M03); MCP connector (M04); caching **strategy** and context-lifecycle **choice** (M02); enterprise IAM (M07); system-level fallback routing (M06); tool-side idempotency (M04) |
| Deliverables | `claudekit`: `completion_gateway`, `completion_classifier`, `reasoning_controller`, `structured_adapter`, `token_budget`, `context_diagnostics`, `tool_contract`, `tool_exchange`, `server_tools` (existing) + `batch_runner`, `resilient_client` (new), API troubleshooting playbook |
| Competency outcome | Can explain any API behaviour from first principles and build a production-grade client layer. |

---

#### M02 — Prompting & Context Engineering

| Attribute | Content |
|---|---|
| Primary responsibility | **Deciding what goes into the context window, in what form, order and lifetime**, using the mechanisms from M01. Strategy, not wire format. |
| Learning objectives | Select a model tier; diagnose and repair prompts; choose prompting techniques; design extraction schemas and retry loops; compose context under a budget; place cache breakpoints for a call pattern; choose a context-lifecycle strategy for long sessions. |
| Prerequisites | M01 (mechanisms). |
| Exam mapping | Primary for all D2 objectives; CCAR-F D4 and D5 (5.1). |

**Chapters**

| Chapter | Scope |
|---|---|
| M02.1 Model behaviour & tier selection | Claude 5 family trade-offs (latency, cost, quality), per-model prompting differences, when to change tier vs change prompt. (Empirical comparison method → M06.4.) |
| M02.2 System prompt & instruction design | Scope, format and behaviour constraints; diagnosing underspecification; avoiding over-constraint; prompt-level guardrails; mid-conversation and turn-scoped system messages; system-prompt wording that biases tool selection |
| M02.3 Prompting techniques | Zero-/few-shot (targeted ambiguous cases), prompted reasoning vs native thinking, prompt chaining, explicit categorical criteria vs vague instructions (false-positive control), examples, interview pattern |
| ★ M02.4 Structured output & extraction design | Required vs nullable fields (anti-fabrication), `other`+detail and `unclear` enums, normalization rules, validation-retry with error feedback, when retry cannot help, self-correction fields (`calculated_total` vs `stated_total`), `detected_pattern` feedback loops |
| M02.5 Context composition & token economics | Inclusion and ordering (stable → dynamic), lost-in-the-middle, case-facts blocks, trimming tool outputs, risks of progressive summarization, cost modelling at call volume |
| M02.6 Reuse & caching strategy | Breakpoint placement across call patterns, modular templates, Skill-based packaging for reuse (authoring in M04.5), cache-preserving changes (per-message effort, mid-conversation tool changes) |
| ★ M02.7 Context lifecycle & memory strategy | Choosing between context editing, compaction (threshold/on-demand/keep-tail), memory tool, scratchpad files and fresh session plus summary; implementing a memory-tool backend; reasoning-effort allocation over long sessions; task budgets |
| M02.8 Prompt & context failure diagnosis | Failure taxonomy (underspecification, conflicting instructions, position effects, stale or polluted context) and a diagnosis workflow (feeds M06.7) |

| Attribute | Content |
|---|---|
| Excluded | API mechanics (M01); runtime session state and resumption (M03); external retrieval (M04); statistical evaluation (M06); untrusted-content security (M07) |
| Deliverables | `promptkit`: versioned template registry; context assembler enforcing a token budget (uses `token_budget`); extraction pipeline with validation-retry; memory-tool storage backend; **minimal regression runner** (seed of M06 `evalkit`). Artifact drill: diagnose 3 broken system prompts. |
| Competency outcome | Can design, justify and debug the context strategy of a production Claude application. |

---

### Layer 2 — Agentic AI Engineering

---

#### M03 — Agent Architecture & Orchestration

| Attribute | Content |
|---|---|
| Primary responsibility | **How agentic systems execute**: patterns, loop control, enforcement, decomposition, multi-agent coordination, state and recovery. Covers the three official runtimes: custom loop, Agent SDK, Managed Agents. |
| Learning objectives | Choose a pattern and justify its delegation boundary; build a correct agent loop; enforce rules deterministically; decompose work across subagents; persist, resume and recover agents; implement the same agent on all three runtimes and compare them. |
| Prerequisites | M01 (tool protocol), M02 (context strategy). |
| Exam mapping | Primary for D1 Pattern Selection and Orchestrator/Subagent Decomposition; CCAR-F D1, 5.2, 5.3, 5.6. |

**Chapters**

| Chapter | Scope |
|---|---|
| M03.1 Architectural patterns | Augmented LLM; workflows (chaining, routing, parallelization, orchestrator-workers, evaluator-optimizer); autonomous agents; Skills-based patterns; deterministic vs model-driven control; delegation boundary |
| M03.2 The agent loop from first principles | On `claudekit.ToolExchange`: `stop_reason`-driven control, termination anti-patterns, turn/token/$ budgets, `pause_turn`; SDK tool runner as comparison |
| ★ M03.3 Control, enforcement & human checkpoints (mechanics) | Prerequisite gates; pre- and post-tool interception; result normalization; escalation triggers; structured handoff summaries; pause → approve → resume mechanics. (Where gates must go → M07.5.) |
| M03.4 Decomposition & multi-agent orchestration | When multi-agent is justified; coordinator/subagent hub-and-spoke; scope partitioning; parallel spawning; iterative refinement; result synthesis; independent-reviewer instances and multi-pass review; explicit context passing; **provenance (claim-source mapping, dates, conflicts)**; dynamic workflows |
| ★ M03.5 State, sessions & recovery | Session persistence; resume vs fresh-with-summary; fork; crash-recovery manifests; **structured error propagation** across agents (failure type, partial results, coverage annotations) |
| M03.6 Claude Agent SDK | `query()` and options, built-in tools, permission modes (SDK semantics), hooks lifecycle, `AgentDefinition` and the `Agent` tool (exam: `Task`), `settingSources`, depth/concurrency/spend caps, sessions |
| ★ M03.7 Claude Managed Agents | Agents, environments, sessions, events; cloud vs self-hosted sandboxes vs fully self-hosted; permission policies; vaults; memory stores; outcomes; multiagent; scheduled deployments; session budgets; webhooks; data-handling limits (ZDR) |
| ★ M03.8 Runtime comparison | Messages API loop vs Agent SDK/headless Claude Code vs Managed Agents: session state, sandboxing, hosting, feature availability, data custody. **Technical comparison only**; the enterprise decision → M08.4 |

| Attribute | Content |
|---|---|
| Excluded | Tool and MCP server implementation (M04); Claude Code file-based configuration (M05); evaluation (M06); gate-placement policy (M07); surface selection (M08) |
| Deliverables | `agentkit` custom loop on `claudekit`. **One Project A agent ("filing research agent") implemented three ways** (custom loop, Agent SDK, Managed Agents) plus a measured comparison report (latency, cost, code size, controls available). Artifact drill: diagnose 2 failed orchestration traces. |
| Competency outcome | Can design an agent system, choose its runtime on technical grounds and implement it on any official runtime. |

---

#### M04 — Tools, MCP, Skills & Knowledge Integration

| Attribute | Content |
|---|---|
| Primary responsibility | **Externally provided capabilities and knowledge**: designing, building and connecting tools, MCP servers, Skills and retrieval systems. |
| Learning objectives | Design tool contracts that select and fail well; build and consume MCP servers; author Skills; choose a connection mechanism and a discovery strategy; choose and build a retrieval architecture; integrate enterprise data safely. |
| Prerequisites | M01.5, M03.2. |
| Exam mapping | Primary for most of D3; CCAR-F D2. |

**Part A — Capability integration**

| Chapter | Scope |
|---|---|
| M04.1 Tool interface engineering | Description design, naming, split vs consolidate, I/O contracts; **structured error contract** (`isError`, category, retryable); empty result vs failure; **idempotency keys for side-effecting tools**; capability bloat and scoping (minimal footprint); context-efficient results |
| ★ M04.2 MCP architecture & protocol (spec 2026-07-28) | Hosts, clients, servers; JSON-RPC base protocol; stateless requests and per-request capability negotiation; tools, resources, prompts; elicitation; utilities; extensions (Tasks, Skills over MCP, MCP Apps); transports |
| M04.3 Building & consuming MCP servers | Python server implementation; resources as content catalogs; client-side helpers; **MCP connector** (remote servers via Messages API); MCP tunnels; community vs custom servers |
| M04.4 MCP authorization mechanics | Spec authorization flow, token handling, delegated per-user access, workload authorization grants. (Threat analysis → M07.3.) |
| M04.5 Agent Skills | SKILL.md structure, progressive disclosure, Skills API (custom/pre-built), Skills in code-execution containers, the Agent SDK and Managed Agents; versioning. (Claude Code frontmatter → M05.3.) |
| ★ M04.6 Connection mechanism & discovery strategy | MCP vs direct API/CLI vs agent-to-agent handoff (latency, security, statefulness); progressive discovery (tool search, Skills, resources) vs loading everything up front |

**Part B — Knowledge integration**

| Chapter | Scope |
|---|---|
| ★ M04.7 Retrieval architecture selection | Pre-built RAG vs agentic search with tools vs full-corpus context, chosen by corpus shape, query pattern, latency and cost |
| M04.8 RAG pipeline engineering | Chunking; embeddings (third-party provider; Claude has no embedding endpoint [U] verify at module start); hybrid lexical+vector; **contextual retrieval** and reranking; fallback configuration; index refresh and staleness; `search_result` blocks and citations for grounding |
| M04.9 Enterprise data integration | SQL/lakehouse access via tools/MCP (read-only views, query guardrails), enterprise APIs, document pipelines, integration-specific failure patterns |

| Attribute | Content |
|---|---|
| Excluded | Agent loop (M03); `.mcp.json` and Claude Code scopes (M05); threat models and IAM (M07); retrieval quality metrics (M06.5) |
| Deliverables | **Finance MCP server** (resources + tools with structured errors and idempotency) for Project A; one custom Skill; retrieval service with contextual retrieval + fallback; connection-mechanism decision memo. Artifact drill: retrieval failure after re-index. |
| Competency outcome | Can build reusable, safe-to-retry integrations and a retrieval layer fit for the data. |

---

#### M05 — Claude Code & Agentic Software Engineering

| Attribute | Content |
|---|---|
| Primary responsibility | **Claude Code as a configurable, governed engineering platform**: file and settings-based configuration, workflows, headless/CI use, team distribution and SDLC accountability. |
| Learning objectives | Configure Claude Code for a team; choose permission modes for interactive vs unattended work; run it in CI with structured output; package and distribute workflows organization-wide; preserve human ownership of AI-generated code. |
| Prerequisites | M03.6 (harness semantics), M04.3/M04.5 (MCP, Skills). |
| Exam mapping | Primary for all D7; CCAR-F D3, 2.4, 2.5. |

**Chapters**

| Chapter | Scope |
|---|---|
| M05.1 Architecture & execution model | Relationship to the Agent SDK harness; surfaces (CLI, IDE, desktop, cloud); context sources |
| M05.2 Project configuration | CLAUDE.md hierarchy, `@import`, `.claude/rules/` with `paths` globs, `/memory`, settings scopes (user/project/local/managed) |
| M05.3 Extension points | Slash commands; skills frontmatter (`context: fork`, `allowed-tools`, `argument-hint`); file-based subagents (`.claude/agents/`); hooks in settings; `.mcp.json` scopes and env expansion; built-in tool selection (Read/Edit/Write/Grep/Glob/Bash) |
| ★ M05.4 Permissions & safe autonomy | `default`, `acceptEdits`, `plan`, `auto` (classifier), `dontAsk`, `bypassPermissions`; allow/deny rules; sandboxing; choosing a mode per context |
| M05.5 Engineering workflows | Plan mode vs direct execution; Explore subagent; test-first iteration; large-codebase context (`/compact`, scratchpads, subagents); `--resume` and fork |
| M05.6 Headless & CI/CD | `-p`, `--output-format json`, `--json-schema`; GitHub Actions; PR review with prior findings; test generation; independent review instance; CI cost control |
| ★ M05.7 Team distribution & central control | Plugins (skills, hooks, subagents, commands, MCP); marketplaces; server-managed and MDM managed settings; `allowedProviders`; apps gateway; central vs team-owned controls for unattended safety |
| ★ M05.8 AI-assisted SDLC governance | Accountability for AI-generated code; review controls; attribution; DevSecOps integration; productivity measurement (method → M06) |

| Attribute | Content |
|---|---|
| Excluded | Agent SDK programmatic API (M03.6); general MCP server building (M04); enterprise security policy (M07) |
| Deliverables | **Project B core.** Target repo = this repository (`claudekit`) for authentic SDLC work. Plugin published to a private marketplace; managed-settings baseline; CI review pipeline. Artifact drill: diagnose a broken team configuration. |
| Competency outcome | Can roll out Claude Code to an engineering organization with enforceable controls. |
| Milestone | ★ **Optional CCAR-F sitting** after M05; M01–M05 cover nearly its full scope [J]. |

---

### Layer 3 — Enterprise Claude Architecture

---

#### M06 — Evaluation, Observability & Optimization *(renamed from "Evaluation, Reliability & Optimization")*

| Attribute | Content |
|---|---|
| Primary responsibility | **Measuring, observing, diagnosing and improving** Claude systems, plus system-level resilience. |
| Learning objectives | Derive evals from business decisions; build datasets and mixed-method graders; calibrate LLM judges; design interpretable experiments; instrument agentic systems; isolate root causes from traces; optimize cost and latency under a quality floor; manage model migration. |
| Prerequisites | M02–M05 (systems to evaluate). |
| Exam mapping | Primary for all D4; D3 Instrumentation Gaps and Relieving the Binding Constraint; CCAR-F 5.5. |

**Chapters**

| Chapter | Scope |
|---|---|
| M06.1 Evaluation strategy | Success criteria from business outcomes; eval per decision (model change, prompt change, release gate); metric dimensions (accuracy, **groundedness**, latency, cost, safety, security); grading targets (output, trajectory, tool calls) |
| M06.2 Datasets & test frameworks | Construction, deployed-distribution coverage, segmentation by type/field, adversarial cases, mixed methods (code, model, human graders) |
| ★ M06.3 LLM-as-judge | Rubrics; position, verbosity, self-preference and drift biases; calibration against human review; judge versioning |
| ★ M06.4 Experimental design | A/B and paired comparison; run-to-run variance; **trials per case**; sample and cost budgets; interpretability |
| M06.5 Agent & retrieval evaluation | Trajectory and tool-use evals; multi-agent evals; retrieval metrics; Managed Agents Outcomes as grader |
| ★ M06.6 Observability | OpenTelemetry (SDK + API tracing), Managed Agents session viewer, Claude Code telemetry; what to log; instrumentation for scaled agentic systems; alerting; drift monitoring; stratified sampling and confidence calibration in production |
| M06.7 Root-cause analysis | From logs and traces: prompt vs retrieval vs hallucination vs tool/subagent error vs model mismatch; post-incident eval-gap analysis |
| M06.8 Resilience engineering | **System-level** controls: model/surface fallback routing, refusal fallback policy, graceful degradation, retry budgets, circuit breakers, SLO measurement |
| M06.9 Cost & latency optimization | Telemetry analysis incl. cache hit rate; tier routing; batching; effort tuning; relieving the binding constraint at least cost to the other |
| ★ M06.10 Model lifecycle | Deprecation timelines; migration readiness; pin, re-tune, re-baseline or defer; regression suites |

| Attribute | Content |
|---|---|
| Excluded | API-level retry mechanics (M01.8); tool idempotency (M04.1); agent error propagation (M03.5); security testing (M07.8) |
| Deliverables | `evalkit` (dataset format, graders, judge calibration, experiment runner with variance analysis); OTel instrumentation and dashboards on Project A; one migration readiness report. Artifact drills: 3 trace-based root-cause cases. |
| Competency outcome | Can prove a Claude system works, detect when it stops working, and say why. |

---

#### M07 — Security, Governance & Risk Management

| Attribute | Content |
|---|---|
| Primary responsibility | **Threats, controls, compliance evidence and governance**: the security and risk view of everything built in M01–M06. |
| Learning objectives | Threat-model and rank risks; close injection paths; analyze auth posture; place layered guardrails and HITL gates; map compliance obligations to architectural controls; identify and mitigate bias by source. |
| Prerequisites | M03, M04, M05. |
| Exam mapping | Primary for all D5; D3 Authentication and Authorization Posture. |

**Chapters**

| Chapter | Scope |
|---|---|
| ★ M07.1 Threat modelling & risk ranking | Attack surface; failure modes; token and quota exhaustion; dependency and **supply-chain** risk (MCP servers, Skills, plugins); ranking by exposure |
| ★ M07.2 Prompt injection | Direct and indirect; surfaces (retrieved documents, tool results, **MCP responses**, **third-party Skills**, subagent output); controls (privilege separation, untrusted-content handling, deterministic gates, output constraints); injection testing |
| M07.3 Identity, credentials & authorization architecture | Auth posture analysis; credential exposure; privilege escalation; workload identity federation; vaults; per-user delegated MCP auth; secrets management; least privilege for agents and subagents |
| M07.4 Guardrails & safety controls | Layered guardrails (input, model, tool, output); placement against misuse paths; classifier refusals; sandboxing and isolation; Managed Agents permission policies |
| M07.5 Human-in-the-loop governance | Gate placement by **reversibility, stakes, accountability**; deterministic vs model-judged gates (why self-reported confidence fails); reviewer capacity |
| ★ M07.6 Data protection & compliance architecture | Inference geo vs workspace geo; surface choice and data processor; ZDR / EFS / HIPAA-ready feature eligibility; retention; PII detection and redaction; audit logging and Compliance API; tenant isolation; obligation-to-control mapping (financial-services cases) |
| M07.7 Responsible AI | Bias source identification (data vs prompt framing vs evaluation design); fairness evaluation; transparency |
| M07.8 Security testing & incident response | Red-teaming agentic systems; injection regression suites; incident runbooks for agent misuse |

| Attribute | Content |
|---|---|
| Excluded | Functional MCP auth flow (M04.4); Claude Code settings syntax (M05); eval methodology (M06) |
| Deliverables | Project A threat model + control matrix; injection test suite in `evalkit`; compliance-obligation mapping for a financial-services scenario. Artifact drill: find the injection path in an architecture diagram. |
| Competency outcome | Can defend a Claude design to a bank's security, risk and compliance functions. |

---

#### M08 — Enterprise Solution Architecture & Production Delivery

| Attribute | Content |
|---|---|
| Primary responsibility | **Integrating everything into a defended, delivered, operated solution** under business, regulatory and cost constraints. |
| Learning objectives | Run structured discovery; decide human/Claude delegation; evaluate end-to-end architectures; select surface and runtime under constraints; write ADRs that state residual risk; deliver from PoC to operated system with a complete handoff. |
| Prerequisites | M03–M07. |
| Exam mapping | Primary for D1 (except Pattern Selection and Orchestrator Decomposition) and all D6. |

**Chapters**

| Chapter | Scope |
|---|---|
| M08.1 Discovery & requirements | Structured discovery; LLM-specific NFRs; **spotting unsupportable commitments** in requirements and SLAs |
| ★ M08.2 Task delegation & value | Delegate / retain / collaborate per process step by reversibility, stakes, accountability; business value pillars; value-based decisions under cost or SLA ceilings |
| M08.3 Reference architectures & end-to-end evaluation | Input → processing → output → feedback; scalability, maintainability, access control; **first component to fail** under load or trust conditions; multi-tenant SaaS patterns |
| ★ M08.4 Platform & deployment decisions | Surface (Anthropic API, Claude Platform on AWS, Bedrock, Google Cloud, Foundry) × runtime × residency × feature availability × operational ownership; capacity planning against rate limits and Priority Tier; TCO |
| M08.5 Architecture decisions & communication | ADRs with explicit trade-offs and residual risk without overstating model certainty; architecture reviews; stakeholder communication |
| M08.6 Delivery lifecycle | PoC design; pilot-to-production; readiness review; rollout; **handoff packages and runbooks**; monitoring and iteration; enablement |

| Attribute | Content |
|---|---|
| Removed from V1.0 | Generic DR, availability, capacity and change-management theory not specific to Claude (you already have it) |
| Excluded | Mechanisms taught in M01–M07 (referenced, never retaught) |
| Deliverables | Project A architecture package: discovery notes, delegation map, reference architecture, surface/runtime ADR set, SLA/SLO document, readiness review, handoff package. Artifact drills: flawed ADR; incomplete handoff. |
| Competency outcome | Can lead a Claude engagement from discovery to operated production and defend every decision. |

---

### Layer 4 — Certification & Expert Assessment

#### M09 — CCAR-P Certification & Expert Assessment

| Attribute | Content |
|---|---|
| Primary responsibility | **Assessment only**: objective audit, integrated practice, readiness decision. No new technical content. |
| Chapters | M09.1 CCAR-F task-statement audit (30) · M09.2 CCAR-P objective audit (39) and targeted remediation · ★ M09.3 Artifact-reasoning bank (consolidated drills: logs, traces, configs, ADRs, handoffs, eval results) · M09.4 Integrated cross-domain case studies · M09.5 Timed mocks (original items, 70-item scenario format, weighted by domain) with explanations · M09.6 Capstone defense and readiness decision |
| Prerequisites | M00–M08. |
| Deliverables | Objective-level readiness scorecard; ≥2 full mocks ≥ target; capstone defense. |
| Exam mapping | All domains. |
| Rule | All practice items are original. No recalled or leaked exam content. |

---

## 4. Module Ownership Matrix

The **owner** teaches the capability once, at its level. Other modules **reference** it and never reteach it.

| # | Capability | Primary owner | Supporting (what they add) | Boundary rule |
|---|---|---|---|---|
| 1 | Models & tiers | M02.1 (selection criteria) | M00 (catalogue), M01.1 (capability discovery), M06.4 (empirical comparison), M06.10 (lifecycle) | Choosing = M02; proving = M06 |
| 2 | Thinking / effort | M01.3 (mechanism) | M02.7 (allocation strategy) | Parameters = M01; how much and when = M02 |
| 3 | Structured outputs | M01.3 (mechanism) | M02.4 (extraction design and retry) | Guarantee = M01; schema semantics = M02 |
| 4 | Prompt caching | M01.4 (mechanism) | M02.6 (placement strategy), M06.9 (hit-rate optimization) | — |
| 5 | Context editing / compaction | M01.4 (mechanism) | M02.7 (lifecycle choice), M05.5 (`/compact` usage) | — |
| 6 | Memory | M02.7 (memory tool + strategy) | M03.7 (Managed Agents memory stores), M05.2 (CLAUDE.md memory) | Product-specific memory taught where the product is owned |
| 7 | Tool use | M01.5 (protocol) | M03.2 (loop), M04.1 (interface design), M06.5 (eval), M07.4 (permissions) | Exactly the V1.0 example table |
| 8 | Tool errors | M01.5.2 (`tool_result` error channel) | M04.1 (error contract), M03.5 (propagation) | — |
| R | **Reliability** | Split by layer: **M01.8** transport (HTTP retries, backoff, rate limits) · **M04.1** side effects (idempotency, retry safety) · **M03.5** agent control (error propagation, recovery) · **M06.8** system (fallback routing, degradation, SLOs) | Exam D3 "Production Reliability Controls" draws on all four; primary M04 | One layer, one owner |
| 9 | Hooks | M03.3/M03.6 (semantics, deterministic enforcement) | M05.3 (settings configuration), M07.4 (governance use) | SDK API = M03; settings files = M05 |
| 10 | Permission modes | M03.6 (SDK semantics) | M05.4 (mode choice and settings for teams/CI), M07.4 | — |
| 11 | Subagents | M03.4/M03.6 | M05.3 (`.claude/agents/` files) | — |
| 12 | Sessions / resume / fork | M03.5 | M05.5 (CLI usage) | — |
| 13 | Agent SDK | M03.6 | M05.1 (as Claude Code's harness) | — |
| 14 | Managed Agents | M03.7 | M00 (concept), M08.4 (selection), M07.6 (data handling) | — |
| 15 | Runtime selection | M03.8 (technical) | M08.4 (enterprise decision) | Facts = M03; decision under constraints = M08 |
| 16 | Deployment surfaces | M08.4 | M00 (concept), M01.8 (API differences), M07.6 (data processor and residency) | — |
| 17 | MCP | M04.2–M04.4 | M00 (concept), M05.3 (`.mcp.json`), M07.2/M07.3 (threats) | — |
| 18 | Agent Skills | M04.5 | M00, M02.6 (reuse), M03.1 (pattern), M05.3 (frontmatter), M07.1 (supply chain) | — |
| 19 | Plugins / marketplace | M05.7 | M07.1 (supply chain) | — |
| 20 | Retrieval / RAG | M04.7–M04.8 | M06.5 (metrics), M07.2 (injection via documents) | — |
| 21 | Authentication | M01.8 (credential mechanics) | M04.4 (MCP auth flow), M05.7 (org login control) | — |
| 22 | Authorization / IAM architecture | M07.3 | M04.1 (tool scoping) | — |
| 23 | Least privilege for tools | M04.1 (capability scoping) | M07.3 (security rationale and posture) | — |
| 24 | Human-in-the-loop | M07.5 (gate placement) | M08.2 (design-time delegation), M03.3 (execution mechanics), M06.6 (confidence calibration) | Where = M07; whether = M08; how = M03 |
| 25 | Escalation | M03.3 | M07.5 | — |
| 26 | Provenance / citations | M03.4 (multi-agent provenance) | M01.6 (citations API), M04.8 (`search_result` grounding) | — |
| 27 | Observability | M06.6 | M03.6 (hook points), M05.7 (Claude Code telemetry config) | — |
| 28 | Cost optimization | M06.9 | M01.4 (meters), M02.5 (composition) | — |
| 29 | Batch processing | M01.7 | M05.6 (CI scheduling), M06.9 (cost lever) | — |
| 30 | Compliance & data residency | M07.6 | M08.4 (surface implications) | — |
| 31 | Bias & fairness | M07.7 | M06.2 (segmented datasets) | — |
| 32 | Production deployment | M08.6 | M06.8 | — |

---

## 5. Official Examination Coverage Matrix

**Coverage key:** **D** = direct (owner teaches and labs it) · **S** = supporting · **★** = gap in V1.0, closed in V2.0.
**Identifiers:** CCAR-P objective titles are official, but the guide does not number them. `P1.a`… are **my labels**. CCAR-F numbers are official.

### 5.1 CCAR-P v1.1 (effective 7 Dec 2026) — 39 objectives

| Domain | ID | Official skill objective | Primary | Supporting | Coverage |
|---|---|---|---|---|---|
| D1 Solution Design & Architecture (18 %) | P1.a | Task Delegation Between Claude and Humans | M08.2 | M07.5, M03.3 | D ★ |
| | P1.b | End-to-End Architecture Evaluation | M08.3 | M07.3 | D |
| | P1.c | Architectural Pattern Selection (incl. Skills-based) | M03.1 | M04.5 | D ★ (Skills-based) |
| | P1.d | Orchestrator and Subagent Decomposition | M03.4 | M06.6 | D |
| | P1.e | Value-Based Architectural Decisions | M08.2 | M06.9 | D |
| | P1.f | Deployment Surface and Agent Runtime Selection | M08.4 | M03.7, M03.8, M07.6, M01.8 | D ★ |
| D2 Models, Prompting & Context (13 %) | P2.a | Model Tier Selection | M02.1 | M06.4 | D |
| | P2.b | System Prompt Diagnosis and Revision | M02.2 | M02.8 | D |
| | P2.c | Prompting Technique Selection (incl. prompted vs native thinking) | M02.3 | M01.3 | D |
| | P2.d | Context Composition and Token Economics | M02.5 | M01.4 | D |
| | P2.e | Cache Breakpoints and Reusable Packaging | M02.6 | M01.4, M04.5 | D ★ (ownership) |
| | P2.f | Reasoning Effort and Context Lifecycle | M02.7 | M01.3, M01.4 | D ★ |
| D3 Integration (21 %) | P3.a | Least-Privilege Tool Configuration | M04.1 | M07.3, M03.6 | D |
| | P3.b | Authentication and Authorization Posture | M07.3 | M04.4, M01.8 | D |
| | P3.c | Relieving the Binding Performance Constraint | M06.9 | M04.8, M02.1 | D ★ |
| | P3.d | Instrumentation and Monitoring Gaps | M06.6 | M03.6 | D ★ |
| | P3.e | Retrieval Architecture Selection (incl. contextual retrieval, fallback) | M04.7 | M04.8 | D ★ |
| | P3.f | Connection Mechanism Selection (MCP / API-CLI / agent-to-agent) | M04.6 | M03.4 | D ★ |
| | P3.g | Progressive Discovery vs. Monolithic Context Loading | M04.6 | M02.5, M01.5.3 | D |
| | P3.h | Production Reliability Controls | M04.1 | M01.8, M03.5, M06.8 | D ★ |
| D4 Evaluation, Testing & Optimization (17 %) | P4.a | Evaluation Coverage Gaps | M06.1 | M06.7 | D ★ |
| | P4.b | Deriving Evaluations from Business Processes | M06.1 | M08.1 | D ★ |
| | P4.c | LLM-as-Judge Design and Bias | M06.3 | — | D ★ |
| | P4.d | Experimental Design for Configuration Comparison | M06.4 | — | D ★ |
| | P4.e | Root-Cause Isolation from Logs and Traces | M06.7 | M02.8, M03.5 | D |
| | P4.f | Cost and Latency Optimization | M06.9 | M02.6 | D |
| | P4.g | Model Version Migration | M06.10 | — | D ★ |
| D5 Governance, Safety & Risk (16 %) | P5.a | Guardrail Placement | M07.4 | M02.2 | D |
| | P5.b | Prompt Injection Surface and Controls | M07.2 | M04.2, M04.5 | D ★ (MCP, Skills surfaces) |
| | P5.c | Risk Assessment and Ranking | M07.1 | — | D ★ |
| | P5.d | Human-in-the-Loop Checkpoints | M07.5 | M03.3 | D |
| | P5.e | Architectural Controls for Compliance Obligations | M07.6 | M08.4 | D ★ |
| | P5.f | Bias Source Identification and Mitigation | M07.7 | M06.2 | D |
| D6 Stakeholder & Lifecycle (7 %) | P6.a | Unsupportable Commitments in Requirements and SLAs | M08.1 | M06.8 | D |
| | P6.b | Architecture Decision Records | M08.5 | — | D |
| | P6.c | Operational Handoff Completeness | M08.6 | M06.6 | D |
| D7 Developer Productivity (8 %) | P7.a | Packaging and Distributing Claude Code Workflows | M05.7 | M04.5 | D ★ (marketplace, central control) |
| | P7.b | Agent SDK and Claude Code Configuration | M05.4 | M03.6 | D |
| | P7.c | Accountability for AI-Generated Code | M05.8 | M07.5 | D ★ |

**Result:** 39 of 39 objectives have a direct owner in V2.0. 22 had no clear owner or were insufficient in V1.0.

### 5.2 CCAR-F v1.1 — 30 task statements (assumed knowledge for CCAR-P)

| Task | Statement (abridged official title) | Primary | Coverage |
|---|---|---|---|
| 1.1 | Design and implement agentic loops | M03.2 | D |
| 1.2 | Coordinator-subagent orchestration | M03.4 | D |
| 1.3 | Subagent invocation, context passing, spawning | M03.4/M03.6 | D ★ (`Task`→`Agent`) |
| 1.4 | Multi-step workflows with enforcement and handoff | M03.3 | D ★ |
| 1.5 | Agent SDK hooks for interception and normalization | M03.3/M03.6 | D |
| 1.6 | Task decomposition strategies | M03.4 | D |
| 1.7 | Session state, resumption, forking | M03.5 | D ★ |
| 2.1 | Tool interfaces with clear descriptions and boundaries | M04.1 | D (partly done in M01.5.1) |
| 2.2 | Structured error responses for MCP tools | M04.1 | D ★ |
| 2.3 | Distribute tools across agents; configure tool choice | M04.1 + M01.5.1 | D |
| 2.4 | Integrate MCP servers into Claude Code and agents | M05.3 + M04.3 | D |
| 2.5 | Built-in tools (Read, Write, Edit, Bash, Grep, Glob) | M05.3 | D |
| 3.1 | CLAUDE.md hierarchy, scoping, modular organization | M05.2 | D |
| 3.2 | Custom slash commands and skills | M05.3 | D |
| 3.3 | Path-specific rules | M05.2 | D |
| 3.4 | Plan mode vs direct execution | M05.5 | D |
| 3.5 | Iterative refinement techniques | M05.5 + M02.3 | D |
| 3.6 | Claude Code in CI/CD | M05.6 | D |
| 4.1 | Explicit criteria to reduce false positives | M02.3 | D |
| 4.2 | Few-shot prompting | M02.3 | D |
| 4.3 | Structured output via tool use and JSON schemas | M01.3/M01.5 + M02.4 | D (mechanism done) |
| 4.4 | Validation, retry and feedback loops | M02.4 | D ★ |
| 4.5 | Batch processing strategies | M01.7 | D ★ |
| 4.6 | Multi-instance and multi-pass review | M03.4 + M05.6 | D |
| 5.1 | Preserve critical information in long interactions | M02.5 | D |
| 5.2 | Escalation and ambiguity resolution | M03.3 | D ★ |
| 5.3 | Error propagation in multi-agent systems | M03.5 | D ★ |
| 5.4 | Context in large codebase exploration | M05.5 + M02.7 | D |
| 5.5 | Human review workflows and confidence calibration | M06.6 + M07.5 | D ★ |
| 5.6 | Provenance and uncertainty in multi-source synthesis | M03.4 | D ★ |

### 5.3 Examination information that could not be fully verified

| Item | Status |
|---|---|
| Exam guide hosting | Both PDFs were retrieved from the Skilljar CDN used by Anthropic Partner Academy. The Partner Academy page itself returned 403, so I could not confirm the PDFs are linked from it today. **[U]** Content matches multiple independent summaries. |
| CCAR-F currency | No December 2026 revision of CCAR-F was found. The November v1.1 is assumed current. **[U]** |
| `Task` vs `Agent` tool | The exam guides use `Task`. Current SDK docs use `Agent` (`Task` still appears in `system:init`). **Answer exam items in the exam's terms.** [V] |
| Exam eligibility | One third-party source says registration is currently limited to Claude Partner Network employees. **[U]** Check your Partner Academy account. |
| Partner Academy course catalogue | Not accessible (403). Course-level alignment is not assessed. **[U]** |
| Items about removed regulation names | The Dec 2026 guide no longer names GDPR, HIPAA or FedRAMP in D5, but compliance-to-control mapping remains [V]. M07.6 still uses them as worked examples. |

---

## 6. Technical Dependency and Learning Sequence

### 6.1 Recommended order (unchanged from V1.0)

```
M00 ✅ → M01 ▶ → M02 → M03 → M04 → M05 → M06 → M07 → M08 → M09
                          │      │      │
                          └── Project A grows from M03 onward ──────┐
                                        └── Project B from M05 ──┐  │
                                                                 ▼  ▼
                                                     M08 integration, M09 defense
```

### 6.2 Key dependencies

| From | To | Dependency |
|---|---|---|
| M01.5 tool protocol | M03.2 agent loop | The loop is built on `ToolExchange` |
| M01.4 context mechanisms | M02.6–M02.7 | Strategy requires the mechanism |
| M02 context strategy | M03 multi-agent context passing | Subagent prompts are context design |
| M03.6 harness semantics | M05 Claude Code config | Same harness. Settings map onto SDK options. |
| M04 MCP/Skills | M05.3/M05.7 | Plugins bundle MCP and Skills |
| M02–M05 systems | M06 | Something to evaluate |
| M06 evalkit | M07.8 | Injection suites run on the eval harness |
| M03–M07 | M08 | Integration and decision-making |

### 6.3 Dependency conflicts and resolutions

| Conflict | Resolution |
|---|---|
| M02 needs measurement before M06 exists | M02 builds a **minimal regression runner**, which becomes `evalkit`'s core in M06. This is a permitted seed, not a duplicate. [J] |
| M03 agents use tools before M04 teaches tool design | M03 uses simple local tools from M01. M04 replaces them with the finance MCP server. |
| M04 Skills assume an agent harness | M04 follows M03, as in V1.0 (order kept for this reason). |
| M05 is largely independent of M04 Part B | M05 may start after M04.6. M04.7–M04.9 can run in parallel with early M05 if useful. |

### 6.4 How completed and future work connect

`claudekit` (M01) → `promptkit` (M02) → `agentkit` + Project A agent (M03) → finance MCP server and retrieval (M04) → Project B on this repo (M05) → `evalkit` + OTel on Project A (M06) → threat model and injection suite (M07) → Project A architecture package (M08) → defense (M09).

---

## 7. Professional Engineering and Lab Roadmap

**Format rule:** notebooks for API experiments (M01–M02). From M03, a Python package with tests, plus notebooks only for exploratory experiments. [J]

| Module | Required implementation capability | Reusable deliverable | Key experiments (incl. negative tests) | Feeds | Observable validation |
|---|---|---|---|---|---|
| M01 | Raw API mastery | `claudekit` package | Batch partial failure + resubmit by `custom_id`; 429/529 with backoff; refusal path; surface client parity test | All | Offline test suite green; recorded-response fixtures replay identically |
| M02 | Context under budget | `promptkit` | Fabrication with required vs nullable fields; lost-in-the-middle placement A/B; cache hit rate vs breakpoint layout; memory tool across sessions | M03, M06 | Measured hit-rate delta; extraction null-vs-fabrication rate |
| M03 | Agents on 3 runtimes | `agentkit`, Project A agent ×3 | Termination anti-patterns; hook blocks over-threshold action; subagent timeout → structured error; crash + manifest resume | Project A | Comparison report with measured latency, cost, controls |
| M04 | Safe integrations + retrieval | Finance MCP server, Skill, retrieval service | Duplicate side effect without/with idempotency key; ambiguous-tool misrouting before/after description fix; stale index after refresh | Project A | Zero duplicate effects under forced retry; retrieval recall@k before/after contextual retrieval |
| M05 | Governed Claude Code rollout | Project B plugin + managed settings + CI | `dontAsk` CI run refusing unapproved tool; `-p --json-schema` output parsed into PR comments; self-review vs independent-review defect catch rate | Project B | CI pipeline runs unattended; plugin installs from private marketplace |
| M06 | Measurement and diagnosis | `evalkit`, OTel dashboards | Judge position-bias test; trials-per-case variance study; injected regression caught by release gate | Project A | Judge–human agreement metric; gate blocks seeded regression |
| M07 | Controls with evidence | Threat model, control matrix, injection suite | Indirect injection via retrieved doc and via MCP response; HITL gate on irreversible step only | Project A | Injection suite pass rate; gate log evidence |
| M08 | Defensible architecture | ADRs, SLA/SLO, handoff package | Surface/runtime decision under residency constraint | Project A | Peer-style review checklist passes |
| M09 | Exam readiness | Scorecard, mocks | — | — | ≥ target on 2 mocks; all 69 objectives self-rated ≥ proficient |

### Capstones

**Project A — Enterprise Financial Intelligence: retained, refined.** [J]
- Build incrementally from M03. It must literally meet the guide's preparation criterion: surface selection, prompt/context engineering, retrieval/tool integration, eval suite, observability, layered guardrails [V].
- Multi-agent only where justified (research decomposition). One component runs on Managed Agents (e.g. scheduled nightly research), so runtime trade-offs are lived, not read.
- Must include: side-effecting tool with idempotency, HITL gate on an irreversible action, OTel traces, ADR set, handoff package.
- "Production" here means production-grade engineering in a personal environment. Label it honestly as not production-validated.

**Project B — Agentic SDLC: retained, refined.** [J]
- Target this repository, so the SDLC work is real.
- Add: plugin + private marketplace, managed settings baseline, `dontAsk`/`auto` mode decision for CI, independent review instance, and an accountability control for AI-generated code.

Together they cover every D3–D7 objective with a hands-on artifact. D1/D6 are covered through Project A's architecture package. No third capstone is needed.

---

## 8. Learning Effort

Planning references for a senior practitioner. Capstone hours are **additional** to module labs.

| Module | Theory & architecture | Hands-on | Validation | Assessment | Total | Done | Remaining |
|---|---:|---:|---:|---:|---:|---:|---:|
| M00 | 8 | 2 | 1 | 1 | 12 | 12 | 1 (delta note) |
| M01 | 14 | 30 | 8 | 3 | 55 | ~35 | ~20 |
| M02 | 10 | 16 | 5 | 2 | 33 | 0 | 33 |
| M03 | 14 | 26 | 7 | 3 | 50 | 0 | 50 |
| M04 | 14 | 28 | 7 | 3 | 52 | 0 | 52 |
| M05 | 8 | 18 | 5 | 2 | 33 | 0 | 33 |
| M06 | 12 | 22 | 6 | 2 | 42 | 0 | 42 |
| M07 | 10 | 14 | 5 | 2 | 31 | 0 | 31 |
| M08 | 10 | 10 | 4 | 2 | 26 | 0 | 26 |
| M09 | 6 | 4 | 10 | 14 | 34 | 0 | 34 |
| Project A (incremental) | — | 55 | 5 | — | 60 | 0 | 60 |
| Project B | — | 27 | 3 | — | 30 | 0 | 30 |
| **Total** | **106** | **252** | **66** | **34** | **458** | **~47** | **~412** |

M01 "done" is estimated from the repository: 10 notebooks and 9 modules, with M01.5.3 in progress. Expect ±20 % variance per module.

---

## 9. Change Log and Impact on Current Progress

| Module | V1.0 scope | V2.0 change | Type | Reason | Impact on completed learning |
|---|---|---|---|---|---|
| M00 | Ecosystem concepts | + Delta note (surfaces, Managed Agents model, terminology) | Added · Terminology | G02, G15 | **≈1 h reading.** No rework. |
| M01 | 26 API topics | Context mechanisms formally owned here; + M01.7 batches/streaming/tiers; + M01.8 failure semantics, auth options, surface API differences, refusals; + M01.9 packaging | Retained · Added · Relocated in (ownership) | G04, G05, G02 | **None.** Completed notebooks keep full value. M01.5.3 continues as planned. |
| M02 | Prompting + context incl. caching, editing, compaction | Mechanisms moved out (to M01); + M02.4 extraction design; + M02.7 lifecycle/memory strategy; model-tier selection made explicit | Relocated out · Added · Depth changed | G04, G12 | Not started |
| M03 | Agents, SDK, Managed Agents (bullets) | + M03.3 enforcement mechanics; + M03.5 state/recovery/error propagation; + M03.7 Managed Agents; + M03.8 runtime comparison; provenance | Added · Depth changed | G03, G09, G13 | Not started |
| M04 | Flat list: tools, MCP, Skills, RAG, data | Split into Part A (capability) and Part B (knowledge); + connection mechanism and discovery strategy; + retrieval architecture selection; MCP updated to spec 2026-07-28; idempotency and structured errors explicit | Restructured · Added · Terminology | G05, G11 | Not started |
| M05 | Claude Code features + SDLC | + permission modes `auto`/`dontAsk`; + marketplace and central control; + SDLC accountability; harness semantics referenced to M03 | Added · Relocated out (semantics) | G14, G17 | Not started |
| M06 | Eval, reliability, optimization | Renamed; + judge bias, experimental design, OTel observability, model lifecycle; reliability limited to system layer | Renamed · Added · Relocated out | G05–G07 | Not started |
| M07 | Broad security list | + threat ranking incl. supply chain and quota exhaustion; injection via MCP/Skills; residency/ZDR/EFS/Compliance API; HITL placement owned here | Added · Depth changed | G08, G09 | Not started |
| M08 | Broad EA + delivery | + task delegation and value; + surface/runtime decision; generic EA theory removed | Added · Removed | G02, G09, G16 | Not started |
| M09 | Exam prep | + CCAR-F audit; + artifact-reasoning bank; optional CCAR-F milestone after M05 | Added | G01, G10, G19 | Not started |
| Capstones | End-of-programme projects | Built incrementally; explicit exam-criterion coverage | Changed sequencing | G18 | None |

**Minimum remediation for completed work:** read the M00 delta note (≈1 h). Nothing else. No completed lesson is repeated.

---

## 10. Final MECE and Completeness Validation

| Check | Result | Evidence / residual risk |
|---|---|---|
| Programme-level MECE | **Pass** | Each module has a unique responsibility statement (§3). Overlaps are resolved by abstraction level (§4). |
| Module ownership | **Pass** | 32 capabilities, one primary owner each. Reliability is explicitly layered. |
| Chapter-level boundaries | **Pass, provisional** | Chapters have scope statements. Lesson-level (third-level) design is deferred to each module start, per brief. |
| Certification completeness | **Pass** | 39/39 CCAR-P objectives and 30/30 CCAR-F task statements mapped to a direct owner. Residual: guide may change "without notice" [V]. Re-check at M09 start. |
| Professional completeness | **Pass, with judgment** | Covers all capabilities named in the guide's audience description plus current platform features of enterprise relevance. Minor features (browser use, Apple Foundation Models, OpenAI SDK compatibility) intentionally excluded as low architectural value. [J] |
| Dependency sequence | **Pass** | No circular dependencies. Two forward seeds are declared (§6.3). |
| Practical coverage | **Pass** | Every module has a reusable deliverable and negative tests. Capstones satisfy the guide's preparation criterion. |
| Learning efficiency | **Improved** | Generic EA content removed. No retaught mechanisms. Artifact drills are short and targeted. |
| Learning continuity | **Pass** | Numbering preserved. M00 and M01 completed work fully retained. Teaching resumes at M01.5.3. |

### Unresolved limitations, to verify when each module starts

1. **MCP spec 2026-07-28 details** (status of sampling/roots; transport specifics; auth flow) — verify at M04.2. [U]
2. **Embedding provider guidance** in current Anthropic docs — verify at M04.8. [U]
3. **Per-surface feature availability** changes frequently — re-verify at M08.4 against each surface's docs. [V as of today, volatile]
4. **Partner Academy course content** not reviewed (access denied). [U]
5. **Exam guide revisions** — re-download before M09.

---

## 11. Sources

Official:
- CCAR-P Exam Guide v1.1, effective 7 Dec 2026 (saved: [Exam/CCAR-P_Exam_Guide_v1.1_2026-12-07.pdf](../Exam/CCAR-P_Exam_Guide_v1.1_2026-12-07.pdf)) — https://cc.sj-cdn.net/instructor/6nizmqk8tpzpfjvt6qmmav7rh/public/1794946420/Claude_Certified_Architect_-_Professional_Exam_Guide_Updated_Dec_7.pdf
- CCAR-P Exam Guide, superseded November 2026 edition — https://cc.sj-cdn.net/instructor/6nizmqk8tpzpfjvt6qmmav7rh/public/1794946331/Claude_Certified_Architect_-_Professional_Exam_Guide.pdf
- CCAR-F Exam Guide v1.1 (saved: [Exam/CCAR-F_Exam_Guide.pdf](../Exam/CCAR-F_Exam_Guide.pdf)) — https://cc.sj-cdn.net/instructor/6nizmqk8tpzpfjvt6qmmav7rh/public/1794946250/Claude_Certified_Architect_-_Foundations_Exam_Guide.pdf
- Claude Platform docs home (models, surfaces, Messages API vs Managed Agents, release notes) — https://platform.claude.com/docs/en/home
- Features overview — https://platform.claude.com/docs/en/build-with-claude/overview
- Managed Agents overview — https://platform.claude.com/docs/en/managed-agents/overview
- API and data retention (ZDR, HIPAA readiness, EFS) — https://platform.claude.com/docs/en/manage-claude/api-and-data-retention
- Claude Code permission modes — https://code.claude.com/docs/en/permission-modes
- Claude Code authentication and managed login controls — https://code.claude.com/docs/en/iam
- Agent SDK subagents (`Agent` tool, `AgentDefinition`) — https://code.claude.com/docs/en/agent-sdk/subagents
- MCP specification (2026-07-28) — https://modelcontextprotocol.io/specification/latest

Secondary (used only to locate the official PDFs and cross-check weights):
- https://szymonpaluch.com/blog/posts/claude-certified-architect-professional
