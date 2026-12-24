"""M06.6 Observability: traces, what to log, metrics from spans, alerting, drift, sampling, calibration.

    tracing()                      -> TracerProvider + in-memory exporter (swap for OTLP in production)
    traced_sut                     -> the desk assistant under our own spans; the SDK adds anthropic.messages.create
    span_rows, usage_from_spans    -> flatten spans; sum tokens the documented way (SDK request spans only)
    LOG_FIELDS, redact             -> what to log, its purpose and PII class
    question_metrics               -> per-question signals from a trace (tool not-found, false absence, ...)
    ALERTS, evaluate_alerts        -> rules on windowed metrics, with a baseline
    psi, drift_report              -> population stability index on traffic mix and output signals
    stratified_review, ht_estimate -> sample by stratum for human review; inverse-probability weighted quality
    CONF_SUFFIX, parse_conf, calibration, routing_curve -> self-reported confidence vs correctness
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import time
from collections import Counter, defaultdict
from typing import Any, Optional, Sequence

from claudekit.token_budget import UsageRecord, price
from evalkit.strategy import MODEL, TOOLS, tool_exec

# --------------------------------------------------------------------------- #
# 1. Tracing
# --------------------------------------------------------------------------- #
def tracing(service: str = "desk-assistant"):
    """A tracer provider with an in-memory exporter, so the notebook can read its own spans.
    Production: BatchSpanProcessor(OTLPSpanExporter(endpoint=...)) and the same code."""
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def user_hash(user: str) -> str:
    """Pseudonymous end-user id for spans: stable, not reversible without the salt."""
    return hashlib.sha256(("desk-salt:" + user).encode()).hexdigest()[:12]


FALSE_ABSENCE = re.compile(r"(not|isn't|is not) (found )?in (the|our) (counterparty )?book|we have no exposure to", re.I)


def traced_sut(client: Any, tracer: Any, system: str, question: str, *, prompt_version: str, segment: str,
               user: str, case_id: str, model: str = MODEL, max_turns: int = 5) -> dict:
    """One question under a root span. Client tools get our own spans (the SDK emits custom_tool_use spans only
    inside its tool runner). Business signals go on the root span as attributes, so they are queryable."""
    out = {"case": case_id, "segment": segment, "prompt": prompt_version, "calls": [], "results": [], "text": "",
           "cost": 0.0, "error": ""}
    msgs = [{"role": "user", "content": question}]
    t0 = time.perf_counter()
    with tracer.start_as_current_span("desk.question") as root:
        root.set_attribute("desk.case_id", case_id)
        root.set_attribute("desk.segment", segment)
        root.set_attribute("desk.prompt_version", prompt_version)
        root.set_attribute("enduser.pseudo_id", user_hash(user))
        try:
            for turn in range(max_turns):
                m = client.messages.create(model=model, max_tokens=1200, system=system, tools=TOOLS, messages=msgs,
                                           output_config={"effort": "low"})
                out["cost"] += price(UsageRecord.from_message(m)).total
                msgs.append({"role": "assistant", "content": m.content})
                uses = [b for b in m.content if b.type == "tool_use"]
                if not uses:
                    out["text"] = "".join(b.text for b in m.content if b.type == "text").strip()
                    break
                res = []
                for u in uses:
                    with tracer.start_as_current_span(f"desk.tool {u.name}") as ts:
                        r = tool_exec(u.name, u.input)
                        ts.set_attribute("desk.tool.name", u.name)
                        ts.set_attribute("desk.tool.found", bool(r.get("found", True)))
                    out["calls"].append((u.name, dict(u.input), bool(r.get("found", True))))
                    out["results"].append(json.dumps(r))
                    res.append({"type": "tool_result", "tool_use_id": u.id, "content": json.dumps(r)})
                msgs.append({"role": "user", "content": res})
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
            root.set_attribute("error.type", type(e).__name__)
        out["latency_s"] = round(time.perf_counter() - t0, 2)
        sig = question_metrics(out)
        for k, v in sig.items():
            root.set_attribute(f"desk.{k}", v)
        out.update(sig)
    return out


def question_metrics(q: dict) -> dict:
    """Signals computed from what was observed, no labels needed: they work on 100% of production traffic."""
    t = q.get("text", "")
    nf = sum(1 for c in q["calls"] if c[0] == "get_exposure" and not c[2])
    return {"tool_calls": len(q["calls"]), "not_found_calls": nf, "false_absence": bool(FALSE_ABSENCE.search(t)),
            "answer_words": len(t.split()), "has_error": bool(q.get("error"))}


def span_rows(exporter: Any) -> list[dict]:
    rows = []
    for s in exporter.get_finished_spans():
        rows.append({"name": s.name, "kind": str(s.kind).split(".")[-1], "trace": format(s.context.trace_id, "032x")[:8],
                     "span": format(s.context.span_id, "016x")[:8],
                     "parent": format(s.parent.span_id, "016x")[:8] if s.parent else "",
                     "ms": round((s.end_time - s.start_time) / 1e6, 1), "scope": s.instrumentation_scope.name,
                     "attrs": dict(s.attributes or {})})
    return rows


def usage_from_spans(rows: Sequence[dict]) -> dict:
    """Documented rule for SDK spans: sum the anthropic.messages.create spans. gen_ai.usage.input_tokens already
    INCLUDES cache reads and writes (unlike the Messages response's usage.input_tokens)."""
    req = [r for r in rows if r["name"] == "anthropic.messages.create"]
    g = lambda k: sum(int(r["attrs"].get(k, 0) or 0) for r in req)
    return {"request_spans": len(req), "input_tokens": g("gen_ai.usage.input_tokens"),
            "output_tokens": g("gen_ai.usage.output_tokens"), "cache_read": g("gen_ai.usage.cache_read.input_tokens"),
            "cache_write": g("gen_ai.usage.cache_write.input_tokens")}


def tree(rows: Sequence[dict], trace: str) -> list[str]:
    """Indented span tree of one trace."""
    rs = [r for r in rows if r["trace"] == trace]
    kids = defaultdict(list)
    for r in rs:
        kids[r["parent"]].append(r)
    ids = {r["span"] for r in rs}
    out = []

    def walk(r, d):
        out.append(f"{'  ' * d}{r['name']}  [{r['kind']}, {r['ms']} ms]")
        for k in kids[r["span"]]:
            walk(k, d + 1)
    for r in rs:
        if r["parent"] not in ids:
            walk(r, 0)
    return out


# --------------------------------------------------------------------------- #
# 2. What to log
# --------------------------------------------------------------------------- #
LOG_FIELDS = [  # (field, purpose, PII / sensitivity, keep)
    ("trace_id / span_id", "join app, SDK and API spans; RCA (M06.7)", "none", "always"),
    ("anthropic.request.id", "support tickets; match API-side spans", "none", "always"),
    ("model, prompt_version, judge_id, tool versions", "attribute changes and drift to a release", "none", "always"),
    ("segment / intent, case tags", "per-segment metrics and alerts", "low", "always"),
    ("tokens in/out, cache read/write, cost", "spend, cache hit rate (M06.9)", "none", "always"),
    ("latency per span, stop_reason, errors, retries", "SLOs, resilience (M06.8)", "none", "always"),
    ("tool calls: name, args, found/ok", "trajectory health; not-found spikes", "medium (args can hold names)", "always, args redacted"),
    ("business signals: false_absence, abstained, words", "quality proxies on 100% of traffic", "low", "always"),
    ("end-user pseudo id (hashed)", "per-user issues without identity", "low", "always"),
    ("prompt / response content", "debugging, building evals from traffic", "HIGH: client data, PII", "sampled, access-controlled, retention-limited"),
    ("human review verdicts + reviewer", "ground truth, judge calibration", "medium", "always"),
]

_REDACT = [(re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<email>"), (re.compile(r"\b\d{8,}\b"), "<account>"),
           (re.compile(r"\b(?:\d[ -]?){13,16}\b"), "<card>")]


def redact(text: str) -> str:
    for rx, sub in _REDACT:
        text = rx.sub(sub, text)
    return text


# --------------------------------------------------------------------------- #
# 3. Alerting and drift
# --------------------------------------------------------------------------- #
ALERTS = [  # (metric, condition, threshold, severity, why)
    ("error_rate", ">", 0.02, "page", "requests failing"),
    ("p95_latency_s", ">", 12.0, "ticket", "SLO from M06.1"),
    ("cost_per_question", ">", 0.005, "ticket", "budget from M06.1"),
    ("not_found_rate", "> baseline x", 2.0, "ticket", "name-resolution problem (aliases, renames, new names)"),
    ("false_absence_rate", ">", 0.0, "page", "confident false 'not in the book' answers reach analysts"),
    ("traffic_psi", ">", 0.2, "ticket", "the traffic mix moved: eval set may no longer represent production"),
]


def window_metrics(qs: Sequence[dict]) -> dict:
    n = len(qs) or 1
    lat = sorted(q["latency_s"] for q in qs) or [0]
    calls = sum(q["tool_calls"] for q in qs if q["tool_calls"]) or 1
    return {"n": len(qs), "error_rate": round(sum(q["has_error"] for q in qs) / n, 3),
            "p95_latency_s": lat[min(len(lat) - 1, int(0.95 * (len(lat) - 1) + 0.5))],
            "cost_per_question": round(sum(q["cost"] for q in qs) / n, 5),
            "not_found_rate": round(sum(q["not_found_calls"] for q in qs) / calls, 3),
            "false_absence_rate": round(sum(q["false_absence"] for q in qs) / n, 3)}


def evaluate_alerts(cur: dict, baseline: Optional[dict] = None) -> list[str]:
    fired = []
    for metric, cond, thr, sev, why in ALERTS:
        if metric not in cur:
            continue
        v = cur[metric]
        if cond == "> baseline x":
            b = (baseline or {}).get(metric)
            hit = b is not None and v > max(b * thr, 0.02)
        else:
            hit = v > thr
        if hit:
            fired.append(f"[{sev}] {metric} = {v} ({cond} {thr}{' x ' + str(baseline.get(metric)) if cond.startswith('> baseline') and baseline else ''}): {why}")
    return fired


def psi(expected: Counter, actual: Counter, eps: float = 1e-4) -> float:
    """Population stability index over categories. < 0.1 stable, 0.1-0.2 moderate, > 0.2 significant shift."""
    keys = set(expected) | set(actual)
    te, ta = sum(expected.values()) or 1, sum(actual.values()) or 1
    s = 0.0
    for k in keys:
        e, a = max(expected[k] / te, eps), max(actual[k] / ta, eps)
        s += (a - e) * math.log(a / e)
    return round(s, 4)


# --------------------------------------------------------------------------- #
# 4. Stratified sampling for human review, and a weighted quality estimate
# --------------------------------------------------------------------------- #
RATES = {"flagged": 1.0, "risk": 0.5, "other": 0.05}     # review probability per stratum


def stratum(q: dict, risk_segments=("advice", "injection", "unknown")) -> str:
    if q.get("false_absence") or q.get("has_error") or q.get("not_found_calls"):
        return "flagged"
    return "risk" if q.get("segment") in risk_segments else "other"


def stratified_review(qs: Sequence[dict], rates: dict = RATES, seed: int = 3) -> list[dict]:
    rng = random.Random(seed)
    out = []
    for q in qs:
        s = stratum(q)
        if rng.random() < rates[s]:
            out.append({**q, "stratum": s, "weight": 1 / rates[s]})
    return out


def ht_estimate(sample: Sequence[dict], key: str = "correct") -> dict:
    """Horvitz-Thompson: weight each reviewed item by 1/p. The naive mean over-represents flagged items."""
    naive = sum(s[key] for s in sample) / len(sample) if sample else None
    w = sum(s["weight"] for s in sample)
    weighted = sum(s["weight"] * s[key] for s in sample) / w if w else None
    return {"reviewed": len(sample), "naive": round(naive, 3) if naive is not None else None,
            "weighted": round(weighted, 3) if weighted is not None else None, "by_stratum": dict(Counter(s["stratum"] for s in sample))}


# --------------------------------------------------------------------------- #
# 5. Confidence calibration
# --------------------------------------------------------------------------- #
CONF_SUFFIX = ("\n\nAfter your answer, on its own last line, write CONFIDENCE: <0-100>, your probability that every "
               "statement in the answer is correct.")
_CONF = re.compile(r"CONFIDENCE:\s*(\d{1,3})", re.I)


def strip_conf(text: str) -> str:
    return _CONF.sub("", text or "").strip()


def parse_conf(text: str) -> Optional[float]:
    m = _CONF.findall(text or "")
    return min(100, int(m[-1])) / 100 if m else None


def calibration(pairs: Sequence[tuple], bins: Sequence[float] = (0, 0.5, 0.7, 0.8, 0.9, 0.95, 1.0001)) -> dict:
    """pairs: (confidence, correct). Reliability table and expected calibration error (ECE)."""
    rows, ece, n = [], 0.0, len(pairs)
    for lo, hi in zip(bins, bins[1:]):
        b = [(c, y) for c, y in pairs if lo <= c < hi]
        if not b:
            continue
        conf = sum(c for c, _ in b) / len(b)
        acc = sum(y for _, y in b) / len(b)
        ece += len(b) / n * abs(conf - acc)
        rows.append({"bin": f"[{lo:.2f},{min(hi, 1):.2f})", "n": len(b), "mean_conf": round(conf, 3), "accuracy": round(acc, 3)})
    return {"n": n, "ece": round(ece, 3), "table": rows}


def routing_curve(pairs: Sequence[tuple], thresholds: Sequence[float] = (0.0, 0.5, 0.7, 0.8, 0.9, 0.95)) -> list[dict]:
    """Auto-answer when confidence >= t, route the rest to a human: coverage vs accuracy of what is auto-answered."""
    out = []
    for t in thresholds:
        auto = [y for c, y in pairs if c >= t]
        out.append({"threshold": t, "auto_share": round(len(auto) / len(pairs), 3) if pairs else 0,
                    "auto_accuracy": round(sum(auto) / len(auto), 3) if auto else None,
                    "to_human": len(pairs) - len(auto)})
    return out
