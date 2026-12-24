"""finance_cli: Project A's read-only finance capabilities as a command-line program (M04.6).

The same handlers as the finance MCP server (finance_tools), a third way to connect them:

    python finance_cli.py companies [--sector S]
    python finance_cli.py section COMPANY_ID {revenue,liquidity,risk_factors,outlook}
    python finance_cli.py update COMPANY_ID
    python finance_cli.py exposures COMPANY_ID [--desk D] [--status S] [--group-by G]

Prints JSON on stdout. Exit 0 on success, 1 on a tool error (JSON on stdout), 2 on bad usage.
There is deliberately no write command: a CLI has no MRTR confirmation, no per-user token and no
per-tool scope (M04.2/M04.4), so the credit-limit write stays behind MCP.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from . import finance_tools as ft
except ImportError:
    import finance_tools as ft


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="finance_cli.py", description="Read Project A filings and credit exposures.")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("companies", help="List companies in the filings mart.")
    c.add_argument("--sector", default="")
    s = sub.add_parser("section", help="Read one FY2025 filing section.")
    s.add_argument("company_id")
    s.add_argument("section", choices=["revenue", "liquidity", "risk_factors", "outlook"])
    u = sub.add_parser("update", help="Latest post-filing trading update.")
    u.add_argument("company_id")
    e = sub.add_parser("exposures", help="Open credit exposures (gold.credit_exposures) with totals.")
    e.add_argument("company_id")
    e.add_argument("--desk", default="all",
                   choices=["all", "corporate_lending", "trade_finance", "markets", "treasury_services"])
    e.add_argument("--status", default="open", choices=["open", "active", "watchlist", "closed", "all"])
    e.add_argument("--group-by", default="none", choices=["none", "desk", "product", "status", "currency"])
    return p


def run(argv: list[str]) -> tuple[int, str]:
    a = parser().parse_args(argv)
    try:
        if a.cmd == "companies":
            out = ft.h_list(ft.ListIn(sector=a.sector))
        elif a.cmd == "section":
            out = ft.h_section(ft.SectionIn(company_id=a.company_id, section=a.section))
        elif a.cmd == "update":
            out = ft.h_update(ft.CompanyIn(company_id=a.company_id))
        else:
            out = ft.h_exposures(ft.ExposuresIn(company_id=a.company_id, desk=a.desk, status=a.status,
                                                group_by=a.group_by))
        return 0, json.dumps(out, default=str)
    except Exception as e:  # ToolError and friends: structured, like the MCP server's isError result
        p = getattr(e, "payload", None)
        body = p() if callable(p) else {"error": {"message": str(e)}}
        # the MCP-era hint names an MCP tool; on this surface the equivalent is a command
        return 1, json.dumps(body, default=str).replace("Call filings_list_companies", "Run `finance_cli.py companies`")


def main() -> int:  # pragma: no cover - process entry point
    code, text = run(sys.argv[1:])
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
