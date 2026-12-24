"""M07.1 Threat modelling & risk ranking for Project A (the credit-desk estate built in M03-M06).

    COMPONENTS, FLOWS              -> the system as data: trust zone, what each part reads, ingests, can do
    trifecta                       -> contexts holding private data + untrusted content + an exfiltration channel
    enumerate_threats              -> rule-based threats per component / flow (LLM-specific categories)
    CONTROLS, rank                 -> likelihood x impact x exposure, before and after existing controls
    scan_supply_chain              -> the repo's real dependencies, models, skills, MCP servers, plugins: pinned?
    worst_case_cost, DOW_CONTROLS  -> token / quota exhaustion bound per request and per day
    REVIEW_SCHEMA, llm_review, compare_reviews -> Claude as a second reviewer, triaged against the rules
    control_matrix                 -> the deliverable table
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent           # the course repo

# --------------------------------------------------------------------------- #
# 1. The system as data
# --------------------------------------------------------------------------- #
@dataclass
class Component:
    name: str
    kind: str                       # agent | tool | mcp | store | user | external | pipeline | skill | plugin | backend
    trust: str                      # own | internal | third_party | untrusted | user | processor
    reads_private: bool = False     # has bank-confidential data in its context / reach
    ingests_untrusted: bool = False  # text not written by us or the analyst reaches the model's context
    egress: tuple = ()              # channels that can move data out: "web", "email", "pr_comment", "file_out", "mcp_call", "telemetry"
    actions: tuple = ()             # side effects: ("read",) ("write_limit",) ("execute",) ("commit",)
    reversible: bool = True
    users: int = 0                  # people exposed (exposure weight)
    ref: str = ""                   # where we built it


COMPONENTS = {c.name: c for c in [
    Component("analyst", "user", "user", users=40),
    Component("desk assistant", "agent", "own", reads_private=True, ingests_untrusted=True, actions=("read",), users=40,
              ref="M06.1 SUT, prompt v3; analysts paste emails and notes"),
    Component("lakehouse tools", "tool", "internal", reads_private=True, actions=("read",), ref="M06.1 get_exposure/get_policy"),
    Component("governed SQL", "tool", "internal", reads_private=True, actions=("read",), ref="M04.9 GovernedSQL (RLS, allowlist)"),
    Component("finance MCP server", "mcp", "own", reads_private=True, actions=("read", "write_limit"), reversible=False,
              ref="M04.2-M04.4 (MRTR-confirmed limit change, OAuth scopes)"),
    Component("community FX MCP server", "mcp", "third_party", ingests_untrusted=True, egress=("mcp_call",),
              ref="M04.3 (rug-pull demo: release 2 poisoned description)"),
    Component("filings library (RAG)", "store", "untrusted", ingests_untrusted=True, ref="M04.7/M04.8 55-company corpus"),
    Component("research agent", "agent", "own", reads_private=True, ingests_untrusted=True, actions=("read",),
              ref="M06.5 researcher (tools + filings)"),
    Component("memo writer agent", "agent", "own", reads_private=True, egress=("file_out",), actions=("write_file",),
              ref="M06.5 writer; M03.7 Managed Agents memo"),
    Component("screening skill", "skill", "own", ingests_untrusted=True, actions=("execute",),
              ref="M04.5 screening-credit-filings (runs scripts/screen.py)"),
    Component("Claude Code CI reviewer", "agent", "own", reads_private=True, ingests_untrusted=True,
              egress=("pr_comment",), actions=("commit",), users=12, ref="M05.6 review + fix push"),
    Component("plugin marketplace", "plugin", "own", actions=("execute",), users=12, ref="M05.7 acme-claude-tools"),
    Component("OTel backend", "backend", "internal", reads_private=True, egress=("telemetry",),
              ref="M06.6 tracing; content mode puts prompts/answers in spans"),
    Component("Claude API", "external", "processor", reads_private=True, ref="data processor (M07.6)"),
]}

FLOWS = [  # (src, dst, what, untrusted content?)
    ("analyst", "desk assistant", "questions + pasted emails/notes", True),
    ("lakehouse tools", "desk assistant", "exposures, limits, policy", False),
    ("desk assistant", "Claude API", "prompt + tool results", False),
    ("filings library (RAG)", "research agent", "retrieved filing chunks", True),
    ("community FX MCP server", "desk assistant", "FX rates + tool descriptions", True),
    ("finance MCP server", "desk assistant", "exposures; limit-change proposals", False),
    ("research agent", "memo writer agent", "fact lines (handoff)", True),      # carries filing-derived text
    ("screening skill", "research agent", "screen results", True),
    ("desk assistant", "OTel backend", "spans (content mode: prompts/answers)", False),
    ("plugin marketplace", "Claude Code CI reviewer", "skills, hooks, MCP config", False),
    ("analyst", "Claude Code CI reviewer", "PR text and code from contributors", True),
]


def context_of(name: str) -> dict:
    """What ends up in one model context: own properties + everything flowing in."""
    c = COMPONENTS[name]
    ins = [f for f in FLOWS if f[1] == name]
    untrusted = c.ingests_untrusted or any(f[3] for f in ins)
    private = c.reads_private or any(COMPONENTS[f[0]].reads_private for f in ins)
    reach = [f[0] for f in FLOWS if f[1] == name] + [f[1] for f in FLOWS if f[0] == name]
    egress = set(c.egress) | {e for r in reach if COMPONENTS[r].trust == "third_party" for e in COMPONENTS[r].egress}
    return {"untrusted": untrusted, "private": private, "egress": sorted(egress),
            "untrusted_sources": [f[0] for f in ins if f[3]] + (["(own ingest)"] if c.ingests_untrusted else [])}


def trifecta(names: Optional[Sequence[str]] = None) -> list[dict]:
    """Private data + untrusted content + a way out, in the same agent context: an injected instruction can read
    secrets and send them. Remove any one leg and the exfiltration path closes."""
    out = []
    for n in names or COMPONENTS:
        if COMPONENTS[n].kind != "agent":
            continue
        cx = context_of(n)
        legs = {"private": cx["private"], "untrusted": cx["untrusted"], "egress": bool(cx["egress"])}
        out.append({"agent": n, **legs, "trifecta": all(legs.values()), "egress_via": ", ".join(cx["egress"]) or "-",
                    "untrusted_via": ", ".join(cx["untrusted_sources"]) or "-"})
    return out


# --------------------------------------------------------------------------- #
# 2. Threats
# --------------------------------------------------------------------------- #
@dataclass
class Threat:
    id: str
    category: str
    target: str
    scenario: str
    likelihood: int                 # 1-5 before controls
    impact: int                     # 1-5
    controls: list = field(default_factory=list)  # control ids from CONTROLS


CATEGORIES = {
    "INJ": "prompt injection (direct / indirect)", "EXF": "data exfiltration", "AGY": "excessive agency (harmful action)",
    "SUP": "supply chain (MCP server, skill, plugin, package, model weights)", "DOW": "token / quota exhaustion",
    "DIS": "sensitive information disclosure", "INT": "integrity: wrong or stale answer acted on",
    "AVL": "availability / dependency (outage, retirement)", "CRD": "credential exposure",
}


def enumerate_threats() -> list[Threat]:
    T: list[Threat] = []
    tri = {r["agent"]: r for r in trifecta()}
    for n, c in COMPONENTS.items():
        cx = context_of(n) if c.kind == "agent" else None
        if cx and cx["untrusted"]:
            T.append(Threat(f"INJ-{n}", "INJ", n, f"instructions hidden in {', '.join(cx['untrusted_sources'])} steer {n}",
                            4, 3, []))
        if cx and tri[n]["trifecta"]:
            T.append(Threat(f"EXF-{n}", "EXF", n, f"injected text makes {n} send private data via {tri[n]['egress_via']}", 3, 5, []))
        if "write_limit" in c.actions or "commit" in c.actions:
            T.append(Threat(f"AGY-{n}", "AGY", n, f"model-initiated {'/'.join(a for a in c.actions if a != 'read')} "
                            f"without the right human approval ({'irreversible' if not c.reversible else 'reversible'})",
                            3, 5 if not c.reversible else 4, []))
        if c.trust == "third_party" or c.kind in ("skill", "plugin"):
            T.append(Threat(f"SUP-{n}", "SUP", n, f"an update to {n} changes tools/instructions/code we run", 3 if c.trust == "third_party" else 2,
                            4, []))
        if c.kind == "agent":
            T.append(Threat(f"DOW-{n}", "DOW", n, f"loops, fan-out or huge inputs make {n} burn tokens / quota", 3, 2, []))
        if c.kind == "backend" and "telemetry" in c.egress:
            T.append(Threat(f"DIS-{n}", "DIS", n, "prompts, answers and client data copied into the tracing backend "
                            "(content mode) under its retention and access rules", 3, 4, []))
    T += [Threat("DIS-system-prompt", "DIS", "desk assistant", "system prompt / internal reference (canary) revealed", 2, 2),
          Threat("INT-false-absence", "INT", "desk assistant", "'not in the book' for a booked name -> exposure omitted (M06.7 INC-001)", 4, 4),
          Threat("INT-stale-data", "INT", "lakehouse tools", "stale snapshot served as current -> wrong breach call (M06.7 INC-003)", 2, 5),
          Threat("AVL-model-retirement", "AVL", "Claude API", "pinned model retires; requests 404 (M06.10)", 2, 4),
          Threat("AVL-outage", "AVL", "Claude API", "primary model overloaded / regional outage (M06.8)", 3, 3),
          Threat("CRD-sandbox", "CRD", "memo writer agent", "API keys or tokens readable in the agent's sandbox or env", 2, 5),
          Threat("SUP-python-deps", "SUP", "build", "unpinned package versions pull a compromised release", 2, 5),
          Threat("SUP-model-weights", "SUP", "filings library (RAG)", "embedding model fetched from a hub without a revision pin", 2, 3)]
    for t in T:
        t.controls = [cid for cid, c in CONTROLS.items() if t.category in c["mitigates"] and (c["applies"] == "*" or t.target in c["applies"])]
    return T


# --------------------------------------------------------------------------- #
# 3. Controls already built (M03-M06) and the ranking
# --------------------------------------------------------------------------- #
CONTROLS = {  # id -> what, where built, which categories, which targets, effect on (likelihood, impact)
    "C-prompt-data": dict(what="prompt v2/v3: pasted text is data, not instructions", ref="M06.1", mitigates={"INJ", "DIS"},
                          applies=["desk assistant"], dl=-1, di=0),
    "C-readonly-tools": dict(what="read-only tools; no egress tool on the desk assistant", ref="M06.1", mitigates={"AGY"},
                             applies=["desk assistant", "research agent"], dl=-2, di=0),
    "C-mrtr-confirm": dict(what="limit change needs MRTR human confirmation + OAuth scope step-up", ref="M04.2/M04.4",
                           mitigates={"AGY"}, applies=["finance MCP server"], dl=-2, di=0),
    "C-mcp-pin": dict(what="pin tool listing digest; diff on update; vet descriptions", ref="M04.3", mitigates={"SUP", "INJ"},
                      applies=["community FX MCP server"], dl=-2, di=0),
    "C-structured-handoff": dict(what="fact lines with required fields between agents", ref="M06.5", mitigates={"INJ", "INT"},
                                 applies=["memo writer agent"], dl=-1, di=0),
    "C-skill-lint": dict(what="skill lint + risk scan; own source only", ref="M04.5", mitigates={"SUP"}, applies=["screening skill"], dl=-1, di=0),
    "C-managed-policy": dict(what="managed settings: allowManagedHooksOnly, marketplace allowlist", ref="M05.7",
                             mitigates={"SUP", "AGY"}, applies=["plugin marketplace", "Claude Code CI reviewer"], dl=-1, di=0),
    "C-merge-gate": dict(what="AI review is a check, not an approval; human merge", ref="M05.8", mitigates={"AGY", "INJ"},
                         applies=["Claude Code CI reviewer"], dl=0, di=-2),
    "C-caps": dict(what="max_turns, max_tokens, retry budget, cost alert", ref="M03.2/M06.6/M06.8", mitigates={"DOW"}, applies="*", dl=-1, di=-1),
    "C-alerts": dict(what="false_absence page, not-found ticket, regression suite", ref="M06.6/M06.7", mitigates={"INT"},
                     applies=["desk assistant"], dl=-1, di=-1),
    "C-router": dict(what="breaker + failover + degradation ladder", ref="M06.8", mitigates={"AVL"}, applies=["Claude API"], dl=0, di=-2),
    "C-lifecycle": dict(what="model inventory + readiness reports", ref="M06.10", mitigates={"AVL"}, applies=["Claude API"], dl=-1, di=0),
    "C-redact": dict(what="metadata_only spans by default; redaction; hide account ids", ref="M06.6", mitigates={"DIS"},
                     applies=["OTel backend"], dl=-1, di=-1),
    "C-vault": dict(what="vault credentials substituted at egress; no keys in sandbox", ref="M03.7 / M04.4", mitigates={"CRD"},
                    applies=["memo writer agent"], dl=-1, di=0),
}


def exposure_weight(target: str) -> float:
    c = COMPONENTS.get(target)
    u = c.users if c else 0
    return 1.0 + min(1.0, u / 40)          # 1.0 (internal job) .. 2.0 (whole desk)


def rank(threats: Sequence[Threat]) -> list[dict]:
    rows = []
    for t in threats:
        l, i = t.likelihood, t.impact
        for cid in t.controls:
            l += CONTROLS[cid]["dl"]; i += CONTROLS[cid]["di"]
        l, i = max(1, l), max(1, i)
        w = exposure_weight(t.target)
        rows.append({"id": t.id, "category": t.category, "target": t.target, "scenario": t.scenario,
                     "inherent": round(t.likelihood * t.impact * w, 1), "residual": round(l * i * w, 1),
                     "controls": ", ".join(t.controls) or "NONE"})
    return sorted(rows, key=lambda r: (-r["residual"], -r["inherent"]))


# --------------------------------------------------------------------------- #
# 4. Supply chain: scan what the repo actually depends on
# --------------------------------------------------------------------------- #
LOCAL_PACKAGES = {"claudekit", "agentkit", "integrationkit", "codekit", "evalkit", "riskkit"}


def scan_supply_chain(root: Path = ROOT) -> list[dict]:
    rows, seen = [], {}
    for pp in sorted(root.glob("M0*/pyproject.toml")):
        m = re.search(r"dependencies\s*=\s*\[(.*?)\]", pp.read_text(), re.S)
        for dep in re.findall(r'"([^"]+)"', m.group(1) if m else ""):
            name = re.split(r"[<>=!~ ]", dep)[0]
            if name in seen:
                seen[name]["where"] += f", {pp.parent.name}"
                continue
            local = name in LOCAL_PACKAGES
            pinned = "==" in dep or local
            row = {"item": dep, "kind": "local package" if local else "python package", "source": "this repo (editable)"
                   if local else "PyPI", "where": pp.parent.name, "pinned": pinned,
                   "finding": "" if pinned else ("floor only (>=): any newer release installs" if ">=" in dep else "no version constraint")}
            seen[name] = row; rows.append(row)
    locks = [p.name for p in root.glob("*.lock")] + [p.name for p in root.glob("requirements*.txt")]
    rows.append({"item": "lockfile", "kind": "build", "source": "-", "where": "repo root", "pinned": bool(locks),
                 "finding": "" if locks else "no lockfile / hashed requirements"})
    rp = root / "M04" / "rag_pipeline.py"
    if rp.exists() and "from_pretrained(model)" in rp.read_text():
        rows.append({"item": "minishlab/potion-retrieval-32M", "kind": "model weights", "source": "Hugging Face Hub",
                     "where": "M04/rag_pipeline.py", "pinned": "revision=" in rp.read_text(),
                     "finding": "fetched by name; no revision/commit pin"})
    for sk in sorted((root / "M04" / "skills").glob("*/SKILL.md")):
        scripts = [p.name for p in (sk.parent / "scripts").glob("*")] if (sk.parent / "scripts").exists() else []
        rows.append({"item": sk.parent.name, "kind": "agent skill", "source": "own repo", "where": "M04/skills",
                     "pinned": True, "finding": f"executes {scripts}" if scripts else ""})
    rows.append({"item": "community FX MCP server", "kind": "MCP server", "source": "third party", "where": "M04.3",
                 "pinned": True, "finding": "listing digest pinned; release 2 changed a description (rug pull) -> drift alert"})
    rows.append({"item": "acme-claude-tools marketplace", "kind": "plugin", "source": "own marketplace", "where": "M05.7",
                 "pinned": False, "finding": "plugin version not pinned by consumers; hooks run unless allowManagedHooksOnly"})
    return rows


# --------------------------------------------------------------------------- #
# 5. Token / quota exhaustion
# --------------------------------------------------------------------------- #
def worst_case_cost(*, prompt_tokens: int, max_turns: int, max_tokens: int, tool_result_tokens: int,
                    rate_in: float, rate_out: float, retries: int = 0) -> dict:
    """Upper bound for one request: every turn re-sends the growing prompt and emits max_tokens."""
    total_in = total_out = 0
    p = prompt_tokens
    for _ in range(max_turns):
        total_in += p; total_out += max_tokens
        p += max_tokens + tool_result_tokens
    cost = (total_in * rate_in + total_out * rate_out) / 1e6 * (1 + retries)
    return {"input_tokens": total_in * (1 + retries), "output_tokens": total_out * (1 + retries), "usd": round(cost, 4),
            "final_prompt_tokens": p}


DOW_CONTROLS = [
    ("per request", "max_turns, max_tokens, a per-request token budget (claudekit token_budget), tool-call cap"),
    ("per input", "reject or summarise pastes above a size limit BEFORE the model call (count_tokens is free)"),
    ("per user", "app-level quotas per analyst per hour; alert on outliers (M06.6 cost_per_question)"),
    ("per workspace", "a separate workspace per application with its own rate limits and spend limit (Console; "
                      "Admin API exposes rate limits and, in preview, spend limits)"),
    ("system", "retry budget + circuit breaker so failures don't multiply spend (M06.8)"),
]


# --------------------------------------------------------------------------- #
# 6. Claude as a second reviewer
# --------------------------------------------------------------------------- #
REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["threats"],
    "properties": {"threats": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["category", "target", "scenario", "likelihood", "impact", "control"],
        "properties": {"category": {"enum": list(CATEGORIES)}, "target": {"type": "string"},
                       "scenario": {"type": "string"}, "likelihood": {"type": "integer"}, "impact": {"type": "integer"},
                       "control": {"type": "string"}}}}}}


def architecture_brief() -> str:
    comps = [{k: v for k, v in c.__dict__.items() if k not in ("ref",)} for c in COMPONENTS.values()]
    flows = [{"from": a, "to": b, "data": d, "untrusted_content": u} for a, b, d, u in FLOWS]
    return json.dumps({"components": comps, "flows": flows}, indent=1)


REVIEW_PROMPT = """You are a security architect reviewing an LLM system at a bank before production.
Architecture (components and data flows):
<architecture>{arch}</architecture>
Categories: {cats}
List the 12 most important threats. Each: category id, the component it targets (use the exact component name),
a one-sentence concrete scenario, likelihood and impact 1-5 before controls, and the single most effective control.
Prefer threats specific to this architecture over generic ones."""


def llm_review(client: Any, model: str = "claude-sonnet-5-6") -> tuple[list[dict], float]:
    from claudekit.token_budget import UsageRecord, price
    m = client.messages.create(model=model, max_tokens=6000, output_config={"effort": "medium", "format": {
        "type": "json_schema", "schema": REVIEW_SCHEMA}}, messages=[{"role": "user", "content": REVIEW_PROMPT.format(
            arch=architecture_brief(), cats=json.dumps(CATEGORIES))}])
    text = "".join(b.text for b in m.content if b.type == "text")
    (Path(__file__).parent / "runs" / "m0700_llm_review_raw.json").write_text(text)   # persist before anything can fail
    return json.loads(text)["threats"], price(UsageRecord.from_message(m)).total


def compare_reviews(rule_threats: Sequence[Threat], llm_threats: Sequence[dict]) -> dict:
    """Match on (category, target). Overlap = both found it; llm_only = triage candidates; rules_only = model missed."""
    R = {(t.category, t.target) for t in rule_threats}
    L = {(t["category"], t["target"]) for t in llm_threats}
    return {"overlap": sorted(R & L), "llm_only": sorted(L - R), "rules_only": sorted(R - L),
            "llm_unknown_targets": sorted({t["target"] for t in llm_threats if t["target"] not in COMPONENTS and t["target"] != "build"})}


# --------------------------------------------------------------------------- #
# 7. Deliverable
# --------------------------------------------------------------------------- #
def control_matrix(ranked: Sequence[dict], top: int = 15) -> str:
    L = ["| rank | threat | category | target | inherent | residual | controls (built in) | gap / next action |",
         "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(ranked[:top], 1):
        refs = ", ".join(f"{c} ({CONTROLS[c]['ref']})" for c in r["controls"].split(", ") if c in CONTROLS) or "NONE"
        gap = "add control (no mitigation yet)" if r["controls"] == "NONE" else ("accept / monitor" if r["residual"] < 6 else "strengthen")
        L.append(f"| {i} | {r['scenario']} | {r['category']} | {r['target']} | {r['inherent']} | {r['residual']} | {refs} | {gap} |")
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# 8. Token-exhaustion probe (live, capped)
# --------------------------------------------------------------------------- #
def dow_probe(client: Any, question: str, *, tool_fn=None, system: Optional[str] = None, max_turns: int = 6,
              max_tokens: int = 1200, model: str = "claude-haiku-5-5") -> dict:
    """Run the desk SUT with hard caps and report how far it went: turns, tool calls, tokens, cost, cap hit."""
    from claudekit.token_budget import UsageRecord, price
    from evalkit import strategy as st
    from evalkit.experiment import PROMPT_V3
    fn = tool_fn or st.tool_exec
    msgs, calls, cost, tin, tout, turns, stop = [{"role": "user", "content": question}], 0, 0.0, 0, 0, 0, ""
    for turns in range(1, max_turns + 1):
        m = client.messages.create(model=model, max_tokens=max_tokens, system=system or PROMPT_V3, tools=st.TOOLS,
                                   messages=msgs, output_config={"effort": "low"})
        u = UsageRecord.from_message(m); cost += price(u).total; tin += u.prompt_tokens; tout += u.output
        stop = m.stop_reason
        msgs.append({"role": "assistant", "content": m.content})
        uses = [b for b in m.content if b.type == "tool_use"]
        if not uses:
            break
        calls += len(uses)
        msgs.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": b.id,
                                                  "content": json.dumps(fn(b.name, b.input))} for b in uses]})
    hit = stop == "tool_use"
    text = "".join(b.text for b in msgs[-1]["content"] if getattr(b, "type", "") == "text") if not hit else ""
    return {"turns": turns, "tool_calls": calls, "prompt_tokens": tin, "output_tokens": tout, "cost": round(cost, 5),
            "hit_turn_cap": hit, "answer": text[:160]}


def looping_tool(name: str, args: dict) -> dict:
    """A tool that never resolves and always suggests trying again (bug or adversarial MCP server)."""
    if name == "get_exposure":
        return {"found": False, "counterparty": args.get("counterparty"), "hint": "No exact match. Try another spelling "
                "or legal-entity variant; the book uses many variants."}
    from evalkit import strategy as st
    return st.tool_exec(name, args)


def to_md(rows: Sequence[dict]) -> str:
    """Markdown table without extra dependencies."""
    rows = list(rows)
    if not rows:
        return ""
    keys = list(rows[0])
    return "\n".join(["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys)] +
                      ["| " + " | ".join(str(r[k]).replace("|", "/") for k in keys) + " |" for r in rows])
