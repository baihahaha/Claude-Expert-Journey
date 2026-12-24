"""A practice paper: shuffled options, scoring by domain, explanations only for wrong answers, and a check for giveaway options."""
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Optional

_T = {"type": "object", "additionalProperties": False, "required": ["answers"], "properties": {"answers": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["id", "letters"], "properties": {"id": {"type": "string"}, "letters": {"type": "string"}}}}}}


def norm(a: str) -> str:
    return "".join(sorted({c for c in a.upper() if c in "ABCDE"}))


class Paper:
    """raw: id -> (question, right options, wrong options, explanation); topics: id -> (title, lessons, ...); ids start with the domain number."""

    def __init__(self, raw: dict, topics: dict, weights: dict, domains: dict, seed: int = 0):
        self.topics, self.weights, self.domains, self.items = topics, weights, domains, {}
        for i, (k, (q, right, wrong, why)) in enumerate(raw.items()):
            opts = [(t, True) for t in right] + [(t, False) for t in wrong]
            random.Random(seed + i).shuffle(opts)
            self.items[k] = {"question": q, "options": dict(zip("ABCDE", (t for t, _ in opts))), "key": "".join(l for l, (_, ok) in zip("ABCDE", opts) if ok), "why": why}

    def paper(self, domain: Optional[int] = None) -> str:
        return "\n\n".join(f"{k}  {it['question']}\n" + "\n".join(f"     {l}. {t}" for l, t in it["options"].items())
                           for k, it in self.items.items() if domain in (None, int(k[0])))

    def right(self, k: str, answers: dict) -> bool:
        return norm(answers.get(k, "")) == self.items[k]["key"]

    def score(self, answers: dict) -> list[dict]:
        rows = []
        for d, name in self.domains.items():
            ks = [k for k in self.items if int(k[0]) == d]
            done, good = sum(bool(norm(answers.get(k, ""))) for k in ks), sum(self.right(k, answers) for k in ks)
            rows.append({"domain": f"{d}. {name}", "exam weight": f"{self.weights[d]}%", "questions": len(ks), "answered": done,
                         "right": good if done == len(ks) else "not finished"})
        return rows

    def weighted(self, answers: dict) -> Optional[float]:
        """Share of right answers, weighted by domain like the exam. Not the exam's scaled score."""
        if any(not norm(answers.get(k, "")) for k in self.items):
            return None
        return sum(self.weights[d] / 100 * r["right"] / r["questions"] for d, r in zip(self.domains, self.score(answers)))

    def review(self, answers: dict) -> str:
        out = [f"{k} {self.topics[k][0]}: you chose {norm(answers[k])}, right is {it['key']}.\n    {it['why']}\n    Reread: {', '.join(self.topics[k][1])}"
               for k, it in self.items.items() if norm(answers.get(k, "")) and not self.right(k, answers)]
        return "\n".join(out) or "Nothing to review (no wrong answers among those given)."

    def save(self, answers: dict, path: str) -> Optional[float]:
        w = self.weighted(answers)
        if w is not None:
            Path(path).write_text(json.dumps({"weighted": round(w, 3), "answers": answers, "wrong": [k for k in self.items if not self.right(k, answers)]}, indent=1))
        return w

    def model_takes_test(self, client: Any, model: str, with_question: bool = True) -> dict:
        """with_question=False shows only the options. A high score then means that the options give the answer away."""
        from archkit.adr import _json_call
        parts = [f"{k} {it['question'] if with_question else '(question hidden; ' + str(len(it['key'])) + ' right option(s))'}\n"
                 + "\n".join(f"{l}. {t}" for l, t in it["options"].items()) for k, it in self.items.items()]
        out, cost, stop = _json_call(client, model, "Answer this multiple-choice test about building with Claude. Give the letter, or two letters where the question asks for TWO.",
                                     "\n\n".join(parts), _T, 8000)
        ans = {a["id"]: a["letters"] for a in (out or {"answers": []})["answers"]}
        return {"model": model, "with question": with_question, "answers": ans, "right": sum(self.right(k, ans) for k in self.items), "of": len(self.items), "stop": stop, "cost": cost}
