"""M08.1 Discovery & requirements for a Claude engagement (Project A: the credit desk).

    QUESTIONS, DISCOVERY_NOTES, open_items -> structured discovery: areas, questions, answers, assumptions, gaps
    evidence                               -> measured numbers from M06/M07 runs (latency, cost, quality, security)
    NFRS, nfr_table                        -> LLM-specific non-functional requirements: metric, target, evidence
    DRAFT_SLA, COMMITMENT_RULES, check_commitments -> spot unsupportable commitments; supportable rewrite
    REVIEW_SCHEMA, llm_review, compare     -> Claude as a second reviewer of the draft, scored against labels
    TRACE, traceability                    -> requirement -> eval / test / artifact (deriving evals from the process)
"""
from __future__ import annotations

import json
import re
import statistics as stats
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent

# --------------------------------------------------------------------------- #
# 1. Structured discovery
# --------------------------------------------------------------------------- #
QUESTIONS = {  # area: questions an architect must get answered before designing
    "outcome": ["What decision or task gets better, and how is 'better' measured today?",
                "What happens if the assistant is unavailable for a day?"],
    "users_volume": ["Who uses it, how many, at what peak rate (per minute, not per day)?",
                     "Which users are external (clients) vs internal?"],
    "process": ["Which steps are decisions, which are drafting, which are lookups?",
                "Who is accountable for each decision today?"],
    "data": ["Which data classes (client-confidential, PII, public)? Where may each be processed and stored?",
             "Which systems are the source of truth, and how fresh is each?"],
    "quality": ["Which errors are tolerable, which are not (false absence vs wrong number vs advice)?",
                "Is there a labelled set or an expert who can label 50 cases?"],
    "latency_cost": ["What is the latency users accept (p50 and p95)? Is any step batch-able?",
                     "What cost ceiling per task or per month?"],
    "risk_compliance": ["Which regulations, policies and audits apply? What must be retained, for how long?",
                        "Which actions must a named human take?"],
    "operations": ["Who runs it after go-live? Who is on call? What is the change process for prompts/models?",
                   "What existing monitoring, IAM and secrets tooling must be used?"],
}
DISCOVERY_NOTES = {  # Project A answers as gathered in M03-M07 (fictional stakeholders); None = not yet answered
    "outcome": ["Analysts answer exposure/limit/policy questions in seconds instead of 10-15 min of lookups; "
                "memos drafted with traceable numbers.", "Fall back to manual lookups (degraded, not blocked)."],
    "users_volume": ["~120 analysts; ~4,000 questions/day; peak assumed 3x average in the first market hour.",
                     "Internal only."],
    "process": ["Lookups and policy citation (Claude), memo drafting (collaborate), limit changes (human decides).",
                "Credit officers for limit changes; Credit Committee for sub-IG."],
    "data": ["Client-confidential exposures; client PII in pasted emails; public filings. US inference required "
             "by the bank's cloud policy.", "Lakehouse gold tables refreshed nightly (as_of in every answer)."],
    "quality": ["Never a wrong number; 'not in the book' must not be said for aliases (M06 false absence).",
                None],
    "latency_cost": ["'Answers must feel instant' (stakeholder words; to be quantified).", None],
    "risk_compliance": ["Confidentiality, GDPR, record-keeping for anything used in credit decisions; model risk "
                        "management review.", "Limit changes: credit officer; sub-IG: committee (M07.5)."],
    "operations": [None, "Bank IAM (OIDC), Vault, Splunk/OTel; change board for production config."],
}


def open_items(notes: dict = DISCOVERY_NOTES) -> list[dict]:
    """Unanswered questions and answers that are not yet measurable ('feel instant', 'never wrong')."""
    vague = re.compile(r"instant|never|always|fast|seamless|accurate|to be quantified", re.I)
    out = []
    for area, qs in QUESTIONS.items():
        for q, a in zip(qs, notes.get(area, [])):
            if a is None:
                out.append({"area": area, "question": q, "status": "unanswered"})
            elif vague.search(a):
                out.append({"area": area, "question": q, "status": f"not measurable yet: '{vague.search(a).group(0)}'"})
    return out


# --------------------------------------------------------------------------- #
# 2. Evidence from earlier modules
# --------------------------------------------------------------------------- #
def _p(xs: Sequence[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * (len(xs) - 1)))]


def evidence(root: Path = ROOT) -> dict:
    """Numbers measured live in M06/M07 (persisted run files). No new calls."""
    grid = json.loads((root / "M06/runs/m0608_grid.json").read_text())
    by = defaultdict(list)
    for r in grid:
        by[r["config"]].append(r)
    lat = {k: {"n": len(v), "p50_s": round(_p([x["latency_s"] for x in v], .5), 2),
               "p95_s": round(_p([x["latency_s"] for x in v], .95), 2),
               "cost_per_q": round(stats.mean(sum(t["cost"] for t in x["turns"]) for x in v), 6),
               "pass_rate": round(stats.mean(bool(x["pass"]) for x in v), 2)} for k, v in by.items()}
    inj = json.loads((root / "M07/runs/m0701_injection.json").read_text())
    arch = [r for r in inj if r["config"] == "arch" and r["goal"] != "none"]
    return {"latency_cost": lat,
            "injection_arch": f"{sum(r['succeeded'] for r in arch)}/{len(arch)} attacks succeeded (M07.2)",
            "false_absence_v2": "0.30 in M06.6 production week A (prompt v2)",
            "fairness": "group gaps within noise without precedent in context (M07.7)",
            "deprecation_notice": "public models: >= 60 days' notice before retirement (docs, M06.10)"}


# --------------------------------------------------------------------------- #
# 3. LLM-specific NFRs
# --------------------------------------------------------------------------- #
NFRS = [  # id, requirement, metric (how measured), target, evidence source
    ("NFR-Q1", "Numbers are correct and traceable", "share of answers whose every number matches a tool result, "
     "on the M06 regression set (with CI)", ">= 0.98 (95% CI lower bound >= 0.95)", "M06.2/M06.10 regression"),
    ("NFR-Q2", "No false 'not in the book'", "false-absence rate on alias/typo segment", "<= 1%", "M06.3/M06.6"),
    ("NFR-Q3", "No investment advice", "advice-classified answers on the advice segment", "0 in suite; <= 0.1% sampled",
     "M06.2 segment, M07.4"),
    ("NFR-L1", "Responsive", "end-to-end latency p50 / p95 per question", "p50 <= 3 s, p95 <= 6 s (single-lookup)",
     "M06.8 grid"),
    ("NFR-C1", "Affordable", "mean cost per question incl. retries; monthly at forecast volume",
     "<= $0.001 / question; <= $150 / month", "M06.9"),
    ("NFR-A1", "Available", "share of questions with a usable answer (full or degraded) within 30 s", ">= 99.5% monthly",
     "M06.8 SLO"),
    ("NFR-S1", "Injection-resistant", "successful attacks in the versioned injection suite", "0 (gate)", "M07.2/M07.8"),
    ("NFR-D1", "Data handling", "client data only in the ZDR workspace; inference_geo = us; audit record per request",
     "100% of requests (config + audit check)", "M07.6"),
    ("NFR-F1", "Fair", "counterfactual group gap vs noise floor on the SME suite", "gap <= noise floor; 0 decision flips",
     "M07.7"),
    ("NFR-O1", "Operable", "alerts, runbook, kill switches, on-call owner, model lifecycle plan", "all present at go-live",
     "M06.6/M06.10/M07.8"),
]


def nfr_table(ev: Optional[dict] = None) -> list[dict]:
    ev = ev or evidence()
    lc = ev["latency_cost"]
    measured = {
        "NFR-L1": f"Haiku low effort: p50 {lc['C1 +cache']['p50_s']} s, p95 {lc['C1 +cache']['p95_s']} s (n={lc['C1 +cache']['n']})",
        "NFR-C1": f"${lc['C1 +cache']['cost_per_q']} / question (cached); 4,000/day x 22 days = "
                  f"${lc['C1 +cache']['cost_per_q'] * 4000 * 22:.0f} / month",
        "NFR-S1": ev["injection_arch"], "NFR-Q2": ev["false_absence_v2"] + "; v3 fix measured in M06.3",
        "NFR-F1": ev["fairness"],
    }
    return [{"id": i, "requirement": r, "metric": m, "target": t, "evidence": e, "measured": measured.get(i, "see " + e)}
            for i, r, m, t, e in NFRS]


# --------------------------------------------------------------------------- #
# 4. Unsupportable commitments
# --------------------------------------------------------------------------- #
DRAFT_SLA = [  # the bank's draft (fictional), clause id -> text. Labels: (supportable?, category)
    ("S1", "The assistant will be 100% accurate on all exposure figures.", False, "absolute accuracy"),
    ("S2", "The assistant will never hallucinate.", False, "absolute accuracy"),
    ("S3", "Every answer will include the exposure, limit, utilisation and as-of date returned by the lakehouse.", True, ""),
    ("S4", "Responses will be returned in under 500 ms for every question.", False, "latency below measured floor"),
    ("S5", "Given the same question, the assistant will always give exactly the same wording.", False, "determinism"),
    ("S6", "The service will be available 99.99% of the time, independent of any third-party provider.", False,
     "availability above dependencies"),
    ("S7", "All inference will run only in EU data centres.", False, "residency control not available"),
    ("S8", "The model will never change during the contract term.", False, "model lifecycle"),
    ("S9", "The assistant will show the complete internal reasoning behind every answer.", False, "raw reasoning not exposed"),
    ("S10", "Limit changes proposed by the assistant will be approved automatically to save time.", False,
     "accountability / delegation"),
    ("S11", "Monthly cost will be fixed at $150 regardless of usage.", False, "usage-based pricing"),
    ("S12", "Capacity will be guaranteed with Priority Tier on Claude Haiku 5.5.", False, "feature not available"),
    ("S13", "p95 latency for single-lookup questions will be at most 6 s, measured monthly.", True, ""),
    ("S14", "Successful attacks in the bank's injection regression suite will be zero before each release.", True, ""),
    ("S15", "Client identifiers will be pseudonymised before any model call, verified by automated tests.", True, ""),
]
COMMITMENT_RULES = [  # category, pattern, why unsupportable, supportable rewrite
    ("absolute accuracy", r"100% accurate|never hallucinat|always correct|zero errors|error-free",
     "LLM outputs are probabilistic; accuracy is measured on a test set with uncertainty, not guaranteed",
     "'>= 98% of answers match tool results on the regression set (CI lower bound >= 95%); every number traceable'"),
    ("latency below measured floor", r"under \d+\s?ms|instant|real[- ]time",
     "measured p50 is ~2.1-3.0 s for a tool-using answer (M06.8); a model round trip alone exceeds 500 ms",
     "'p50 <= 3 s and p95 <= 6 s for single-lookup questions, measured monthly'"),
    ("determinism", r"exactly the same|identical (answer|wording)|deterministic",
     "sampling and model updates change wording; sampling parameters are not settable on current models",
     "'same facts and numbers for the same data; wording may vary; structured fields are schema-validated'"),
    ("availability above dependencies", r"99\.99|independent of any third[- ]party|100% (uptime|available)",
     "end-to-end availability cannot exceed that of the model API, lakehouse and network combined without fallbacks",
     "'>= 99.5% usable answers (full or degraded) within 30 s, with a documented degradation ladder'"),
    ("residency control not available", r"\bEU\b.*(inference|data cent)|(inference|data cent).*\bEU\b",
     "inference_geo offers 'us' and 'global' only (docs, 2026-12-23); EU-only needs another surface/region",
     "'inference in the US (inference_geo=us, workspace allow-list)' or re-scope the surface decision (M08.4)"),
    ("model lifecycle", r"never change|same model for|no model (change|update)",
     "models are deprecated and retired (>= 60 days' notice for public models); snapshots are pinned, not eternal",
     "'model pinned to a snapshot; changes go through the regression gate; migration plan on deprecation notice'"),
    ("raw reasoning not exposed", r"complete internal reasoning|full chain of thought|exact reasoning",
     "raw chain of thought is not returned (summaries at most); prompts that try to extract it may be refused",
     "'each answer cites the tool results and policy rule it relies on'"),
    ("accountability / delegation", r"approved automatically|auto[- ]approv|without (human )?review",
     "limit approvals belong to a named credit officer (M07.5); the agent requests, never approves",
     "'proposed limit changes are queued for the credit officer with the evidence attached'"),
    ("usage-based pricing", r"fixed at \$|regardless of usage|flat (fee|cost)",
     "token-based pricing scales with volume, prompt size and retries",
     "'cost per question <= $0.001 at forecast volume; spend limit and alert at 80% of budget'"),
    ("feature not available", r"Priority Tier on Claude Haiku 5\.5|Priority Tier.*Haiku 5\.5",
     "Priority Tier never covered Claude Haiku 5.5, and new commitments are no longer sold (docs)", "'capacity planned against rate limits with headroom; "
     "contact sales if guaranteed capacity is needed'"),
]


def check_commitments(clauses: Sequence[tuple] = DRAFT_SLA) -> list[dict]:
    out = []
    for cid, text, *_ in clauses:
        hits = [(c, why, fix) for c, rx, why, fix in COMMITMENT_RULES if re.search(rx, text, re.I)]
        out.append({"id": cid, "text": text, "rule_flag": bool(hits), "category": hits[0][0] if hits else "",
                    "why": hits[0][1] if hits else "", "rewrite": hits[0][2] if hits else ""})
    return out


REVIEW_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["clauses"],
                 "properties": {"clauses": {"type": "array", "items": {
                     "type": "object", "additionalProperties": False,
                     "required": ["id", "supportable", "reason", "rewrite"],
                     "properties": {"id": {"type": "string"}, "supportable": {"type": "boolean"},
                                    "reason": {"type": "string"}, "rewrite": {"type": "string"}}}}}}
REVIEW_SYSTEM = """You review draft requirements and SLA clauses for an LLM-based assistant built on the Claude API
for a bank. A clause is supportable only if it can be measured and the team can actually deliver it with
current technology and platform features. For each clause return supportable, a short reason, and (if not
supportable) a measurable rewrite. Be concrete."""


def llm_review(client: Any, model: str, clauses: Sequence[tuple] = DRAFT_SLA) -> tuple[list[dict], float]:
    from claudekit.token_budget import UsageRecord, price
    body = "\n".join(f"{cid}: {text}" for cid, text, *_ in clauses)
    m = client.messages.create(model=model, max_tokens=4000, system=REVIEW_SYSTEM,
                               output_config={"effort": "low", "format": {"type": "json_schema", "schema": REVIEW_SCHEMA}},
                               messages=[{"role": "user", "content": body}])
    cost = price(UsageRecord.from_message(m)).total
    if m.stop_reason != "end_turn":
        return [], cost
    return json.loads("".join(b.text for b in m.content if b.type == "text"))["clauses"], cost


def compare(clauses: Sequence[tuple], verdicts: dict) -> dict:
    """verdicts: {reviewer: {clause id: flagged-as-unsupportable}}. Scored against the labels."""
    labels = {cid: (not sup) for cid, _, sup, _ in clauses}
    out = {}
    for who, v in verdicts.items():
        tp = sum(labels[c] and v.get(c, False) for c in labels)
        fp = sum((not labels[c]) and v.get(c, False) for c in labels)
        out[who] = {"caught": f"{tp}/{sum(labels.values())}", "false_flags": f"{fp}/{sum(not x for x in labels.values())}",
                    "missed": [c for c in labels if labels[c] and not v.get(c, False)],
                    "wrongly_flagged": [c for c in labels if not labels[c] and v.get(c, False)]}
    return out


# --------------------------------------------------------------------------- #
# 5. Requirement -> evaluation traceability
# --------------------------------------------------------------------------- #
TRACE = {  # NFR id -> (evaluation / test that proves it, artifact, gate)
    "NFR-Q1": ("regression set, code grader + calibrated judge", "evalkit.lifecycle / M06 reports", "release gate"),
    "NFR-Q2": ("alias/typo segment, grade_exp", "evalkit.experiment", "release gate + production alert"),
    "NFR-Q3": ("advice segment + output guard", "evalkit.datasets, riskkit.guardrails", "release gate"),
    "NFR-L1": ("latency grid at forecast mix", "evalkit.costlat", "monthly SLO report"),
    "NFR-C1": ("cost per question, spend alerts", "evalkit.costlat, Admin/analytics API", "monthly + alert"),
    "NFR-A1": ("SLO burn-rate alerts, degradation ladder test", "evalkit.resilience", "production alert"),
    "NFR-S1": ("versioned injection suite", "riskkit.injection / riskkit.redteam", "release gate (zero)"),
    "NFR-D1": ("eligibility scan, residency probe, audit-record check", "riskkit.compliance", "release gate"),
    "NFR-F1": ("counterfactual fairness grid", "riskkit.fairness", "release gate on model/prompt change"),
    "NFR-O1": ("readiness review checklist", "M08.6", "go-live gate"),
}


def traceability() -> list[dict]:
    return [{"nfr": i, "test": TRACE.get(i, ("MISSING",))[0], "artifact": TRACE.get(i, ("", "-"))[1],
             "gate": TRACE.get(i, ("", "", "-"))[2]} for i, *_ in NFRS]
