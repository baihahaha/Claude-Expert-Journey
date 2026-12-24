"""connection_strategy: how Project A connects to a capability, and how Claude discovers it (M04.6).

    estate_catalog, PROJECT_A        the bank's tool estate at scale: Project A + other teams' servers
    discovery_tools, select, discovery_eval   load everything vs tool search (bm25 / regex) with hot tools
    bench_*                          per-call latency of the same capability: direct, MCP (memory/HTTP), CLI
    bash_allowlist_hook              the control a CLI connection needs in the Agent SDK
    handoff_config                   agent-to-agent handoff on Managed Agents (multiagent block)
    Need, recommend                  the mechanism decision, with reasons
    write_memo                       the M04 deliverable: connection-mechanism decision memo (Markdown)

Tool search and programmatic tool calling mechanics are M01.5.3; this module measures the *choice*.
"""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

try:
    from . import finance_tools as ft
except ImportError:
    import finance_tools as ft

HERE = Path(__file__).resolve().parent
MODEL = "claude-haiku-5-5"
BM25 = {"type": "tool_search_tool_bm25_20251119", "name": "tool_search_tool_bm25"}
REGEX = {"type": "tool_search_tool_regex_20251119", "name": "tool_search_tool_regex"}
SEARCH_NAMES = {BM25["name"], REGEX["name"]}

# --------------------------------------------------------------------------- #
# 1. The estate: Project A's tools among every other team's
# --------------------------------------------------------------------------- #
PROJECT_A = [t for t in ft.designs()["consolidated"].tools(MODEL)[0]]
PROJECT_A_NAMES = [t["name"] for t in PROJECT_A]

_Q = {"type": "object", "properties": {"query": {"type": "string", "description": "What to look for."}},
      "required": ["query"]}
_ID = {"type": "object", "properties": {"id": {"type": "string", "description": "The record id."}}, "required": ["id"]}

# domain -> (system, [(entity, what it holds)])
_DOMAINS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "treasury": ("Treasury Management System", [("cash_position", "intraday cash position by currency and account"),
                                                ("liquidity_buffer", "high-quality liquid asset buffer and LCR inputs"),
                                                ("funding_plan", "the quarterly wholesale funding plan"),
                                                ("ftp_curve", "funds-transfer-pricing curve by tenor"),
                ("hedge", "an interest-rate or FX hedge booked by treasury")]),
    "payments": ("Payments Hub", [("payment", "a payment instruction and its status"),
                                  ("sanctions_hit", "a payment held by sanctions screening"),
                                  ("standing_order", "a client's standing order"),
                                  ("swift_message", "an MT/MX SWIFT message"),
                ("payment_limit", "a client's daily payment limit")]),
    "kyc": ("KYC platform", [("client_file", "a client's know-your-customer file and refresh date"),
                             ("beneficial_owner", "beneficial owners recorded for a client"),
                             ("pep_screen", "politically-exposed-person screening results"),
                             ("risk_score", "the client's financial-crime risk score"),
                ("document_request", "an outstanding KYC document request to a client")]),
    "compliance": ("Compliance case manager", [("alert", "a transaction-monitoring alert"),
                                               ("case", "a compliance investigation case"),
                                               ("policy_breach", "a recorded policy breach"),
                                               ("training_record", "an employee's compliance training record"),
                ("conflict_check", "a conflicts-of-interest check")]),
    "trade": ("Trade finance system", [("documentary_credit", "a documentary credit (letter of credit) issued for a client"),
                                       ("guarantee", "a bank guarantee issued for a client"),
                                       ("shipment_document", "bills of lading and shipping documents"),
                                       ("trade_limit", "a client's trade finance line utilisation"),
                ("supplier_finance_program", "a supplier finance (reverse factoring) programme")]),
    "collateral": ("Collateral management system", [("pledge", "collateral pledged against a facility"),
                                                    ("valuation", "the latest valuation of a collateral item"),
                                                    ("margin_call", "an open margin call"),
                                                    ("haircut_schedule", "collateral haircut schedule by asset class"),
                ("insurance_policy", "insurance assigned over collateral")]),
    "loanops": ("Loan servicing platform", [("drawdown", "a facility drawdown request and its status"),
                                            ("repayment_schedule", "scheduled repayments of a loan"),
                                            ("interest_accrual", "accrued interest on a loan"),
                                            ("covenant_certificate", "a borrower's submitted covenant compliance certificate"),
                ("fee_invoice", "a facility fee invoice to a borrower")]),
    "esg": ("ESG data service", [("emissions", "a company's reported scope 1-3 emissions"),
                                 ("esg_score", "a third-party ESG score for a company"),
                                 ("controversy", "ESG controversies reported for a company"),
                                 ("transition_plan", "a company's climate transition plan assessment"),
                ("green_loan_tag", "the green or sustainability-linked tag on a facility")]),
    "reporting": ("Regulatory reporting", [("corep_return", "a COREP capital return"),
                                           ("finrep_return", "a FINREP financial return"),
                                           ("large_exposure_report", "the large-exposures regulatory report"),
                                           ("submission", "a regulatory submission and its acknowledgement"),
                ("data_request", "an ad hoc data request from a regulator")]),
    "datacat": ("Data catalog", [("dataset", "a lakehouse dataset's schema, owner and freshness"),
                                 ("lineage_record", "an upstream or downstream lineage record of a dataset"),
                                 ("quality_check", "data-quality check results for a dataset"),
                                 ("access_request", "a request for access to a dataset"),
                ("glossary_term", "a business glossary term and its definition")]),
    "audit": ("Internal audit", [("finding", "an internal audit finding"),
                                 ("action_plan", "the remediation plan for an audit finding"),
                                 ("control_test", "a control test result"),
                                 ("audit_plan", "the annual audit plan entry"),
                ("issue_log", "the audit issue log entry")]),
    "procurement": ("Procurement", [("vendor", "a vendor record"), ("purchase_order", "a purchase order"),
                                    ("invoice", "a vendor invoice and payment status"),
                                    ("contract_renewal", "an upcoming vendor contract renewal"),
                ("vendor_risk_review", "a third-party risk review of a vendor")]),
}
_VERBS = [("get", "Return {what} by id from the {system}.", _ID),
          ("list", "List {plural} in the {system}, newest first. Use this to browse {plural}.", _Q),
          ("search", "Search {plural} in the {system} by free text. Returns ids and one-line summaries.", _Q)]


def _generated() -> list[dict]:
    out = []
    for dom, (system, entities) in _DOMAINS.items():
        for ent, what in entities:
            plural = ent.replace("_", " ") + ("es" if ent.endswith(("s", "ch")) else "s")
            for verb, tpl, schema in _VERBS:
                name = f"{dom}_{verb}_{ent}" if verb == "get" else f"{dom}_{verb}_{ent}s"
                out.append({"name": name, "description": tpl.format(what=what, system=system, plural=plural),
                            "input_schema": schema})
    return out


def _distractors() -> list[dict]:
    return [{"name": n, "description": d, "input_schema": _Q} for n, d in ft._DISTRACTORS]


def estate_catalog(n: int = 200) -> list[dict]:
    """Deterministic: Project A's 5 tools, the 25 M04.1 distractors (some overlap on purpose), then other teams'
    namespaced tools, cut to n. Sorted by name so the tools prefix is stable (prompt cache)."""
    tools = PROJECT_A + _distractors() + _generated()
    if n > len(tools):
        raise ValueError(f"the estate has {len(tools)} tools")
    return sorted(tools[:n], key=lambda t: t["name"])


def definition_chars(tools: list[dict]) -> int:
    return sum(len(json.dumps(t)) for t in tools)


# --------------------------------------------------------------------------- #
# 2. Discovery strategies, measured on tool selection
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Strategy:
    name: str
    size: int                    # catalog size
    search: Optional[dict] = None  # BM25 | REGEX | None (load everything)
    hot: tuple[str, ...] = ()    # tools kept loaded when searching

    def tools(self) -> list[dict]:
        cat = estate_catalog(self.size)
        if not self.search:
            return cat
        return [self.search] + [t if t["name"] in self.hot else {**t, "defer_loading": True} for t in cat]


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    expected: Optional[str]      # first client tool that should be called; None = answer without a tool
    also_ok: tuple[str, ...] = ()  # equally correct alternatives (list vs search over the same records)


SYSTEM = ("You are the credit desk's research assistant at a bank. Use the bank's tools to answer; call a tool "
          "rather than guessing. Tools exist for filings, credit exposures, CRM, risk, markets, treasury, payments, "
          "KYC, compliance, trade finance, collateral, loan servicing, ESG, regulatory reporting, the data catalog, "
          "internal audit and procurement.")

TASKS = [
    Task("exposure", "How much is drawn on the bank's open facilities to Dunmore Outfitters (DNMR), by desk?",
         "exposures_query"),
    Task("filing", "What does Brightwater Foods' (BRWF) FY2025 annual report say about liquidity?", "filings_get_section"),
    Task("watchlist", "Which counterparties are currently on the credit watchlist?", "risk_list_watchlist"),
    Task("covenant_cert", "Has Fenwick Home Stores submitted its covenant compliance certificate? Search the loan "
                          "servicing platform.", "loanops_search_covenant_certificates", ("loanops_list_covenant_certificates",)),
    Task("lc", "Find the letters of credit we issued for Alder Freight.", "trade_search_documentary_credits",
         ("trade_list_documentary_credits",)),
    Task("lineage", "Which upstream datasets feed gold.credit_exposures? Look in the data catalog.",
         "datacat_search_lineage_records", ("datacat_list_lineage_records",)),
    Task("no_tool", "In one sentence, what does 'covenant headroom' mean?", None),
]


@dataclass
class Selection:
    strategy: str
    task: str
    expected: Optional[str]
    picked: Optional[str]
    also_ok: tuple
    searches: list[str]
    found: list[str]
    input_tokens: int
    cache_read: int
    stop: str
    seconds: float

    @property
    def ok(self) -> bool:
        return self.picked == self.expected or (self.picked is not None and self.picked in self.also_ok)

    def row(self) -> dict:
        return {"strategy": self.strategy, "task": self.task, "expected": self.expected or "-",
                "picked": self.picked or "-", "ok": self.ok, "searches": len(self.searches),
                "query": "; ".join(self.searches)[:60], "in_tok": self.input_tokens, "s": self.seconds}


def parse_selection(msg: Any) -> tuple[Optional[str], list[str], list[str]]:
    picked, searches, found = None, [], []
    for b in msg.content:
        t = getattr(b, "type", "")
        if t == "server_tool_use" and b.name in SEARCH_NAMES:
            inp = b.input or {}
            searches.append(str(inp.get("query") or inp.get("pattern") or ""))
        elif t == "tool_search_tool_result":
            c = b.content
            refs = getattr(c, "tool_references", None) or []
            found += [r.tool_name for r in refs]
        elif t == "tool_use" and picked is None:
            picked = b.name
    return picked, searches, found


def select(client: Any, strategy: Strategy, task: Task, *, ledger: Any = None, cache: bool = True) -> Selection:
    """One request; records the first client tool Claude calls (after any searches). Nothing is executed."""
    tools = strategy.tools()
    system: Any = SYSTEM
    if cache:   # cache the stable prefix (tools + system); deferred tools may not carry cache_control
        system = [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]
    req = dict(model=MODEL, max_tokens=1200, system=system, tools=tools, output_config={"effort": "low"},
               messages=[{"role": "user", "content": task.prompt}])
    t0 = time.perf_counter()
    msg = (ledger.call(client, pattern=f"discovery:{strategy.name}", label=task.id, **req) if ledger
           else client.messages.create(**req))
    picked, searches, found = parse_selection(msg)
    u = msg.usage
    return Selection(strategy.name, task.id, task.expected, picked, task.also_ok, searches, found,
                     u.input_tokens + (u.cache_read_input_tokens or 0) + (u.cache_creation_input_tokens or 0),
                     u.cache_read_input_tokens or 0, msg.stop_reason, round(time.perf_counter() - t0, 1))


def discovery_eval(client: Any, strategies: list[Strategy], tasks: list[Task] = TASKS, *,
                   ledger: Any = None) -> list[Selection]:
    return [select(client, s, t, ledger=ledger) for s in strategies for t in tasks]


def summarize(sel: list[Selection]) -> list[dict]:
    out = []
    for name in dict.fromkeys(s.strategy for s in sel):
        rows = [s for s in sel if s.strategy == name]
        out.append({"strategy": name, "accuracy": f"{sum(r.ok for r in rows)}/{len(rows)}",
                    "mean in_tok": round(statistics.mean(r.input_tokens for r in rows)),
                    "cached %": round(100 * sum(r.cache_read for r in rows) / max(1, sum(r.input_tokens for r in rows))),
                    "searches": sum(len(r.searches) for r in rows),
                    "mean s": round(statistics.mean(r.seconds for r in rows), 1),
                    "misses": ", ".join(f"{r.task}->{r.picked or 'none'}" for r in rows if not r.ok) or "-"})
    return out


def upfront_tokens(client: Any, tools: list[dict]) -> int:
    """count_tokens (free) of a one-word request with these tools, minus the same request without tools."""
    base = client.messages.count_tokens(model=MODEL, messages=[{"role": "user", "content": "hi"}]).input_tokens
    with_tools = client.messages.count_tokens(model=MODEL, tools=tools,
                                              messages=[{"role": "user", "content": "hi"}]).input_tokens
    return with_tools - base


# --------------------------------------------------------------------------- #
# 3. The same capability through four connections: per-call latency
# --------------------------------------------------------------------------- #
CALL = ("exposures_query", {"company_id": "DNMR", "group_by": "desk"})
CLI_ARGS = ["exposures", "DNMR", "--group-by", "desk"]


def _timed(fn: Callable[[], Any], n: int) -> dict:
    fn()                                     # warm-up (imports, connections)
    ms = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        ms.append((time.perf_counter() - t0) * 1000)
    return {"median_ms": round(statistics.median(ms), 3), "p95_ms": round(sorted(ms)[max(0, int(0.95 * n) - 1)], 3), "n": n}


def bench_direct(n: int = 200) -> dict:
    """A client tool: your process runs the handler. No serialization beyond what you choose."""
    _, args = CALL
    return _timed(lambda: json.dumps(ft.h_exposures(ft.ExposuresIn.model_validate(args)), default=str), n)


async def bench_mcp_memory(n: int = 100) -> dict:
    """MCP over the SDK's in-memory transport: the full protocol, no network."""
    import finance_server as fs
    from mcp.client import Client
    name, args = CALL
    async with Client(fs.build_server()) as c:
        await c.call_tool(name, args)
        ms = []
        for _ in range(n):
            t0 = time.perf_counter()
            await c.call_tool(name, args)
            ms.append((time.perf_counter() - t0) * 1000)
    return {"median_ms": round(statistics.median(ms), 3), "p95_ms": round(sorted(ms)[max(0, int(0.95 * n) - 1)], 3), "n": n}


def bench_mcp_http(n: int = 50) -> dict:
    """MCP over Streamable HTTP to a real localhost server (uvicorn): one POST per tools/call."""
    import finance_server as fs
    import mcp_wire as mw
    name, args = CALL
    with mw.HttpWire(app=fs.build_server().streamable_http_app(json_response=True)) as w:
        req = lambda: w.send(mw.request(1, "tools/call", {"name": name, "arguments": args}))
        return _timed(req, n)


def bench_cli(n: int = 10) -> dict:
    """A CLI: one process per call (interpreter start + imports + run)."""
    cmd = [sys.executable, str(HERE / "finance_cli.py"), *CLI_ARGS]
    return _timed(lambda: subprocess.run(cmd, capture_output=True, text=True, check=True), n)


# --------------------------------------------------------------------------- #
# 4. Controls each connection needs
# --------------------------------------------------------------------------- #
def bash_allowlist_hook(allowed: list[str], log: Optional[list] = None):
    """Agent SDK PreToolUse hook for Bash: allow only commands that start with an allowed prefix and contain
    no shell control characters. A CLI connection means the model holds a shell: this is the boundary."""
    bad = re.compile(r"[;&|`$<>\n]|\.\.")

    async def hook(inp, tool_use_id, ctx):
        if inp.get("tool_name") != "Bash":
            return {}
        cmd = str(inp.get("tool_input", {}).get("command", "")).strip()
        ok = any(cmd.startswith(p) for p in allowed) and not bad.search(cmd)
        if log is not None:
            log.append({"command": cmd[:120], "allowed": ok})
        if ok:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "Only the finance CLI may run here, as one plain "
                                       "command (no pipes, redirects or chaining)."}}
    return hook


def handoff_config(*, name: str, analyst_agent_id: str, analyst_version: int, model: str = MODEL) -> dict:
    """Agent-to-agent handoff on Managed Agents (beta managed-agents-2026-04-01): the coordinator may delegate
    only to one predefined, version-pinned agent; inline (unsaved) agents are off."""
    return {"name": name, "model": model,
            "multiagent": {"type": "multiagent_20261001",
                           "subagents": {"predefined_agents": [{"type": "agent", "id": analyst_agent_id,
                                                                "version": analyst_version}],
                                         "inline_agents": {"type": "disabled"}}}}


# --------------------------------------------------------------------------- #
# 5. The decision
# --------------------------------------------------------------------------- #
@dataclass
class Need:
    """One capability Project A must connect. Answer the questions; `recommend` gives the mechanism."""
    capability: str
    caller: str                  # "model" (Claude decides when) | "code" (your workflow decides)
    per_user_auth: bool = False  # acts as the signed-in user (OAuth, entitlements)
    writes: bool = False         # side effects
    reusers: int = 1             # how many hosts/agents/teams consume it
    needs_judgement: bool = False  # the callee must reason, plan, use its own tools
    long_running: bool = False   # minutes, or needs its own context and state
    latency_budget_ms: float = 1000
    in_sandbox_shell: bool = False  # the agent already has a shell and a vetted CLI exists


@dataclass
class Recommendation:
    capability: str
    mechanism: str
    reasons: list[str] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)

    def row(self) -> dict:
        return {"capability": self.capability, "mechanism": self.mechanism, "why": "; ".join(self.reasons),
                "controls": "; ".join(self.controls)}


def recommend(n: Need) -> Recommendation:
    r = Recommendation(n.capability, "")
    if n.needs_judgement or n.long_running:
        r.mechanism = "agent-to-agent handoff"
        r.reasons.append("the callee must reason with its own context, tools and state: that is an agent, not a tool")
        r.controls += ["pin the callee agent version", "least-privilege tools for the callee",
                       "shared sandbox/vault on Managed Agents: the callee inherits credentials, scope them",
                       "structured result contract back to the caller"]
        return r
    if n.caller == "code":
        r.mechanism = "direct API call (no model in the loop)"
        r.reasons.append("your code decides when to call it: a model-facing protocol adds latency and nothing else")
        r.controls += ["service credentials in the workflow, never in the prompt"]
        return r
    if n.per_user_auth or n.writes or n.reusers > 1:
        r.mechanism = "MCP server"
        if n.reusers > 1:
            r.reasons.append(f"{n.reusers} consumers: one contract, discovered at runtime, instead of N integrations")
        if n.per_user_auth:
            r.reasons.append("per-user OAuth, scopes and audience-bound tokens are specified by MCP authorization")
        if n.writes:
            r.reasons.append("writes need confirmation (MRTR/elicitation), idempotency and per-tool scopes")
        r.controls += ["OAuth 2.1 + per-tool scopes (M04.4)", "pin + drift checks for third-party servers (M04.3)",
                       "structured errors + idempotency (M04.1)"]
        return r
    if n.in_sandbox_shell:
        r.mechanism = "CLI in the agent's shell"
        r.reasons.append("read-only, single consumer, agent already has a shell: a vetted CLI costs no protocol work")
        r.controls += ["allowlist the command (PreToolUse hook / permissions)", "no secrets in the shell environment",
                       "read-only commands only"]
        return r
    r.mechanism = "client tool (direct, in your host)"
    r.reasons.append("single host, read-only, model-invoked: a function in your process is the least machinery")
    r.controls += ["tool contract + structured errors (M04.1)"]
    if n.latency_budget_ms < 50:
        r.reasons.append(f"latency budget {n.latency_budget_ms:.0f} ms rules out a network hop")
    return r


def write_memo(path: Path | str, *, recs: list[Recommendation], latency: dict, discovery: list[dict],
               upfront: dict, notes: list[str]) -> Path:
    """The M04 deliverable. Everything in it is measured in M0405 or decided by `recommend`."""
    L = ["# Project A: connection mechanism and discovery decision", "",
         "Produced by `M04/M0405_ConnectionDiscovery.ipynb`. Model `claude-haiku-5-5`, effort low.", "",
         "## Decisions", "", "| Capability | Mechanism | Why | Controls |", "|---|---|---|---|"]
    L += [f"| {r.capability} | **{r.mechanism}** | {'; '.join(r.reasons)} | {'; '.join(r.controls)} |" for r in recs]
    L += ["", "## Evidence: per-call latency of the same read (exposures by desk)", "",
          "| Connection | Median ms | p95 ms | n |", "|---|---|---|---|"]
    L += [f"| {k} | {v['median_ms']} | {v['p95_ms']} | {v['n']} |" for k, v in latency.items()]
    L += ["", "## Evidence: discovery strategy at estate scale", "",
          "| Catalog | Tool-definition tokens loaded up front |", "|---|---|"]
    L += [f"| {k} | {v:,} |" for k, v in upfront.items()]
    L += ["", "| Strategy | Accuracy | Mean input tokens | Searches | Misses |", "|---|---|---|---|---|"]
    L += [f"| {d['strategy']} | {d['accuracy']} | {d['mean in_tok']:,} | {d['searches']} | {d['misses']} |"
          for d in discovery]
    L += ["", "## Notes", ""] + [f"- {n}" for n in notes] + [""]
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(L))
    return p
