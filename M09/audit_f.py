"""M09.1 CCAR-F audit: which of the 30 task statements do our notebooks really cover?

    TASKS                 -> the 30 task statements (guide v1.1), each with the points it tests and a search pattern per point
    scan, coverage, gaps  -> where each point appears in the notebooks M01-M08
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEIGHTS = {1: 27, 2: 18, 3: 20, 4: 20, 5: 15}
DOMAINS = {1: "Agentic architecture & orchestration", 2: "Tool design & MCP integration", 3: "Claude Code configuration & workflows",
           4: "Prompt engineering & structured output", 5: "Context management & reliability"}

TASKS = {  # task -> (short title, notebooks to reread, {tested point: pattern})
    "1.1": ("Agentic loops", ["M0301"], {
        "loop on tool_use, stop on end_turn": r"stop_reason.{0,200}(tool_use|end_turn)", "results go back into the conversation": r"tool_result",
        "don't end the loop by parsing text": r"(pars\w+|check\w*|look\w*).{0,60}(text|\"done\"|natural language).{0,80}(stop|end|terminat|finish|complet|loop)|text.{0,60}(completion|termination) (signal|indicator)",
        "turn cap is a safety net, not the stop rule": r"(max_turns|iteration cap|turn (cap|limit)|turn budget).{0,160}(safety|backstop|guard|net|not the)"}),
    "1.2": ("Coordinator and subagents", ["M0303"], {
        "hub and spoke: all traffic through the coordinator": r"hub.and.spoke|through the (coordinator|orchestrator|lead)", "subagents have their own context": r"(isolated|own|fresh|separate) context|do(es)? not inherit|don't inherit",
        "too narrow a split leaves gaps": r"(narrow|coverage gap|coverage).{0,120}(decompos|split|subtask|topic)|(decompos|split).{0,160}(narrow|coverage|miss)", "check for gaps, then delegate again": r"re-?delegat|coverage (check|gap|loop)|gap.{0,60}(round|again|second|re-)"}),
    "1.3": ("Spawning subagents and passing context", ["M0303", "M0305"], {
        "Task / Agent tool must be allowed": r"allowed_?tools.{0,120}(Task|Agent)|[\"'`](Task|Agent)[\"'`].{0,120}allowed_?tools|`Task`", "AgentDefinition": r"AgentDefinition", "findings go into the prompt": r"(pass|put|includ|inject)\w*.{0,80}(finding|context|result)s?.{0,80}(prompt|brief|subagent)",
        "several spawn calls in one response = parallel": r"parallel.{0,200}(one (response|turn|message)|same (response|turn|message)|single (response|turn))|(one|same|single) (response|turn|message).{0,120}parallel"}),
    "1.4": ("Enforcement and handoff", ["M0302"], {
        "prerequisite gate in code": r"prerequisite", "prompts alone are not a guarantee": r"prompt.{0,120}(probabilistic|not (a )?(guarantee|enforce)|can(not|'t) (guarantee|enforce)|non-zero)|deterministic", "structured handoff to a person": r"hand-?off.{0,160}(summary|packet|root cause|recommended|structured|person|human)",
        "split a request with several concerns": r"multi-?(concern|issue|intent|part)|several (concerns|issues)"}),
    "1.5": ("Hooks", ["M0302", "M0305"], {
        "PreToolUse blocks calls": r"PreToolUse", "PostToolUse changes results": r"PostToolUse", "normalize dates and codes": r"normali[sz]\w*.{0,160}(date|timestamp|unix|ISO|format|unit)|(date|timestamp|unix|ISO).{0,100}normali[sz]", "hooks give guarantees, prompts don't": r"hook.{0,200}(deterministic|guarantee|enforce)"}),
    "1.6": ("Task decomposition", ["M0300", "M0303"], {
        "prompt chaining for predictable work": r"prompt chain|chaining", "adaptive plan for open-ended work": r"(adaptive|dynamic).{0,80}(decompos|plan|orchestrat|subtask)|orchestrator.workers", "per-file pass plus cross-file pass": r"per.file.{0,250}(cross.file|integration)|cross.file"}),
    "1.7": ("Sessions: resume and fork", ["M0304", "M0504"], {
        "--resume": r"--resume|resume=", "fork": r"fork_session|--fork-session|forkSession", "tell a resumed session what changed": r"(resum|stale).{0,250}(changed|modified|edited|re-?read)", "stale results: fresh start with a summary": r"(stale|outdated).{0,250}(summary|fresh|new session)|(fresh|new) session.{0,160}summary"}),
    "2.1": ("Tool descriptions and boundaries", ["M0106", "M0400"], {
        "descriptions drive selection": r"description.{0,160}(select|choos|pick|rout)", "when to use it, and when not": r"when (not )?to use|do not use|don't use (it|this)", "overlapping tools: rename or split": r"overlap.{0,200}|rename.{0,80}tool|split.{0,80}tool", "system prompt wording can override": r"system prompt.{0,200}(keyword|overrid|steer|bias|pull).{0,80}|keyword.{0,120}(tool|select)"}),
    "2.2": ("Structured tool errors", ["M0400", "M0402"], {
        "isError": r"isError|is_error", "error categories": r"(transient|validation|permission|business).{0,120}(transient|validation|permission|business)", "retryable flag": r"retryable|retriable", "empty result is not an error": r"(empty|no match|found.{0,5}false|not found).{0,160}(error|failure|valid)|(error|failure).{0,120}(empty result|no match)"}),
    "2.3": ("Tools per agent, tool_choice", ["M0106", "M0400", "M0303"], {
        "too many tools hurt selection": r"(too many|fewer|number of|\d+) tools.{0,160}(select|accura|degrad|confus|choice)", "least-privilege tools per role": r"(least privilege|scoped|only the tools|tool (allow-?list|scope)).{0,120}", "auto / any / forced / none": r"tool_choice.{0,250}(any|forced|\"tool\")", "small cross-role tool (verify_fact)": r"verify_fact|cross-role|scoped (lookup|verify|verification)"}),
    "2.4": ("MCP servers in Claude Code and agents", ["M0402", "M0502", "M0405"], {
        "project scope: .mcp.json": r"\.mcp\.json", "user scope: ~/.claude.json": r"~/\.claude\.json|user.scope", "environment variables in .mcp.json": r"\$\{[A-Z_]+(:-[^}]*)?\}|variable expansion|env(ironment)? var\w* expan", "resources as a catalogue": r"resource.{0,200}(catalog|catalogue|schema|list|browse|read)", "existing server before own server": r"(existing|community|off-the-shelf|vendor|official).{0,80}(MCP )?server|build.{0,40}(vs|or|versus).{0,20}(buy|use|reuse)"}),
    "2.5": ("Built-in tools", ["M0502", "M0504", "M0500"], {
        "Grep = content, Glob = paths": r"Grep.{0,300}Glob|Glob.{0,300}Grep", "Edit needs a unique match": r"Edit.{0,250}(unique|not unique|more than once|old_string|exact match)", "fallback Read + Write": r"Read.{0,60}(\+|then|and|→).{0,20}Write.{0,120}", "Grep first, then Read along the imports": r"(Grep|search).{0,200}(entry point|then Read|follow\w* import|trace)|incremental"}),
    "3.1": ("CLAUDE.md hierarchy", ["M0501"], {
        "user, project, directory level": r"~/\.claude/CLAUDE\.md", "user level is not shared": r"(user.level|personal|~/\.claude).{0,250}(not (be )?shared|teammate|version control|only you|git|just you)", "@import": r"@import|`@[\w./~-]+`|@path|imports?.{0,40}@", ".claude/rules/": r"\.claude/rules", "/memory shows what is loaded": r"/memory|/context"}),
    "3.2": ("Commands and skills", ["M0502", "M0404"], {
        ".claude/commands/": r"\.claude/commands|commands/", "context: fork": r"context: ?fork", "allowed-tools": r"allowed-tools", "argument-hint": r"argument-hint", "skill = on demand, CLAUDE.md = always": r"(skill.{0,250}(on demand|on-demand|when (needed|relevant|invoked)).{0,200})|CLAUDE\.md.{0,200}(always|every session)"}),
    "3.3": ("Path-specific rules", ["M0501"], {
        "paths: with glob patterns": r"paths:", "loaded only for matching files": r"(only|when).{0,100}(match\w*).{0,60}(file|path|read|edit)|load\w*.{0,100}(match|path)", "rules instead of many directory files": r"(spread|across|many|several|scattered).{0,100}(director|folder).{0,200}|test files"}),
    "3.4": ("Plan mode or direct execution", ["M0504", "M0503"], {
        "plan mode for large or open changes": r"plan mode", "direct for small, clear changes": r"(direct|skip (the )?plan|small|one-line|single-file).{0,200}(change|fix|edit|execution)", "Explore subagent": r"Explore"}),
    "3.5": ("Iterative refinement", ["M0504", "M0202"], {
        "examples instead of prose": r"(input.output|concrete) (example|pair)s?|example.{0,80}(instead|rather|better|beat)", "tests first": r"test-driven|TDD|tests? first|failing test", "interview pattern": r"interview|AskUserQuestion|ask (me )?questions", "all issues at once, or one by one": r"(one (message|prompt)|all (the )?(issues|problems)|together|at once|batch\w*).{0,200}(interact|independent|related|one by one|sequential)|interact\w*.{0,120}(fix|issue|problem)"}),
    "3.6": ("Claude Code in CI/CD", ["M0505"], {
        "-p": r"claude -p|`-p`|--print", "--json-schema": r"--json-schema", "independent reviewer session": r"(independent|fresh|separate|second|different) (reviewer|session|instance|context|claude)", "report only new findings on re-runs": r"(prior|previous|earlier|already).{0,60}(finding|comment|review).{0,160}(new|again|duplicate|repeat|still)|duplicate comment|(only|just) new"}),
    "4.1": ("Explicit criteria", ["M0202", "M0505"], {
        "criteria instead of 'be conservative'": r"be conservative|high.confidence|explicit criteria|vague", "false positives cost trust": r"false positive.{0,250}(trust|ignore|noise|dismiss)|trust.{0,150}false (positive|alarm)", "switch off noisy categories": r"(disable|switch(ed)? off|turn(ed)? off|drop|suppress|mute|remov).{0,80}categor|categor.{0,120}(disable|off|suppress|mute)", "severity levels with examples": r"severity.{0,250}(example|criteria|defin|level)"}),
    "4.2": ("Few-shot examples", ["M0202"], {
        "2-4 examples for unclear cases": r"few-?shot", "show the reasoning for a choice": r"(example|few-?shot).{0,200}(reason|why|because|rationale)", "examples for varied document formats": r"(example|few-?shot).{0,250}(layout|format|varied|structure|table|informal)"}),
    "4.3": ("Structured output", ["M0103", "M0106", "M0203"], {
        "tool with a JSON schema": r"input_schema", "schema stops syntax errors, not wrong values": r"(schema|strict|valid).{0,250}(semantic|wrong value|not (the )?(truth|correct)|still (be )?wrong|meaning)|semantic", "nullable fields against invention": r"nullable|\"null\"|null.{0,120}(fabricat|invent|missing|absent)", "enum with 'other' or 'unclear'": r"[\"'`]other[\"'`]|unclear"}),
    "4.4": ("Validation and retry", ["M0203"], {
        "retry with the exact error": r"(retry|repair|re-?ask).{0,250}(error|violation|feedback|message)", "retry can't find absent facts": r"(retry|retries|retrying).{0,250}(absent|not in the (document|source)|missing|cannot (help|fix)|can't (help|fix)|won't help|useless)", "calculated_total vs stated_total": r"(calculated|computed|stated|printed)_?\s?total|line items.{0,100}(sum|total)", "detected_pattern": r"detected_pattern|dismiss"}),
    "4.5": ("Batch processing", ["M0110"], {
        "50% cheaper, up to 24 h, no latency promise": r"(50 ?%|half).{0,300}24|24.?h.{0,200}(50 ?%|half)", "not for blocking work": r"(block|pre-merge|interactive|waiting|real.?time|user).{0,200}batch|batch.{0,250}(block|pre-merge|interactive|waiting|real.?time)", "custom_id; resend only failures": r"custom_id", "submission interval from the SLA": r"(SLA|deadline|window|cadence).{0,200}(24|submit|submission|interval)|submi\w+.{0,120}(every|cadence|frequency)", "no tool loop inside a batch request": r"batch.{0,300}(tool loop|multi-turn|client tools|agentic loop|tool (call|use))"}),
    "4.6": ("Multi-pass and independent review", ["M0303", "M0505", "M0507"], {
        "a session reviews its own work badly": r"(self.review|own (work|code|output|changes)|same session).{0,250}", "independent instance": r"(independent|fresh|separate|second) (review\w*|session|instance|context|claude)", "local passes plus integration pass": r"per.file|cross.file|integration pass"}),
    "5.1": ("Keep critical facts", ["M0204", "M0206"], {
        "case facts block": r"case.facts|facts block|pinned facts|fact(s)? (sheet|ledger|table)", "summaries lose numbers and dates": r"summar\w*.{0,250}(lose|lost|drop|vague|number|date|amount)", "lost in the middle": r"lost in the middle|middle of", "trim tool results": r"trim\w*|prun\w*|only the (relevant )?fields|project(ion|ed) fields"}),
    "5.2": ("Escalation and ambiguity", ["M0302"], {
        "request for a person: at once": r"(ask\w*|request\w*|want\w*|demand\w*).{0,80}(human|person|agent).{0,200}(immediate|at once|honou?r|right away|without)|explicit\w* (request|ask).{0,80}(human|person)", "policy gap: escalate": r"polic\w+.{0,120}(silent|gap|exception|ambiguous|does not cover|doesn't cover)", "mood and self-rated confidence are poor signals": r"sentiment|self-reported confidence|(self.rated|own) confidence", "several matches: ask": r"(multiple|several|two|more than one) match\w*.{0,200}|ambiguous.{0,120}(ask|clarif)|disambiguat"}),
    "5.3": ("Error propagation", ["M0304", "M0303"], {
        "failure type, attempt, partial result, alternative": r"partial.{0,60}(result|finding|output)", "access failure is not an empty result": r"(empty|no result|zero result).{0,200}(fail|error|timeout|success)", "never hide an error, never stop everything": r"(silent\w*|swallow\w*|suppress\w*|hide|hid(den)?).{0,120}(error|fail)", "recover locally first": r"(local(ly)?|inside the (worker|subagent)|worker).{0,120}(recover|retr)"}),
    "5.4": ("Large codebases", ["M0504", "M0206", "M0304"], {
        "scratchpad file": r"scratchpad|notes file|NOTES\.md|progress file", "/compact": r"/compact", "subagents for noisy search": r"subagent.{0,250}(explor|search|verbose|noisy|summary)", "manifest for crash recovery": r"manifest|checkpoint"}),
    "5.5": ("Human review and calibration", ["M0605", "M0704", "M0203"], {
        "averages hide weak segments": r"(aggregate|average|overall|segment).{0,250}(hide|mask|segment|per-segment)", "stratified sample of confident results": r"stratif", "field-level confidence": r"(field|per-field).{0,120}confidence|confidence.{0,120}(per field|field)", "calibrate on labelled data": r"calibrat"}),
    "5.6": ("Provenance and uncertainty", ["M0303"], {
        "claim-source mapping": r"claim.{0,60}source|provenance", "conflicts: show both values": r"conflict\w*.{0,250}(both|source|annotat|report|flag|keep)", "dates to explain differences": r"(publication|collected|collection|as.of|published|fiscal|period).{0,60}(date|year|quarter|time)?.{0,160}(conflict|contradict|differ)|conflict.{0,200}(date|as.of|year|period)", "established vs contested in the report": r"contested|established|well-supported|coverage (note|annotation|gap)"}),
}


@lru_cache(maxsize=1)
def _cells() -> list[tuple]:
    """(notebook, heading above, text) for each cell of M01-M08."""
    out = []
    for f in sorted(ROOT.glob("M0[1-8]/M0*.ipynb")):
        head = ""
        for c in json.loads(f.read_text())["cells"]:
            text = "".join(c["source"])
            h = re.findall(r"^#{1,3} (.+)$", text, re.M) if c["cell_type"] == "markdown" else []
            head = h[0] if h else head
            out.append((f.stem.split("_")[0], head, text))
    return out


def scan(pattern: str) -> dict:
    """notebook -> number of cells that match"""
    hits: dict = {}
    for nb, _, text in _cells():
        if re.search(pattern, text, re.I | re.S):
            hits[nb] = hits.get(nb, 0) + 1
    return hits


def coverage() -> list[dict]:
    rows = []
    for t, (title, home, points) in TASKS.items():
        for p, rx in points.items():
            h = scan(rx)
            rows.append({"task": t, "title": title, "point": p, "home cells": sum(h.get(n, 0) for n in home), "all cells": sum(h.values()),
                         "where": ", ".join(f"{k}({v})" for k, v in sorted(h.items(), key=lambda x: -x[1])[:4])})
    return rows


def snippet(pattern: str, notebooks: list, width: int = 110, limit: int = 3) -> list[str]:
    out = []
    for nb, head, text in _cells():
        m = re.search(pattern, text, re.I | re.S)
        if m and (not notebooks or nb in notebooks):
            a = max(0, m.start() - width // 2)
            out.append(f"{nb} [{head[:40]}] ...{' '.join(text[a:m.end() + width // 2].split())[:width * 3]}")
    return out[:limit]


# --------------------------------------------------------------------------- #
# Second opinion: a model reads the matching passages and must quote them
# --------------------------------------------------------------------------- #
VERDICTS = ("taught", "mentioned", "missing")
_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["points"], "properties": {"points": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["n", "verdict", "quote"], "properties": {
        "n": {"type": "integer"}, "verdict": {"type": "string", "enum": list(VERDICTS)},
        "quote": {"type": "string", "description": "exact quote (at most 25 words) that shows it, or empty"}}}}}}
_SYSTEM = """You audit course notebooks against exam points. For each numbered point decide from the passages only:
taught = the passages explain it well enough to answer an exam question about it; mentioned = it appears, but the idea or the
reason is not explained; missing = it does not appear. Quote the passage exactly. Do not use your own knowledge as evidence."""


def passages(task: str, per_point: int = 5, width: int = 900) -> str:
    """Matching passages from the lessons for this task, plus the best matches elsewhere."""
    _, home, points = TASKS[task]
    out, seen = [], set()
    for rx in points.values():
        found = [(nb not in home, i, nb, head, text, m) for i, (nb, head, text) in enumerate(_cells()) if (m := re.search(rx, text, re.I | re.S))]
        for _, i, nb, head, text, m in sorted(found, key=lambda x: x[:2])[:per_point]:
            a = max(0, m.start() - width // 3)
            if (i, a // 400) not in seen:
                seen.add((i, a // 400))
                out.append(f"[{nb}, {head[:50]}]\n{text[a:a + width]}")
    return "\n---\n".join(out)


def second_opinion(client, task: str, model: str = "claude-haiku-5-5") -> dict:
    from archkit.adr import _json_call
    text = passages(task)
    pts = list(TASKS[task][2])
    out, cost, stop = _json_call(client, model, _SYSTEM, f"<passages>\n{text}\n</passages>\n\nPoints:\n" + "\n".join(f"{i}. {p}" for i, p in enumerate(pts, 1)), _SCHEMA, 4000)
    flat = lambda s: re.sub(r"[\W_]+", " ", s).lower().strip()
    res = {}
    for x in (out or {"points": []})["points"]:
        if 1 <= x["n"] <= len(pts):
            proof = bool(flat(x["quote"])) and all(flat(q) in flat(text) for q in re.split(r"\.\.\.|\u2026", x["quote"]))
            res[pts[x["n"] - 1]] = {"verdict": x["verdict"], "quote": x["quote"], "quote found": proof}
    return {"task": task, "points": res, "stop": stop, "cost": cost}


def run_second_opinions(client) -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(lambda t: second_opinion(client, t), TASKS))


# --------------------------------------------------------------------------- #
# Result: my reading of the weak points, after both checks (everything not listed here is covered)
# --------------------------------------------------------------------------- #
FINAL = {  # (task, point) -> missing: no lesson explains it | thin: it appears, but not well enough for an exam question
    ("1.4", "split a request with several concerns"): "missing", ("1.6", "per-file pass plus cross-file pass"): "missing",
    ("4.6", "local passes plus integration pass"): "missing", ("2.3", "small cross-role tool (verify_fact)"): "missing",
    ("2.5", "Grep first, then Read along the imports"): "missing", ("3.3", "rules instead of many directory files"): "missing",
    ("3.5", "all issues at once, or one by one"): "missing", ("4.1", "false positives cost trust"): "missing", ("4.1", "switch off noisy categories"): "missing",
    ("1.2", "check for gaps, then delegate again"): "thin", ("1.3", "several spawn calls in one response = parallel"): "thin",
    ("2.1", "system prompt wording can override"): "thin", ("2.4", "existing server before own server"): "thin", ("2.5", "fallback Read + Write"): "thin",
    ("4.1", "severity levels with examples"): "thin", ("4.2", "show the reasoning for a choice"): "thin", ("4.2", "examples for varied document formats"): "thin",
    ("5.2", "request for a person: at once"): "thin", ("5.2", "policy gap: escalate"): "thin", ("5.2", "mood and self-rated confidence are poor signals"): "thin",
    ("5.2", "several matches: ask"): "thin", ("5.3", "recover locally first"): "thin", ("5.5", "averages hide weak segments"): "thin",
    ("5.5", "field-level confidence"): "thin", ("5.6", "established vs contested in the report"): "thin"}


def final_status() -> list[dict]:
    rows = []
    for t, (title, home, points) in TASKS.items():
        st = {p: FINAL.get((t, p), "covered") for p in points}
        rows.append({"task": t, "title": title, "points": len(points), "covered": sum(v == "covered" for v in st.values()),
                     "thin": sum(v == "thin" for v in st.values()), "missing": sum(v == "missing" for v in st.values()), "notebooks": ", ".join(home)})
    return rows
