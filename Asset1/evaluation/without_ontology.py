"""The comparison: the same data, the same agent and the same text search, but no ontology.
Claude sees the tables and columns as they are and must know itself what a term means. A calculator is included, so that the
comparison shows the value of the meaning and not of arithmetic."""
from typing import Annotated, Any, Optional

import mcp_types as mt
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from ontology import FormulaProblem, Ontology


def build_plain_server(tools: Any) -> MCPServer:
    data, only_numbers = tools.data, Ontology()
    app, ro = MCPServer("plain-data", version="0.1.0"), mt.ToolAnnotations(read_only_hint=True)
    tables = "; ".join(f"{t} ({', '.join(m['columns'])})" for t, m in data.tables.items())
    Ids = Annotated[Optional[list[str]], Field(description="Values of company_id. Leave out for all companies.")]

    @app.tool(annotations=ro, description=f"Read rows of a database table. Tables and columns: {tables}")
    def read_table(table: str, company_ids: Ids = None, fiscal_year: Optional[int] = None,
                   term: Annotated[Optional[str], Field(description="Only for the table figure: one value of the column term.")] = None) -> dict[str, Any]:
        if table not in data.tables:
            raise ToolError(f"Unknown table. Tables: {', '.join(data.tables)}")
        meta, where = data.tables[table], []
        for col, val in (("company_id", company_ids), ("fiscal_year", fiscal_year and [fiscal_year]), ("term", term and [term])):
            if val and col in meta["columns"]:
                where.append((col, "in", val))
        return {"rows": [data._clean(meta, r) if table != "company" else r for r in data.neon.select(table, list(meta["columns"]), where, meta["key"])]}

    @app.tool(annotations=ro)
    def calculate(expression: Annotated[str, Field(description="Numbers with + - * / ( )")]) -> dict[str, Any]:
        """Calculate with numbers."""
        try:
            return {"value": round(only_numbers.evaluate(expression, lambda t, s: 1 / 0)[0], 4)}
        except (FormulaProblem, ZeroDivisionError) as e:
            raise ToolError(f"Not possible: {e}") from None

    @app.tool(annotations=ro)
    def search_reports(query: str, company_ids: Ids = None) -> dict[str, Any]:
        """Search the text of the annual reports by meaning."""
        return {"passages": data.search(query, company_ids or ())}

    return app
