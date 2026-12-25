"""MCP server with the tools. Any MCP client can use it, not only the Asset1 application.

    python server.py        (stdio)
"""
from typing import Annotated, Any, Callable, Literal, Optional

import mcp_types as mt
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from connectors import ConnectorError
from tools import ToolProblem, Tools

Companies = Annotated[Optional[list[str]], Field(description="Company ids from find_company. Leave out for all companies.")]
Years = Annotated[Optional[list[int]], Field(description="Fiscal years, for example [2025]. Leave out for the latest year.")]

def build_server(tools: Optional[Tools] = None) -> MCPServer:
    t = tools or Tools()
    year = t.ont.reference_date.year
    # The choices come from the ontology and the metadata: a new ratio or fact appears here without a change of code.
    Ratio = Literal[tuple(t.ont.ratios)]
    Fact = Literal[tuple(sorted(t.fact_ids(internal=False)))]
    Item = Literal[tuple(sorted(t.fact_ids(internal=True)))]
    with_due = {k: ", ".join(sorted(f for f in t.fact_ids(k) if "due" in t.data.describe(f))) for k in (False, True)}
    Due = {k: Annotated[Optional[int], Field(description=f"Only for {v}: year in which it must be repaid. This year = {year}.")]
           for k, v in with_due.items()}
    DueReport, DueBank = Due[False], Due[True]
    app = MCPServer("asset1-finance", version="0.1.0",
                    instructions=f"Read-only financial data. External = annual reports, internal = our bank. This year = {year}.")
    read_only = mt.ToolAnnotations(read_only_hint=True, open_world_hint=False)

    def run(fn: Callable[..., dict], *args: Any) -> dict[str, Any]:
        try:
            return fn(*args)
        except (ToolProblem, ConnectorError) as e:      # expected problems: Claude reads the message
            raise ToolError(str(e)) from None

    @app.tool(annotations=read_only)
    def find_company(name: Annotated[str, Field(description="Company name as the analyst wrote it.")]) -> dict[str, Any]:
        """Find the id of a company. Use this first when the question names a company. Says if the name is unclear or unknown."""
        return run(t.find_company, name)

    @app.tool(annotations=read_only)
    def explain_term(term: Annotated[str, Field(description="A banking term, for example 'quick ratio' or 'loan from us'.")]) -> dict[str, Any]:
        """Give the definition of a banking term, its formula and unit, and whether its data is external or internal."""
        return run(t.explain_term, term)

    @app.tool(annotations=read_only)
    def calculate_ratio(ratio: Ratio, company_ids: Companies = None, fiscal_years: Years = None) -> dict[str, Any]:
        """Calculate a ratio that the bank has defined, from the annual reports. Returns the value, the formula, the figures used and
        their sources, or the reason why it can't be calculated. For anything the bank has not defined, use calculate."""
        return run(t.calculate_ratio, ratio, company_ids, fiscal_years)

    @app.tool(annotations=read_only)
    def calculate(name: Annotated[str, Field(description="Short name of what is calculated.")],
                  formula: Annotated[str, Field(description=f"Uses + - * / ( ), numbers and reported figures: {', '.join(t.ont.figures)}. "
                                                            "previous(x) = the same figure one year earlier.")],
                  company_ids: Companies = None, fiscal_years: Years = None) -> dict[str, Any]:
        """Calculate anything else: a formula of reported figures for each company and year, for example trade_receivables / revenue * 365,
        or a formula of numbers that other tools returned, for example a sum or a share. Use this for every calculation."""
        return run(t.calculate, name, formula, company_ids, fiscal_years)

    @app.tool(annotations=read_only)
    def get_company_facts(fact: Fact, company_ids: Companies = None, fiscal_years: Years = None, due_year: DueReport = None) -> dict[str, Any]:
        """Get figures and facts that companies state in their annual reports (EXTERNAL data), each with its page. Debt here is all
        debt from every lender; for loans that our own bank gave, use get_bank_data. If a fact is not found, also try search_reports."""
        return run(t.get_company_facts, fact, company_ids, fiscal_years, due_year)

    @app.tool(annotations=read_only)
    def get_bank_data(item: Item, company_ids: Companies = None, due_year: DueBank = None) -> dict[str, Any]:
        """Get data from the records of our own bank (INTERNAL data)."""
        return run(t.get_bank_data, item, company_ids, due_year)

    @app.tool(annotations=read_only)
    def search_reports(query: Annotated[str, Field(description="What to look for, in a few words or a short sentence.")],
                       company_ids: Companies = None,
                       fiscal_years: Annotated[Optional[list[int]], Field(description="Fiscal years. Leave out for all years.")] = None) -> dict[str, Any]:
        """Search the text of the annual reports by meaning, for example strategy, products, risks, reasons for a change.
        Not for ratios, and only as a second choice for figures and facts."""
        return run(t.search_reports, query, company_ids, fiscal_years)

    return app


if __name__ == "__main__":
    build_server().run()
