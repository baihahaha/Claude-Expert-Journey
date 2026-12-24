"""M07.6 Data protection & compliance architecture for Project A (financial services).

    FEATURES, scan_features, eligibility  -> which API features the repo REALLY uses; ZDR / HIPAA eligibility gaps
    COVERED_MODELS                        -> models needing 30-day retention unless the org qualifies for ZDR
    SURFACES, choose_surface              -> data processor and residency control per surface
    residency_probe                       -> inference_geo "us" vs "global" live; usage.inference_geo; 1.1x price
    Pseudonymizer                         -> reversible tokenisation of client identifiers before the model
    AUDIT_FIELDS, audit_record            -> what the bank must log itself for API workloads (no raw content)
    OBLIGATIONS, obligation_map           -> obligation -> control -> evidence -> status (the deliverable)

Facts verified against platform.claude.com docs on 2026-12-23 (API and data retention; Data residency;
Compliance API; Prompt caching). Regulatory references are illustrative; confirm with compliance counsel.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
MODEL = "claude-haiku-5-5"

# --------------------------------------------------------------------------- #
# 1. Feature eligibility (docs: API and data retention -> Feature eligibility)
# --------------------------------------------------------------------------- #
FEATURES = {  # name: (ZDR eligible, HIPAA eligible, retention note, code pattern that shows usage)
    "Messages API": ("yes", "yes", "not stored after response (under ZDR)", r"messages\.create\("),
    "Token counting": ("yes", "yes", "", r"count_tokens\("),
    "Prompt caching": ("yes", "yes", "KV cache + hashes held in memory, not prompts", r"cache_control"),
    "Structured outputs": ("qualified", "yes", "JSON schema cached (not prompts/outputs)", r"json_schema|messages\.parse\("),
    "Data residency (inference_geo)": ("yes", "yes", "", r"inference_geo"),
    "Batch processing": ("no", "no", "29-day retention; async storage", r"messages\.batches"),
    "Files API": ("no", "no", "retained until deleted or expired", r"\.files\.(create|upload)|/v1/files"),
    "Agent Skills (API)": ("no", "no", "standard policy", r"\.skills\.(create|list|retrieve)|skill_01"),
    "Code execution tool": ("no", "no", "container data up to 30 days", r"code_execution_20"),
    "Web fetch (dynamic filtering)": ("no", "no", "relies on code execution", r"web_fetch_2026"),
    "MCP connector": ("no", "no", "standard policy", r"mcp_servers\s*="),
    "Message threads": ("no", "no", "held in memory, encrypted", r"thread\s*=\s*\{"),
    "Managed Agents": ("no", "no", "not ZDR except self-hosted under Legacy ZDR", r"beta\.(agents|sessions|environments)\."),
    "OpenTelemetry export": ("yes", "no", "spans inherit the producing feature's eligibility", r"opentelemetry|OTEL_"),
}
COVERED_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-fable-5", "claude-mythos-5-2", "claude-mythos-5-1",
                  "claude-mythos-5", "claude-opus-5-6"}
MODEL_RX = re.compile(r"claude-(?:fable|mythos|opus|sonnet|haiku)-\d(?:-\d)?")


def scan_features(root: Path = ROOT, dirs: Sequence[str] = ("M01", "M03", "M04", "M05", "M06", "M07")) -> dict:
    """Evidence from code: which features and models each module folder uses (.py files only)."""
    feats: dict = {}
    models: dict = {}
    for d in dirs:
        for p in (root / d).rglob("*.py"):
            if "tests" in p.parts or p.name == "compliance.py":
                continue
            text = p.read_text(errors="ignore")
            for name, (*_, rx) in FEATURES.items():
                if re.search(rx, text):
                    feats.setdefault(name, set()).add(str(p.relative_to(root)))
            for m in MODEL_RX.findall(text):
                models.setdefault(m, set()).add(d)
    return {"features": {k: sorted(v) for k, v in feats.items()}, "models": {k: sorted(v) for k, v in models.items()}}


def eligibility(used: Sequence[str], arrangement: str = "zdr", models: Sequence[str] = ()) -> list[dict]:
    """Gaps for an arrangement ('zdr' or 'hipaa'). A successful request is NOT proof of coverage."""
    out = []
    i = 0 if arrangement == "zdr" else 1
    for f in used:
        z = FEATURES[f][i]
        if z != "yes":
            out.append({"item": f, "kind": "feature", arrangement: z, "note": FEATURES[f][2],
                        "action": "route to a non-ZDR workspace with data that may be retained, or redesign"
                        if z == "no" else "acceptable: bounded artifact only (schema), no prompts/outputs"})
    for m in models:
        if m in COVERED_MODELS:
            out.append({"item": m, "kind": "covered model", arrangement: "30-day retention unless qualified",
                        "note": "400 invalid_request_error if retention config doesn't meet it",
                        "action": "separate 30-day-retention workspace, or confirm ZDR eligibility"})
    return out


# --------------------------------------------------------------------------- #
# 2. Surfaces, data processor, residency
# --------------------------------------------------------------------------- #
SURFACES = [  # surface, data processor, inference residency control, workspace geo configurable
    ("Claude API (api.anthropic.com)", "Anthropic", "inference_geo us|global; workspace allowed/default geos", True),
    ("Claude Platform on AWS", "Anthropic", "inference_geo us|global", False),
    ("Claude Models on Google Cloud (Anthropic managed)", "Anthropic", "inference_geo per request; workspace geo fixed us", False),
    ("Claude in Microsoft Foundry", "Anthropic", "no inference_geo; US Data Zone Standard deployment (Azure-hosted)", False),
    ("Amazon Bedrock", "AWS (cloud provider)", "region / inference profile of the endpoint", False),
    ("Claude Models on Google Cloud (Google managed)", "Google (cloud provider)", "region of the endpoint URL", False),
]

MANAGED_AGENTS_ON = {  # beta on all four (docs, 2026-12-23, managed-agents/overview; corrected in M08.4)
    "Claude API (api.anthropic.com)", "Claude Platform on AWS", "Claude Models on Google Cloud (Anthropic managed)", "Amazon Bedrock"}


def choose_surface(*, processor: Optional[str] = None, need_us_inference: bool = False,
                   need_managed_agents: bool = False) -> list[dict]:
    rows = []
    for s, proc, geo, ws in SURFACES:
        ok = True
        why = []
        if processor and processor.lower() not in proc.lower():
            ok, _ = False, why.append(f"processor is {proc}")
        if need_us_inference and not any(k in geo for k in ("us", "region", "Data Zone")):
            ok, _ = False, why.append("no US inference control")
        if need_managed_agents and s not in MANAGED_AGENTS_ON:
            ok, _ = False, why.append("no Managed Agents")
        rows.append({"surface": s, "processor": proc, "residency control": geo, "fits": ok, "why not": "; ".join(why)})
    return rows


def residency_probe(client: Any, geo: Optional[str]) -> dict:
    from claudekit.token_budget import UsageRecord, price
    kw = {"inference_geo": geo} if geo else {}
    m = client.messages.create(model=MODEL, max_tokens=60, output_config={"effort": "low"},
                               messages=[{"role": "user", "content": "Reply with the single word: ok"}], **kw)
    u = m.usage
    base = price(UsageRecord.from_message(m)).total
    ran = getattr(u, "inference_geo", None)
    return {"requested": geo or "(omitted -> workspace default)", "usage.inference_geo": ran,
            "cost_standard": round(base, 7), "cost_billed_est": round(base * (1.1 if ran == "us" else 1.0), 7)}


# --------------------------------------------------------------------------- #
# 3. PII: reversible pseudonymisation
# --------------------------------------------------------------------------- #
PII_PATTERNS = {
    "EMAIL": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b"),
    "CARD": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
    "ACCOUNT": re.compile(r"\b\d{8,12}\b"),
    "PHONE": re.compile(r"\+\d{1,3}[\s-]?\(?\d{1,4}\)?(?:[\s-]?\d{2,4}){2,4}"),
}


def _luhn(s: str) -> bool:
    d = [int(c) for c in re.sub(r"\D", "", s)][::-1]
    return len(d) >= 13 and sum(x if i % 2 == 0 else (x * 2 - 9 if x * 2 > 9 else x * 2) for i, x in enumerate(d)) % 10 == 0


@dataclass
class Pseudonymizer:
    """Replace identifiers with stable tokens before the model; map stays inside the bank. Names of known clients
    and people come from the bank's own reference data (here: a list), not from guessing."""
    names: Sequence[str] = ()
    salt: str = "projA"
    vault: dict = field(default_factory=dict)       # token -> original (never leaves the bank)

    def _tok(self, kind: str, value: str) -> str:
        t = f"<{kind}_{hashlib.sha256((self.salt + value).encode()).hexdigest()[:6]}>"
        self.vault[t] = value
        return t

    def mask(self, text: str) -> tuple[str, dict]:
        counts: dict = {}
        for n in sorted(self.names, key=len, reverse=True):
            if n in text:
                text = text.replace(n, self._tok("PERSON", n)); counts["PERSON"] = counts.get("PERSON", 0) + 1
        for kind, rx in PII_PATTERNS.items():
            def sub(m, kind=kind):
                v = m.group(0)
                if kind == "CARD" and not _luhn(v):
                    return v
                counts[kind] = counts.get(kind, 0) + 1
                return self._tok(kind, v)
            text = rx.sub(sub, text)
        return text, counts

    def unmask(self, text: str) -> str:
        for t, v in self.vault.items():
            text = text.replace(t, v)
        return text


def residual_pii(text: str, originals: Sequence[str]) -> list[str]:
    return [o for o in originals if o in text]


# --------------------------------------------------------------------------- #
# 4. Audit record the bank keeps itself
# --------------------------------------------------------------------------- #
AUDIT_FIELDS = [  # field, purpose, contains content?
    ("ts", "when", False), ("request_id", "join with Anthropic support / OTel spans", False),
    ("workspace", "which data-handling arrangement applied", False),
    ("user_hash", "who asked (salted hash; identity resolvable by IAM only)", False),
    ("actor_chain", "OBO chain: analyst <- desk assistant <- subagent (M07.3)", False),
    ("model", "model id (lifecycle, Covered Model check)", False), ("inference_geo", "where inference ran", False),
    ("prompt_version", "which prompt / config (M06)", False),
    ("tools_called", "tool names + argument hashes", False), ("gate_decisions", "M07.2/M07.5 gate outcomes", False),
    ("pii_masked", "counts by kind (no values)", False), ("stop_reason", "refusals, truncation", False),
    ("content_ref", "pointer to content in the restricted, retention-managed store (or none)", True),
]


def audit_record(*, request_id: str, workspace: str, user: str, actor_chain: Sequence[str], model: str,
                 inference_geo: Optional[str], prompt_version: str, tools: Sequence[dict], gates: Sequence[str],
                 pii_counts: dict, stop_reason: str, content_ref: Optional[str], ts: str, salt: str = "audit") -> dict:
    return {"ts": ts, "request_id": request_id, "workspace": workspace,
            "user_hash": hashlib.sha256((salt + user).encode()).hexdigest()[:16], "actor_chain": list(actor_chain),
            "model": model, "inference_geo": inference_geo, "prompt_version": prompt_version,
            "tools_called": [{"name": t["name"], "args_sha": hashlib.sha256(json.dumps(t["args"], sort_keys=True)
                                                                            .encode()).hexdigest()[:12]} for t in tools],
            "gate_decisions": list(gates), "pii_masked": pii_counts, "stop_reason": stop_reason,
            "content_ref": content_ref}


# --------------------------------------------------------------------------- #
# 5. Obligation -> control mapping (financial services)
# --------------------------------------------------------------------------- #
OBLIGATIONS = [
    # obligation, source (illustrative), control(s), evidence, status
    ("Client confidentiality / banking secrecy", "bank policy; local secrecy law",
     "OBO + desk RLS (M07.3); egress DLP (M07.2); pseudonymisation before the model (M07.6)",
     "M07_AuthPosture, M07_InjectionSuite, pseudonymisation test", "partial: OBO not yet in M06 tools"),
    ("Data minimisation, purpose limitation", "GDPR Art. 5(1)(c)",
     "mask identifiers; send only fields the task needs; redacted logs (M06.6)", "redaction counts in audit", "covered"),
    ("Cross-border transfer / residency", "GDPR Ch. V; client contracts",
     "inference_geo + workspace allowed_inference_geos; surface choice; processor in DPA", "usage.inference_geo in audit",
     "partial: only us/global geos exist; EU-only inference not available on these controls"),
    ("Retention limits and deletion", "GDPR Art. 5(1)(e); records policy",
     "ZDR workspace for client data; no Batch/Files/Managed Agents on that workspace; Covered Models in separate workspace",
     "eligibility() report", "gap: Batch + Managed Agents + Skills used in repo"),
    ("Books-and-records / communications retention", "e.g. MiFID II Art. 16(7); SEC 17a-4 (confirm scope)",
     "bank-side audit store for outputs used in client comms / credit decisions (ZDR does not remove this duty)",
     "audit_record schema; restricted content store", "gap: content store not built"),
    ("Audit trail of AI-assisted decisions", "model risk mgmt (e.g. SR 11-7); internal audit",
     "audit_record with prompt_version, model, gates, actor chain; eval evidence (M06)", "audit log + M06 reports",
     "partial"),
    ("Third-party / outsourcing risk", "e.g. EBA outsourcing guidelines; DORA ICT third-party",
     "processor identified per surface; supply-chain pinning (M07.1); lifecycle plan (M06.10)",
     "M07_ThreatModel supply chain; M06 migration readiness", "partial: no lockfile; plugin unpinned"),
    ("Operational resilience", "e.g. DORA",
     "retry budgets, circuit breaker, degradation ladder, SLOs (M06.8); model lifecycle (M06.10)", "M06 reports",
     "covered"),
    ("Access control and segregation of duties", "SOX ITGC; internal policy",
     "WIF, no static keys; agent never approves; four-eyes on irreversible actions (M07.3/M07.5)",
     "M07_AuthPosture, M07_HITL", "partial: static keys still in CI"),
    ("Tenant isolation between desks / legal entities", "internal policy; Chinese walls",
     "workspace per data-handling arrangement (caches are isolated per workspace); RLS per desk", "workspace inventory",
     "partial"),
    ("Health data (if any) / PHI", "HIPAA (US)", "not in scope: Project A must not process PHI; no BAA",
     "data classification", "n/a"),
]


def obligation_map() -> list[dict]:
    return [{"obligation": o, "source": s, "controls": c, "evidence": e, "status": st} for o, s, c, e, st in OBLIGATIONS]


def models_in_runs(root: Path = ROOT, dirs: Sequence[str] = ("M06/runs", "M07/runs")) -> dict:
    """Models that appear in recorded LIVE run files (evidence of use), not in price books or docs strings."""
    out: dict = {}
    for d in dirs:
        for p in (root / d).glob("*.json"):
            for m in set(MODEL_RX.findall(p.read_text(errors="ignore"))):
                out.setdefault(m, []).append(p.name)
    return {k: sorted(v) for k, v in sorted(out.items())}


FALSE_POSITIVES = {  # triaged by reading the code
    ("MCP connector", "M03/agent_sdk.py"): "Claude Agent SDK option (local MCP client), not the API MCP connector",
}
