# M00.D · Delta Note: what changed in the Claude ecosystem

**Reading time:** about 1 hour. **No lab, no practice.**
**Read before:** M01.8.
**Why this exists:** the earlier M00 lessons were written before several platform changes. This note adds only what is new or renamed. It does not repeat M00, and it links to M01 where a topic is already taught there.

Facts verified against the Claude docs, December 2026. Where the exam guide uses an older name, both names are given.

---

## 1. Deployment surfaces: who runs it, who processes the data

M0100 §2 taught the five surfaces and their client classes. This section adds the **governance view**: who operates the endpoint, which contract covers your data, and which features you lose.

### 1.1 Operator and data processor

| Surface | Operated by | Contract / billing | What that means for data |
|---|---|---|---|
| **Claude API** (also called the Anthropic API) | Anthropic | Anthropic | Anthropic processes the data under Anthropic's terms. |
| **Claude Platform on AWS** | Anthropic, inside AWS | AWS Marketplace | Anthropic's platform with **same-day feature parity**; procurement and billing through AWS. |
| **Claude Models on Google Cloud (Anthropic managed)** | Anthropic, inside Google Cloud | Google Cloud | Anthropic-operated, purchased through Google Cloud. |
| **Amazon Bedrock** | AWS | AWS | AWS operates the endpoint, under your AWS agreement, IAM, regions and networking. |
| **Claude Models on Google Cloud (Google managed)**, formerly "Vertex AI" | Google | Google Cloud | Google operates the endpoint, under your Google Cloud agreement. |
| **Microsoft Foundry** | Microsoft (hosted on Azure) or Anthropic (hosted on Anthropic) | Microsoft Marketplace, at Anthropic list prices | Depends on the deployment type; features differ between the two. |

The decision usually isn't "which model is best". It's **which contract, identity system, network boundary and region the enterprise already approved**. A team inside a strict AWS landing zone often *must* use Bedrock or Claude Platform on AWS, whatever the feature list says.

### 1.2 Feature lag is real

Partner-operated surfaces (Bedrock, Google managed, Foundry on Azure) get a **subset** of features, and new features may arrive later. Examples (Dec 2026):

| Feature | Claude API / Platform on AWS | Bedrock | Google managed (Vertex) | Foundry |
|---|---|---|---|---|
| Message Batches | ✅ | ❌ | ❌ | ❌ |
| Files API | ✅ | ❌ | ❌ | Anthropic-hosted only |
| Models API (capability discovery) | ✅ | ❌ | ❌ | ❌ |
| Web search / web fetch | ✅ / ✅ | ❌ / ❌ | basic search only / ❌ | ✅ (basic on Azure) |
| Code execution, Agent Skills, programmatic tool calling | ✅ | ❌ | ❌ | Anthropic-hosted only |
| Managed Agents | beta | beta (different client, fewer features) | ❌ | ❌ |
| `inference_geo` (data residency) | ✅ | ❌ | ❌ | ❌ |
| Fast mode | Claude API ✅, Platform on AWS ❌ | ❌ | Fable 5.2 / Mythos 5.2 only | separate `-fast` deployment |

Claude Models on Google Cloud (**Anthropic** managed) is not in this table because it follows the Claude API column, `inference_geo` included, with a few exceptions.

The rule to remember: **check feature availability per surface before you design around a feature.** A design that needs batches, the Files API or Managed Agents rules out some surfaces.

### 1.3 Data residency and retention, in one paragraph each

**Residency.** On the Claude API, `inference_geo` (for example `"us"`) pins **where inference runs**, and `usage.inference_geo` reports where it ran. US-only inference costs **1.1x**. This is separate from where your workspace data is stored. On Bedrock and Google managed, residency comes from the **cloud region** you call.

**Retention (ZDR).** Zero Data Retention is an arrangement under which eligible endpoints don't store your inputs and outputs. **Eligibility is per feature**, and the exam likes this:
* **Not ZDR-eligible:** Message Batches (results are stored for 29 days), Managed Agents (sessions keep history), message threads.
* **Model restriction:** Claude Fable 5.2 requires 30-day retention, so ZDR organizations get a 400 unless Anthropic has expressly authorized it.
* **Eligible:** for example the core Messages API and fast mode (with the model restriction above).

So "we are under ZDR" rules out some features. The full governance treatment is in M07.6.

---

## 2. Managed Agents at concept level

There are now **three ways to get an agent loop**. Which one you pick decides who owns the harness (the loop and context management) and who owns the infrastructure.

| | You write | Loop (harness) runs | Tools execute | Typical use |
|---|---|---|---|---|
| **Messages API + your own loop** (or the SDK's Tool Runner) | the `while stop_reason == "tool_use"` loop, or just tool functions | in your code | in your code | full control, human-approval steps, ZDR/HIPAA needs |
| **Claude Agent SDK** (Claude Code as a library) | a prompt + options | in your process | built-in Read/Write/Bash/Grep... + MCP, on your machine | coding and file agents on your own infrastructure |
| **Managed Agents** (beta) | an agent config + your custom tool results | on **Anthropic's** orchestration layer | in a **per-session container** (cloud) or your own sandbox (self-hosted) | long-running hosted agents, without running a harness yourself |

### 2.1 The resource model

```text
Agent (config, versioned)        model, system prompt, tools, MCP servers, skills
   │   create ONCE, update → new immutable version
   ▼
Environment                      where tools run: "cloud" container or "self_hosted"
   ▼
Session (every run)              pins an agent version; owns a container/workspace
   │  ⇅ events (SSE stream):     user.message → agent.tool_use → ... → session idle
   ├─ Vault                      credentials: MCP OAuth, bearer tokens, environment variables
   │                             (substituted at egress, so the sandbox sees only a placeholder)
   ├─ Memory store               knowledge kept across sessions
   ├─ Permission policy          per tool: always_allow / always_ask / auto (server evaluates)
   ├─ Outcome                    a rubric; a grader iterates the agent until it passes
   └─ Budget                     hard dollar cap per session
```

Key ideas:
* **Agents are persisted and versioned.** Create once, store the ID, update in place. Sessions pin a version, so a prompt change never breaks running sessions and can be rolled back. Teams keep agent definitions as files in version control and sync them (`ant apply`).
* **Sessions are stateful and event-driven.** You send events (`user.message`, tool results, tool confirmations) and read an event stream. The stream has no replay, so a client must reconnect and reconcile.
* **Human-in-the-loop is built in** through permission policies (`always_ask` → the session waits for `user.tool_confirmation`).
* **Billing:** session runtime **on top of** tokens. Session history is kept until you delete it.

### 2.2 When to choose which (exam angle)

| Requirement in the scenario | Points to |
|---|---|
| "We don't want to host or operate an agent loop / sandbox" | Managed Agents |
| "Agent configs must be versioned and rolled back" | Managed Agents |
| "Must be ZDR / HIPAA" | Messages API with your own loop (Managed Agents is not eligible; self-hosted sandboxes only under existing legacy ZDR terms) |
| "Runs on Vertex / Foundry" | Messages API (Managed Agents isn't offered there) |
| "Coding agent on our own build servers with file and shell tools" | Claude Agent SDK |
| "Single classification / extraction call" | No agent at all: one Messages call (or a batch) |

The full design treatment is in M03.7 (Managed Agents) and M08.4 (surface selection).

---

## 3. Terminology: current names vs older or exam names

| You may read (older / exam guide) | Current name or behaviour | Note |
|---|---|---|
| Anthropic API | **Claude API** | same thing |
| Vertex AI | **Claude Models on Google Cloud (Google managed)** | plus a separate **Anthropic managed** offering |
| Azure AI Foundry | **Microsoft Foundry** | hosted on Azure or hosted on Anthropic |
| Claude Code SDK | **Claude Agent SDK** | Claude Code's harness as a library |
| `Task` tool (subagents) | **`Agent`** tool | the exam still says `Task`; the `system:init` message still lists "Task" |
| Extended thinking with `budget_tokens` | **Adaptive thinking + `effort`** | `budget_tokens` returns a 400 on the Claude 5 family (M0102) |
| `thinking: {type: "disabled"}` | model-specific: allowed on Haiku 5.5 at effort `high` or below; `between_tools` on Sonnet 5.5; **impossible** on Opus 5.5 / Fable 5.2 | M0102 |
| `temperature` / `top_p` / `top_k` | **removed** on API version `2026-10-21` | M0100 §5 |
| Assistant prefill | **400** on the 4.6+ families | use structured outputs (M0103) |
| `tool_choice: any / tool` (forced) | **400** on Opus 5.5, Sonnet 5.5, Fable 5.1/5.2 | use `auto` + `strict`, or structured outputs (M0106) |
| `output_format` request parameter | **`output_config.format`** | `messages.parse(output_format=...)` is an SDK helper and is still fine |
| `files-api-…` / `skills-…` beta headers | Files API and Skills are **GA** (`client.files`, `client.skills`) | the old beta headers return the old shapes |
| Priority Tier | **legacy**, no longer sold | M0110 §6 |
| "Agent runtime" (loose term) | **harness** = loop + context management; **deployment** = where it runs | the docs call Managed Agents "a prebuilt agent harness" |
| MCP capabilities | server features: **tools, resources, prompts**; client feature: **elicitation**; extensions: Tasks, Skills over MCP, MCP Apps; spec 2026-07-28 | M04 |

---

## 4. The Claude 5 family at concept level

| Model | ID | $ in / out per MTok | Position |
|---|---|---|---|
| **Claude Fable 5.2** | `claude-fable-5-2` | 8 / 40 | most capable widely released; longest, hardest agentic work |
| Claude Mythos 5.2 | `claude-mythos-5-2` | 8 / 40 | same capabilities, verified organizations only |
| **Claude Opus 5.5** | `claude-opus-5-5` | 4 / 20 | the default high-end workhorse |
| **Claude Sonnet 5.5** | `claude-sonnet-5-5` | 2 / 10 | speed and capability for everyday coding, agents, enterprise work |
| **Claude Haiku 5.5** | `claude-haiku-5-5` | 0.10 / 0.50 (prompts ≤ 100k tokens) | high-volume, low-latency, sub-agents, classification |

All five: **1M-token context, 128K max output** (large outputs need streaming), vision and PDF input, adaptive thinking with `effort` (`low` → `max`).

What changed in behaviour, and why it matters for design:
* **Thinking is on by default**, and on Opus 5.5 and Fable 5.2 it cannot be turned off. **`effort`** is the main cost/quality dial (default `medium` on Opus 5.5 and Haiku 5.5, `high` elsewhere). Thinking tokens bill as output and count toward `max_tokens`.
* **Choose a model per route, not globally.** A newer model at lower effort often beats an older one at high effort. A single model also means a single prompt-cache namespace, since caches are per model.
* **Refusals are a stop reason**, not an error: HTTP 200 with `stop_reason: "refusal"` and a `stop_details.category`. On Opus 5.5, Sonnet 5.5 and Fable 5.2 you can opt into **server-side fallbacks** to another model. The mechanics are in M01.8.
* **Preserved thinking:** thinking blocks are tied to the model and the conversation. Pass them back unchanged, and keep history append-only (editing history can invalidate them). This matters for harness design in M03.
* **Model-specific features:** fast mode (Opus 5.5, Fable 5.2), task budgets, mid-conversation system messages and so on vary by model. Discover them through the **Models API** (M0100 §7), not from memory.
* **Lifecycle:** models are deprecated and retired on a schedule. Pin tested IDs in config, and plan migrations with evals (M06.10).

---

## 5. Where each topic continues

| Topic | Taught in |
|---|---|
| Surface selection as an architecture decision | M08.4 |
| Data processor, residency, ZDR in governance | M07.6 |
| API-level differences between surfaces, credentials, refusal fallbacks | M01.8 |
| Managed Agents design (sessions, permissions, outcomes, multi-agent) | M03.7 |
| Model selection criteria | M02.1 |
| Empirical model comparison and lifecycle | M06.4, M06.10 |
| MCP | M04.2–M04.4 |
