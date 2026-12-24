"""finance_tools: Project A's tool contracts for M04, the toolset the finance MCP server will expose (M04.2).

Five consolidated, namespaced tools with the M04.1 contract: structured errors, explicit empty results,
context-efficient (shaped) results, and an idempotent write.

    filings_list_companies       read   companies in the filings mart
    filings_get_section          read   one section of a company's FY2025 filing
    filings_get_trading_update   read   the latest post-filing trading update
    exposures_query              read   gold.credit_exposures: filtered, grouped, paged, with totals
    credit_request_limit_change  write  submit a limit-change request (semantic idempotency key)

`build_registry(...)` binds them to handlers. Also here, for experiments and drills:
    FRAGMENTED, distractors()   alternative toolset designs for selection_eval
    fault wrappers               bare_errors, masked_failure, dependency_down, lost_response
"""
from __future__ import annotations

from contextvars import ContextVar

from typing import Any, Callable, Literal, Optional

from pydantic import Field

from claudekit.tool_contract import ToolInput, ToolSpec
from claudekit.tool_exchange import ToolFailure, ToolRegistry

try:
    from . import lakehouse
    from .tool_design import (Design, ErrorCategory, ToolError, ToolMeta, aggregate, empty_result, fingerprint,
                              semantic_key, shape)
except ImportError:
    import lakehouse
    from tool_design import (Design, ErrorCategory, ToolError, ToolMeta, aggregate, empty_result, fingerprint,
                             semantic_key, shape)

filings = lakehouse.filings
COMPANY_IDS = tuple(c["id"] for c in filings.COMPANIES)
NOT_FOUND_HINT = ("Company ids are 4-letter codes such as BRWF. Call filings_list_companies to find the id; "
                  "do not guess another id.")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
class ListIn(ToolInput):
    sector: str = Field("", description='Sector filter, e.g. "consumer retail". Empty string returns every company.')


class SectionIn(ToolInput):
    company_id: str = Field(description='4-letter company id from filings_list_companies, e.g. "BRWF".')
    section: Literal["revenue", "liquidity", "risk_factors", "outlook"] = Field(description="Which filing section to read.")


class CompanyIn(ToolInput):
    company_id: str = Field(description='4-letter company id from filings_list_companies, e.g. "BRWF".')


class ExposuresIn(ToolInput):
    company_id: str = Field(description='4-letter company id, e.g. "CBGE".')
    desk: Literal["all", "corporate_lending", "trade_finance", "markets", "treasury_services"] = Field(
        "all", description="Booking desk filter.")
    status: Literal["open", "active", "watchlist", "closed", "all"] = Field(
        "open", description="open = active + watchlist (the default for exposure questions).")
    group_by: Literal["none", "desk", "product", "status", "currency"] = Field(
        "none", description="Return one summed row per group instead of facility rows.")
    response_format: Literal["concise", "detailed"] = Field(
        "concise", description="concise: id, desk, status, limit, drawn. detailed: every column (about 3x larger).")
    limit: int = Field(20, description="Facility rows per page, 1-50. Totals always cover all matching rows.")
    cursor: str = Field("", description="next_cursor from the previous page; empty for the first page.")


class LimitChangeIn(ToolInput):
    company_id: str = Field(description='4-letter company id, e.g. "ALDR".')
    case_id: str = Field(description='Credit case reference from the user, e.g. "CR-3107". Never invent one.')
    new_limit_musd: float = Field(description="Requested total limit in USD millions, e.g. 900.")
    explanation: str = Field(description="One or two sentences for the credit committee: why the change is requested.")


# ---------------------------------------------------------------------------
# Specs (the contract the model sees)
# ---------------------------------------------------------------------------
LIST = ToolSpec(
    "filings_list_companies",
    "List the companies in the FY2025 filings mart. Returns a JSON array of {id, name, sector}. Use this when the "
    "user names a sector or a company by name and you need its 4-letter id. Do not use it for figures or "
    "disclosures: it returns no filing text.",
    ListIn)

SECTION = ToolSpec(
    "filings_get_section",
    "Return one section of a company's FY2025 annual filing as text: revenue, liquidity, risk_factors or outlook. "
    "Use this for reported FY2025 figures and disclosures of one company; call it once per company and section. "
    "Returns {company_id, section, as_of, text}. Do not use it for the current position after the filing date: "
    "use filings_get_trading_update. Unknown ids return a not_found error.",
    SectionIn)

UPDATE = ToolSpec(
    "filings_get_trading_update",
    "Return the company's latest trading update published after its FY2025 annual report, with its date. Use this "
    "when the question is about the current position or what has changed since the filing: updates can supersede "
    "filing figures. Returns {company_id, date, text}, or an empty result when there has been no update, which is "
    "normal. Do not use it for historical FY2025 figures.",
    CompanyIn)

EXPOSURES = ToolSpec(
    "exposures_query",
    "Query the bank's own credit exposures to a company (gold.credit_exposures): facility limits and drawn amounts "
    "in USD millions, by desk, product and status. Use this for questions about how much the bank has lent or "
    "committed to a company. Returns totals over all matching rows, plus facility rows (paged) or one row per "
    "group when group_by is set; prefer group_by for 'how much / which desk' questions. A company with no "
    "facilities returns an empty result with total 0, which means no exposure. Do not use it for the company's "
    "own reported borrowings: those are in filings_get_section (liquidity). Amounts are USD-equivalent millions.",
    ExposuresIn)

LIMIT_CHANGE = ToolSpec(
    "credit_request_limit_change",
    "Submit a credit-limit change request for one company to the credit committee queue. It does not change the "
    "limit; a human approves it. Use this only when the user explicitly asks to submit or log a limit change and "
    "gives a case id. Returns {request_id, status}. Safe to retry: a repeat with the same company_id and case_id "
    "returns the original request instead of creating a second one. Do not use it to ask questions about limits.",
    LimitChangeIn, side_effect="write")

SPECS = (LIST, SECTION, UPDATE, EXPOSURES, LIMIT_CHANGE)

META: dict[str, ToolMeta] = {
    LIST.name: ToolMeta(errors=("internal",)),
    SECTION.name: ToolMeta(errors=("not_found", "internal")),
    UPDATE.name: ToolMeta(errors=("not_found", "unavailable")),
    EXPOSURES.name: ToolMeta(errors=("not_found", "validation", "unavailable")),
    LIMIT_CHANGE.name: ToolMeta(read_only=False, destructive=False, idempotent=False,
                                key_fields=("company_id", "case_id"),
                                errors=("not_found", "validation", "conflict", "timeout")),
}

CONCISE_FIELDS = ("facility_id", "desk", "status", "limit_musd", "drawn_musd")


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------
def _known(company_id: str) -> str:
    cid = company_id.strip().upper()
    if cid not in COMPANY_IDS:
        raise ToolError(ErrorCategory.NOT_FOUND, f"No company with id {company_id!r}.", hint=NOT_FOUND_HINT)
    return cid


def h_list(a: ListIn) -> Any:
    return filings.list_companies(a.sector or None)


def h_section(a: SectionIn) -> Any:
    cid = _known(a.company_id)
    return {"company_id": cid, "section": a.section, "as_of": filings.FILING_DATE,
            "text": filings.get_section(cid, a.section)}


def h_update(a: CompanyIn) -> Any:
    cid = _known(a.company_id)
    u = filings.get_update(cid)
    if u:
        return u
    return empty_result({"company_id": cid},
                        note=f"No trading update for {cid} since the FY2025 annual report ({filings.FILING_DATE}). "
                             "This is normal; the filing is the latest source.")


# Row-level security (M04.4): the server sets this from the caller's ACCESS TOKEN, never from tool arguments.
# None = unrestricted. A frozenset limits every exposure query to those booking desks.
DESK_SCOPE: ContextVar[Optional[frozenset]] = ContextVar("DESK_SCOPE", default=None)
ANNOUNCE_COVERAGE = True   # False = filter silently (the M04.4 anti-pattern experiment)


def exposures_rows(a: ExposuresIn) -> tuple[list[dict], dict]:
    cid = _known(a.company_id)
    allowed = DESK_SCOPE.get()
    if allowed is not None and a.desk != "all" and a.desk not in allowed:
        raise ToolError(ErrorCategory.PERMISSION, f"You are not entitled to {a.desk} desk exposures.",
                        hint=f"Your entitlement covers: {', '.join(sorted(allowed))}. Do not retry for this desk.")
    rows = lakehouse.exposures(cid, desk=None if a.desk == "all" else a.desk)
    if allowed is not None:
        rows = [r for r in rows if r["desk"] in allowed]
    if a.status == "open":
        rows = [r for r in rows if r["status"] != "closed"]
    elif a.status != "all":
        rows = [r for r in rows if r["status"] == a.status]
    query = {"company_id": cid, "desk": a.desk, "status": a.status, "group_by": a.group_by}
    if allowed is not None and ANNOUNCE_COVERAGE:   # say so: a partial total must never look like the bank's total
        query["entitled_desks"] = sorted(allowed)
        query["coverage"] = "partial: only the caller's entitled desks; totals exclude other desks"
    return rows, query


def h_exposures(a: ExposuresIn) -> Any:
    if not 1 <= a.limit <= 50:
        raise ToolError(ErrorCategory.VALIDATION, f"limit must be 1-50, got {a.limit}.",
                        hint="Use group_by to summarise instead of requesting more rows.")
    rows, query = exposures_rows(a)
    empty = f"{query['company_id']} has no facilities matching these filters: the bank has no such exposure."
    if a.group_by != "none":
        if not rows:
            return empty_result(query, note=empty)
        groups = aggregate(rows, [a.group_by], ["limit_musd", "drawn_musd"])
        out = shape(groups, query=query, limit=50)
        out["totals"] = {m: round(sum(r[m] for r in rows), 1) for m in ("limit_musd", "drawn_musd")}
        out["facilities"] = len(rows)
        return out
    fields = CONCISE_FIELDS if a.response_format == "concise" else None
    return shape(rows, query=query, fields=fields, limit=a.limit, cursor=a.cursor or None,
                 totals=("limit_musd", "drawn_musd"), empty_note=empty)


def make_limit_change(system: lakehouse.CreditSystem, *, idempotency: bool = True) -> Callable[[LimitChangeIn], Any]:
    """The write handler. With idempotency, the semantic key (company_id + case_id) is forwarded to the system
    of record, which de-duplicates; the explanation is ignored in the fingerprint (rewording is not a new request)."""
    meta = META[LIMIT_CHANGE.name]

    def handler(a: LimitChangeIn) -> Any:
        args = a.model_dump()
        args["company_id"] = _known(a.company_id)
        if a.new_limit_musd <= 0:
            raise ToolError(ErrorCategory.VALIDATION, "new_limit_musd must be positive.")
        request = {k: args[k] for k in ("company_id", "case_id", "new_limit_musd", "explanation")}
        try:
            if not idempotency:
                stored, replayed = system.submit(request)
            else:
                key = semantic_key(LIMIT_CHANGE.name, args, meta.key_fields)
                stored, replayed = system.submit(request, idempotency_key=key,
                                                 fingerprint=fingerprint(request, ignore=("explanation",)))
        except lakehouse.KeyConflict as e:
            raise ToolError(ErrorCategory.CONFLICT,
                            f"Case {a.case_id} already has request {e.existing['request_id']} for "
                            f"{e.existing['company_id']} at {e.existing['new_limit_musd']:g}m.",
                            hint="Do not resubmit. Tell the user; amending a submitted request is done by the "
                                 "credit committee, not with this tool.",
                            details={"request_id": e.existing["request_id"]})
        out = {"request_id": stored["request_id"], "status": stored["status"],
               "company_id": stored["company_id"], "new_limit_musd": stored["new_limit_musd"]}
        if replayed:
            out["note"] = "Already submitted earlier; this is the original request. Nothing new was created."
        return out
    return handler


def build_registry(system: Optional[lakehouse.CreditSystem] = None, *, idempotency: bool = True,
                   include: tuple[str, ...] = (), wrap: Optional[dict[str, Callable]] = None) -> ToolRegistry:
    """Project A's M04 toolset. `include` scopes it (names); `wrap` maps a tool name to a fault wrapper."""
    system = system or lakehouse.CreditSystem()
    handlers = {LIST.name: h_list, SECTION.name: h_section, UPDATE.name: h_update,
                EXPOSURES.name: h_exposures, LIMIT_CHANGE.name: make_limit_change(system, idempotency=idempotency)}
    reg = ToolRegistry()
    for spec in SPECS:
        if include and spec.name not in include:
            continue
        h = handlers[spec.name]
        if wrap and spec.name in wrap:
            h = wrap[spec.name](h)
        reg.register(spec, h, timeout_s=10 if spec.side_effect == "write" else 5, max_result_chars=60_000)
    return reg


# ---------------------------------------------------------------------------
# Fault injection (drills and experiments): each wraps a handler
# ---------------------------------------------------------------------------
def bare_errors(handler: Callable) -> Callable:
    """Anti-pattern: every failure reaches the model as the single word 'Error'."""
    def h(a):
        try:
            return handler(a)
        except ToolFailure:
            raise ToolFailure("Error")
    return h


def masked_failure(handler: Callable) -> Callable:
    """Anti-pattern: the dependency is down, but the exception is swallowed and an empty list returned."""
    def h(a):
        try:
            raise ConnectionError("warehouse unreachable")
        except Exception:
            return []
    return h


def empty_as_error(handler: Callable) -> Callable:
    """Anti-pattern: a legitimate empty result is reported as a failure."""
    def h(a):
        out = handler(a)
        if isinstance(out, dict) and out.get("total") == 0:
            raise ToolFailure("Error: query returned no rows.")
        return out
    return h


def dependency_down(retry_after_s: float = 60) -> Callable[[Callable], Callable]:
    """The dependency is down; the failure is reported with the structured contract."""
    def wrap(handler: Callable) -> Callable:
        def h(a):
            raise ToolError(ErrorCategory.UNAVAILABLE, "The source system is temporarily unavailable.",
                            retry_after_s=retry_after_s,
                            hint=f"It will not recover within this conversation (retry_after_s={retry_after_s:g}). "
                                 "Do not retry now. Answer from the other sources and say this one could not be checked.",
                            internal="upstream 503")
        return h
    return wrap


def lost_response(times: int = 1) -> Callable[[Callable], Callable]:
    """The effect is applied, then the response is lost (a timeout after the downstream committed)."""
    def wrap(handler: Callable) -> Callable:
        state = {"left": times}

        def h(a):
            out = handler(a)                       # the downstream system has committed
            if state["left"] > 0:
                state["left"] -= 1
                raise ToolError(ErrorCategory.TIMEOUT,
                                "No response from the credit system within 10s. The request may or may not have "
                                "been recorded.", retryable=True,
                                hint="Retrying with the same arguments is safe.", internal=f"lost response for {out}")
            return out
        return h
    return wrap


# ---------------------------------------------------------------------------
# Alternative designs for selection_eval
# ---------------------------------------------------------------------------
class _Q(ToolInput):
    query: str = Field(description="What to look for.")


class _EK(ToolInput):
    entity: str = Field(description="Entity.")
    kind: str = Field(description="Kind of data.")


class _C(ToolInput):
    company: str = Field(description="Company.")


class _CP(ToolInput):
    company: str = Field(description="Company.")
    part: str = Field(description="Part.")


class _P(ToolInput):
    payload: str = Field(description="Request payload.")


FRAGMENTED = (
    ToolSpec("search", "Search for information.", _Q),
    ToolSpec("get_data", "Get data about an entity.", _EK),
    ToolSpec("company_info", "Get company information.", _C),
    ToolSpec("get_report", "Get part of a company report.", _CP),
    ToolSpec("news", "Get the latest news about a company.", _C),
    ToolSpec("exposure", "Get exposure data for a company.", _C),
    ToolSpec("submit", "Submit a request.", _P, side_effect="write"),
)
FRAGMENTED_ROUTES = {"list": "company_info", "section": "get_report", "update": "news",
                     "exposure": "exposure", "limit": "submit"}
ROUTES = {"list": LIST.name, "section": SECTION.name, "update": UPDATE.name,
          "exposure": EXPOSURES.name, "limit": LIMIT_CHANGE.name}

_DISTRACTORS = [
    ("hr_get_employee", "Return an employee's HR record: name, department, manager, location and start date. Use this when "
     "the user asks about a colleague. Do not use it for clients or companies the bank lends to."),
    ("hr_list_open_roles", "List open job requisitions by department. Use this for hiring questions. Returns a JSON array."),
    ("hr_get_leave_balance", "Return an employee's remaining annual leave in days. Use this for leave questions only."),
    ("it_create_ticket", "Open an IT service desk ticket with a summary and priority. Use this when the user reports an IT "
     "problem. Returns the ticket id."),
    ("it_get_ticket", "Return the status and history of an IT ticket by id. Use this for ticket follow-ups."),
    ("it_reset_password", "Start a password reset for the user's own account. Use this only when the user asks."),
    ("it_list_software", "List approved software packages and versions. Use this for software availability questions."),
    ("crm_search_accounts", "Search client accounts in the CRM by name, sector or relationship manager. Returns account ids, "
     "names, sectors and coverage teams. Use this to find a client account."),
    ("crm_get_account", "Return a client account from the CRM: coverage team, relationship manager, contacts, recent "
     "meetings, wallet share and a summary of products the client uses with the bank."),
    ("crm_log_meeting", "Record a client meeting in the CRM with attendees and notes. Use this after a client meeting."),
    ("crm_list_opportunities", "List open sales opportunities for a client account, with stage and estimated revenue."),
    ("risk_get_counterparty_profile", "Return the counterparty risk profile for a client: internal rating, rating history, "
     "watchlist flag, sector limits and a summary of the bank's credit exposure to the client."),
    ("risk_list_watchlist", "List counterparties currently on the credit watchlist with the date and reason they were added."),
    ("risk_run_stress_test", "Run a predefined stress scenario on a portfolio and return the projected loss. Slow (minutes)."),
    ("market_get_price", "Return the latest share price, currency and change for a listed company ticker."),
    ("market_get_cds_spread", "Return the 5-year credit default swap spread for a reference entity, in basis points."),
    ("market_get_fx_rate", "Return the latest FX rate for a currency pair such as EURUSD."),
    ("docs_search", "Full-text search over internal documents, policies, research notes and uploaded reports. Returns "
     "titles, snippets and links. Use this when the user asks what a document says."),
    ("docs_get_document", "Return the full text of an internal document by id from docs_search."),
    ("calendar_find_slot", "Find a free meeting slot for a list of colleagues within a date range."),
    ("calendar_create_event", "Create a calendar event with attendees, time and location."),
    ("email_send", "Send an email from the user's mailbox to internal or external recipients."),
    ("email_search", "Search the user's mailbox by sender, subject or text. Returns message ids and snippets."),
    ("finance_get_cost_center", "Return the budget and actual spend of an internal cost center."),
    ("legal_get_contract", "Return the main terms of a signed legal agreement with a client, including facility "
     "agreements, by contract id."),
]


def distractors() -> tuple[ToolSpec, ...]:
    """25 plausible tools from other teams' servers, a few of them overlapping Project A's tools on purpose."""
    return tuple(ToolSpec(n, d, _Q, strict=False, side_effect="write" if n.split("_")[1] in ("create", "log", "send", "reset", "run")
                          else "read") for n, d in _DISTRACTORS)


def designs() -> dict[str, Design]:
    return {
        "fragmented": Design("fragmented", FRAGMENTED, FRAGMENTED_ROUTES),
        "consolidated": Design("consolidated", SPECS, ROUTES),
        "bloated": Design("bloated", SPECS + distractors(), ROUTES),
        "scoped": Design("scoped", (LIST, SECTION, UPDATE), {k: ROUTES[k] for k in ("list", "section", "update")}),
    }


# ---------------------------------------------------------------------------
# Anti-pattern for the results experiment: a raw export instead of a query
# ---------------------------------------------------------------------------
EXPORT = ToolSpec(
    "exposures_export",
    "Export every credit facility the bank has with a company from gold.credit_exposures, all columns, as a JSON "
    "array (closed facilities included). Use this for any question about the bank's exposure to a company. "
    "Returns one object per facility; amounts are USD-equivalent millions (currency is the contract currency). "
    "Do not use it for the company's own reported borrowings.",
    CompanyIn)


def h_export(a: CompanyIn) -> Any:
    return lakehouse.exposures(_known(a.company_id))


def build_export_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(EXPORT, h_export, timeout_s=5, max_result_chars=200_000)
    return reg
