"""M09.2 CCAR-P audit: can our lessons carry an exam question on each of the 39 objectives?

    OBJECTIVES                -> the 39 objectives (guide v1.1), each with the lessons that teach it and the points a question can turn on
    lesson_text               -> the full text of these lessons (all markdown cells)
    second_opinion            -> Claude reads the full lessons and must quote its evidence; code checks the quotes
    FINAL, final_status       -> the result after I read the weak points myself
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from .audit_f import ROOT, VERDICTS

WEIGHTS = {1: 18, 2: 13, 3: 21, 4: 17, 5: 16, 6: 7, 7: 8}
DOMAINS = {1: "Solution design & architecture", 2: "Models, prompting & context", 3: "Integration", 4: "Evaluation, testing & optimization",
           5: "Governance, safety & risk", 6: "Stakeholders & lifecycle", 7: "Developer productivity"}

OBJECTIVES = {  # id -> (short title, lessons, points)
    "1.1": ("Delegation between Claude and people", ["M0801", "M0704"], [
        "assign each step to Claude, a person, or both, by reversibility, stakes and accountability", "accountability stays with a named person even when Claude does the work",
        "a step that fixed rules can do belongs to ordinary code, not to Claude"]),
    "1.2": ("End-to-end architecture evaluation", ["M0802", "M0800"], [
        "find the component that fails first under a stated load", "find the component that fails first under a trust condition (who can reach what)",
        "check input, processing, output and feedback separately; a missing feedback path is a design gap", "access control belongs in the data layer, not in the prompt"]),
    "1.3": ("Architectural pattern selection", ["M0300", "M0404"], [
        "workflow when the steps are known in advance, agent when they are not", "when one call with retrieval or tools (augmented LLM) is enough",
        "Skills-based pattern when the same procedure must be reused and governed across teams", "the chosen pattern sets the delegation boundary: what the model may decide"]),
    "1.4": ("Orchestrator and subagent decomposition", ["M0303", "M0304", "M0604"], [
        "dependent or overlapping subtasks are a bad split", "a failed subagent must be visible to the coordinator and in the final result",
        "one trace or correlation id across all agents", "synthesis can lose sources or hide conflicts", "restart only the failed subtask, from saved state"]),
    "1.5": ("Value-based decisions", ["M0801", "M0608"], [
        "cost or SLA ceiling first (filter), then the highest value", "value counted as a measurable business outcome, not as usage or model quality",
        "compare features across value pillars such as efficiency, transformation, productivity, cost and SLA", "include review time and running cost in the value of a feature"]),
    "1.6": ("Deployment surface and runtime", ["M0803", "M0705", "M0307"], [
        "a residency or custody obligation removes options before preferences count", "zero data retention is about how long data is kept, not where it is processed",
        "features arrive later or not at all on some cloud platforms", "Managed Agents: Anthropic runs the loop and keeps session state; own runtime: you do",
        "which surface or runtime rules out which other choice (not every combination exists)"]),
    "2.1": ("Model tier selection", ["M0200", "M0608"], [
        "remove models that miss a binding limit, then take the cheapest that is left", "compare cost per successful task, not price per token",
        "name the limit that each rejected model misses", "try effort on one model before building a cascade"]),
    "2.2": ("System prompt diagnosis", ["M0201", "M0207"], [
        "find the unspecified part: scope, format, behaviour in edge cases", "smallest change that fixes the cause, then a regression run",
        "too strict a rule breaks legitimate variation", "conflicting instructions give inconsistent output"]),
    "2.3": ("Prompting technique selection", ["M0202", "M0203", "M0102"], [
        "match the technique to the observed failure", "few-shot for unclear judgement or format cases", "prompted reasoning versus native thinking: when which",
        "structured output fixes the format, not the content", "extra tokens of a technique must pay for themselves"]),
    "2.4": ("Context composition and token economics", ["M0204", "M0104"], [
        "measure each part of the context and multiply by call volume", "trim tool results to the needed fields",
        "facts such as amounts and dates must survive trimming and summaries", "cached tokens still use the context window"]),
    "2.5": ("Cache breakpoints and packaging", ["M0205", "M0105"], [
        "stable content before changing content", "a change early in the prompt invalidates everything after it", "TTL chosen by the time between calls",
        "minimum length below which nothing is cached", "Skills as reusable packaging with progressive loading"]),
    "2.6": ("Effort and context lifecycle", ["M0206", "M0102"], [
        "context editing removes old tool results", "memory tool keeps facts across sessions", "compaction summarises when the conversation gets long",
        "more effort only where a measurement shows a gain", "what each strategy loses, and its effect on the cache"]),
    "3.1": ("Least-privilege tools", ["M0400", "M0702", "M0405"], [
        "remove tools that the role doesn't need", "scope down: read-only, limited tables, limited paths", "replace many loaded tools with a context-efficient access pattern",
        "least privilege from observed use (granted but never used)"]),
    "3.2": ("Authentication and authorization posture", ["M0702", "M0403"], [
        "shared service identity versus acting on behalf of the user", "token passthrough and confused deputy", "short-lived credentials instead of static keys",
        "secrets never in prompts, logs or the repository", "a subagent never gets more rights than its caller"]),
    "3.3": ("Relieving the binding constraint", ["M0608", "M0407", "M0406"], [
        "name the binding constraint first: accuracy or latency", "a change that helps the other metric doesn't solve the problem",
        "reranking or fewer, better chunks instead of more chunks", "find where time goes (retrieval, first token, output, turns) before changing anything"]),
    "3.4": ("Instrumentation and monitoring gaps", ["M0605", "M0606"], [
        "successful HTTP status doesn't mean a correct answer: quality needs its own signal", "log inputs, tool calls, versions and results so that a run can be explained",
        "alerts on signals that need no labels (drift, empty results, refusals)", "random sample reviewed by people to find silent failures", "one trace across agents and tools"]),
    "3.5": ("Retrieval architecture selection", ["M0406", "M0407"], [
        "full corpus in context for a small, stable corpus", "agentic search for changing data or multi-step questions", "index for a large corpus with many simple queries and tight latency",
        "contextual retrieval: add context to each chunk before indexing", "combine keyword and vector search", "fallback when retrieval finds nothing good"]),
    "3.6": ("Connection mechanism selection", ["M0405", "M0402"], [
        "MCP when several clients need the same capability", "direct API or CLI for one consumer or tight latency", "agent-to-agent handoff when the other side has its own state and judgement",
        "how each mechanism handles state and identity"]),
    "3.7": ("Progressive discovery versus loading everything", ["M0405", "M0404"], [
        "many tools, few used per task: load on demand", "small or always used set: load up front", "on-demand loading costs extra turns or latency", "effect on tool selection accuracy"]),
    "3.8": ("Production reliability controls", ["M0400", "M0111", "M0607"], [
        "idempotency key for tools with side effects", "retry only temporary errors, with backoff, jitter and the retry-after header", "a timeout doesn't tell whether the action happened",
        "fallback route with known quality", "limit retries or concurrency so that retries don't make the overload worse"]),
    "4.1": ("Evaluation coverage gaps", ["M0600", "M0606"], [
        "find the missing dimension: accuracy, groundedness, latency, cost, safety, security", "grade the right target: the final answer, a step, or the retrieval",
        "every production failure becomes a test case", "an average hides a weak segment"]),
    "4.2": ("Evaluations from business processes", ["M0600", "M0601"], [
        "each decision (model change, prompt change, release) needs its own evaluation", "success criterion from the business outcome", "test set reflects real traffic, plus rare and risky cases",
        "mix of methods: code checks, model graders, people"]),
    "4.3": ("LLM-as-judge design and bias", ["M0602", "M0609"], [
        "position bias: swap the order", "verbosity bias: length must not score", "self-preference: judge from another family or checked against people",
        "judge drift: fixed judge version and re-calibration", "calibrate against human labels before trusting the judge", "correct the bias that the evidence shows, not all of them"]),
    "4.4": ("Experimental design", ["M0603"], [
        "same cases for both versions (paired)", "several trials per case to separate effect from run-to-run variation", "more cases or more trials: which one helps when",
        "decide metric and rule before the run", "change one thing at a time", "sample size from the effect that matters and the budget"]),
    "4.5": ("Root cause from logs and traces", ["M0606", "M0207"], [
        "retrieval failure: the right document was never in the context", "hallucination: the right evidence was there, the answer ignores it", "tool or subagent error passed on as a normal result",
        "model mismatch: fails with correct context and prompt, a stronger model passes", "replay with one change to confirm the cause"]),
    "4.6": ("Cost and latency optimization", ["M0608", "M0205", "M0604"], [
        "find where spend or time is concentrated first", "low cache hit rate: look for changing content near the start", "batch for work nobody waits for",
        "every saving is checked against the quality floor", "output tokens and number of turns often dominate"]),
    "4.7": ("Model version migration", ["M0609"], [
        "plan backwards from the retirement date", "pinned version versus alias", "re-tune prompts when the regression shows prompt-related failures",
        "re-baseline evaluations and re-calibrate judges", "deferring is only an option while the old model is still served"]),
    "5.1": ("Guardrail placement", ["M0703", "M0701"], [
        "put the control where the misuse path passes: input, tool, output", "a control must not block legitimate use: measure false positives",
        "deterministic control for actions, model-based for language", "a prompt is not an enforcement layer"]),
    "5.2": ("Prompt injection", ["M0701", "M0404", "M0700"], [
        "all retrieved text, tool results, MCP responses and third-party Skills are untrusted", "limit what the agent can do after it has read untrusted content",
        "separate reader without tools (quarantine)", "break the combination of private data, untrusted content and a way out", "review and pin third-party Skills and MCP servers"]),
    "5.3": ("Risk assessment and ranking", ["M0700", "M0707"], [
        "rank by exposure: likelihood times impact, given existing controls", "token and quota exhaustion as a risk", "dependency and supply-chain risk",
        "after a control, state the residual risk"]),
    "5.4": ("Human-in-the-loop checkpoints", ["M0704", "M0302"], [
        "gate before irreversible or high-stakes actions only", "too many gates create queues and approval without reading", "the gate stops the one action, other work continues",
        "the reviewer sees what will be executed, not a summary of the plan", "what happens if nobody answers (timeout)", "the model's own confidence is not a gate"]),
    "5.5": ("Controls for compliance obligations", ["M0705", "M0803"], [
        "map each obligation to a control and to evidence", "region of processing, retention and access are different obligations", "which features are not covered by zero data retention",
        "PII is removed or replaced before the model call", "tenant isolation enforced in code and data", "audit log that the customer keeps"]),
    "5.6": ("Bias source and mitigation", ["M0706"], [
        "bias from data, from the prompt's framing, or from the evaluation design", "test by changing only the group attribute (paired cases)", "mitigation must fit the source",
        "a proxy attribute can carry the bias when the group is removed", "difference in results is not yet proof of bias: check legitimate factors"]),
    "6.1": ("Unsupportable commitments", ["M0800", "M0805"], [
        "100% accuracy or 'never wrong' can't be promised", "turn it into a measurable target with a process for errors", "promises that depend on Anthropic or a cloud provider (uptime, model lifetime)",
        "identical output for identical input can't be promised", "solve by a clearer requirement or by a change of design"]),
    "6.2": ("Architecture decision records", ["M0804"], [
        "check the record against every stakeholder constraint", "state the trade-off and the residual risk", "claims about model behaviour with sample size and uncertainty",
        "alternatives with the reason for rejection", "conditions for opening the decision again"]),
    "6.3": ("Operational handoff", ["M0805", "M0707"], [
        "what would block the receiving team: missing assumption, dependency or runbook step", "runbook with trigger, action, owner and rollback", "who owns prompts, evaluations and model updates afterwards",
        "test the package with someone who doesn't know the system"]),
    "7.1": ("Packaging Claude Code workflows", ["M0506", "M0502"], [
        "plugin contains skills, hooks, subagents, commands and MCP configuration", "marketplace for distribution and versions", "managed settings for rules that nobody may switch off",
        "security centrally, working style left to teams", "restrict which marketplaces and MCP servers may be used", "unattended runs need enforced limits because nobody answers prompts"]),
    "7.2": ("Agent SDK and Claude Code configuration", ["M0503", "M0305", "M0505"], [
        "what each permission mode allows (default, acceptEdits, plan, auto, dontAsk, bypassPermissions)", "dontAsk with an allow list for CI", "bypassPermissions only in an isolated environment",
        "deny rules win over allow rules, and hooks can still block", "subagent definition: own tools, own model", "headless: turn and cost limits, machine-readable output"]),
    "7.3": ("Accountability for AI-generated code", ["M0507", "M0505"], [
        "a named person owns and approves each change", "the author (or its agent) must not be the only reviewer", "AI review supports human review, it doesn't replace it",
        "attribution and provenance make changes traceable", "review effort by risk of the change"]),
}


@lru_cache(None)
def lesson_text(nb: str) -> str:
    f = next(ROOT.glob(f"{nb[:3]}/{nb}_*.ipynb"))
    return "\n\n".join("".join(c["source"]) for c in json.loads(f.read_text())["cells"] if c["cell_type"] == "markdown")


_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["points"], "properties": {"points": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["n", "verdict", "quote"], "properties": {
        "n": {"type": "integer"}, "verdict": {"type": "string", "enum": list(VERDICTS)},
        "quote": {"type": "string", "description": "one exact, continuous quote (at most 25 words) that best shows it, or empty"}}}}}}
_SYSTEM = """You audit course lessons against exam points. For each numbered point decide from the lessons only:
taught = the lessons explain the point AND its reason, well enough to solve a scenario question about it;
mentioned = it appears, but the idea or its reason is not explained; missing = it does not appear.
Be strict: a related topic is not the point. The quote must be about exactly this point. Do not use your own knowledge as evidence."""


def second_opinion(client, oid: str, model: str = "claude-haiku-5-5") -> dict:
    from archkit.adr import _json_call
    _, homes, pts = OBJECTIVES[oid]
    text = "\n\n".join(f"<lesson id='{n}'>\n{lesson_text(n)}\n</lesson>" for n in homes)
    out, cost, stop = _json_call(client, model, _SYSTEM, f"{text}\n\nPoints:\n" + "\n".join(f"{i}. {p}" for i, p in enumerate(pts, 1)), _SCHEMA, 6000)
    flat = lambda s: re.sub(r"[\W_]+", " ", s).lower().strip()
    res = {}
    for x in (out or {"points": []})["points"]:
        if 1 <= x["n"] <= len(pts):
            proof = bool(flat(x["quote"])) and all(flat(q) in flat(text) for q in re.split(r"\.\.\.|\u2026", x["quote"]))
            res[pts[x["n"] - 1]] = {"verdict": x["verdict"], "quote": x["quote"], "quote found": proof}
    return {"objective": oid, "points": res, "stop": stop, "cost": cost}


def run_second_opinions(client) -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(lambda o: second_opinion(client, o), OBJECTIVES))


# --------------------------------------------------------------------------- #
# Result after I read the weak points in the lessons (everything not listed here is covered)
# --------------------------------------------------------------------------- #
FINAL = {  # (objective, point) -> missing: no lesson explains it | thin: it appears, but not well enough for an exam question
    ("5.4", "the gate stops the one action, other work continues"): "missing",
    ("5.6", "difference in results is not yet proof of bias: check legitimate factors"): "missing",
    ("1.4", "one trace or correlation id across all agents"): "thin",
    ("1.5", "value counted as a measurable business outcome, not as usage or model quality"): "thin",
    ("1.5", "compare features across value pillars such as efficiency, transformation, productivity, cost and SLA"): "thin",
    ("1.6", "zero data retention is about how long data is kept, not where it is processed"): "thin",
    ("3.3", "a change that helps the other metric doesn't solve the problem"): "thin",
    ("4.3", "correct the bias that the evidence shows, not all of them"): "thin",
    ("4.5", "model mismatch: fails with correct context and prompt, a stronger model passes"): "thin",
    ("4.7", "plan backwards from the retirement date"): "thin"}


def final_status() -> list[dict]:
    rows = []
    for o, (title, homes, pts) in OBJECTIVES.items():
        v = [FINAL.get((o, p), "covered") for p in pts]
        rows.append({"objective": o, "title": title, "points": len(pts), "covered": v.count("covered"), "thin": v.count("thin"), "missing": v.count("missing"), "lessons": ", ".join(homes)})
    return rows
