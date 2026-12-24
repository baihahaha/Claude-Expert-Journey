"""filings: Project A seed data, a small filings mart in the lakehouse.

Project A ("Enterprise Financial Intelligence") is a filing research agent. Until M04 replaces
these with the finance MCP server and a retrieval service, the agent reads from this in-memory
stand-in for `gold.filings_sections` and `gold.companies`.

All companies are fictional. Figures are in USD millions, fiscal year 2025.
Two defects are planted on purpose:
  * Cobalt Grid Energy: segment revenues do not add up to total revenue (a gate must catch it).
  * Dunmore Outfitters: going-concern language that is genuinely ambiguous (voting shows it).
"""
from __future__ import annotations

import re
from typing import Optional

COMPANIES = [
    {"id": "ALDR", "name": "Alder Freight Inc.", "sector": "logistics"},
    {"id": "BRWF", "name": "Brightwater Foods plc", "sector": "consumer retail"},
    {"id": "CBGE", "name": "Cobalt Grid Energy", "sector": "utilities"},
    {"id": "DNMR", "name": "Dunmore Outfitters Ltd", "sector": "consumer retail"},
    {"id": "EMBR", "name": "Ember Analytics Corp", "sector": "software"},
    {"id": "FNWK", "name": "Fenwick Home Stores", "sector": "consumer retail"},
]

SECTION_NAMES = ("revenue", "liquidity", "risk_factors", "outlook")

SECTIONS: dict[tuple[str, str], str] = {
    ("ALDR", "revenue"): "FY2025 total revenue was $4,820m (FY2024: $4,410m). Segment revenue: Road $3,010m, Rail $1,210m, Air $600m.",
    ("ALDR", "liquidity"): "Cash and equivalents of $610m. Total borrowings $1,900m, maturing 2027-2031. An $800m revolving credit facility was undrawn at year end.",
    ("ALDR", "risk_factors"): "Fuel price volatility; driver availability; customer concentration (top 5 customers 31% of revenue).",
    ("ALDR", "outlook"): "Management expects mid-single-digit revenue growth in FY2026, subject to freight volumes.",

    ("BRWF", "revenue"): "FY2025 total revenue was $2,350m (FY2024: $2,280m). Segment revenue: Grocery $1,700m, Online $650m.",
    ("BRWF", "liquidity"): "Cash of $140m. Borrowings of $980m. Of a $300m revolving facility, $250m was drawn at year end. Covenant headroom on net debt / EBITDA narrowed to 0.4x.",
    ("BRWF", "risk_factors"): "Food cost inflation; supplier concentration; a covenant breach could make borrowings repayable on demand.",
    ("BRWF", "outlook"): "The Group plans to reduce net debt through working-capital actions and a store disposal programme.",

    ("CBGE", "revenue"): "FY2025 total revenue was $7,400m (FY2024: $6,950m). Segment revenue: Generation $4,100m, Networks $2,900m.",
    ("CBGE", "liquidity"): "Cash of $1,200m. Borrowings of $9,800m, largely regulated-asset debt. Facilities of $2,000m undrawn.",
    ("CBGE", "risk_factors"): "Regulatory resets; weather-driven demand; capital expenditure overruns on grid upgrades.",
    ("CBGE", "outlook"): "Regulated returns are expected to remain stable through the current price-control period.",

    ("DNMR", "revenue"): "FY2025 total revenue was $910m (FY2024: $1,020m). Segment revenue: Stores $620m, Online $290m.",
    ("DNMR", "liquidity"): "Cash of $35m. Borrowings of $410m. The $100m revolving facility was fully drawn at year end and matures in August 2026.",
    ("DNMR", "risk_factors"): ("The facility maturing in August 2026 has not yet been refinanced. These conditions indicate that a material "
                               "uncertainty exists that may cast significant doubt on the Group's ability to continue as a going concern. "
                               "The directors note that a refinancing has been agreed in principle with the existing lenders and that, "
                               "if completed, it would remove this uncertainty."),
    ("DNMR", "outlook"): "Management is focused on cash preservation and closing loss-making stores.",

    ("EMBR", "revenue"): "FY2025 total revenue was $1,280m (FY2024: $1,050m). Segment revenue: Subscriptions $1,050m, Services $230m.",
    ("EMBR", "liquidity"): "Cash and short-term investments of $900m. No borrowings. A $250m facility is available and undrawn.",
    ("EMBR", "risk_factors"): "Competition; data-protection regulation; dependence on two cloud providers.",
    ("EMBR", "outlook"): "Subscription revenue growth of 15-20% is expected in FY2026.",

    ("FNWK", "revenue"): "FY2025 total revenue was $1,640m (FY2024: $1,590m). Segment revenue: Stores $1,300m, Online $340m.",
    ("FNWK", "liquidity"): "Cash of $220m. Borrowings of $300m maturing 2029. A $200m revolving facility was undrawn.",
    ("FNWK", "risk_factors"): "Consumer demand for big-ticket items; housing market activity; supply-chain lead times.",
    ("FNWK", "outlook"): "Management expects flat revenue in FY2026 with margin improvement from sourcing.",
}


def list_companies(sector: Optional[str] = None) -> list[dict]:
    """gold.companies, optionally filtered by sector (case-insensitive)."""
    return [c for c in COMPANIES if sector is None or c["sector"].lower() == sector.lower()]


def get_section(company_id: str, section: str) -> str:
    """gold.filings_sections lookup; raises KeyError with a helpful message."""
    key = (company_id.upper(), section.lower())
    if key not in SECTIONS:
        raise KeyError(f"no section {section!r} for company {company_id!r}; sections: {', '.join(SECTION_NAMES)}")
    return SECTIONS[key]


def company(company_id: str) -> dict:
    for c in COMPANIES:
        if c["id"] == company_id.upper():
            return c
    raise KeyError(company_id)


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "of", "and", "in", "for", "to", "was", "is", "at", "what", "which", "how", "did", "does", "fy2025"}


def search(query: str, k: int = 3) -> list[tuple[str, str, str]]:
    """Keyword retrieval over all sections: [(company_id, section, text)] ranked by overlap.
    Company names count: 'Alder' matches ALDR's sections."""
    q = {w for w in _WORD.findall(query.lower()) if w not in _STOP}
    scored = []
    for (cid, sec), text in SECTIONS.items():
        words = set(_WORD.findall((text + " " + company(cid)["name"] + " " + sec.replace("_", " ")).lower()))
        s = len(q & words)
        if s:
            scored.append((s, cid, sec, text))
    scored.sort(key=lambda x: -x[0])
    return [(cid, sec, text) for _, cid, sec, text in scored[:k]]


def segment_check(total: float, segments: dict[str, float], tolerance: float = 0.01) -> list[str]:
    """Deterministic gate: segments must add up to the total within `tolerance` (relative)."""
    s = sum(segments.values())
    if total <= 0:
        return [f"total revenue must be positive, got {total}"]
    if abs(s - total) / total > tolerance:
        return [f"segments sum to {s:,.0f} but total is {total:,.0f} (gap {total - s:,.0f})"]
    return []


# --------------------------------------------------------------------------- #
# M03.4: dated sources. FY2025 filings describe the period ending 2025-12-31; trading updates
# published later can supersede them. Provenance must carry the date so synthesis can tell.
# --------------------------------------------------------------------------- #
FILING_DATE = "2025-12-31"          # period end of the FY2025 annual reports

UPDATES: dict[str, tuple[str, str]] = {
    "BRWF": ("2026-03-16", "Trading update: following the completed disposal of 14 stores for $120m, covenant headroom "
                           "on net debt / EBITDA improved to 0.6x. Revolver drawings were reduced to $180m."),
    "DNMR": ("2026-02-20", "Dunmore announced that the refinancing of its $100m revolving facility has been completed, "
                           "extending maturity to August 2029. The directors consider that the material uncertainty "
                           "disclosed in the FY2025 annual report no longer exists."),
    "CBGE": ("2026-01-30", "Cobalt Grid Energy restated FY2025 segment revenue: Generation $4,500m (previously reported "
                           "$4,100m), Networks $2,900m. Total revenue of $7,400m is unchanged."),
}


def get_update(company_id: str) -> Optional[dict]:
    """Latest trading update after the FY2025 filing, or None."""
    u = UPDATES.get(company_id.upper())
    return {"company_id": company_id.upper(), "date": u[0], "text": u[1]} if u else None


def source_text(kind: str, company_id: str, section: str = "") -> Optional[tuple[str, str]]:
    """(text, date) of a source, for provenance checks. kind: filing | trading_update."""
    try:
        if kind == "filing":
            return get_section(company_id, section), FILING_DATE
        if kind == "trading_update":
            u = get_update(company_id)
            return (u["text"], u["date"]) if u else None
    except KeyError:
        return None
    return None
