"""M09.6 readiness: one decision from all results in runs/. While something is missing, the decision stays open.

    ratings_sheet(), parse_ratings(text)     -> your own rating (1 to 4) for all 69 objectives
    evidence(folder)                         -> per CCAR-P objective: questions seen and right (self-test M09.2 and both mocks)
    scorecard(ratings, folder)               -> targets, results, decision, reading list
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .audit_f import TASKS
from .audit_p import DOMAINS, OBJECTIVES, WEIGHTS

LEVELS = {1: "I have to look it up", 2: "I recognise it, but mix it up with similar things", 3: "I can choose it and say why (proficient)", 4: "I can defend it and name the case where it is wrong"}
TARGETS = {"mock": .80, "minutes": 85, "sure": .70, "domain": .65, "rating": 3, "defence": 3}      # my suggestion, not official


def ratings_sheet() -> str:
    line = lambda x, i, t: f"{x}{i}: {'':3}# {t}"
    return "\n".join([line("P", o, v[0]) for o, v in OBJECTIVES.items()] + [line("F", t, v[0]) for t, v in TASKS.items()])


def parse_ratings(text: str) -> dict:
    return {k: int(v) for k, v in re.findall(r"^\s*([PF]\d\.\d+)\s*:\s*([1-4])\b", text, re.M)}


def _load(folder: str, name: str) -> dict | None:
    f = Path(folder) / name
    return json.loads(f.read_text()) if f.exists() else None


def evidence(folder: str = "runs") -> dict:
    """objective -> [right, seen]. A guess that happened to be right counts as seen, not as right."""
    from .mock import Mock
    ev = {o: [0, 0] for o in OBJECTIVES}
    st = _load(folder, "m0901_my_score.json")
    if st:
        for o in ev:
            ev[o][1] += 1
            ev[o][0] += o not in st["wrong"]
    for no in (1, 2):
        s = _load(folder, f"m0904_mock{no}_score.json")
        if s:
            m = Mock(no, folder)
            for n, it in m.items.items():
                ev[it["objective"]][1] += 1
                ev[it["objective"]][0] += m.right(n, {int(k): v for k, v in s["answers"].items()})
    return ev


def scorecard(ratings: dict, folder: str = "runs") -> dict:
    T, rows, missing, failed = TARGETS, [], [], []

    def add(what: str, target: str, result: str | None, ok: bool | None):
        rows.append({"what": what, "target": target, "result": result or "missing", "status": "open" if ok is None else "reached" if ok else "NOT reached"})
        if ok is None:
            missing.append(what)
        elif not ok:
            failed.append(what)

    mocks = [_load(folder, f"m0904_mock{n}_score.json") for n in (1, 2)]
    for n, m in enumerate(mocks, 1):
        add(f"Mock {n}: right", f"at least {T['mock']:.0%}", m and f"{m['share']:.0%}", m and m["share"] >= T["mock"])
        timed = bool(m) and m["minutes"] == m["minutes"]                # NaN if the clock wasn't started
        add(f"Mock {n}: time", f"at most {T['minutes']} min", f"{m['minutes']:.0f} min" if timed else None, m["minutes"] <= T["minutes"] if timed else None)
        sure = m and (m["right"] - m["guessed and right"]) / m["of"]
        add(f"Mock {n}: right without guessing", f"at least {T['sure']:.0%}", m and f"{sure:.0%}", m and sure >= T["sure"])
    low = []
    if all(mocks):
        for a, b in zip(mocks[0]["domains"], mocks[1]["domains"]):
            if (a["right"] + b["right"]) / (a["of"] + b["of"]) < T["domain"]:
                low.append(a["domain"])
    add("Each domain, both mocks", f"at least {T['domain']:.0%}", (", ".join(low) + " below" if low else "all") if all(mocks) else None, not low if all(mocks) else None)

    need = [f"P{o}" for o in OBJECTIVES] + [f"F{t}" for t in TASKS]
    given, weak = [k for k in need if k in ratings], [k for k in need if ratings.get(k, 9) < T["rating"]]
    add("Own rating, 69 objectives", f"all at least {T['rating']}", f"{len(given)} rated, {len(weak)} below {T['rating']}" if given else None, None if len(given) < len(need) else not weak)

    d = _load(folder, "m0905_my_defence.json") or {}
    good = sum(v["met"] >= T["defence"] for v in d.values())
    add("Capstone defence", f"8 answers, each at least {T['defence']} of 4 points", f"{len(d)} answered, {good} good enough" if d else None, None if len(d) < 8 else good == 8)

    ev = evidence(folder)
    over = [o for o, (r, n) in ev.items() if n >= 2 and r / n <= .5 and ratings.get(f"P{o}", 0) >= 3]
    todo = sorted((o for o, (r, n) in ev.items() if (n and r / n <= .5) or f"P{o}" in weak), key=lambda o: (-WEIGHTS[int(o[0])], ev[o][0] - ev[o][1]))
    if missing:
        decision = f"OPEN: {len(missing)} of {len(rows)} results are missing."
    elif failed:
        decision = "NOT YET: " + "; ".join(failed) + "."
    else:
        decision = "READY by my targets: book the exam. This is not a prediction of the exam result."
    return {"decision": decision, "rows": rows, "missing": missing, "failed": failed,
            "rated too high": [{"objective": f"P{o}", "title": OBJECTIVES[o][0], "your rating": ratings[f"P{o}"], "right": f"{ev[o][0]} of {ev[o][1]}"} for o in over],
            "reread": [{"objective": f"P{o}", "title": OBJECTIVES[o][0], "right": f"{ev[o][0]} of {ev[o][1]}", "lessons": ", ".join(OBJECTIVES[o][1])} for o in todo]
                      + [{"objective": k, "title": TASKS[k[1:]][0], "right": "-", "lessons": ", ".join(TASKS[k[1:]][1])} for k in weak if k[0] == "F"]}
