"""Layer 3: the ontology. Meaning of the terms, and the formulas. Knows nothing about tables or databases."""
from __future__ import annotations

import ast
import operator
import re
from pathlib import Path
from typing import Callable, Optional

import yaml

HERE = Path(__file__).resolve().parent
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
GROUPS = ("ratios", "figures", "facts", "time_terms", "entities")


class FormulaProblem(ValueError):
    """The formula can't be calculated; the message says why."""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class Ontology:
    def __init__(self, path: Path = HERE / "ontology.yaml"):
        raw = yaml.safe_load(path.read_text())
        self.reference_date, self.relations, self.checks = raw["reference_date"], raw["relations"], raw["checks"]
        self.groups = {g: raw[g] for g in GROUPS}
        self.ratios, self.figures, self.facts = (raw[g] for g in ("ratios", "figures", "facts"))
        self._index: dict[str, tuple[str, str]] = {}
        for g in GROUPS:
            for tid, t in raw[g].items():
                for word in (tid, t["name"], *t.get("synonyms", [])):
                    self._index.setdefault(_norm(word), (g, tid))

    def find(self, word: str) -> Optional[tuple[str, str, dict]]:
        """(group, term id, definition) for an id, a name or a synonym."""
        hit = self._index.get(_norm(word))
        return (*hit, self.groups[hit[0]][hit[1]]) if hit else None

    def similar(self, word: str, n: int = 5) -> list[str]:
        want = set(_norm(word).split())
        scored = [(len(want & set(k.split())), self.groups[g][t]["name"]) for k, (g, t) in self._index.items()]
        return list(dict.fromkeys(name for s, name in sorted(scored, key=lambda x: -x[0]) if s))[:n]

    # ---- formulas: the bank's own (ratios) and any other formula made of figures and numbers ------------------------
    def inputs(self, formula: str) -> list[tuple[str, int]]:
        """Figures that a formula needs: (figure id, 0 = same year or -1 = year before)."""
        out: list[tuple[str, int]] = []
        self._walk(formula, lambda t, shift: out.append((t, shift)) or (1.0, 1), dry=True)
        return list(dict.fromkeys(out))

    def evaluate(self, formula: str, value: Callable[[str, int], float]) -> tuple[float, bool]:
        """(result, is it an amount of money?). Code calculates, not Claude. Nothing is executed with eval()."""
        result, money = self._walk(formula, lambda t, shift: (value(t, shift), 1))
        return result, money == 1

    def calculate(self, ratio: str, value: Callable[[str, int], float]) -> float:
        result, _ = self.evaluate(self.ratios[ratio]["formula"], value)
        return result * 100 if self.ratios[ratio]["unit"] == "percent" else result

    def _walk(self, formula: str, figure: Callable[[str, int], tuple[float, int]], dry: bool = False) -> tuple[float, int]:
        """Reads the formula step by step. Each part is (number, power of money), so that money + a pure number is refused."""
        def name(n: ast.AST) -> str:
            hit = self.find(n.id) if isinstance(n, ast.Name) else None
            if not hit or hit[0] != "figures":
                raise FormulaProblem(f"{ast.unparse(n)!r} is not a reported figure")
            return hit[1]

        def go(n: ast.AST) -> tuple[float, int]:
            if isinstance(n, ast.Constant) and type(n.value) in (int, float):
                return float(n.value), 0
            if isinstance(n, ast.Name):
                return figure(name(n), 0)
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "previous" and len(n.args) == 1 and not n.keywords:
                return figure(name(n.args[0]), -1)
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
                v, m = go(n.operand)
                return -v, m
            if isinstance(n, ast.BinOp) and type(n.op) in OPS:
                (a, ma), (b, mb) = go(n.left), go(n.right)
                if isinstance(n.op, (ast.Add, ast.Sub)):
                    if ma != mb:
                        raise FormulaProblem(f"{ast.unparse(n)!r} mixes an amount of money with something else")
                    return OPS[type(n.op)](a, b), ma
                if isinstance(n.op, ast.Mult):
                    return a * b, ma + mb
                return (1.0 if dry else a / b), ma - mb
            raise FormulaProblem(f"{ast.unparse(n)!r} is not allowed; use + - * / ( ), numbers, figures and previous(figure)")
        if len(formula) > 500:
            raise FormulaProblem("it is too long")
        try:
            return go(ast.parse(formula.strip(), mode="eval").body)
        except (SyntaxError, ValueError, RecursionError) as e:
            raise e if isinstance(e, FormulaProblem) else FormulaProblem("it can't be read") from None
