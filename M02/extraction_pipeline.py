"""extraction_pipeline.py - M02.4 extraction design on top of claudekit.structured_adapter.

The adapter (M0103) guarantees a *typed* value. This module decides whether the value is *usable*:

* ``audit_schema``        design lint for an extraction model: required-but-not-nullable fields that
                          sources may omit (fabrication risk), closed enums with no escape value,
                          ``other`` without a ``*_detail`` field, union budget
* ``parse_amount`` / ``parse_date``   deterministic normalizers (do in code what code can do)
* ``Issue``               a validation finding with a *kind* that decides the retry policy:
                            fixable   - the answer is in the source; feedback can fix it -> retry
                            uncertain - model slip or document problem; retry once, then review
                            unfixable - value absent / document contradicts itself -> review, never retry
* validators              ``totals_check`` (self-correction: stated vs calculated vs code),
                          ``line_math_check``, ``grounded``, ``required_by_business``, ``matches``
* ``ExtractionPipeline``  extract -> validate -> retry only what retry can fix -> accepted /
                          repaired / review / failed, with tokens and cost per document
* ``pattern_report``      outcomes grouped by the model's ``detected_pattern``: where to improve next
"""
from __future__ import annotations

import concurrent.futures as cf
import re
import typing
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Callable, Iterable, Optional, Sequence

from anthropic import transform_schema
from pydantic import BaseModel

from claudekit.structured_adapter import StructuredAdapter, lint_schema
from technique_bench import _cost

ESCAPES = {"other", "unclear"}


# --------------------------------------------------------------------------- #
# 1. Schema design audit
# --------------------------------------------------------------------------- #

def _nullable(ann: Any) -> bool:
    return type(None) in typing.get_args(ann)


def _literal_values(ann: Any) -> Optional[tuple]:
    """Literal[...] values, looking through Optional[...]."""
    if typing.get_origin(ann) is typing.Literal:
        return typing.get_args(ann)
    for a in typing.get_args(ann):
        if typing.get_origin(a) is typing.Literal:
            return typing.get_args(a)
    if isinstance(ann, type) and issubclass(ann, Enum):
        return tuple(m.value for m in ann)
    return None


def _sub_models(ann: Any) -> list[type[BaseModel]]:
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return [ann]
    return [m for a in typing.get_args(ann) for m in _sub_models(a)]


def audit_schema(model: type[BaseModel], may_be_absent: Iterable[str] = (), _prefix: str = "") -> list[str]:
    """Design findings for an extraction schema.

    ``may_be_absent``: fields that real source documents sometimes do not contain (from profiling
    your corpus). Such a field must be nullable, or the model is forced to invent a value.
    """
    absent = set(may_be_absent)
    findings: list[str] = []
    names = set(model.model_fields)
    for name, f in model.model_fields.items():
        path, ann = f"{_prefix}{name}", f.annotation
        if path in absent and not _nullable(ann):
            findings.append(f"fabrication risk: '{path}' can be absent in sources but is required and not "
                            f"nullable -> the model must invent a value (make it Optional, no default)")
        vals = _literal_values(ann)
        if vals is not None:
            if not ESCAPES & set(vals):
                findings.append(f"closed enum: '{path}' {list(vals)} has no 'other'/'unclear' -> an unseen value "
                                f"is silently forced into the nearest label")
            if "other" in vals and f"{name}_detail" not in names:
                findings.append(f"lost detail: '{path}' allows 'other' but there is no '{name}_detail' field")
        if not f.description and not _sub_models(ann) and vals is None and ann not in (bool,):
            findings.append(f"no rule: '{path}' has no description -> format/normalization rule unstated")
        for sub in _sub_models(ann):
            findings += audit_schema(sub, absent, f"{path}[].")
    if not _prefix:
        lint = lint_schema(transform_schema(model))
        findings += [f"api limit: {w}" for w in lint["warnings"]]
        findings.append(f"budget: {lint['union_params']} union (nullable) params of 16, "
                        f"{lint['optional_params']} optional params of 24")
    return findings


# --------------------------------------------------------------------------- #
# 2. Deterministic normalizers
# --------------------------------------------------------------------------- #

def parse_amount(text: Any, decimal: str = "auto") -> Optional[float]:
    """'1.234,56 EUR' / '$1,234.56' / '(120.00)' / '-570.00' -> float.  decimal: 'auto' | '.' | ','."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip()
    neg = s.startswith("(") and s.endswith(")") or "-" in s or "\u2212" in s
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    if decimal == "auto":
        last = max(s.rfind("."), s.rfind(","))
        # a separator followed by exactly 3 digits and no other separator type is ambiguous: treat as thousands
        decimal = s[last] if last != -1 and len(s) - last - 1 in (1, 2) else ""
    if decimal:
        thousands = "," if decimal == "." else "."
        s = s.replace(thousands, "").replace(decimal, ".")
    else:
        s = s.replace(",", "").replace(".", "")
    v = float(s)
    return -v if neg else v


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(text: Optional[str], order: str = "DMY") -> Optional[str]:
    """Date text -> ISO 'YYYY-MM-DD'. ``order`` resolves numeric dates: 'DMY' (EU/UK) or 'MDY' (US)."""
    if not text:
        return None
    s = str(text).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s).isoformat()
    m = re.fullmatch(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", s)          # November 30, 2026
    if m:
        return date(int(m[3]), _MONTHS[m[1].lower()], int(m[2])).isoformat()
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        d, mo = (a, b) if order == "DMY" else (b, a)
        return date(y, mo, d).isoformat()
    raise ValueError(f"unrecognised date: {text!r}")


# --------------------------------------------------------------------------- #
# 3. Validators that produce feedback
# --------------------------------------------------------------------------- #

class Kind(str, Enum):
    FIXABLE = "fixable"       # the answer is in the source
    UNCERTAIN = "uncertain"   # model slip OR document problem: one retry tells them apart
    UNFIXABLE = "unfixable"   # absent from the source / source contradicts itself


@dataclass(frozen=True)
class Issue:
    field: str
    message: str
    kind: Kind
    rule: str = ""

    def __str__(self) -> str:
        return f"[{self.kind.value}] {self.field}: {self.message}"


Validator = Callable[[Any, str], list]


def _squash(s: str) -> str:
    return re.sub(r"[\s\-_/.:#]", "", str(s)).lower()


def grounded(*fields: str) -> Validator:
    """Each non-null value must appear in the source (ignoring spacing/punctuation)."""
    def check(rec: Any, source: str) -> list[Issue]:
        out = []
        for f in fields:
            v = getattr(rec, f, None)
            if v not in (None, "") and _squash(v) not in _squash(source):
                out.append(Issue(f, f"value {v!r} does not appear in the document. Copy it exactly as printed, "
                                    f"or use null if the document has no such value.", Kind.FIXABLE, "grounded"))
        return out
    return check


def required_by_business(*fields: str) -> Validator:
    """A business rule says the field must be present. If the model returned null, the *document*
    lacks it: no retry can fix that. Route to review (e.g. ask the supplier)."""
    def check(rec: Any, source: str) -> list[Issue]:
        return [Issue(f, "required by AP policy but not in the document", Kind.UNFIXABLE, "required")
                for f in fields if getattr(rec, f, None) in (None, "")]
    return check


def matches(field_name: str, pattern: str, hint: str) -> Validator:
    rx = re.compile(pattern)

    def check(rec: Any, source: str) -> list[Issue]:
        v = getattr(rec, field_name, None)
        if v is not None and not rx.fullmatch(str(v)):
            return [Issue(field_name, f"{v!r} breaks the format rule: {hint}", Kind.FIXABLE, "format")]
        return []
    return check


def line_math_check(lines: str = "line_items", tol: float = 0.011) -> Validator:
    def check(rec: Any, source: str) -> list[Issue]:
        out = []
        for i, li in enumerate(getattr(rec, lines, []) or []):
            q, p, a = getattr(li, "quantity", None), getattr(li, "unit_price", None), getattr(li, "amount", None)
            if None not in (q, p, a) and abs(q * p - a) > max(tol, abs(a) * 1e-4):
                out.append(Issue(f"{lines}[{i}]", f"quantity x unit_price = {q * p:.2f} but amount = {a:.2f}; "
                                 f"re-read this line", Kind.FIXABLE, "line_math"))
        return out
    return check


def totals_check(*, lines: str = "line_items", tax: str = "tax_amount", stated: str = "stated_total",
                 calculated: str = "calculated_total", tax_included: Optional[str] = None,
                 tol: float = 0.011) -> Validator:
    """Self-correction: compare the document's total, the model's own sum and the code's sum.

    code_total = sum(line amounts) + tax   (tax not added when ``tax_included`` names a true flag)
      calculated != code_total -> the model's arithmetic or line capture is off   -> fixable
      stated     != code_total -> missed/extra line, or the document is wrong     -> uncertain
    """
    def check(rec: Any, source: str) -> list[Issue]:
        amounts = [li.amount for li in (getattr(rec, lines, []) or [])]
        t = getattr(rec, tax, None) or 0.0
        incl = bool(getattr(rec, tax_included, False)) if tax_included else False
        code_total = round(sum(amounts) + (0.0 if incl else t), 2)
        out = []
        calc = getattr(rec, calculated, None)
        if calc is not None and abs(calc - code_total) > tol:
            out.append(Issue(calculated, f"your {calculated} {calc:.2f} differs from the sum of your line items"
                             f"{'' if incl else ' plus tax'} ({code_total:.2f})", Kind.FIXABLE, "self_check"))
        st = getattr(rec, stated, None)
        if st is not None and abs(st - code_total) > tol:
            out.append(Issue(stated, f"the document states {st:.2f} but line items{'' if incl else ' + tax'} "
                             f"sum to {code_total:.2f}. Check for missed lines, discounts, or subtotal/"
                             f"carried-forward rows wrongly captured as line items.", Kind.UNCERTAIN, "totals"))
        return out
    return check


# --------------------------------------------------------------------------- #
# 4. The pipeline: retry only what retry can fix
# --------------------------------------------------------------------------- #

@dataclass
class ExtractionResult:
    doc_id: str
    status: str                       # accepted | repaired | review | failed
    record: Any = None
    issues: list = field(default_factory=list)       # remaining issues (review) or failure reason
    history: list = field(default_factory=list)      # issues found at each attempt
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0

    @property
    def pattern(self) -> Optional[str]:
        return getattr(self.record, "detected_pattern", None)

    def row(self) -> str:
        why = "; ".join(f"{i.rule}:{i.field}" for i in self.issues)[:70]
        return (f"{self.doc_id:<5} {self.status:<9} {self.calls:>5} {self.input_tokens:>7} "
                f"{self.output_tokens:>6}  {why}")


def results_table(results: Iterable[ExtractionResult]) -> str:
    rows = [f"{'doc':<5} {'status':<9} {'calls':>5} {'in_tok':>7} {'out_tok':>6}  open issues"]
    return "\n".join(rows + [r.row() for r in results])


class ExtractionPipeline:
    """extract -> validate -> targeted retry -> accepted | repaired | review | failed.

    naive=True reproduces the common anti-pattern: every issue is sent back as "fix this",
    up to max_retries, with no permission to answer null.
    """

    def __init__(self, client: Any, output_type: type[BaseModel], *, system: str,
                 validators: Sequence[Validator] = (), model: str = "claude-haiku-5-5",
                 effort: str = "low", max_retries: int = 2, naive: bool = False, max_tokens: int = 4096):
        self.output_type, self.system, self.validators = output_type, system, list(validators)
        self.model, self.max_retries, self.naive = model, max_retries, naive
        self.adapter = StructuredAdapter(client, model=model, effort=effort, max_tokens=max_tokens, repair=False)

    def validate(self, rec: Any, source: str) -> list[Issue]:
        return [i for v in self.validators for i in v(rec, source)]

    def feedback(self, issues: Sequence[Issue]) -> str:
        if self.naive:
            return ("Validation failed:\n- " + "\n- ".join(f"{i.field}: {i.message}" for i in issues) +
                    "\nFix every field listed and return the corrected JSON.")
        return ("Validation found problems with your JSON:\n- " +
                "\n- ".join(f"{i.field}: {i.message}" for i in issues) +
                "\nRe-read the document and return the corrected JSON. Change only what the document supports; "
                "if a value is not in the document, use null.")

    def run(self, source: str, doc_id: str = "") -> ExtractionResult:
        res = ExtractionResult(doc_id, "failed")
        convo = [{"role": "user", "content": f"<document>\n{source}\n</document>"}]
        for attempt in range(self.max_retries + 1):
            r = self.adapter.run(self.output_type, messages=convo, system=self.system)
            for a in r.attempts:
                res.calls += 1
                res.input_tokens += a.input_tokens or 0
                res.output_tokens += a.output_tokens or 0
            if r.message is not None and getattr(r.message, "usage", None):
                res.cost += _cost(self.model, r.message.usage)
            if not r.ok:                                  # truncated / refused / API error: not a validation problem
                res.status, res.issues = "failed", [f"{r.outcome.value}: {'; '.join(r.issues)}"]
                return res
            res.record = r.value
            issues = self.validate(r.value, source)
            res.history.append(issues)
            if not issues:
                res.status, res.issues = ("accepted" if attempt == 0 else "repaired"), []
                return res
            if self.naive:
                retryable = issues
            elif any(i.kind is Kind.UNFIXABLE for i in issues):
                retryable = []                            # a human sees this document anyway: don't pay for retries
            else:
                retryable = [i for i in issues if i.kind is Kind.FIXABLE or
                             (i.kind is Kind.UNCERTAIN and attempt == 0)]
            if not retryable or attempt == self.max_retries:
                res.status, res.issues = "review", issues
                return res
            convo = convo + [{"role": "assistant", "content": r.message.content},
                             {"role": "user", "content": self.feedback(retryable)}]
        return res

    def run_many(self, docs: dict, max_workers: int = 12, timeout_s: float = 240) -> list[ExtractionResult]:
        with cf.ThreadPoolExecutor(max_workers) as ex:
            futs = {ex.submit(self.run, src, did): did for did, src in docs.items()}
            done = {futs[f]: f.result() for f in cf.as_completed(futs, timeout=timeout_s)}
        return [done[d] for d in docs]


# --------------------------------------------------------------------------- #
# 5. detected_pattern feedback loop
# --------------------------------------------------------------------------- #

def pattern_stats(results: Iterable[ExtractionResult]) -> dict:
    stats: dict = defaultdict(lambda: {"docs": 0, "status": Counter(), "rules": Counter()})
    for r in results:
        s = stats[r.pattern or "-"]
        s["docs"] += 1
        s["status"][r.status] += 1
        for issues in r.history:
            s["rules"].update({i.rule for i in issues})
    return dict(stats)


def pattern_report(results: Iterable[ExtractionResult]) -> str:
    rows = [f"{'detected_pattern':<24} {'docs':>4} {'accepted':>8} {'repaired':>8} {'review':>6} {'failed':>6}  rules hit"]
    for p, s in sorted(pattern_stats(results).items(), key=lambda kv: -kv[1]["status"]["review"]):
        st = s["status"]
        rules = ", ".join(f"{k}x{v}" for k, v in s["rules"].most_common(3))
        rows.append(f"{p:<24} {s['docs']:>4} {st['accepted']:>8} {st['repaired']:>8} {st['review']:>6} "
                    f"{st['failed']:>6}  {rules}")
    return "\n".join(rows)


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    import json
    from typing import Literal
    from pydantic import Field
    from claudekit.testing import fake_client, message_response

    class Line(BaseModel):
        description: str = Field(description="as printed")
        quantity: float = Field(description="number")
        unit_price: float = Field(description="number")
        amount: float = Field(description="number")

    class Doc(BaseModel):
        po_number: Optional[str] = Field(description="as printed; null if absent")
        terms: Literal["net_30", "other", "unclear"]
        terms_detail: Optional[str] = Field(description="printed text when other/unclear")
        line_items: list[Line]
        tax_amount: Optional[float] = Field(description="null if not printed")
        stated_total: Optional[float] = Field(description="as printed")
        calculated_total: float = Field(description="sum of lines + tax")
        detected_pattern: Literal["standard", "other"]

    class Bad(BaseModel):
        po_number: str
        terms: Literal["net_30", "net_60"]
        kind: Literal["a", "other"]

    f = audit_schema(Bad, may_be_absent=["po_number"])
    assert any("fabrication risk" in x for x in f) and any("closed enum" in x for x in f)
    assert any("lost detail" in x for x in f)
    assert not any("fabrication" in x or "closed" in x for x in audit_schema(Doc, ["po_number"]))

    assert parse_amount("1.234,56 \u20ac") == 1234.56 and parse_amount("$1,234.56") == 1234.56
    assert parse_amount("(120.00)") == -120.0 and parse_amount("-570.00") == -570.0
    assert parse_amount("1.150") == 1150.0 and parse_amount("10.210,20") == 10210.2
    assert parse_date("05.03.2026") == "2026-03-05" and parse_date("03/05/2026", "MDY") == "2026-03-05"
    assert parse_date("November 30, 2026") == "2026-11-30"

    def rec(**kw):
        base = dict(po_number="PO-1", terms="net_30", terms_detail=None, detected_pattern="standard",
                    line_items=[dict(description="a", quantity=2, unit_price=5, amount=10)],
                    tax_amount=None, stated_total=10, calculated_total=10)
        base.update(kw)
        return json.dumps(base)

    src = "Invoice PO-1 a 2 x 5 = 10 total 10"
    validators = [grounded("po_number"), totals_check(), line_math_check(), required_by_business("po_number")]

    # fixable -> repaired on the second call
    cli = fake_client([message_response(rec(calculated_total=12)), message_response(rec())])
    r = ExtractionPipeline(cli, Doc, system="x", validators=validators).run(src, "d1")
    assert r.status == "repaired" and r.calls == 2 and r.history[0][0].rule == "self_check", r

    # unfixable (absent PO) -> review after ONE call; naive -> burns all retries
    no_po = message_response(rec(po_number=None))
    r = ExtractionPipeline(fake_client([no_po]), Doc, system="x", validators=validators).run(src, "d2")
    assert r.status == "review" and r.calls == 1 and r.issues[0].kind is Kind.UNFIXABLE
    r = ExtractionPipeline(fake_client([no_po] * 3), Doc, system="x", validators=validators,
                           naive=True).run(src, "d2")
    assert r.status == "review" and r.calls == 3

    # uncertain (document total disagrees) -> one retry, then review
    bad_total = message_response(rec(stated_total=11))
    r = ExtractionPipeline(fake_client([bad_total] * 2), Doc, system="x", validators=validators).run(src, "d3")
    assert r.status == "review" and r.calls == 2 and r.issues[0].rule == "totals"

    # ungrounded PO (invented) -> fixable
    r = ExtractionPipeline(fake_client([message_response(rec(po_number="PO-999")), message_response(rec())]),
                           Doc, system="x", validators=validators).run(src, "d4")
    assert r.status == "repaired" and r.history[0][0].rule == "grounded"

    # refusal -> failed, no retry
    r = ExtractionPipeline(fake_client([message_response(stop_reason="refusal")]), Doc, system="x",
                           validators=validators).run(src, "d5")
    assert r.status == "failed" and r.calls == 1

    assert "standard" in pattern_report([r for r in [ExtractionResult("x", "accepted",
                                         Doc.model_validate_json(rec()))]])
    return "extraction_pipeline self_test: OK"


if __name__ == "__main__":
    print(self_test())
