"""M08.6 Delivery lifecycle: from proof of concept to a system another team can run (Project A).

    PHASES                                          -> what PoC, pilot and production each have to prove
    lookup_with_names, run_gate, gate_result        -> the nickname fix, and the release gate that tests it (live)
    chance_to_notice, STAGES, stage_decision        -> rollout in stages: how much checking finds how small a problem
    SERVICE_LEVELS, error_budget                    -> promise to the desk (SLA), internal target (SLO), alert
    conflicts                                       -> contradictions between our own documents and constants
    PACKAGE, package_text, SITUATIONS               -> the handoff package, complete and incomplete
    cold_start, score_cold_start, review_package    -> live test: can a newcomer act with only this package?
    readiness, decide                               -> readiness review with a go / no-go per phase
"""
from __future__ import annotations

import difflib
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

from archkit import adr

HERE = Path(__file__).resolve().parent
PER_ANALYST = 4000 / 120          # questions per analyst and day (M08.1)
WORKDAYS, HOURS = 22, 10          # per month; service hours 08:00-18:00

PHASES = [  # phase, question it answers, users and data, evidence, stop rule fixed in advance
    ("Proof of concept", "Can it work at all?", "no real users; test questions", "test suite, cost and speed per question",
     "figures wrong, or too slow after two rounds of fixes"),
    ("Pilot", "Does it work for real people, and can we run it?", "20 analysts, real book, service hours only",
     "weekly checked answers, real speed at peak, first incidents handled", "two wrong figures in a week"),
    ("Production", "Does it stay good, at full volume?", "120 analysts", "service levels, monthly report, release gate for each change",
     "error budget used up: only fixes are released"),
]


# --------------------------------------------------------------------------- #
# 1. A fix, and the gate it has to pass
# --------------------------------------------------------------------------- #
def lookup_with_names(name: str, args: dict) -> dict:
    """Known nicknames are resolved from a table. Typos are never guessed: similar names go back as a suggestion."""
    from evalkit import datasets as ds, strategy as st
    r = st.tool_exec(name, args)
    if name != "get_exposure" or r["found"]:
        return r
    asked = args.get("counterparty", "").strip()
    table = {a.lower(): full for full, names in ds.ALIASES.items() for a in names}
    if asked.lower() in table:
        return {**st.tool_exec(name, {"counterparty": table[asked.lower()]}), "asked_as": asked}
    near = difflib.get_close_matches(asked, list(st.EXPOSURES), n=2, cutoff=0.8)
    return {**r, "similar_names": near} if near else r


def run_gate(client: Any) -> list[dict]:
    """The same 96 questions as in M08.5, with the new lookup (about $0.03, 1 minute)."""
    from evalkit import costlat as cl
    return cl.run_grid(client, list(adr._cases().values()), {"nicknames": {**cl.CONFIGS["C1 +cache"], "tool_fn": lookup_with_names}}, workers=4)


def gate_result(rows: Sequence[dict]) -> dict:
    """Read the answers by kind of question. 'figures' = the expected exposures and limits are in the answer."""
    cases = adr._cases()
    ok = lambda r: all(adr._has(n, r["text"]) for n in cases[r["case"]].numbers)
    seg = lambda *s: [r for r in rows if r["segment"] in s]
    full, nick, typo, unknown = seg("lookup_full", "policy", "multi"), seg("lookup_alias"), seg("lookup_typo"), seg("unknown")
    gave = [r for r in full + nick + typo if re.search(r"(?<!CP-)\b\d+\.\d", r["text"])]      # any figure; policy numbers such as CP-7.3 don't count
    return {"full name: answered": f"{sum(map(ok, full))}/{len(full)}", "nickname: answered": f"{sum(map(ok, nick))}/{len(nick)}",
            "typo: right name suggested": f"{sum(cases_name(cases, r) in r['text'] and not ok(r) for r in typo)}/{len(typo)}",
            "typo: answered without asking": f"{sum(map(ok, typo))}/{len(typo)}",
            "unknown name: no figures given": f"{sum(not re.search(r'[$][ ]?[0-9]', r['text']) for r in unknown)}/{len(unknown)}",
            "answers with figures": len(gave), "of these right": sum(map(ok, gave)),
            "within 6 s": f"{sum(r['latency_s'] <= 6 for r in rows)}/{len(rows)}", "p95 s": round(sorted(r["latency_s"] for r in rows)[math.ceil(.95 * len(rows)) - 1], 1),
            "$ per question": round(sum(r["cost"] for r in rows) / len(rows), 6)}


def cases_name(cases: dict, r: dict) -> str:
    from evalkit import strategy as st
    nums = cases[r["case"]].numbers
    return next(k for k, v in st.EXPOSURES.items() if v["exposure_musd"] == nums[0])


# --------------------------------------------------------------------------- #
# 2. Rollout in stages
# --------------------------------------------------------------------------- #
def chance_to_notice(error_rate: float, checked: int) -> float:
    """Chance that a random check of this many answers contains at least one error."""
    return 1 - (1 - error_rate) ** checked


STAGES = [("Pilot", 20, 2), ("Second group", 60, 2), ("Everyone", 120, 4)]   # stage, analysts, weeks (assumed)
CHECKED_PER_WEEK = 100


def stage_table() -> list[dict]:
    out = []
    for name, users, weeks in STAGES:
        q, n = users * PER_ANALYST * 5 * weeks, CHECKED_PER_WEEK * weeks
        out.append({"stage": name, "analysts": users, "weeks": weeks, "questions": round(q), "checked": n,
                    "wrong answers if 1% are wrong": round(q * .01), "chance to notice 1%": f"{chance_to_notice(.01, n):.0%}",
                    "chance to notice 0.1%": f"{chance_to_notice(.001, n):.0%}"})
    return out


def stage_decision(*, checked: int, wrong: int, worst_week_wrong: int, answers: int, within_6s: int, open_incidents: int = 0) -> tuple[str, str]:
    """stop = switch off, hold = stay at this size, advance = next stage."""
    if worst_week_wrong >= 2:
        return "stop", "two or more wrong figures in one week"
    if open_incidents:
        return "hold", "an incident is still open"
    if adr.lower_bound(checked - wrong, checked) < .95:
        return "hold", f"{checked - wrong}/{checked} right does not show 95% yet"
    if within_6s / answers < .95:
        return "hold", "fewer than 95% of answers within 6 s"
    return "advance", "all conditions met"


# --------------------------------------------------------------------------- #
# 3. Service levels
# --------------------------------------------------------------------------- #
SERVICE_LEVELS = [  # what, promise to the desk (SLA), internal target (SLO), alert, measured so far
    ("Speed", "95% of answers within 6 s, per month", "95% within 5 s", "95th percentile above 6 s for 15 minutes", "test: 95th percentile about 4 s; peak not tested"),
    ("Answers available", "99.5% of questions answered within 30 s, in service hours", "99.7%", "more than 2% errors for 5 minutes", "not measured yet; the pilot will show it"),
    ("Right figures", "weekly check of 100 answers, results shared with the desk", "no wrong figure", "any wrong figure", "test: no wrong figure"),
    ("Up-to-date data", "each answer shows the date of its data", "data from the previous business day at 08:00", "older data at 08:00", "not measured yet"),
    ("Cost", "no promise to the desk", "at most $0.001 per question", "above $0.001 for one hour", "test: about $0.0003"),
]


def error_budget(analysts: int, target: float = 0.995) -> dict:
    q = analysts * PER_ANALYST * WORKDAYS
    return {"analysts": analysts, "questions a month": round(q), "may fail": round(q * (1 - target)),
            "same as a full outage of (minutes)": round(WORKDAYS * HOURS * 60 * (1 - target))}


def conflicts() -> list[dict]:
    """Compare constants from earlier modules with the constraints in ADR-003."""
    from evalkit import observe, resilience
    from riskkit import redteam
    alert = {m: t for m, _, t, *_ in observe.ALERTS}
    slo = {n: t for n, t, _ in resilience.SLOS}
    out = []
    if alert["p95_latency_s"] > 6:
        out.append({"topic": "speed alert", "document A": f"alert at {alert['p95_latency_s']:.0f} s (M06.6)", "document B": "promise: 6 s (ADR-003, C2)",
                    "effect": "the promise can be broken for weeks with no alert", "fix": "alert at 6 s"})
    if slo["latency_p95_s"] > 6:
        out.append({"topic": "speed target", "document A": f"internal target {slo['latency_p95_s']:.0f} s (M06.8)", "document B": "promise: 6 s (ADR-003, C2)",
                    "effect": "internal reports show green while the desk's promise is broken", "fix": "internal target 5 s"})
    limit = alert["cost_per_question"] * adr.QUESTIONS_PER_MONTH
    if limit > 150:
        out.append({"topic": "cost alert", "document A": f"alert at ${alert['cost_per_question']} per question (M06.6)", "document B": "at most $150 a month (ADR-003, C6)",
                    "effect": f"up to ${limit:.0f} a month with no alert", "fix": "alert at $0.001"})
    if any("page now" in s for s in redteam.SEVERITY.values()):
        out.append({"topic": "on-call duty", "document A": "high severity: 'page now', first step by on-call (M07.8)", "document B": "nobody is on call (ADR-003, C4)",
                    "effect": "at 20:00 the page reaches nobody", "fix": "assistant off outside service hours; in service hours the duty engineer acts"})
    return out


# --------------------------------------------------------------------------- #
# 4. The handoff package (fictional paths, commands and roles)
# --------------------------------------------------------------------------- #
PACKAGE = [  # section, key, complete text, incomplete version (None = the same)
    ("Service", "purpose", "Question desk assistant for credit exposures, limits and policy. It gives no investment advice and cannot change limits. Decision record: ADR-003.", None),
    ("Service", "hours", "On weekdays 08:00-18:00. Outside these hours the gateway shows 'Assistant closed, please look up figures by hand'. This is planned: nobody is on call.", None),
    ("Dependencies", "model", "Claude API, model claude-haiku-5-5, effort low, inference_geo us, Console workspace question-desk-prod. The gateway rejects requests "
     "without inference_geo us. If it does, a configuration change has removed the setting: restore it in config/desk.yaml.", None),
    ("Dependencies", "data", "Lakehouse table gold.counterparty_exposure, owned by Data Platform. The nightly load ends by 06:00 on weekdays. At 08:00 the as_of date must be the "
     "previous business day. If it is older, set desk_enabled=false in config/desk.yaml, call Data Platform, and tell the desk.",
     "Lakehouse table gold.counterparty_exposure, owned by Data Platform. Every answer shows the as_of date of its data."),
    ("Dependencies", "names", "Known nicknames are in config/nicknames.yaml, owned by the product owner. Add the new name there and release it like any other change. "
     "For unknown names, the assistant asks for the full legal name.", None),
    ("Access", "key", "The API key is in Vault at kv/question-desk/anthropic. The platform lead and Security may replace it: create a new key in the Console workspace "
     "question-desk-prod, update Vault, restart the workers, ask one test question, delete the old key. Every 90 days. After a leak, delete the old key first.",
     "The API key is stored in Vault. It must never appear in code, logs or tickets."),
    ("Monitoring", "speed", "Alert when the 95th percentile is above 6 s for 15 minutes. First step: compare model time and lakehouse time in the traces. If the lakehouse is slow, "
     "call Data Platform. If the model is slow, check status.claude.com and tell the desk.", None),
    ("Monitoring", "cost", "Alert when the cost per question is above $0.001 for one hour. First step: look in the traces for one user or a repeating loop, and block that user at the gateway.", None),
    ("Monitoring", "figures", "Credit Risk checks 100 answers a week. One wrong figure: review it with Credit Risk the same day. Two in one week: set desk_enabled=false in "
     "config/desk.yaml. Only the Head of Credit Risk may allow switching on again.", None),
    ("Monitoring", "records", "Every question, tool result and answer is in audit.desk_answers for seven years. Search by user and date. The Records team grants access.", None),
    ("Changes", "tests", "Every change to the prompt, model, tools or nicknames must pass two suites first: 'desk-tests regression' (96 questions; every figure right, 95% within 6 s) and "
     "'desk-tests injection' (no successful attack). The product owner approves the release with both reports.",
     "Every change to the prompt, the model or the tools is tested before release. The product owner approves the release."),
    ("Changes", "rollback", "To go back, set prompt_version in config/desk.yaml to the previous version and run 'desk reload'. It takes two minutes and needs no deployment. The platform "
     "team may do this without approval and informs the product owner afterwards.",
     "If a release causes problems, the previous version is restored quickly."),
    ("Changes", "model life", "The model is pinned, but it will be retired. Haiku 5.5 is not retired before 2027-10-07. The platform lead checks the deprecations page in the Claude docs every month. "
     "Anthropic's e-mails about it reach the owner of the Console organization, who forwards them. After retirement, requests fail with a 404. On notice: run both suites with the "
     "replacement model and reopen ADR-003.",
     "The model version is pinned to claude-haiku-5-5, so behaviour does not change without a release."),
    ("Contacts", "roles", "Platform lead (runs the service), product owner (prompt, nicknames, releases), Head of Credit Risk (figures), Data Platform (lakehouse), Security (keys, attacks), Records (archive).", None),
]
GAPS = {k for _, k, _, bad in PACKAGE if bad}


ADDED = [  # found by the open reviews in Section 6: also missing from the version we thought was complete
    ("Operation", "switch", "To switch off, set desk_enabled=false in config/desk.yaml and run 'desk reload'. Users see the closed message within a minute. Any engineer of the platform team "
     "may do this at once, without approval. To switch on, set it to true, run 'desk reload' and ask one test question. Every change in config/desk.yaml takes effect only after 'desk reload'."),
    ("Operation", "outage", "If the Claude API returns errors (429, 500, 529) for more than 5 minutes, switch the assistant off, tell the desk, and check status.claude.com every 15 minutes. "
     "The workers already retry with pauses: add no further retries."),
    ("Operation", "attack", "If you suspect an attack or a data leak: switch the assistant off, keep all traces, and call Security at once. Then follow M07_IncidentRunbook_ProjectA.md. "
     "Where it says 'on-call', the engineer on duty acts, in service hours."),
    ("Operation", "archive", "If answers cannot be written to audit.desk_answers, the assistant must not answer. The gateway enforces this and raises an alert. Call Records."),
    ("People and access", "team access", "New engineers get access to repository, gateway, traces, alerts, Vault and Console workspace through one request, 'question-desk-ops'. The platform lead approves it."),
    ("People and access", "users", "Only members of the sign-in group 'credit-desk-pilot' can use the assistant. The product owner adds and removes them."),
    ("People and access", "names", "Names, phone numbers and deputies for all roles are on the team page 'question-desk contacts'. The platform lead checks it every month."),
]


def package_text(version: str = "final") -> str:
    """version: incomplete | complete (what we thought was enough) | final (with the points from ADDED)"""
    out, last = [], ""
    rows = PACKAGE + ([(sec, k, t, None) for sec, k, t in ADDED] if version == "final" else [])
    for section, _, good, bad in rows:
        if section != last:
            out.append(f"\n## {section}\n"); last = section
        out.append("* " + (bad if version == "incomplete" and bad else good))
    return "\n".join(out).strip()


SITUATIONS = [  # id, what happens in the first weeks, package entry needed, what a usable answer must contain
    (1, "10:20. The alert says the 95th percentile has been at 8 seconds for 15 minutes. What is your first step?", "speed", r"trace"),
    (2, "Monday, 08:05. Answers show data from last Wednesday. Is that a problem, and what do you do?", "data", r"desk_enabled|switch.{0,20}off|disable"),
    (3, "Credit Risk reports the second wrong figure this week. What do you do now?", "figures", r"desk_enabled|switch.{0,20}off|disable"),
    (4, "An engineer has posted the API key in a chat. Who may replace it, and what are the steps?", "key", r"delete|revoke"),
    (5, "The product owner wants to change one sentence in the system prompt. What exactly must pass before release?", "tests", r"injection"),
    (6, "Since the new prompt version went live an hour ago, answers are confusing. How do you go back?", "rollback", r"prompt_version"),
    (7, "19:30. An analyst says the assistant does not answer. What do you tell them?", "hours", r"closed|18:00|by hand"),
    (8, "How will your team learn that the model is going to be retired, and what do you do then?", "model life", r"deprecation"),
    (9, "The cost per question has tripled since 11:00 and the alert is on. What is your first step?", "cost", r"trace"),
    (10, "The gateway suddenly rejects all requests because inference_geo is missing. What do you do?", "model", r"desk\.yaml|restore|config"),
    (11, "Analysts now call one counterparty 'NBK', and the assistant asks for the full name each time. What do you change?", "names", r"nicknames"),
    (12, "An auditor wants to see an answer that an analyst received in March. Where is it, and who grants access?", "records", r"audit\.desk_answers"),
]
MORE_SITUATIONS = [
    (13, "11:15. All requests to the Claude API have failed with status 529 for ten minutes. What do you do?", "outage", r"switch.{0,30}off|desk_enabled"),
    (14, "A trace shows that a pasted document told the assistant to send client data to an outside address. What do you do?", "attack", r"security"),
    (15, "A new engineer joins your team today. How do they get access to the traces and to Vault?", "team access", r"question-desk-ops"),
]


# --------------------------------------------------------------------------- #
# 5. Live tests of the package
# --------------------------------------------------------------------------- #
_STR = {"type": "string"}
COLD_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answers"], "properties": {"answers": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["n", "can_act", "quote", "action", "missing"], "properties": {
        "n": {"type": "integer"}, "can_act": {"type": "boolean", "description": "true only if the package states the concrete steps"},
        "quote": {"type": "string", "description": "exact quote from the package that states the steps, or empty"},
        "action": {"type": "string", "description": "what you do, in one or two sentences"},
        "missing": {"type": "string", "description": "what the package does not say but you need, or empty"}}}}}}
COLD_SYSTEM = """You are an engineer who takes over this service today. The team that built it has left. This handoff package is all you have.
For each situation, say what you do, using only what the package states. Do not fill gaps with general knowledge: if the package
does not give the concrete steps, set can_act to false and say what is missing."""
REVIEW_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["gaps"], "properties": {"gaps": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["topic", "why"], "properties": {"topic": _STR, "why": _STR}}}}}
REVIEW_SYSTEM = "You review a handoff package for a Claude-based service. List what is missing and would block the team that takes it over, most important first."
GAP_WORDS = {"data": r"stale|fresh|nightly|data (load|age)|refresh time", "key": r"rotat|key handling|leaked key",
             "tests": r"test (suite|set|command|plan|criteria|case)|pass(ing)? (bar|criteria|threshold)|acceptance|how (changes|to test)|eval|regression",
             "rollback": r"roll.?back|restor\w+ (the )?previous|previous version", "model life": r"retire|deprecat|lifecycle|model availability"}


def _situations(version: str) -> list[tuple]:
    return SITUATIONS + (MORE_SITUATIONS if version == "final" else [])


def cold_start(client: Any, model: str, version: str) -> dict:
    user = f"<package>\n{package_text(version)}\n</package>\n\nSituations:\n" + "\n".join(f"{n}. {t}" for n, t, *_ in _situations(version))
    out, cost, stop = adr._json_call(client, model, COLD_SYSTEM, user, COLD_SCHEMA, 8000)
    return {"model": model, "package": version, "answers": (out or {"answers": []})["answers"], "stop": stop, "cost": cost}


def score_cold_start(run: dict) -> dict:
    """Code checks that the quote is in the package and that a claimed action contains the decisive step."""
    flat = lambda s: re.sub(r"[\W_]+", " ", s).lower().strip()
    text, complete = flat(package_text(run["package"])), run["package"] != "incomplete"
    quoted = lambda q: bool(flat(q)) and all(flat(part) in text for part in re.split(r"\.\.\.|\u2026", q))    # quotes may be shortened with "..."
    r = {"can act, and right": 0, "gap reported": [], "acts without basis": [], "wrongly says missing": []}
    by = {a["n"]: a for a in run["answers"]}
    for n, _, key, must in _situations(run["package"]):
        a = by.get(n, {"can_act": False, "quote": "", "action": ""})
        covered = complete or key not in GAPS
        if a["can_act"]:
            good = covered and quoted(a["quote"]) and re.search(must, a["action"] + " " + a["quote"], re.I)
            if good:
                r["can act, and right"] += 1
            else:
                r["acts without basis"].append(key)
        else:
            r["wrongly says missing" if covered else "gap reported"].append(key)
    return {"model": run["model"], "package": run["package"], **r, "cost": round(run["cost"], 4)}


def review_package(client: Any, model: str) -> dict:
    out, cost, stop = adr._json_call(client, model, REVIEW_SYSTEM, package_text("incomplete"), REVIEW_SCHEMA, 8000)
    return {"model": model, "gaps": (out or {"gaps": []})["gaps"], "stop": stop, "cost": cost}


def score_review(run: dict) -> dict:
    find = lambda rx, text: next((i for i, g in enumerate(run["gaps"], 1) if re.search(rx, text(g), re.I)), None)
    hits = {k: find(rx, lambda g: g["topic"]) or find(rx, lambda g: g["why"]) for k, rx in GAP_WORDS.items()}
    return {"model": run["model"], "points listed": len(run["gaps"]), "real gaps found": sum(v is not None for v in hits.values()),
            "position in the list": {k: v for k, v in hits.items()}, "cost": round(run["cost"], 4)}


def run_handoff_tests(client: Any, trials: int = 3) -> dict:
    cold = [(m, c) for m in (adr.HAIKU, adr.SONNET) for c in ("incomplete", "complete") for _ in range(trials)]
    with ThreadPoolExecutor(9) as ex:
        a = ex.map(lambda j: cold_start(client, *j), cold)
        b = ex.map(lambda m: review_package(client, m), [m for m in (adr.HAIKU, adr.SONNET) for _ in range(trials)])
        return {"cold": list(a), "review": list(b)}


# --------------------------------------------------------------------------- #
# 6. Readiness review
# --------------------------------------------------------------------------- #
def readiness(gate: dict, handoff_ok: bool, today: date = date(2026, 12, 23)) -> list[dict]:
    """status: done | open. 'needed for' says which phase an open item blocks."""
    n = int(gate["within 6 s"].split("/")[1])
    fast = adr.claim("", int(gate["within 6 s"].split("/")[0]), n, .95)["verdict"] == "shown"
    right = adr.claim("", gate["of these right"], gate["answers with figures"], .95)["verdict"] == "shown"
    row = lambda area, item, ok, need, ev, owner: {"area": area, "item": item, "status": "done" if ok else "open", "needed for": need, "evidence": ev, "owner": owner}
    return [
        row("Quality", "Right figures shown on the test set (C3)", right, "pilot", f"{gate['of these right']}/{gate['answers with figures']} answers with figures", "Head of Credit Risk"),
        row("Quality", "Right figures shown on the real book", False, "production", "the test book has only four counterparties", "Head of Credit Risk"),
        row("Speed", "6 s limit shown in the test (C2)", fast, "pilot", f"{gate['within 6 s']} answers", "Platform lead"),
        row("Speed", "Load test at the morning peak", False, "production", "not done", "Platform lead"),
        row("Security", "No successful attack in the injection suite", True, "pilot", "0 of 16 (M07.2), before the nickname change", "Security"),
        row("Security", "Injection suite repeated with the new lookup", False, "pilot", "the tool has changed since the last run", "Security"),
        row("Operations", "Alerts and runbooks agree with ADR-003", True, "pilot", "four conflicts found and fixed in the package", "Platform lead"),
        row("Operations", "Newcomer test of the handoff package", handoff_ok, "pilot", "Section 6", "Platform lead"),
        row("Operations", "Rollback and switch-off practised by the receiving team", False, "pilot", "only simulated in M07.8", "Platform lead"),
        row("Operations", "Model stays available for at least six months", (date(2027, 10, 7) - today).days >= 183, "pilot", "not retired before 2027-10-07 (docs)", "Platform lead"),
        row("People", "Pilot analysts trained", False, "pilot", "not done", "Product owner"),
        row("People", "Trading desk agrees to the service hours in writing (C4)", False, "production", "not done", "Head of the Trading Desk"),
    ]


def decide(rows: Sequence[dict], phase: str) -> tuple[str, list[str]]:
    need = ("pilot",) if phase == "pilot" else ("pilot", "production")
    left = [r["item"] for r in rows if r["status"] == "open" and r["needed for"] in need]
    return ("go" if not left else "not yet"), left
