"""M09.3 practice engine: read an artifact, name the line that proves the cause, choose the measure.

    CaseBank.show(id), score(answers), review(answers), model_takes_test(client, model, ...)
    answers = {"A": ("7", "B"), "B": ("3 9", "D")}      # line number(s), option
"""
from __future__ import annotations

import random
import re
from typing import Any

_T = {"type": "object", "additionalProperties": False, "required": ["answers"], "properties": {"answers": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["id", "lines", "letter"], "properties": {
        "id": {"type": "string"}, "lines": {"type": "array", "items": {"type": "integer"}}, "letter": {"type": "string"}}}}}}


def _lines(a: Any) -> set:
    return {int(x) for x in re.findall(r"\d+", str(a))}


class CaseBank:
    """raw: id -> dict(kind, domain, title, task, artifact, ask, evidence=[allowed line sets], right, wrong=[...], why, look, lessons)"""

    def __init__(self, raw: dict, seed: int = 0):
        self.cases = {}
        for i, (k, c) in enumerate(raw.items()):
            opts = [(c["right"], True)] + [(w, False) for w in c["wrong"]]
            random.Random(seed + i).shuffle(opts)
            self.cases[k] = {**c, "lines": c["artifact"].strip("\n").split("\n"), "options": dict(zip("ABCD", (t for t, _ in opts))),
                             "key": next(l for l, (_, ok) in zip("ABCD", opts) if ok), "evidence": [set(e) for e in c["evidence"]]}

    def show(self, k: str, artifact: bool = True, question: bool = True) -> str:
        c = self.cases[k]
        n = len(c["evidence"][0])
        out = [f"CASE {k} · {c['kind']}: {c['title']}"] if question else [f"CASE {k}"]
        if question:
            out += [c["task"]]
        if artifact:
            out += [""] + [f"{i:>3} | {l}" for i, l in enumerate(c["lines"], 1)]
        if question:
            out += ["", f"(1) {c['ask']} Give {'ONE line number' if n == 1 else 'TWO line numbers'}."]
        return "\n".join(out + ["(2) What is the best measure?"] + [f"     {l}. {t}" for l, t in c["options"].items()])

    def _check(self, k: str, a: tuple) -> tuple[bool, bool]:
        c = self.cases[k]
        return _lines(a[0]) in c["evidence"], str(a[1]).strip().upper() == c["key"]

    def done(self, answers: dict) -> list[str]:
        return [k for k in self.cases if k in answers and _lines(answers[k][0]) and str(answers[k][1]).strip()]

    def score(self, answers: dict) -> dict:
        r = {k: self._check(k, answers[k]) for k in self.done(answers)}
        return {"cases answered": f"{len(r)} of {len(self.cases)}", "line found": sum(e for e, _ in r.values()), "measure right": sum(m for _, m in r.values()),
                "both right": sum(e and m for e, m in r.values()), "right measure, wrong line": [k for k, (e, m) in r.items() if m and not e],
                "right line, wrong measure": [k for k, (e, m) in r.items() if e and not m], "both wrong": [k for k, (e, m) in r.items() if not e and not m]}

    def review(self, answers: dict) -> str:
        """Explains only the answered cases in which something was wrong."""
        out = []
        for k in self.done(answers):
            c, (e, m) = self.cases[k], self._check(k, answers[k])
            if not (e and m):
                proof = " or ".join(" and ".join(map(str, sorted(s))) for s in c["evidence"])
                out.append(f"CASE {k} ({c['title']}): line {proof}, measure {c['key']}.\n    Why: {c['why']}\n    How to see it: {c['look']}\n    Reread: {', '.join(c['lessons'])}")
        return "\n\n".join(out) or "Nothing to review (no mistakes in the cases answered so far)."

    def model_takes_test(self, client: Any, model: str, artifact: bool = True) -> dict:
        """artifact=False: only the options. A high score then means that the options give the answer away."""
        from archkit.adr import _json_call
        text = "\n\n==========\n\n".join(self.show(k, artifact, artifact) for k in self.cases)
        out, cost, stop = _json_call(client, model, "Solve these artifact cases about building with Claude. For each case give the line number(s) and one letter. "
                                     "If no artifact is shown, give an empty list of lines and your best guess for the letter.", text, _T, 12000)
        ans = {a["id"]: (" ".join(map(str, a["lines"])), a["letter"]) for a in (out or {"answers": []})["answers"]}
        chk = {k: self._check(k, ans.get(k, ("", ""))) for k in self.cases}
        return {"model": model, "artifact": artifact, "answers": ans, "line found": sum(e for e, _ in chk.values()), "measure right": sum(m for _, m in chk.values()),
                "of": len(chk), "wrong": {k: ans.get(k) for k, (e, m) in chk.items() if not m or (artifact and not e)}, "stop": stop, "cost": cost}
