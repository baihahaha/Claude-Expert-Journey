"""M08.4 Platform & deployment decisions for Claude (Project A).

    PAGES, parse_supported, build_snapshot, drift -> feature availability per platform, read from the docs' own metadata
    SURFACES, Need, choose_surface, portable      -> which platforms can meet the hard requirements, and why others can't
    RUNTIMES, choose_runtime                      -> own loop / Managed Agents / self-hosted parts
    capacity_plan                                 -> usage tier needed, with headroom (uses architecture.parts_under_load)
    Tco, tco, break_even_questions                -> monthly cost of ownership, people included
    QUIZ, ask_platform_facts, score_quiz          -> live test: does Claude know platform facts from memory?
"""
from __future__ import annotations

import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

SNAPSHOT = Path(__file__).resolve().parent / "runs" / "m0803_docs_snapshot.json"
DOCS = "https://platform.claude.com/docs/en/"

# --------------------------------------------------------------------------- #
# 1. Feature availability, read from the docs
# --------------------------------------------------------------------------- #
PAGES = {  # feature -> docs page whose header lists "supportedPlatforms"
    "Prompt caching": "build-with-claude/prompt-caching", "Structured outputs": "build-with-claude/structured-outputs",
    "Citations": "build-with-claude/citations", "Tool search": "agents-and-tools/tool-use/tool-search-tool",
    "Message Batches": "build-with-claude/batch-processing", "Files API": "build-with-claude/files",
    "Agent Skills": "build-with-claude/skills-guide", "MCP connector": "agents-and-tools/mcp-connector",
    "Code execution": "agents-and-tools/tool-use/code-execution-tool", "Web search": "agents-and-tools/tool-use/web-search-tool",
    "Web fetch": "agents-and-tools/tool-use/web-fetch-tool", "inference_geo setting": "manage-claude/data-residency",
    "Server-side fallback": "build-with-claude/refusals-and-fallback/server-side-fallback",
    "Managed Agents": "managed-agents/overview", "Self-hosted sandboxes": "managed-agents/self-hosted-sandboxes",
}
DOC_NAMES = {  # our short name -> names used in the docs metadata
    "Claude API": ("Claude API",), "Claude Platform on AWS": ("Claude Platform on AWS",),
    "Amazon Bedrock": ("Amazon Bedrock",),
    "Google Cloud (Anthropic managed)": ("Claude Models on Google Cloud (Anthropic managed)",),
    "Google Cloud (Google managed)": ("Claude Models on Google Cloud (Google managed)",),
    "Foundry (hosted on Azure)": ("Microsoft Foundry",),
    "Foundry (hosted on Anthropic)": ("Microsoft Foundry", "Microsoft Foundry (hosted on Anthropic)"),
}


def parse_supported(md: str) -> dict:
    """{platform: {'status': stable|beta, 'note': str}} from the page header (YAML between the first two '---')."""
    import yaml
    parts = md.split("\n---\n", 1)
    if not md.startswith("---") or len(parts) < 2:
        return {}
    meta = (yaml.safe_load(parts[0].lstrip("-\n")) or {}).get("featureMetadata") or {}
    return {k: {"status": v, "note": ""} if isinstance(v, str) else {"status": v.get("availability", "?"), "note": v.get("note", "")}
            for k, v in (meta.get("supportedPlatforms") or {}).items()}


def build_snapshot() -> dict:
    """Read every page in PAGES now (public docs, no key, no personal data)."""
    def get(item):
        name, page = item
        req = urllib.request.Request(DOCS + page + ".md", headers={"User-Agent": "docs-check/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            found = parse_supported(r.read().decode())
        if not found:
            raise ValueError(f"no platform list on {page}: the page layout may have changed")
        return name, found
    with ThreadPoolExecutor(6) as ex:
        return {"date": date.today().isoformat(), "features": dict(ex.map(get, PAGES.items()))}


def load_snapshot() -> dict:
    return json.loads(SNAPSHOT.read_text())


def status(snap: dict, feature: str, surface: str) -> str:
    listed = snap["features"][feature]
    return next((listed[n]["status"] for n in DOC_NAMES[surface] if n in listed), "-")


def matrix(snap: dict) -> dict:
    return {f: {s: status(snap, f, s) for s in DOC_NAMES} for f in snap["features"]}


def drift(old: dict, new: dict) -> list[str]:
    a, b = matrix(old), matrix(new)
    return [f"{f} on {s}: {a.get(f, {}).get(s, '-')} -> {b[f][s]}" for f in b for s in b[f] if a.get(f, {}).get(s, "-") != b[f][s]]


# --------------------------------------------------------------------------- #
# 2. Which platform?
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Surface:
    operator: str      # who runs the model service
    processor: str     # who processes the prompts as data processor
    inference: tuple   # where inference can be pinned
    sign_in: str
    limits_by: str     # who sets rate limits
    price: str


SURFACES = {  # docs, 2026-12-23
    "Claude API": Surface("Anthropic", "Anthropic", ("global", "us"), "API key or WIF", "Anthropic", "list; US-only 1.1x"),
    "Claude Platform on AWS": Surface("Anthropic", "Anthropic", ("global", "us"), "AWS IAM or API key", "Anthropic", "list, via AWS Marketplace; US-only 1.1x"),
    "Amazon Bedrock": Surface("AWS", "AWS", ("global", "us", "eu"), "AWS IAM or API key", "AWS", "AWS price list; regional +10%"),
    "Google Cloud (Anthropic managed)": Surface("Anthropic", "Anthropic", ("global", "us"), "Google Cloud IAM", "Anthropic", "list; US-only 1.1x"),
    "Google Cloud (Google managed)": Surface("Google", "Google", ("global", "us", "eu"), "Google Cloud IAM", "Google", "Google price list; regional +10%"),
    "Foundry (hosted on Azure)": Surface("Anthropic, on Azure", "Anthropic", ("global", "us"), "Entra ID or API key", "Azure/Anthropic", "list, via Azure Marketplace; US-only 1.1x"),
    "Foundry (hosted on Anthropic)": Surface("Anthropic", "Anthropic", ("global",), "Entra ID or API key", "Azure/Anthropic", "list, via Azure Marketplace"),
}


@dataclass(frozen=True)
class Need:
    name: str
    inference: Optional[str] = None        # "us" | "eu"
    processor: Optional[str] = None        # who must be the data processor
    cloud: Optional[str] = None            # "AWS" | "Google" | "Azure": access and billing must go through it
    features: tuple = ()


CLOUD = {"AWS": ("Claude Platform on AWS", "Amazon Bedrock"), "Google": ("Google Cloud (Anthropic managed)", "Google Cloud (Google managed)"),
         "Azure": ("Foundry (hosted on Azure)", "Foundry (hosted on Anthropic)")}


def choose_surface(need: Need, snap: dict) -> list[dict]:
    """Hard requirements only. Every failed one is listed, so a rejected option can be defended."""
    rows = []
    for name, s in SURFACES.items():
        why = []
        if need.inference and need.inference not in s.inference:
            why.append(f"no {need.inference.upper()}-only inference")
        if need.processor and need.processor != s.processor:
            why.append(f"data processor is {s.processor}")
        if need.cloud and name not in CLOUD[need.cloud]:
            why.append(f"not bought through {need.cloud}")
        why += [f"no {f}" for f in need.features if status(snap, f, name) == "-"]
        rows.append({"surface": name, "fits": not why, "why not": "; ".join(why)})
    return rows


NEEDS = [
    Need("A. US bank, question desk", inference="us", features=("Prompt caching", "Structured outputs")),
    Need("B. AWS must be the only data processor", processor="AWS", features=("Prompt caching", "Structured outputs")),
    Need("C. EU bank, inference only in the EU", inference="eu", features=("Prompt caching", "Structured outputs")),
    Need("D. Nightly scan with the Batch API", features=("Message Batches",)),
    Need("E. Managed Agents, bought through AWS", cloud="AWS", features=("Managed Agents",)),
    Need("F. Managed Agents, EU inference, Google Cloud", inference="eu", cloud="Google", features=("Managed Agents",)),
]


def portable(snap: dict, surfaces: Sequence[str]) -> tuple[list, list]:
    """(features offered on all of these surfaces, features missing on at least one)."""
    m = matrix(snap)
    ok = [f for f in m if all(m[f][s] != "-" for s in surfaces)]
    return ok, [f for f in m if f not in ok]


# --------------------------------------------------------------------------- #
# 3. Which runtime?
# --------------------------------------------------------------------------- #
RUNTIMES = [  # who runs what (docs, 2026-12-23)
    {"runtime": "Own loop (Messages API)", "agent loop": "you", "tools run at": "you", "session history at": "you",
     "zero data retention": "possible", "state": "stable"},
    {"runtime": "Agent SDK", "agent loop": "SDK, in your process", "tools run at": "you", "session history at": "you",
     "zero data retention": "possible", "state": "stable"},
    {"runtime": "Managed Agents", "agent loop": "provider", "tools run at": "provider", "session history at": "provider",
     "zero data retention": "no", "state": "beta"},
    {"runtime": "Managed Agents + own sandboxes", "agent loop": "provider", "tools run at": "you", "session history at": "provider",
     "zero data retention": "no", "state": "beta"},
    {"runtime": "Self-hosted Managed Agents", "agent loop": "you (their software)", "tools run at": "you", "session history at": "you",
     "zero data retention": "possible (Legacy ZDR)", "state": "access on request"},
]


def choose_runtime(*, open_ended: bool, zero_retention: bool = False, history_on_own_systems: bool = False,
                   tools_in_own_network: bool = False, can_run_servers: bool = True) -> tuple[str, str]:
    """First rule that applies. open_ended = the steps are not known in advance / long sessions with files or code."""
    if not open_ended:
        return "Own loop (Messages API)", "short, predictable turns: a small loop is enough"
    if zero_retention or history_on_own_systems:
        if can_run_servers:
            return "Self-hosted Managed Agents", "history must stay with you; ask for access, or use the Agent SDK until then"
        return "Agent SDK", "history must stay with you and there is no team to run a service"
    if tools_in_own_network:
        return "Managed Agents + own sandboxes", "tools need systems inside your network; the loop does not"
    return "Managed Agents", "long, open-ended work: let the provider run the loop and the sandbox"


# --------------------------------------------------------------------------- #
# 4. Capacity
# --------------------------------------------------------------------------- #
def capacity_plan(banks: Sequence[int] = (1, 10, 40, 100), config: str = "C1 +cache", max_used: float = 0.7) -> list[dict]:
    """Smallest usage tier whose tightest Claude limit stays below max_used at peak."""
    from archkit import architecture as ar
    use, out = ar.usage_per_question(), []
    for b in banks:
        q, row = b * ar.PEAK_PER_BANK, None
        for tier in ar.TIERS:
            p = ar.first_to_fail([x for x in ar.parts_under_load(config, tier, usage=use) if x.name.startswith("Claude")])
            row = {"banks": b, "questions/min": q, "tier": tier, "tightest limit": p.name.replace("Claude ", ""), "used": f"{q / p.max_questions:.0%}"}
            if q / p.max_questions <= max_used:
                break
        else:
            row |= {"tier": "above Scale: ask for a custom limit"}
        out.append(row)
    return out


# --------------------------------------------------------------------------- #
# 5. Total cost of ownership
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Tco:
    token_cost: float = 0.000295        # $ per question, MEASURED (M06.9, Haiku 5.5 with caching)
    us_only: float = 1.1                # price factor for US-only inference (docs)
    session_seconds: float = 0          # Managed Agents: running time per question, MEASURED (M03.8)
    session_hour: float = 0.08          # $ per running session-hour (docs)
    build_hours: float = 480            # assumption
    run_hours: float = 40               # per month: on-call, upgrades, evals (assumption)
    infra: float = 600                  # $ per month (assumption)
    hourly: float = 110                 # $ (assumption)
    months: int = 36


OWN = Tco()
MANAGED = Tco(session_seconds=6.3, build_hours=200, run_hours=18, infra=100)
QUESTIONS_PER_BANK = 4000 * 22


def tco(t: Tco, questions: float) -> dict:
    d = {"tokens": questions * t.token_cost * t.us_only, "session time": questions * t.session_seconds / 3600 * t.session_hour,
         "infrastructure": t.infra, "running it (people)": t.run_hours * t.hourly, "build, spread over 3 years": t.build_hours * t.hourly / t.months}
    d["total per month"] = sum(d.values())
    return {k: round(v) for k, v in d.items()}


def break_even_questions(a: Tco = OWN, b: Tco = MANAGED) -> float:
    """Questions per month at which a (more fixed cost) becomes cheaper than b (more cost per question)."""
    fixed = lambda t: t.infra + t.run_hours * t.hourly + t.build_hours * t.hourly / t.months
    per_q = lambda t: t.token_cost * t.us_only + t.session_seconds / 3600 * t.session_hour
    return (fixed(a) - fixed(b)) / (per_q(b) - per_q(a))


# --------------------------------------------------------------------------- #
# 6. Live test: platform facts from memory vs from the docs
# --------------------------------------------------------------------------- #
QUIZ = [("Message Batches", "Amazon Bedrock"), ("Message Batches", "Claude Platform on AWS"), ("Managed Agents", "Amazon Bedrock"),
        ("Managed Agents", "Google Cloud (Anthropic managed)"), ("Managed Agents", "Foundry (hosted on Anthropic)"),
        ("Files API", "Google Cloud (Google managed)"), ("Files API", "Foundry (hosted on Azure)"), ("Files API", "Foundry (hosted on Anthropic)"),
        ("Web search", "Amazon Bedrock"), ("Web search", "Google Cloud (Google managed)"), ("Structured outputs", "Amazon Bedrock"),
        ("Agent Skills", "Claude Platform on AWS"), ("MCP connector", "Foundry (hosted on Azure)"), ("Server-side fallback", "Claude Platform on AWS"),
        ("Tool search", "Google Cloud (Google managed)"), ("Code execution", "Foundry (hosted on Azure)")]
QUIZ_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answers"], "properties": {"answers": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["n", "answer"], "properties": {
        "n": {"type": "integer"}, "answer": {"type": "string", "enum": ["yes", "no", "unsure"]}}}}}}


def ask_platform_facts(client: Any, model: str, snap: Optional[dict] = None) -> dict:
    """snap=None: from memory. With snap: the feature table is in the prompt."""
    from claudekit.token_budget import UsageRecord, price
    system = "You answer questions about which Claude features are available (stable or beta) on which cloud platform. Say 'unsure' if you do not know."
    if snap:
        system += f"\nUse only this table from the docs ({snap['date']}); '-' means not available:\n" + json.dumps(matrix(snap))
    q = "\n".join(f"{i}. Is '{f}' available on {s}?" for i, (f, s) in enumerate(QUIZ, 1))
    m = client.messages.create(model=model, max_tokens=4000, system=system, messages=[{"role": "user", "content": q}],
                               output_config={"effort": "low", "format": {"type": "json_schema", "schema": QUIZ_SCHEMA}})
    answers = json.loads("".join(b.text for b in m.content if b.type == "text"))["answers"] if m.stop_reason == "end_turn" else []
    return {"model": model, "source": "docs table" if snap else "memory", "stop": m.stop_reason,
            "answers": {str(a["n"]): a["answer"] for a in answers}, "cost": price(UsageRecord.from_message(m)).total}


def score_quiz(run: dict, snap: dict) -> dict:
    r = {"correct": 0, "wrong": 0, "unsure": 0}
    wrong = []
    for i, (f, s) in enumerate(QUIZ, 1):
        truth, a = "no" if status(snap, f, s) == "-" else "yes", run["answers"].get(str(i), "unsure")
        k = "unsure" if a == "unsure" else "correct" if a == truth else "wrong"
        r[k] += 1
        if k == "wrong":
            wrong.append(f"{f} / {s}: said {a}")
    return {"model": run["model"], "source": run["source"], **r, "wrong answers": wrong, "cost": round(run["cost"], 5)}
