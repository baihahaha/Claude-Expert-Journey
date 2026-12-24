"""A tiny stdio MCP server for M05.3: one read-only tool. Run: python fx_server.py"""
import os

import mcp_types as mt
from mcp.server.mcpserver import MCPServer

RATES = {"EUR": 1.09, "GBP": 1.27, "USD": 1.0}
app = MCPServer("fx", version="1.0.0", instructions="Spot FX rates to USD for the treasury desk.")


@app.tool(annotations=mt.ToolAnnotations(read_only_hint=True, open_world_hint=False))
def fx_rate(ccy: str) -> dict:
    """Spot rate from `ccy` (EUR, GBP or USD) to USD, and the desk this server was configured for."""
    return {"pair": f"{ccy}/USD", "rate": RATES.get(ccy.upper()), "desk": os.environ.get("FX_DESK", "<unset>")}


if __name__ == "__main__":
    app.run("stdio")
