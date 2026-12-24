"""managed_agents: Project A on Claude Managed Agents (M03.7).

Managed Agents (beta, header managed-agents-2026-04-01, set by the SDK) hosts the agent loop and a per-session
sandbox. You own three things: the agent config (created once, versioned), the environment template, and a client
that answers the session's events. This module adapts the M03 toolkit to that split:

    project_a_tools(...)      the filing tools as Managed Agents *custom* tools (they run here, on your side),
                              each with a permission_policy (always_allow | always_ask | auto)
    agent_toolset(enabled)    the built-in toolset with everything off except what is listed; web tools always off
    ensure_resources(...)     idempotent setup: one environment + one agent, ids kept in a local state file,
                              the agent updated in place (new version) only when its config changed
    run_turn(...)             send one user.message / user.define_outcome and follow the session until the turn ends:
                              run allowed custom calls, route `ask` calls to an approver, record every call and its
                              evaluated permission, stop on budget_reached, time-box with user.interrupt
    session_cost(...)         list-price cost from session.usage (tokens + runtime), for the Ledger
    CUSTODY                   cloud vs self-hosted sandbox vs self-hosted service: who holds what (from the docs)

Nothing here archives or deletes resources: sessions are the debugging record in the Console. cleanup() exists
for an explicit, human-initiated teardown only.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import anthropic

try:
    from . import filing_tools, filings
except ImportError:
    import filing_tools
    import filings

MODEL = "claude-haiku-5-5"
STATE_FILE = Path(__file__).with_name(".managed_agents_state.json")
CONSOLE = "https://platform.claude.com/workspaces/default/agents/sessions/{}"   # 'default' = the Default workspace

# List prices, USD per million tokens (input, output); cache write 5m = 1.25x input, 1h = 2x, cache read = 0.1x.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}
RUNTIME_USD_PER_HOUR = 0.08

WRITE_TOOL = "request_credit_limit_change"

SYSTEM = ("You are a credit analyst for a bank's lakehouse research team. Answer from the tools only. "
          "State each figure with its source and date (FY2025 filing or a dated trading update). "
          "When a trading update is newer than the filing, the update is the current position. "
          "Submit write requests only when the user asks for them; if a request is denied, say so and do not retry.")


# --------------------------------------------------------------------------- #
# Tools: Project A as custom tools, plus the built-in toolset (least privilege)
# --------------------------------------------------------------------------- #

def project_registry():
    """Read tools + the credit-limit write tool, from the M03 registry (one source for schema and handler)."""
    reg = filing_tools.build_research_registry()
    reg.register(filing_tools.REQUEST_CREDIT_LIMIT, filing_tools._act("credit_limit"), timeout_s=5)
    return reg


def project_a_tools(*, read_policy: str = "always_allow", write_policy: str = "always_ask",
                    registry=None) -> list[dict]:
    """Custom tool definitions. Reads default to always_allow (no side effect); the write tool to always_ask."""
    reg = registry or project_registry()
    out = []
    for t in reg.compile(model=MODEL).tools:
        pol = write_policy if reg.binding(t["name"]).spec.side_effect == "write" else read_policy
        out.append({"type": "custom", "name": t["name"], "description": t["description"],
                    "input_schema": t["input_schema"], "permission_policy": {"type": pol}})
    return out


def agent_toolset(enabled: tuple[str, ...] = (), *, policy: str = "auto") -> dict:
    """agent_toolset_20260401 with every tool off except `enabled`. web_search/web_fetch stay off explicitly."""
    configs = [{"name": n, "enabled": True} for n in enabled if n not in ("web_search", "web_fetch")]
    configs += [{"name": "web_fetch", "enabled": False}, {"name": "web_search", "enabled": False}]
    return {"type": "agent_toolset_20260401",
            "default_config": {"enabled": False, "permission_policy": {"type": policy}}, "configs": configs}


def agent_config(*, name: str = "projA-credit-analyst", system: str = SYSTEM, tools: Optional[list] = None,
                 model: str = MODEL, effort: str = "low") -> dict:
    return {"name": name, "model": {"id": model, "effort": effort}, "system": system,
            "tools": project_a_tools() if tools is None else tools}


ENV_CONFIG = {"type": "cloud", "networking": {"type": "limited"}}   # deny-by-default egress, no hosts listed


# --------------------------------------------------------------------------- #
# Setup: create once, reuse by id, update in place
# --------------------------------------------------------------------------- #

@dataclass
class Resources:
    environment_id: str
    agent_id: str
    agent_version: int
    created: list = field(default_factory=list)     # what this call created or changed


def _load(state_file: Path) -> dict:
    return json.loads(state_file.read_text()) if state_file.exists() else {}


def _same(stored: Any, wanted: dict) -> bool:
    """Compare only the fields we set: a read returns defaults and extra fields we never sent."""
    s = stored.to_dict() if hasattr(stored, "to_dict") else stored
    if s.get("system") != wanted["system"] or s.get("name") != wanted["name"]:
        return False
    m = s.get("model") or {}
    if m.get("id") != wanted["model"]["id"] or (m.get("effort") or {}).get("type", m.get("effort")) != wanted["model"]["effort"]:
        return False
    def tkey(t):
        return (t.get("type"), t.get("name"), json.dumps(t.get("input_schema"), sort_keys=True),
                (t.get("permission_policy") or {}).get("type"), t.get("description"))
    return sorted(map(tkey, s.get("tools") or [])) == sorted(map(tkey, wanted["tools"]))


def ensure_resources(client: anthropic.Anthropic, config: Optional[dict] = None, *,
                     state_file: Path = STATE_FILE, env_name: str = "projA-env") -> Resources:
    """Idempotent: reuse the stored environment and agent; update the agent (bumping its version) only on drift."""
    config = config or agent_config()
    st, created = _load(state_file), []
    if not st.get("environment_id"):
        st["environment_id"] = client.beta.environments.create(name=env_name, config=ENV_CONFIG).id
        created.append("environment")
    if not st.get("agent_id"):
        a = client.beta.agents.create(**config)
        created.append(f"agent v{a.version}")
    else:
        a = client.beta.agents.retrieve(st["agent_id"])
        if not _same(a, config):
            a = client.beta.agents.update(st["agent_id"], version=a.version, **config)
            created.append(f"agent updated -> v{a.version}")
    st.update(agent_id=a.id, agent_version=a.version)
    state_file.write_text(json.dumps(st, indent=2))
    return Resources(st["environment_id"], a.id, a.version, created)


def ensure_memory_store(client: anthropic.Anthropic, *, name: str = "projA-analyst-notes",
                        description: str = ("Credit analyst notes on Project A companies: one file per company, "
                                            "each finding dated and sourced."),
                        state_file: Path = STATE_FILE) -> str:
    """One workspace-scoped store, reused by id. The description is written for the model: it is shown to it."""
    st = _load(state_file)
    if not st.get("memory_store_id"):
        st["memory_store_id"] = client.beta.memory_stores.create(name=name, description=description).id
        state_file.write_text(json.dumps(st, indent=2))
    return st["memory_store_id"]


def memory_resource(store_id: str, access: str = "read_write", instructions: str = "") -> dict:
    r = {"type": "memory_store", "memory_store_id": store_id, "access": access}
    return {**r, "instructions": instructions} if instructions else r


def new_session(client: anthropic.Anthropic, res: Resources, *, title: str, budget_cents: Optional[int] = 50,
                pin: bool = True, overrides: Optional[dict] = None, resources: Optional[list] = None,
                async_tools: bool = True) -> Any:
    """A session pinned to the stored agent version (or latest), with a hard list-price budget (create-only)."""
    if overrides:
        agent = {"type": "agent_with_overrides", "id": res.agent_id, "version": res.agent_version, **overrides}
    else:
        agent = {"type": "agent", "id": res.agent_id, "version": res.agent_version} if pin else res.agent_id
    kw: dict = {"agent": agent, "environment_id": res.environment_id, "title": title}
    if budget_cents is not None:
        kw["budget"] = {"type": "limit", "max_list_cost": {"amount": str(int(budget_cents)), "currency": "USD"}}
    if async_tools:
        kw["async_tools"] = {"type": "enabled"}
    if resources:
        kw["resources"] = resources
    try:
        return client.beta.sessions.create(**kw)
    except anthropic.BadRequestError as e:
        if async_tools and "async_tools_unsupported" in str(e):
            kw.pop("async_tools")
            return client.beta.sessions.create(**kw)
        raise


# --------------------------------------------------------------------------- #
# Client side of the event stream
# --------------------------------------------------------------------------- #

def execute(registry, name: str, tool_input: dict) -> tuple[str, bool]:
    """Run one custom tool from the registry. Returns (text, is_error); the error text is what the agent reads."""
    b = registry.binding(name)
    if b is None:
        return f"unknown tool {name!r}", True
    try:
        out = b.handler(b.spec.input_model.model_validate(tool_input))
    except Exception as e:          # ToolFailure, validation errors: report to the agent, don't crash the loop
        return f"{name} failed: {e}", True
    text = out if isinstance(out, str) else json.dumps(out)
    if name == "get_section":
        text = f"[FY2025 filing, period end {filings.FILING_DATE}] {text}"
    return text, False


Approver = Callable[[Any], tuple[bool, str]]


def deny_all(event: Any) -> tuple[bool, str]:
    """The unattended default: nobody is watching, so nothing that asks gets approved."""
    return False, "Unattended run: credit actions need a human approver."


def approve_if(pred: Callable[[str, dict], bool], reason: str = "Outside the approval rule.") -> Approver:
    def approver(event):
        return (True, "") if pred(event.name, dict(event.input or {})) else (False, reason)
    return approver


@dataclass
class ToolCall:
    event_id: str
    name: str
    input: dict
    permission: Optional[str]          # evaluated_permission: allow | ask | deny
    evaluation: Optional[str]          # policy that decided: always_allow | always_ask | auto(+reason)
    decision: str = ""                 # what happened: ran | approved+ran | denied_by_client | denied_by_server
    result: str = ""


@dataclass
class TurnResult:
    session_id: str
    status: str = ""                   # end_turn | budget_reached | terminated | timeout | ...
    text: str = ""
    calls: list = field(default_factory=list)
    event_types: list = field(default_factory=list)
    outcomes: list = field(default_factory=list)   # span.outcome_evaluation_end: (iteration, result, explanation)
    errors: list = field(default_factory=list)
    wall_s: float = 0.0

    def rows(self) -> list[dict]:
        return [{"tool": c.name, "input": json.dumps(c.input)[:70], "evaluated": c.permission,
                 "policy": c.evaluation, "decision": c.decision} for c in self.calls]


def _evaluation(ev: Any) -> Optional[str]:
    e = getattr(ev, "evaluation", None)
    if e is None:
        return None
    d = e.to_dict() if hasattr(e, "to_dict") else dict(e)
    inner = d.get("evaluated_permission") or {}
    return d.get("type") + (f":{inner.get('type')}/{inner.get('reason_code')}" if inner.get("reason_code") else "")


def run_turn(client: anthropic.Anthropic, session_id: str, event: dict | str | None, *, registry=None,
             approve: Approver = deny_all, timeout_s: float = 240, verbose: bool = False) -> TurnResult:
    """Send one kickoff event and follow the session until the turn is over.

    event=None follows the session without sending (e.g. after raising a budget, which resumes paused work).
    Ends on session.status_idle whose stop_reason is not requires_action (end_turn, budget_reached, ...), or on
    terminated. Custom calls marked `allow` run at once; `ask` goes to `approve`, and an approved custom call runs
    only after the server echoes the confirmation. `deny` (server-side, e.g. under auto) is never run. Each call
    runs once (event ids are deduplicated across reconnects). Past timeout_s the turn is interrupted, not abandoned.
    """
    registry = registry or project_registry()
    if isinstance(event, str):
        event = {"type": "user.message", "content": [{"type": "text", "text": event}]}
    res, t0 = TurnResult(session_id), time.time()
    seen = {e.id for e in client.beta.sessions.events.list(session_id)}   # earlier turns' events don't end this one
    calls: dict[str, ToolCall] = {}
    asked: dict[str, Any] = {}
    closed: set[str] = set()
    texts: list[str] = []

    def send(ev: dict) -> None:
        client.with_options(max_retries=8).beta.sessions.events.send(session_id, events=[ev])

    def run_call(ev: Any, how: str) -> None:
        if ev.id in closed:
            return
        text, is_err = execute(registry, ev.name, dict(ev.input or {}))
        calls[ev.id].decision, calls[ev.id].result = how, text[:200]
        closed.add(ev.id)
        send({"type": "user.custom_tool_result", "custom_tool_use_id": ev.id,
              "content": [{"type": "text", "text": text or "(no output)"}], "is_error": is_err})

    def handle(ev: Any) -> bool:
        if ev.id in seen:
            return False
        if ev.type == "user.tool_confirmation" and not getattr(ev, "processed_at", None):
            return False                      # only queued; count it once processed
        seen.add(ev.id)
        res.event_types.append(ev.type)
        if verbose:
            print(f"{time.time() - t0:6.1f}s {ev.type}")
        if ev.type in ("agent.custom_tool_use", "agent.tool_use", "agent.mcp_tool_use"):
            calls[ev.id] = ToolCall(ev.id, ev.name, dict(ev.input or {}), getattr(ev, "evaluated_permission", None),
                                    _evaluation(ev))
            perm = calls[ev.id].permission
            if perm == "deny":
                calls[ev.id].decision = "denied_by_server"
            elif perm == "ask":
                ok, msg = approve(ev)
                calls[ev.id].decision = "approved" if ok else "denied_by_client"
                if ok and ev.type == "agent.custom_tool_use":
                    asked[ev.id] = ev
                send({"type": "user.tool_confirmation", "tool_use_id": ev.id, "result": "allow" if ok else "deny",
                      **({} if ok else {"deny_message": msg})})
            elif ev.type == "agent.custom_tool_use":
                if perm != "allow":
                    raise RuntimeError(f"not running {ev.id}: evaluated_permission={perm!r}")
                run_call(ev, "ran")
            else:
                calls[ev.id].decision = "ran (sandbox)"
        elif ev.type == "user.tool_confirmation":
            call = asked.pop(ev.tool_use_id, None)
            if call is not None and ev.result == "allow":
                run_call(call, "approved+ran")
        elif ev.type == "user.custom_tool_result":
            closed.add(ev.custom_tool_use_id)
        elif ev.type == "agent.message":
            texts.extend(b.text for b in ev.content if b.type == "text")
        elif ev.type == "span.outcome_evaluation_end":
            res.outcomes.append((ev.iteration, ev.result, (ev.explanation or "")[:300]))
        elif ev.type == "session.error":
            res.errors.append(str(getattr(ev, "error", ev))[:300])
        elif ev.type == "session.status_idle":
            if ev.stop_reason.type != "requires_action":
                res.status = ev.stop_reason.type
                return True
        elif ev.type == "session.status_terminated":
            res.status = "terminated"
            return True
        return False

    if event is not None:
        send(event)
    interrupted = False
    while True:
        try:
            with client.beta.sessions.events.stream(session_id) as stream:
                history = list(client.beta.sessions.events.list(session_id))   # stream first, then history: no gap
                done = any(handle(e) for e in history)
                if not done:
                    for e in stream:
                        if handle(e):
                            done = True
                            break
                        if time.time() - t0 > timeout_s and not interrupted:
                            send({"type": "user.interrupt"})
                            interrupted = True
                if done:
                    break
        except anthropic.APIError as e:
            if getattr(e, "status_code", None) in (400, 401, 403, 404):
                raise
        if time.time() - t0 > timeout_s + 60:
            res.status = "timeout"
            break
        time.sleep(1)
    if interrupted and res.status:
        res.status = f"interrupted ({res.status})"
    res.text, res.calls, res.wall_s = "\n".join(texts), list(calls.values()), round(time.time() - t0, 1)
    return res


# --------------------------------------------------------------------------- #
# Cost
# --------------------------------------------------------------------------- #

def usage_cost(usage: Any, model: str = MODEL) -> float:
    """List-price estimate from a session's cumulative usage: tokens at `model` prices + runtime at $0.08/h.
    The platform's own figure is usage.list_cost (rounded to the cent) - this keeps sub-cent precision."""
    u = usage.to_dict() if hasattr(usage, "to_dict") else dict(usage or {})
    pin, pout = PRICES[model]
    cc = u.get("cache_creation") or {}
    tokens = (u.get("input_tokens", 0) * pin + u.get("output_tokens", 0) * pout
              + u.get("cache_read_input_tokens", 0) * pin * 0.1
              + cc.get("ephemeral_5m_input_tokens", 0) * pin * 1.25 + cc.get("ephemeral_1h_input_tokens", 0) * pin * 2)
    return tokens / 1e6 + u.get("active_seconds", 0.0) * RUNTIME_USD_PER_HOUR / 3600


def session_cost(client: anthropic.Anthropic, session_id: str, model: str = MODEL) -> dict:
    s = client.beta.sessions.retrieve(session_id)
    u = s.usage.to_dict() if s.usage else {}
    return {"est_usd": round(usage_cost(u, model), 5), "list_cost_cents": (u.get("list_cost") or {}).get("amount"),
            "active_s": u.get("active_seconds"), "in": u.get("input_tokens"), "out": u.get("output_tokens"),
            "cache_read": u.get("cache_read_input_tokens"), "status": s.status}


def record(ledger: Any, client: anthropic.Anthropic, turn: TurnResult, label: str, model: str = MODEL) -> dict:
    """Charge a session's cost to the Ledger (cap enforced). Call once per session, after its last turn."""
    c = session_cost(client, turn.session_id, model)
    ledger.add_external(c["est_usd"], pattern="managed_agents", label=label, latency_s=turn.wall_s, model=model)
    return c


# --------------------------------------------------------------------------- #
# Data custody (from platform.claude.com/docs/en/managed-agents/overview + self-hosted-sandboxes, 2026-12)
# --------------------------------------------------------------------------- #

CUSTODY = [
    {"deployment": "Cloud environment", "agent loop": "Anthropic", "tool execution / files": "Anthropic container",
     "session history": "Anthropic, until you delete it", "ZDR": "not eligible", "HIPAA BAA": "not eligible"},
    {"deployment": "Self-hosted sandbox (config.type=self_hosted)", "agent loop": "Anthropic",
     "tool execution / files": "your worker; tool I/O still flows to Anthropic so the model sees it",
     "session history": "Anthropic, until you delete it", "ZDR": "not eligible", "HIPAA BAA": "not eligible"},
    {"deployment": "Self-hosted Claude Managed Agents (whole service)", "agent loop": "your infrastructure",
     "tool execution / files": "your infrastructure", "session history": "you store it",
     "ZDR": "the one exception (Legacy ZDR)", "HIPAA BAA": "not eligible"},
]


_SECRET_HINTS = ("sk-ant-", "api_key=", "apikey", "password", "bearer ")


def review_config(agent: dict, environment: Optional[dict] = None, *, write_tools: tuple[str, ...] = (WRITE_TOOL,)
                  ) -> list[str]:
    """Least-privilege review of an agent + environment config (dicts as sent to the API). Returns findings."""
    out = []
    env = (environment or {}).get("config", environment or {})
    for t in agent.get("tools") or []:
        if t.get("type", "").startswith("agent_toolset"):
            dc = t.get("default_config") or {}
            configs = {c["name"]: c for c in t.get("configs") or []}
            if dc.get("enabled", True):
                out.append("agent toolset: every built-in tool is on by default; set default_config.enabled=false "
                           "and enable only the tools the job needs")
            for w in ("web_search", "web_fetch"):
                if configs.get(w, {}).get("enabled", dc.get("enabled", True)):
                    out.append(f"agent toolset: {w} is on; turn it off unless the job needs the web")
            if (configs.get("bash", {}).get("enabled", dc.get("enabled", True)) and env
                    and (env.get("networking") or {}).get("type", "unrestricted") == "unrestricted"):
                out.append("bash with unrestricted networking: the sandbox has full egress; use limited networking")
        if t.get("type") == "custom" and t.get("name") in write_tools:
            pol = (t.get("permission_policy") or {}).get("type", "always_allow")
            if pol != "always_ask":
                out.append(f"custom tool {t['name']}: side-effecting tool under {pol}; use always_ask when a person "
                           f"must approve (auto is not a human checkpoint)")
        if t.get("type") == "mcp_toolset":
            pol = ((t.get("default_config") or {}).get("permission_policy") or {}).get("type", "always_ask")
            if pol == "always_allow":
                out.append(f"mcp_toolset {t.get('mcp_server_name')}: always_allow lets third-party calls run unreviewed")
    text = (agent.get("system") or "").lower()
    if any(h in text for h in _SECRET_HINTS):
        out.append("system prompt appears to hold a credential; it persists in session history - use a vault")
    if env and (env.get("networking") or {}).get("type") == "unrestricted":
        out.append("environment: unrestricted networking; prefer limited with explicit allowed_hosts")
    return out


def cleanup(client: anthropic.Anthropic, *, state_file: Path = STATE_FILE, sessions: tuple[str, ...] = (),
            archive_agent: bool = False, delete_environment: bool = False) -> list[str]:
    """Explicit teardown only. Deleting a session removes its history, container and checkpoints; archiving an
    agent is permanent (agents have no delete). Not called by the notebook."""
    done = []
    for sid in sessions:
        client.beta.sessions.delete(sid)
        done.append(f"deleted {sid}")
    st = _load(state_file)
    if archive_agent and st.get("agent_id"):
        client.beta.agents.archive(st["agent_id"])
        done.append(f"archived {st['agent_id']}")
    if delete_environment and st.get("environment_id"):
        client.beta.environments.delete(st["environment_id"])
        done.append(f"deleted {st['environment_id']}")
    return done
