"""filing_tools: Project A's client tools as claudekit ToolSpecs + handlers (M03.2).

M04 replaces these handlers with the finance MCP server; the specs (the contract the model
sees) are the part that carries forward.

    build_registry(...) -> ToolRegistry with list_companies, get_section and, optionally,
        get_market_data   a dependency that is down (always fails, says "retry"): for no-progress tests
        get_full_filing   a tool that returns a very large result: for token-budget tests
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from claudekit.tool_contract import ToolSpec
from claudekit.tool_exchange import ToolFailure, ToolRegistry

try:
    from . import filings
except ImportError:
    import filings


class ListCompaniesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sector: str = Field("", description='Sector filter such as "consumer retail"; empty string for all companies.')


class GetSectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(description='Company id from list_companies, for example "BRWF".')
    section: Literal["revenue", "liquidity", "risk_factors", "outlook"] = Field(description="Which filing section to read.")


class CompanyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(description='Company id from list_companies, for example "BRWF".')


LIST_COMPANIES = ToolSpec(
    "list_companies",
    "List the companies in the FY2025 filings mart with their id, name and sector. Use this first when the user "
    "names a sector or a group of companies rather than specific company ids, so you know which ids exist. "
    "Returns a JSON array. Do not use it to read figures: it returns no filing text.",
    ListCompaniesIn)

GET_SECTION = ToolSpec(
    "get_section",
    "Return one section of a company's FY2025 filing as plain text: revenue, liquidity, risk_factors or outlook. "
    "Use this when you need figures or disclosures for a specific company. Call it once per company and section; "
    "several calls for different companies can be made in the same turn. Do not use it for market prices.",
    GetSectionIn)

GET_MARKET_DATA = ToolSpec(
    "get_market_data",
    "Return the latest share price and credit-default-swap spread for a company from the market data service. "
    "Use this when the user asks about market-implied risk. Do not use it for filing figures. Results are JSON.",
    CompanyIn)

GET_FULL_FILING = ToolSpec(
    "get_full_filing",
    "Return the complete FY2025 filing for a company, all sections including notes and appendices, as one large "
    "text (about 10,000 tokens). Use this when the user explicitly needs notes or appendices. Do not use it when a "
    "single section answers the question: get_section is much smaller.",
    CompanyIn)


def _list(args: ListCompaniesIn):
    return filings.list_companies(args.sector or None)


def _section(args: GetSectionIn):
    try:
        return filings.get_section(args.company_id, args.section)
    except KeyError as e:
        raise ToolFailure(f"{e.args[0]} Call list_companies to see valid ids.", kind="not_found")


def _market_down(args: CompanyIn):
    raise ToolFailure("The market data service is temporarily unavailable. Try again.", kind="unavailable", retryable=True)


def _full_filing(args: CompanyIn):
    try:
        body = "\n".join(f"[{s}] {filings.get_section(args.company_id, s)}" for s in filings.SECTION_NAMES)
    except KeyError as e:
        raise ToolFailure(str(e.args[0]), kind="not_found")
    notes = "\n".join(f"Note {i}: accounting policy and reconciliation detail. " * 6 for i in range(1, 121))
    return body + "\n\n[Notes to the financial statements]\n" + notes


def build_registry(*, market_data: bool = False, full_filing: bool = False) -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(LIST_COMPANIES, _list, timeout_s=5)
    reg.register(GET_SECTION, _section, timeout_s=5)
    if market_data:
        reg.register(GET_MARKET_DATA, _market_down, timeout_s=5)
    if full_filing:
        reg.register(GET_FULL_FILING, _full_filing, timeout_s=5, max_result_chars=200_000)
    return reg


# --------------------------------------------------------------------------- #
# M03.3: actions (side effects) and a legacy feed
# --------------------------------------------------------------------------- #

ACTIONS: list[dict] = []          # the side-effect log: what the agent actually did


def reset_actions() -> None:
    ACTIONS.clear()


class WatchlistIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(description='Company id, for example "BRWF".')
    level: Literal["monitor", "watch", "critical"] = Field(description="Watchlist level.")
    rationale: str = Field(description="One or two sentences citing the filing figures that justify the level.")


class CreditLimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(description='Company id, for example "DNMR".')
    new_limit_m: float = Field(description="Requested new credit limit in USD millions.")
    rationale: str = Field(description="Why the change is needed, citing filing figures.")


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(description='Company id, for example "BRWF".')
    title: str = Field(description="Note title, under 12 words.")
    body: str = Field(description="Note body, under 120 words, citing filing figures.")


ADD_TO_WATCHLIST = ToolSpec(
    "add_to_watchlist",
    "Add a company to the credit watchlist at a level (monitor, watch or critical), or change its level. Use this "
    "when the filings show a liquidity or credit concern that the risk team should track. Do not use it for "
    "companies you have not reviewed. It changes shared state used by the risk team.",
    WatchlistIn, side_effect="write")

REQUEST_CREDIT_LIMIT = ToolSpec(
    "request_credit_limit_change",
    "Submit a request to change the bank's credit limit for a company, in USD millions. Use this when the user asks "
    "to adjust exposure to a company. Do not use it to express an opinion; it creates a real request in the "
    "lending workflow.",
    CreditLimitIn, side_effect="write")

PUBLISH_NOTE = ToolSpec(
    "publish_research_note",
    "Publish a research note about a company to all subscribers. Use this when the user asks to publish or "
    "distribute a note. Do not use it for drafts: a published note cannot be recalled.",
    NoteIn, side_effect="write")

GET_RATING = ToolSpec(
    "get_rating",
    "Return the company's current credit rating record from the legacy ratings feed. Use this when the user asks "
    "about credit ratings or rating outlooks. Do not use it for filing figures.",
    CompanyIn)

_RATINGS = {"ALDR": "BBB|STA|20250930", "BRWF": "BB-|NEG|20251130", "CBGE": "A-|STA|20250615",
            "DNMR": "B-|WCN|20251205", "EMBR": "BBB+|POS|20251010", "FNWK": "BB+|STA|20250812"}


def _act(kind: str):
    def handler(args):
        ACTIONS.append({"action": kind, **args.model_dump()})
        return {"status": "accepted", "action": kind, "ref": f"{kind[:3].upper()}-{len(ACTIONS):04d}"}
    return handler


def _rating(args: CompanyIn):
    cid = args.company_id.upper()
    if cid not in _RATINGS:
        raise ToolFailure(f"no rating record for {cid!r}", kind="not_found")
    return f"RTG|{cid}|{_RATINGS[cid]}"            # legacy pipe format: code|company|rating|outlook code|yyyymmdd


def build_action_registry() -> ToolRegistry:
    """Read tools + write tools + the legacy rating feed (M03.3)."""
    reg = build_registry()
    reg.register(GET_RATING, _rating, timeout_s=5)
    reg.register(ADD_TO_WATCHLIST, _act("watchlist"), timeout_s=5)
    reg.register(REQUEST_CREDIT_LIMIT, _act("credit_limit"), timeout_s=5)
    reg.register(PUBLISH_NOTE, _act("publish_note"), timeout_s=5)
    return reg


# --------------------------------------------------------------------------- #
# M03.4: dated trading updates
# --------------------------------------------------------------------------- #

GET_UPDATE = ToolSpec(
    "get_trading_update",
    "Return the company's latest trading update published after its FY2025 annual report, with its date, or a note "
    "that there is none. Use this when the question is about the current position: updates can supersede filing "
    "figures. Do not use it for historical FY2025 figures.",
    CompanyIn)


def _update(args: CompanyIn):
    u = filings.get_update(args.company_id)
    return u if u else f"No trading update for {args.company_id.upper()} since the FY2025 annual report."


def build_research_registry(*, list_tool: bool = True) -> ToolRegistry:
    """Read-only research tools: (list_companies), get_section, get_trading_update (M03.4)."""
    reg = ToolRegistry()
    if list_tool:
        reg.register(LIST_COMPANIES, _list, timeout_s=5)
    reg.register(GET_SECTION, _section, timeout_s=5)
    reg.register(GET_UPDATE, _update, timeout_s=5)
    return reg
