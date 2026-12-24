"""M09.5 mock exams: 70 questions, weighted like the CCAR-P blueprint, in mixed order.

    m = Mock(1); m.start(); print(m.page(1)); m.finish(text); print(m.review(text))
    text: one line per question, for example "12: B" or "13: AD"; a "?" at the end marks a guess ("14: C?")
"""
from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path
from typing import Any

from .audit_p import DOMAINS, OBJECTIVES, WEIGHTS
from .testkit import _T, norm

SIZE, TARGET, PAGE = 70, 80, 10          # the real exam: 70 questions in 120 minutes, but with longer texts


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p, d = k / n, 1 + z * z / n
    m, h = (p + z * z / (2 * n)) / d, z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5 / d
    return m - h, m + h


class Mock:
    def __init__(self, no: int, folder: str = "runs"):
        from .mock_items import SETS
        self.no, self.folder = no, Path(folder)
        order = list(range(len(SETS)))
        random.Random(50 + no).shuffle(order)
        self.items = {}
        for n, i in enumerate(order, 1):
            obj, opts, *versions = SETS[i]
            # which of the two situations comes in which mock is drawn, so that neither mock is the "easier half" by design
            text, right, why = versions[(no - 1 + random.Random(700 + i).randrange(2)) % 2]
            right = {right} if isinstance(right, int) else set(right)
            idx = list(range(len(opts)))
            random.Random(1000 * no + i).shuffle(idx)
            self.items[n] = {"objective": obj, "set": i, "question": text, "options": dict(zip("ABCDE", (opts[j] for j in idx))),
                             "key": "".join(l for l, j in zip("ABCDE", idx) if j in right), "why": why}

    # ---- taking the exam
    def page(self, p: int) -> str:
        return "\n\n".join(f"{n}. {self.items[n]['question']}\n" + "\n".join(f"     {l}. {t}" for l, t in self.items[n]["options"].items())
                           for n in range((p - 1) * PAGE + 1, p * PAGE + 1))

    @staticmethod
    def sheet() -> str:
        return "\n".join(f"{n}: " for n in range(1, SIZE + 1))

    def _clock(self) -> Path:
        return self.folder / f"m0904_mock{self.no}_start.txt"

    def start(self) -> str:
        if self._clock().exists():
            return f"Already started, {self.minutes():.0f} minutes ago. To begin again, delete {self._clock()}."
        self._clock().write_text(str(time.time()))
        return f"Mock {self.no} started. {SIZE} questions. The texts are shorter than in the real exam: aim for {TARGET} minutes, 10 questions every 11."

    def minutes(self) -> float:
        return (time.time() - float(self._clock().read_text())) / 60 if self._clock().exists() else float("nan")

    @staticmethod
    def parse(text: str) -> tuple[dict, set]:
        answers, guessed = {}, set()
        for n, a in re.findall(r"^\s*(\d+)\s*[:.]\s*([A-Ea-e ,]*\??)", text, re.M):
            if norm(a):
                answers[int(n)] = norm(a)
                if "?" in a:
                    guessed.add(int(n))
        return answers, guessed

    # ---- result
    def right(self, n: int, answers: dict) -> bool:
        return answers.get(n, "") == self.items[n]["key"]

    def result(self, answers: dict, guessed: set = frozenset()) -> dict:
        k = sum(self.right(n, answers) for n in self.items)
        lo, hi = wilson(k, SIZE)
        rows = []
        for d, name in DOMAINS.items():
            ns = [n for n, it in self.items.items() if int(it["objective"][0]) == d]
            r = sum(self.right(n, answers) for n in ns)
            rows.append({"domain": f"{d}. {name}", "exam weight": f"{WEIGHTS[d]}%", "right": r, "of": len(ns), "share": f"{r / len(ns):.0%}"})
        return {"right": k, "of": SIZE, "share": k / SIZE, "range": (lo, hi), "answered": len(answers), "domains": rows,
                "guessed and right": sum(self.right(n, answers) for n in guessed), "guessed": len(guessed)}

    def finish(self, text: str) -> dict:
        """Saves the result once all questions are answered. Repeating it doesn't overwrite the first attempt."""
        answers, guessed = self.parse(text)
        r = {**self.result(answers, guessed), "minutes": self.minutes()}
        f = self.folder / f"m0904_mock{self.no}_score.json"
        r["saved"] = False
        if len(answers) == SIZE and not f.exists():
            f.write_text(json.dumps({**r, "saved": True, "answers": answers, "wrong objectives": sorted({self.items[n]["objective"] for n in self.items if not self.right(n, answers)})}, indent=1))
            r["saved"] = True
        return r

    def review(self, text: str) -> str:
        """Explains wrong and guessed answers, sorted by exam weight."""
        answers, guessed = self.parse(text)
        if len(answers) < SIZE:
            return f"{len(answers)} of {SIZE} answered. The explanations appear when all questions are answered (in the real exam, too, an empty answer never scores)."
        todo = [n for n in self.items if not self.right(n, answers) or n in guessed]
        todo.sort(key=lambda n: (-WEIGHTS[int(self.items[n]["objective"][0])], self.items[n]["objective"]))
        return "\n\n".join(f"{n}. [{it['objective']} {OBJECTIVES[it['objective']][0]}] you: {answers[n]}, right: {it['key']} = {' + '.join(it['options'][l] for l in it['key'])}\n    {it['why']}\n    Reread: {', '.join(OBJECTIVES[it['objective']][1])}"
                           for n in todo for it in [self.items[n]]) or "Everything right, nothing guessed."

    # ---- quality check
    def model_takes_test(self, client: Any, model: str, with_question: bool = True) -> dict:
        from archkit.adr import _json_call
        parts = [f"{n}. {it['question'] if with_question else '(question hidden; ' + str(len(it['key'])) + ' right option(s))'}\n" + "\n".join(f"{l}. {t}" for l, t in it["options"].items())
                 for n, it in self.items.items()]
        out, cost, stop = _json_call(client, model, "Answer this multiple-choice exam about building with Claude. Give the question number as id, and the letter, or two letters where the question asks for TWO. "
                                     "If the questions are hidden, choose the option that is most likely right.", "\n\n".join(parts), _T, 12000)
        ans = {int(re.sub(r"\D", "", a["id"]) or 0): norm(a["letters"]) for a in (out or {"answers": []})["answers"]}
        return {"mock": self.no, "model": model, "with question": with_question, "right": sum(self.right(n, ans) for n in self.items), "of": SIZE,
                "wrong": {n: ans.get(n) for n in self.items if not self.right(n, ans)}, "stop": stop, "cost": cost}
