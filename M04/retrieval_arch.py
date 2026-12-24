"""retrieval_arch: retrieval architecture selection for Project A (M04.7).

Three ways to give Claude the knowledge in Project A's research library, measured on the same queries:

    rag_answer          pre-built RAG: an index built ahead of time, top-k chunks, ONE model call
    agentic_answer      agentic search: the model calls list / search / read tools over the live store
    full_corpus_answer  full-corpus context: the whole library in a cached system prompt

When indexing is chosen, the index can be plain, title-prefixed, or **contextual** (a Claude-written
50-100 token context prepended to each chunk before indexing, as in Anthropic's *Contextual Retrieval*).
`routed_answer` adds the fallback configuration: RAG first, agentic search when a trigger fires
(query pattern, stale source, low retrieval score, model reports insufficient context).
`select_architecture` encodes the decision rules for a stated corpus and workload.

The library is deterministic and fictional (30 companies, FY2025 annual reports, dated trading updates,
the bank's credit policy). The six Project A companies keep their M03 facts (`agentkit.filings`).
Most sections refer to "the Group", not to the company by name, as real annual reports do: a chunk
cut out of its document loses who it is about. That is the problem contextual retrieval solves.

Lexical BM25 stands in for the index here. Embeddings, hybrid search and reranking are M04.8;
the architecture decision does not depend on which retriever sits inside the index.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import math
import random
import re
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence

from agentkit import filings as F

MODEL = "claude-haiku-5-5"
INDEX_DATE = "2026-03-01"        # the pre-built index was last rebuilt on this date
FY = "FY2025"

# --------------------------------------------------------------------------- #
# 1. The library
# --------------------------------------------------------------------------- #


@dataclass
class Doc:
    doc_id: str
    kind: str                      # filing | update | policy
    title: str
    date: str
    sections: list                 # [(section_name, text)]
    company_id: str = ""
    company: str = ""
    sector: str = ""

    def text(self) -> str:
        return f"# {self.title}\nDate: {self.date}\n\n" + "\n\n".join(
            f"## {_heading(s)}\n{t}" for s, t in self.sections)


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    section: str
    text: str
    title: str
    date: str
    kind: str
    company_id: str = ""


def _heading(s: str) -> str:
    return s.replace("_", " ").capitalize()


# Facts per company. covenant = (kind, threshold, actual); headroom is stated in the text.
# mu = material uncertainty related to going concern disclosed in the FY2025 annual report.
_BASE = {   # the six Project A companies (M03 facts) + what the M03 mart did not hold
    "ALDR": dict(cash=610, debt=1900, rcf=800, drawn=0, cov=("leverage", 3.5, 2.1), mu=False),
    "BRWF": dict(cash=140, debt=980, rcf=300, drawn=250, cov=("leverage", 3.5, 3.1), mu=False),
    "CBGE": dict(cash=1200, debt=9800, rcf=2000, drawn=0, cov=("interest", 2.5, 4.3), mu=False),
    "DNMR": dict(cash=35, debt=410, rcf=100, drawn=100, cov=("leverage", 4.0, 3.4), mu=True, maturity="August 2026"),
    "EMBR": dict(cash=900, debt=0, rcf=250, drawn=0, cov=None, mu=False),
    "FNWK": dict(cash=220, debt=300, rcf=200, drawn=0, cov=("leverage", 3.0, 1.9), mu=False),
}

_NEW = [   # id, name, sector, cash, debt, rcf, drawn, covenant, mu
    ("HLDN", "Halden Logistics plc", "logistics", 840, 2300, 600, 150, ("interest", 3.0, 4.6), False),
    ("BRHL", "Brantley Haulage Corp", "logistics", 520, 1400, 400, 90, ("leverage", 3.5, 2.6), False),
    ("OKFD", "Okefield Shipping Ltd", "logistics", 300, 1750, 250, 60, ("leverage", 4.0, 3.1), False),
    ("ANCL", "Ancell Freight Group", "logistics", 410, 880, 300, 0, ("interest", 3.5, 5.2), False),
    ("QLMR", "Quillmere Retail Group", "consumer retail", 95, 760, 250, 210, ("leverage", 3.25, 2.95), False),
    ("PLBK", "Pellbrook Apparel Ltd", "consumer retail", 22, 330, 80, 80, ("leverage", 3.0, 2.8), True),
    ("CRVL", "Corrin & Vale Stores", "consumer retail", 180, 540, 200, 40, ("leverage", 3.5, 2.6), False),
    ("MSGT", "Mossgate Market plc", "consumer retail", 260, 620, 250, 0, ("leverage", 3.5, 2.2), False),
    ("RDCK", "Ruddock Foods plc", "consumer retail", 150, 700, 220, 70, ("interest", 3.0, 3.8), False),
    ("LNMR", "Linmoor Water plc", "utilities", 450, 6200, 900, 0, ("interest", 2.0, 3.1), False),
    ("SDGP", "Sedgecombe Power", "utilities", 700, 7900, 1500, 300, ("interest", 2.5, 3.6), False),
    ("ASGH", "Aster Grid Holdings", "utilities", 380, 5100, 800, 0, ("leverage", 6.5, 5.4), False),
    ("KSTR", "Kestrine Systems", "software", 1100, 0, 300, 0, None, False),
    ("NOVQ", "Noviq Data Ltd", "software", 240, 150, 100, 0, ("leverage", 3.0, 0.9), False),
    ("HRWF", "Harrowfield Software", "software", 610, 400, 200, 0, ("interest", 4.0, 9.5), False),
    ("QRRA", "Quorra Cloud Inc", "software", 330, 0, 150, 0, None, False),
    ("VRNH", "Varnhold Engineering AG", "industrials", 60, 1200, 300, 300, ("leverage", 3.5, 3.0), True),
    ("DRMR", "Draymoor Industries", "industrials", 410, 1600, 500, 100, ("leverage", 3.5, 2.4), False),
    ("FLCT", "Felcote Components", "industrials", 150, 520, 150, 20, ("interest", 3.0, 4.1), False),
    ("GRSW", "Garrick Steel Works", "industrials", 290, 1900, 450, 200, ("leverage", 4.0, 3.2), False),
    ("TSLY", "Tessaly Home Care Inc", "healthcare", 18, 450, 120, 120, ("leverage", 4.5, 3.6), True),
    ("BLMC", "Bellmere Clinics", "healthcare", 230, 900, 300, 50, ("leverage", 4.0, 2.9), False),
    ("IVRN", "Ivorine Diagnostics", "healthcare", 520, 300, 150, 0, ("interest", 4.0, 7.7), False),
    ("WXMS", "Wexley Medical Supplies", "healthcare", 175, 610, 200, 30, ("leverage", 3.5, 2.5), False),
]

# 25 more fictional companies, generated. They are kept OUT of consumer retail and logistics, never disclose a
# material uncertainty, and never state a dividend, so the gold answers above stay true by construction.
_SYL1 = ["Ash", "Bram", "Cal", "Dun", "Ell", "Fair", "Glen", "Hol", "Ing", "Kel", "Lor", "Mar", "Nor", "Orr", "Pen",
         "Rav", "Sel", "Tor", "Ulm", "Wen", "Yar", "Zel", "Brec", "Cran", "Delf"]
_SYL2 = ["by", "ton", "wick", "more", "field", "ford", "stead", "worth", "ley", "hurst"]
_SUFFIX = {"utilities": ["Energy", "Water plc", "Networks"], "software": ["Systems", "Software Ltd", "Analytics Inc"],
           "industrials": ["Industries", "Engineering", "Components plc"], "healthcare": ["Health", "Medical Ltd", "Care Group"]}


def _generated(seed: int = 5, n: int = 25) -> list:
    rng, out, used = random.Random(seed), [], set()
    sectors = list(_SUFFIX)
    for i in range(n):
        sector = sectors[i % len(sectors)]
        base = _SYL1[i] + rng.choice(_SYL2)
        cid = (base[:3] + base[-1]).upper()
        while cid in used or cid in _BASE or any(cid == x[0] for x in _NEW):
            cid = cid[:3] + chr(ord("A") + rng.randint(0, 25))
        used.add(cid)
        cash, debt = rng.randint(80, 1500), rng.choice([0, rng.randint(200, 6000)])
        rcf = rng.choice([150, 200, 300, 500, 800])
        drawn = rng.choice([0, 0, rng.randint(10, rcf // 2)])
        if debt == 0:
            cov = None
        elif rng.random() < 0.5:
            th = rng.choice([3.0, 3.5, 4.0]); cov = ("leverage", th, round(th - rng.uniform(0.6, 2.0), 1))
        else:
            th = rng.choice([2.5, 3.0, 4.0]); cov = ("interest", th, round(th + rng.uniform(0.7, 4.0), 1))
        out.append((cid, f"{base} {rng.choice(_SUFFIX[sector])}", sector, cash, debt, rcf, drawn, cov, False))
    return out


POLICY_ID = "POLICY-CRP7"
SINGLE_NAME_LIMITS = {"A- or better": 400, "BBB+ to BBB-": 250, "BB+ to BB-": 150, "B+ to B-": 60}

# Trading updates: (company_id, date, text). Updates name the company: they are press releases.
_UPDATES = [
    ("CBGE", F.UPDATES["CBGE"][0], F.UPDATES["CBGE"][1]),
    ("DNMR", F.UPDATES["DNMR"][0], F.UPDATES["DNMR"][1]),
    ("HLDN", "2026-02-10", "Halden Logistics plc announced a five-year contract with a national grocer covering "
                           "chilled distribution in the north of England. The contract is expected to add about "
                           "$90m of annual revenue from FY2027. Guidance for FY2026 is unchanged."),
    ("BRWF", F.UPDATES["BRWF"][0], F.UPDATES["BRWF"][1]),   # 2026-03-16: AFTER the index date
    ("QLMR", "2026-03-20", "Quillmere Retail Group completed a sale-and-leaseback of its distribution centre for "
                           "$85m and used the proceeds to repay revolver drawings, which fell to $125m. Covenant "
                           "headroom on net debt / EBITDA improved to 0.6x."),
]

_FILLER = {
    "governance": [
        "The Board met eleven times during the year and each committee reviewed its terms of reference.",
        "The audit committee oversaw the external audit tender and recommended the reappointment of the auditor.",
        "Directors' remuneration remained aligned with the policy approved by shareholders at the last AGM.",
        "The Board considers that it complied with the provisions of the applicable governance code throughout the year.",
        "An external evaluation of Board effectiveness concluded that the Board operates effectively.",
        "The nomination committee led the succession process for two non-executive directors.",
        "Internal audit reported directly to the chair of the audit committee and had unrestricted access.",
        "The Group's whistleblowing arrangements were reviewed and no significant matters were raised.",
    ],
    "sustainability": [
        "Scope 1 and 2 emissions fell during the year, mainly from energy efficiency projects at larger sites.",
        "The Group continued to purchase renewable electricity for most of its operations.",
        "Employee engagement scores improved, and voluntary turnover declined compared with the prior year.",
        "Health and safety performance remained a priority, with a lower lost-time injury rate than last year.",
        "Supplier audits covered labour standards, environmental practices and anti-bribery controls.",
        "Climate-related risks are assessed under the TCFD framework and reported to the Board annually.",
        "Community investment programmes supported local training and education initiatives.",
        "Water use and waste to landfill are tracked monthly and reported against multi-year targets.",
    ],
}


# Annual reports are mostly boilerplate. It is realistic bulk (and lexical noise) for the index and the context.
_BOILER = {
    "chair_statement": ["I am pleased to present the annual report for the year.", "The year brought {adj} trading conditions in our markets.",
                        "Colleagues across the business responded with {adj2} commitment.", "We welcomed {n} new non-executive directors to the Board.",
                        "Our priorities remain customers, cost discipline and capital allocation.", "I thank shareholders for their continued support.",
                        "The Board visited {n} operating sites during the year.", "We continued to invest in systems and in the skills of our people."],
    "strategy": ["Our strategy rests on {n} pillars: customer focus, operational efficiency, disciplined growth and sustainability.",
                 "We measure progress against key performance indicators reviewed by the Board each quarter.",
                 "Capital is allocated first to maintaining the asset base, then to organic growth, then to returns to shareholders.",
                 "We completed {n} bolt-on initiatives during the year and exited one non-core activity.",
                 "Digital capabilities are being extended across the operating model.", "Pricing discipline remained a focus in a {adj} environment.",
                 "We expect the strategic programme to complete within {n} years.", "Management incentives are linked to the strategic KPIs."],
    "accounting_policies": ["The financial statements are prepared under IFRS as adopted for use in the relevant jurisdiction.",
                            "The consolidated financial statements are presented in US dollars, rounded to the nearest million.",
                            "Subsidiaries are consolidated from the date control is obtained.", "Goodwill is tested for impairment at least annually.",
                            "Leases are recognised as right-of-use assets with a corresponding lease liability.",
                            "Inventories are stated at the lower of cost and net realisable value.",
                            "Critical judgements include the useful lives of assets and the recoverability of deferred tax.",
                            "No new standards adopted during the year had a material effect on the financial statements.",
                            "Financial instruments are classified as measured at amortised cost or at fair value.",
                            "Provisions are recognised when there is a present obligation and a reliable estimate can be made."],
    "remuneration": ["The remuneration committee met {n} times during the year.", "Base salary increases for executives were in line with the wider workforce.",
                     "The annual bonus was assessed against financial and strategic targets.", "Long-term incentive awards vest over three years subject to performance.",
                     "Shareholding requirements apply to executive directors during and after employment.",
                     "No discretion was exercised in determining outcomes for the year.", "Malus and clawback provisions apply to variable pay.",
                     "The committee reviewed workforce remuneration and related policies."],
    "auditor_report": ["In our opinion the financial statements give a true and fair view of the state of affairs at the year end.",
                       "We conducted our audit in accordance with International Standards on Auditing.",
                       "Key audit matters included revenue recognition and the carrying value of goodwill.",
                       "Overall materiality was set with reference to a percentage of profit before tax.",
                       "We are independent of the Group in accordance with the ethical requirements relevant to our audit.",
                       "Our audit covered {n} components representing most of the Group's revenue.",
                       "We have nothing to report in respect of other information in the annual report.",
                       "We evaluated management's assessment of the use of the going concern basis of accounting."],
    "employees": ["The Group employed about {k} people at the year end.", "Training hours per employee increased compared with the prior year.",
                  "Gender balance in senior management improved slightly.", "An all-employee share plan was offered in {n} countries.",
                  "Employee forums met regularly and reported to a designated non-executive director.",
                  "Wellbeing programmes were extended to all sites.", "Apprenticeship intake rose during the year.",
                  "Pay gap reporting is published annually on the Group's website."],
    "principal_subsidiaries": ["The principal subsidiaries are wholly owned unless stated otherwise.",
                               "Operating subsidiaries are incorporated in {n} countries.", "All subsidiaries have a 31 December year end.",
                               "Holding companies provide financing and treasury services to the operating companies.",
                               "Dormant entities are excluded from the list for brevity.", "Branches operate in several overseas jurisdictions.",
                               "Intra-group balances are eliminated on consolidation.", "No subsidiary has significant non-controlling interests."],
    "tax": ["The effective tax rate for the year was {pct}%.", "The Group's tax strategy is approved by the Board and published annually.",
            "Deferred tax assets are recognised to the extent future taxable profits are probable.",
            "Uncertain tax positions are assessed and provided for where appropriate.", "The Group does not use artificial tax structures.",
            "Cash tax paid was lower than the charge because of timing differences.", "Tax risks are reviewed by the audit committee.",
            "The Group engages openly with tax authorities in each jurisdiction."],
    "pensions": ["The Group operates defined contribution schemes in most countries.", "A closed defined benefit scheme remains in one jurisdiction.",
                 "The last triennial valuation was agreed with the trustees during the year.", "Contributions to defined contribution schemes are expensed as incurred.",
                 "The scheme's investment strategy de-risked further during the year.", "Actuarial assumptions are reviewed annually.",
                 "No deficit recovery contributions are currently required.", "Pension risks are monitored by a Board committee."],
    "financial_review": ["Operating costs were managed tightly through procurement and productivity programmes.",
                         "Capital expenditure focused on maintenance and selected growth projects.", "Working capital moved in line with activity levels.",
                         "Foreign exchange movements had a {adj} effect on reported results.", "Net finance costs reflected the level and mix of borrowings.",
                         "Adjusted measures are reconciled to statutory measures in the alternative performance measures section.",
                         "Exceptional items related mainly to restructuring.", "Free cash flow was used to fund investment and reduce leverage."],
    "risk_management": ["The Board has overall responsibility for risk management and internal control.",
                        "Risks are identified by business units and consolidated into a Group risk register.",
                        "Each principal risk has an owner, mitigating controls and a target risk rating.",
                        "Emerging risks are reviewed by the executive committee each quarter.",
                        "The internal control framework is reviewed annually by the audit committee.",
                        "Cyber security controls were tested by an external specialist during the year.",
                        "Business continuity plans were exercised at major sites.", "Risk appetite statements were refreshed by the Board."],
    "shareholder_information": ["The annual general meeting will be held in May.", "Shareholders can elect to receive communications electronically.",
                                "The share register is maintained by an independent registrar.", "Financial calendar dates are published on the Group's website.",
                                "Shareholders should beware of unsolicited approaches about investments.", "Analyst coverage is listed in the investor section.",
                                "Results presentations are webcast and archived.", "Queries can be directed to the company secretary."],
}
_WORDS = {"adj": ["challenging", "mixed", "steady", "volatile", "improving"], "adj2": ["remarkable", "consistent", "great", "admirable"]}


def _boilerplate(section: str, rng: random.Random) -> str:
    pool = _BOILER[section]
    out = []
    for t in rng.sample(pool, min(len(pool), 7)):
        out.append(t.format(adj=rng.choice(_WORDS["adj"]), adj2=rng.choice(_WORDS["adj2"]), n=rng.randint(2, 9),
                            k=f"{rng.randint(2, 40) * 500:,}", pct=rng.randint(19, 27)))
    return " ".join(out)


def _cov_text(cov: Optional[tuple]) -> str:
    if cov is None:
        return ("The Group has no borrowings and is therefore not subject to financial covenants. The committed "
                "facility contains customary undertakings but no financial maintenance tests.")
    kind, th, act = cov
    if kind == "leverage":
        head = round(th - act, 2)
        return (f"The principal facilities are subject to a leverage covenant requiring net debt to EBITDA of not more "
                f"than {th:g}x, tested semi-annually. At the year end the ratio was {act:g}x, giving covenant headroom "
                f"of {head:g}x. A breach would allow lenders to demand repayment of outstanding amounts.")
    head = round(act - th, 2)
    return (f"The revolving credit facility requires interest cover (EBITDA to net finance costs) of not less than "
            f"{th:g}x, tested quarterly. Interest cover at the year end was {act:g}x, giving covenant headroom of "
            f"{head:g}x. No other financial covenants apply to the Group's borrowings.")


def _gc_text(mu: bool, maturity: str = "", rng: Optional[random.Random] = None) -> str:
    if mu:
        due = maturity or "the coming year"
        return ("The directors have prepared cash-flow forecasts for a period of at least twelve months. The "
                f"revolving facility matures in {due} and has not yet been refinanced. These conditions indicate that "
                "a material uncertainty exists that may cast significant doubt on the Group's ability to continue as a "
                "going concern. The directors are in discussions with lenders and believe a refinancing will be "
                "completed, and have therefore prepared the financial statements on the going concern basis.")
    tails = ["Forecasts include a severe but plausible downside covering lower volumes and higher input costs.",
             "Under the downside scenario the Group retains liquidity headroom and remains within its covenants.",
             "Reverse stress testing indicated that the conditions required for a shortfall are remote."]
    t = (rng or random.Random(0)).sample(tails, 2)
    return ("The directors have assessed the Group's prospects and liquidity over a period of at least twelve months "
            "from the approval of these financial statements. " + " ".join(t) + " The directors therefore have a "
            "reasonable expectation that the Group has adequate resources, and consider that no material "
            "uncertainty exists in relation to going concern.")


def _filing(cid: str, name: str, sector: str, f: dict, rng: random.Random) -> Doc:
    rev = F.SECTIONS.get((cid, "revenue")) or _revenue_text(rng)
    risk = F.SECTIONS.get((cid, "risk_factors")) or _risk_text(sector, rng)
    outlook = F.SECTIONS.get((cid, "outlook")) or _outlook_text(rng)
    drawn = ("was undrawn at the year end" if f["drawn"] == 0 else
             "was fully drawn at the year end" if f["drawn"] >= f["rcf"] else f"had ${f['drawn']}m drawn at the year end")
    liq = (f"Cash and cash equivalents at the year end were ${f['cash']}m. Total borrowings were ${f['debt']:,}m. "
           f"The ${f['rcf']}m revolving credit facility {drawn}"
           + (f" and matures in {f['maturity']}." if f.get("maturity") else ".")
           + " Liquidity is managed centrally by the treasury function, which monitors daily cash positions.")
    sections = [
        ("overview", f"{name} ({cid}) is a {sector} business. This annual report covers the financial year ended "
                     f"31 December 2025 ({FY}). In this report, 'the Group' means {name} and its subsidiaries. "
                     + " ".join(rng.sample(_FILLER["governance"], 2))),
        ("revenue", rev.replace("FY2025 ", "").replace("Segment revenue:", "Revenue by segment:")
                     + " Revenue is recognised when control of goods or services passes to the customer."),
        ("liquidity", liq),
        ("debt_and_covenants", _cov_text(f["cov"])),
        ("going_concern", _gc_text(f["mu"], f.get("maturity", ""), rng)),
        ("risk_factors", risk + " The Board reviews principal risks twice a year against its risk appetite."),
        ("outlook", outlook),
        ("governance", " ".join(rng.sample(_FILLER["governance"], 4))),
        ("sustainability", " ".join(rng.sample(_FILLER["sustainability"], 4))),
    ] + [(sec, _boilerplate(sec, rng)) for sec in _BOILER]
    return Doc(f"{cid}-AR-{FY}", "filing", f"{name}: Annual Report {FY}", F.FILING_DATE, sections, cid, name, sector)


def _revenue_text(rng: random.Random) -> str:
    total = rng.randint(400, 6000)
    a = round(total * rng.uniform(0.55, 0.8))
    return f"Total revenue was ${total:,}m (FY2024: ${round(total * rng.uniform(0.9, 1.05)):,}m). Segment revenue: Core ${a:,}m, Other ${total - a:,}m."


def _risk_text(sector: str, rng: random.Random) -> str:
    pool = {"logistics": ["fuel price volatility", "driver shortages", "customer concentration", "port congestion"],
            "consumer retail": ["weak consumer demand", "input cost inflation", "store lease commitments", "supplier concentration"],
            "utilities": ["regulatory resets", "weather-driven demand", "capital programme overruns", "interest rate exposure"],
            "software": ["competition", "data-protection regulation", "cloud provider dependence", "talent retention"],
            "industrials": ["order intake cyclicality", "raw material prices", "project execution", "pension obligations"],
            "healthcare": ["reimbursement rate changes", "staff availability", "regulatory inspections", "clinical liability"]}[sector]
    return "Principal risks: " + "; ".join(rng.sample(pool, 3)) + "."


def _outlook_text(rng: random.Random) -> str:
    return rng.choice(["Management expects low-single-digit revenue growth in FY2026 with stable margins.",
                       "The Group expects trading in FY2026 to be in line with the Board's expectations.",
                       "Management expects modest margin improvement in FY2026 from cost actions taken in FY2025."])


def _policy() -> Doc:
    lim = "; ".join(f"{g}: ${v}m" for g, v in SINGLE_NAME_LIMITS.items())
    s = [
        ("purpose", "Credit Risk Policy CRP-7 sets the rules for lending to corporate borrowers. It applies to every "
                    "desk that originates or holds corporate credit exposure, and it is owned by Credit Risk Policy."),
        ("single_name_limits", "The maximum aggregate exposure to a single borrower group depends on its internal "
                               f"rating grade: {lim}. Borrowers rated below B- require credit committee approval for "
                               "any new exposure. Limits apply across all desks combined."),
        ("watchlist_triggers", "A borrower must be referred to the watchlist when any of the following occurs: covenant "
                               "headroom falls below 0.5x on any financial covenant; the borrower's annual report "
                               "discloses a material uncertainty related to going concern; the internal rating is "
                               "downgraded by two or more notches within twelve months; or revolver utilisation "
                               "exceeds 80% for two consecutive month-ends."),
        ("review_frequency", "Watchlist borrowers are reviewed monthly by the credit officer and quarterly by the "
                             "credit committee. Other borrowers are reviewed at least annually."),
        ("sector_concentration", "Exposure to consumer retail must not exceed 15% of the corporate book. Utilities "
                                 "and healthcare are capped at 20% each. Concentration is reported monthly."),
        ("definitions", "Covenant headroom is the distance between the reported ratio and the covenant level, in turns "
                        "of EBITDA (x). Revolver utilisation is drawn amount divided by the committed facility."),
        ("exceptions", "Exceptions to this policy need the written approval of the Chief Credit Officer and are "
                       "recorded in the exceptions register with an expiry date no later than twelve months."),
    ]
    return Doc(POLICY_ID, "policy", "Credit Risk Policy CRP-7 (bank internal)", "2025-10-01", s)


class Library:
    """The live document store. `index_view()` is what the pre-built index saw on INDEX_DATE."""

    def __init__(self, docs: list[Doc]):
        self.docs = {d.doc_id: d for d in docs}

    @property
    def companies(self) -> dict:
        return {d.company_id: {"id": d.company_id, "name": d.company, "sector": d.sector}
                for d in self.docs.values() if d.kind == "filing"}

    def live(self) -> list[Doc]:
        return sorted(self.docs.values(), key=lambda d: (d.kind != "policy", d.company_id, d.date, d.doc_id))

    def index_view(self, as_of: str = INDEX_DATE) -> list[Doc]:
        return [d for d in self.live() if d.date <= as_of]

    def newer_than(self, company_id: str, as_of: str = INDEX_DATE) -> list[Doc]:
        return [d for d in self.live() if d.company_id == company_id and d.date > as_of]

    def render(self, docs: Optional[Iterable[Doc]] = None) -> str:
        """The full corpus as one stable string (deterministic order: cache-friendly)."""
        return "\n\n".join(f'<document id="{d.doc_id}" kind="{d.kind}" date="{d.date}">\n{d.text()}\n</document>'
                           for d in (docs if docs is not None else self.live()))


def build_library(seed: int = 11) -> Library:
    rng = random.Random(seed)
    docs: list[Doc] = [_policy()]
    for c in F.COMPANIES:
        docs.append(_filing(c["id"], c["name"], c["sector"], _BASE[c["id"]], rng))
    for cid, name, sector, cash, debt, rcf, drawn, cov, mu in _NEW + _generated():
        docs.append(_filing(cid, name, sector, dict(cash=cash, debt=debt, rcf=rcf, drawn=drawn, cov=cov, mu=mu), rng))
    names = {d.company_id: d.company for d in docs if d.kind == "filing"}
    sectors = {d.company_id: d.sector for d in docs if d.kind == "filing"}
    for cid, date, text in _UPDATES:
        docs.append(Doc(f"{cid}-TU-{date}", "update", f"{names[cid]}: trading update {date}", date,
                        [("trading_update", text)], cid, names[cid], sectors[cid]))
    return Library(docs)


def chunks_of(docs: Iterable[Doc]) -> list[Chunk]:
    """One chunk per section (sections are a few hundred tokens at most). Chunk ids are stable."""
    return [Chunk(f"{d.doc_id}#{s}", d.doc_id, s, t, d.title, d.date, d.kind, d.company_id)
            for d in docs for s, t in d.sections]


# --------------------------------------------------------------------------- #
# 2. A lexical index (BM25) and three ways to index a chunk
# --------------------------------------------------------------------------- #
_WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
STOP = set("""a an and are as at be by for from has have in is it its of on or that the their this to was were
which with what who how does did do when where whose than then there these those per into over under about
any all every each list our we you i me my your please tell show""".split())


def tokens(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in STOP:
            continue
        for suf in ("ings", "ing", "ies", "es", "s", "ed"):      # a very light stemmer: refinanced ~ refinancing
            if len(w) > 5 and w.endswith(suf):
                w = w[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.append(w)
    return out


class BM25Index:
    """Okapi BM25 over chunks. `represent(chunk)` decides what text is indexed for each chunk:
    the chunk alone (plain), title + chunk, or generated context + chunk (contextual)."""

    def __init__(self, chunks: Sequence[Chunk], represent: Callable[[Chunk], str] = lambda c: c.text,
                 *, k1: float = 1.2, b: float = 0.75, name: str = "plain"):
        self.chunks, self.name, self.k1, self.b = list(chunks), name, k1, b
        self.docs = [tokens(represent(c)) for c in self.chunks]
        self.tf = [Counter(d) for d in self.docs]
        self.avg = sum(map(len, self.docs)) / max(len(self.docs), 1)
        df = Counter(w for d in self.docs for w in set(d))
        n = len(self.docs)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}

    def search(self, query: str, k: int = 5, where: Optional[Callable[[Chunk], bool]] = None) -> list[tuple]:
        q = tokens(query)
        scored = []
        for i, c in enumerate(self.chunks):
            if where and not where(c):
                continue
            tf, dl, s = self.tf[i], len(self.docs[i]), 0.0
            for w in q:
                if w in tf:
                    f = tf[w]
                    s += self.idf[w] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avg))
            if s > 0:
                scored.append((c, round(s, 3)))
        scored.sort(key=lambda x: (-x[1], x[0].chunk_id))
        return scored[:k]


def title_prefix(c: Chunk) -> str:
    """The zero-cost baseline: document title and section heading in front of the chunk."""
    return f"{c.title}. {_heading(c.section)}. {c.text}"


# --------------------------------------------------------------------------- #
# 3. Contextual retrieval: Claude writes a short context for each chunk (document cached)
# --------------------------------------------------------------------------- #
# The prompt from Anthropic's "Introducing Contextual Retrieval" (Sept 2024).
CONTEXT_PROMPT = ("Here is the chunk we want to situate within the whole document\n<chunk>\n{chunk}\n</chunk>\n"
                  "Please give a short succinct context to situate this chunk within the overall document for the "
                  "purposes of improving search retrieval of the chunk. Answer only with the succinct context and "
                  "nothing else.")
# A domain-tuned variant (the post recommends "prompts tailored to your specific domain or use case"): it asks for
# the facts a credit analyst searches by (who, sector, period, the chunk's own figures) and no cross-references.
DOMAIN_CONTEXT_PROMPT = ("Here is the chunk we want to situate within the whole document\n<chunk>\n{chunk}\n</chunk>\n"
                         "Write one or two sentences of context for a search index: the company's full name and ticker "
                         "id, its sector, the document and the period, and what this chunk itself states (its metrics "
                         "and figures). Do not describe other sections. Answer only with the context.")


def _text(msg: Any) -> str:
    return "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text").strip()


def contextualize(client: Any, docs: Sequence[Doc], *, ledger: Any = None, model: str = MODEL,
                  workers: int = 24, timeout_s: float = 600, prompt: str = CONTEXT_PROMPT,
                  pattern: str = "contextualize") -> dict:
    """{chunk_id: context}. The whole document goes in a cached block; the first chunk of each document
    writes the cache and the rest of that document's chunks read it (warm first, then fan out: M02.6)."""
    out: dict = {}

    def one(d: Doc, s: str, t: str) -> tuple:
        req = dict(model=model, max_tokens=300, output_config={"effort": "low"},
                   messages=[{"role": "user", "content": [
                       {"type": "text", "text": f"<document>\n{d.text()}\n</document>", "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "text": prompt.format(chunk=t)}]}])
        t0 = time.perf_counter()
        m = client.messages.create(**req)
        if ledger is not None:
            ledger.record(m, pattern=pattern, label=f"{d.doc_id}#{s}", latency_s=time.perf_counter() - t0)
        return f"{d.doc_id}#{s}", _text(m)

    def per_doc(d: Doc) -> list:
        first = one(d, *d.sections[0])                      # writes the document cache
        with cf.ThreadPoolExecutor(4) as ex:                # the rest read it
            rest = list(ex.map(lambda st: one(d, *st), d.sections[1:]))
        return [first] + rest

    with cf.ThreadPoolExecutor(max(1, workers // 4)) as ex:
        for pairs in ex.map(per_doc, docs, timeout=timeout_s):
            out.update(dict(pairs))
    return out


def contextual(contexts: dict) -> Callable[[Chunk], str]:
    return lambda c: f"{contexts.get(c.chunk_id, '')} {c.text}".strip()


# --------------------------------------------------------------------------- #
# 4. Queries with checkable answers and gold chunks
# --------------------------------------------------------------------------- #
NOT_FOUND = re.compile(r"\b(not (?:found|available|included|provided|disclosed|stated|mentioned|reported|contain)|"
                       r"no (?:information|data|mention|record|figure|disclosure)|(?:does|do)(?:n't| not) (?:contain|include|state|disclose|mention|report|provide|identify|specify)|"
                       r"(?:cannot|can.t|could not|couldn.t) (?:find|locate|determine|answer)|unable to (?:find|determine|answer))", re.I)


@dataclass
class Query:
    qid: str
    text: str
    pattern: str                         # lookup | exhaustive | multi_hop | fresh | absent
    must: tuple = ()                     # regexes that must all match the answer
    must_not: tuple = ()                 # regexes that must not match
    gold: tuple = ()                     # chunk ids that hold the answer (for recall@k)
    absent: bool = False                 # the answer is not in the library

    def check(self, answer: str) -> bool:
        a = answer or ""
        if self.absent:
            return bool(NOT_FOUND.search(a)) and not re.search(r"\$\s?\d[\d.,]*\s*(?:per share|a share)", a, re.I)
        lead = re.split(r"(?<=[.!?])\s", a.strip(), maxsplit=1)[0]
        if self.pattern in ("lookup", "fresh") and NOT_FOUND.search(lead):
            return False                 # leads with "not in the sources": a miss, even if another company's figure follows
        return all(re.search(p, a, re.I) for p in self.must) and not any(re.search(p, a, re.I) for p in self.must_not)


def _ar(cid: str, s: str) -> str:
    return f"{cid}-AR-{FY}#{s}"


QUERIES = [
    Query("L1", "What minimum interest cover does Halden Logistics' revolving credit facility require?", "lookup",
          must=(r"\b3(?:\.0)?\s*(?:x|times)",), gold=(_ar("HLDN", "debt_and_covenants"),)),
    Query("L2", "What were Alder Freight's cash and cash equivalents at the FY2025 year end?", "lookup",
          must=(r"610",), gold=(_ar("ALDR", "liquidity"),)),
    Query("L3", "What net debt to EBITDA level does Quillmere Retail Group's leverage covenant allow?", "lookup",
          must=(r"3\.25",), gold=(_ar("QLMR", "debt_and_covenants"),)),
    Query("L4", "Under the bank's credit policy, what covenant headroom triggers a watchlist referral?", "lookup",
          must=(r"0\.5\s*x",), gold=(f"{POLICY_ID}#watchlist_triggers",)),
    Query("L5", "What is the bank's maximum single-name exposure for a borrower rated BB?", "lookup",
          must=(r"150",), gold=(f"{POLICY_ID}#single_name_limits",)),
    Query("L6", "What was Cobalt Grid Energy's restated Generation segment revenue?", "lookup",
          must=(r"4,?500",), gold=("CBGE-TU-2026-01-30#trading_update",)),
    Query("E1", "List every company whose FY2025 annual report discloses a material uncertainty related to going concern.",
          "exhaustive", must=(r"Dunmore|DNMR", r"Pellbrook|PLBK", r"Varnhold|VRNH", r"Tessaly|TSLY"),
          gold=tuple(_ar(c, "going_concern") for c in ("DNMR", "PLBK", "VRNH", "TSLY"))),
    Query("E2", "Which consumer retail companies had covenant headroom below 0.5x at the FY2025 year end?", "exhaustive",
          must=(r"Brightwater|BRWF", r"Quillmere|QLMR", r"Pellbrook|PLBK"), must_not=(r"Fenwick|FNWK", r"Mossgate|MSGT"),
          gold=tuple(_ar(c, "debt_and_covenants") for c in ("BRWF", "QLMR", "PLBK"))),
    Query("M1", "Which logistics company had the largest cash balance at the FY2025 year end, and how much was it?",
          "multi_hop", must=(r"Halden|HLDN", r"840"),
          gold=tuple(_ar(c, "liquidity") for c in ("HLDN", "ALDR", "BRHL", "OKFD", "ANCL"))),
    Query("F1", "What are Brightwater Foods' current revolver drawings?", "fresh",
          must=(r"180",), gold=("BRWF-TU-2026-03-16#trading_update",)),
    Query("N1", "What dividend per share did Ember Analytics pay for FY2025?", "absent", absent=True),
]


def recall_at(index: BM25Index, queries: Iterable[Query], k: int) -> dict:
    """Per query: share of its gold chunks found in the top k (gold chunks missing from the index count as misses)."""
    out = {}
    for q in queries:
        if not q.gold:
            continue
        hits = {c.chunk_id for c, _ in index.search(q.text, k)}
        out[q.qid] = sum(g in hits for g in q.gold) / len(q.gold)
    return out


def failure_rate(index: BM25Index, queries: Iterable[Query], k: int) -> float:
    """Anthropic's metric: 1 - recall@k, over all gold chunks."""
    gold = [(q, g) for q in queries for g in q.gold]
    found = 0
    cache: dict = {}
    for q, g in gold:
        if q.qid not in cache:
            cache[q.qid] = {c.chunk_id for c, _ in index.search(q.text, k)}
        found += g in cache[q.qid]
    return 1 - found / max(len(gold), 1)


# --------------------------------------------------------------------------- #
# 5. The three architectures
# --------------------------------------------------------------------------- #
@dataclass
class Answer:
    arch: str
    qid: str
    text: str
    ok: Optional[bool] = None
    calls: int = 0
    cost: float = 0.0
    seconds: float = 0.0
    input_tokens: int = 0
    retrieved: list = field(default_factory=list)
    route: str = ""
    triggers: list = field(default_factory=list)
    error: str = ""


def _record(ledger: Any, msg: Any, pattern: str, label: str, t0: float) -> float:
    """Record the call; return its own cost (computed from its usage, so parallel calls never mix)."""
    if ledger is None:
        return 0.0
    ledger.record(msg, pattern=pattern, label=label, latency_s=time.perf_counter() - t0)
    try:
        from claudekit.token_budget import UsageRecord, price
        return price(UsageRecord.from_message(msg)).total
    except Exception:
        return 0.0


def _in_tokens(msg: Any) -> int:
    u = msg.usage
    return (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)


RAG_SYSTEM = ("You answer questions for a bank's credit research team using ONLY the numbered sources provided. "
              "Name the company and cite source ids. If the sources do not contain the answer, say it is not in the "
              "sources and set sufficient to false; never fill a gap from general knowledge. Set sufficient to false "
              "also when the question asks for a complete list or a comparison and the sources may not cover every "
              "candidate. Answer in at most 80 words.")
RAG_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answer", "sufficient"],
              "properties": {"answer": {"type": "string"}, "sufficient": {"type": "boolean"}}}


def render_sources(hits: Sequence[tuple]) -> str:
    return "\n\n".join(f'<source id="{c.chunk_id}" title="{c.title}" date="{c.date}">\n{c.text}\n</source>'
                       for c, _ in hits)


def rag_answer(client: Any, index: BM25Index, q: Query, *, k: int = 5, ledger: Any = None, model: str = MODEL,
               pattern: str = "rag") -> Answer:
    """Pre-built RAG: retrieve top-k from the index built on INDEX_DATE, then one model call."""
    t0 = time.perf_counter()
    hits = index.search(q.text, k)
    m = client.messages.create(model=model, max_tokens=1200, system=RAG_SYSTEM,
                               output_config={"effort": "low", "format": {"type": "json_schema", "schema": RAG_SCHEMA}},
                               messages=[{"role": "user", "content": f"{render_sources(hits)}\n\nQuestion: {q.text}"}])
    cost = _record(ledger, m, pattern, q.qid, t0)
    try:
        data = json.loads(_text(m))
    except json.JSONDecodeError:
        data = {"answer": _text(m), "sufficient": False}
    a = Answer(pattern, q.qid, data["answer"], calls=1, cost=cost, seconds=time.perf_counter() - t0,
               input_tokens=_in_tokens(m), retrieved=[(c.chunk_id, s) for c, s in hits])
    a.triggers = [] if data.get("sufficient", True) else ["insufficient"]
    a.ok = q.check(a.text)
    return a


# ---- agentic search: tools over the LIVE store ------------------------------------------------------
AGENT_SYSTEM = ("You research a bank's document library for its credit team. Use the tools to find evidence; read "
                "the relevant sections before answering. For 'list every' or comparison questions, make sure you "
                "have checked every candidate. Prefer the most recent dated source for current figures. If the "
                "library does not contain the answer, say so. Name companies and cite doc ids. Final answer in at "
                "most 80 words.")

AGENT_TOOLS = [
    {"name": "library_list",
     "description": "List documents in the library with doc_id, kind (filing | update | policy), company, sector and "
                    "date. Filter by kind and/or sector. Use it to find candidates before reading.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "kind": {"type": "string", "enum": ["filing", "update", "policy"]},
         "sector": {"type": "string", "description": "e.g. 'consumer retail', 'logistics'"}}}},
    {"name": "library_search",
     "description": "Keyword search over the CURRENT library. Returns up to max_hits matching sections with doc_id, "
                    "company, section, date and a snippet, plus the total number of matches. Filter by kind, sector "
                    "or company_id to narrow it. Read a section with library_read before relying on it.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["query"], "properties": {
         "query": {"type": "string"}, "kind": {"type": "string", "enum": ["filing", "update", "policy"]},
         "sector": {"type": "string"}, "company_id": {"type": "string"},
         "max_hits": {"type": "integer", "minimum": 1, "maximum": 40}}}},
    {"name": "library_read",
     "description": "Return one section of a document verbatim, or the list of its sections when section is omitted.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["doc_id"], "properties": {
         "doc_id": {"type": "string"}, "section": {"type": "string"}}}},
]


class LibraryTools:
    """The agent's view: the live store, searched at request time (no index to go stale)."""

    def __init__(self, lib: Library):
        self.lib = lib
        self.chunks = chunks_of(lib.live())
        self.index = BM25Index(self.chunks, title_prefix, name="live")
        self.meta = {d.doc_id: d for d in lib.live()}

    def run(self, name: str, args: dict) -> str:
        try:
            return json.dumps(getattr(self, name)(**args))
        except Exception as e:          # structured error, the model can act on it (M04.1)
            return json.dumps({"error": {"category": "validation", "retryable": False, "message": str(e)}})

    def library_list(self, kind: Optional[str] = None, sector: Optional[str] = None) -> list:
        return [{"doc_id": d.doc_id, "kind": d.kind, "company_id": d.company_id, "company": d.company,
                 "sector": d.sector, "date": d.date} for d in self.lib.live()
                if (kind is None or d.kind == kind) and (sector is None or d.sector.lower() == sector.lower())]

    def library_search(self, query: str, kind: Optional[str] = None, sector: Optional[str] = None,
                       company_id: Optional[str] = None, max_hits: int = 15) -> dict:
        def where(c: Chunk) -> bool:
            d = self.meta[c.doc_id]
            return ((kind is None or d.kind == kind) and (sector is None or d.sector.lower() == sector.lower())
                    and (company_id is None or d.company_id == company_id.upper()))
        allhits = self.index.search(query, 10_000, where)
        hits = allhits[:max_hits]
        return {"total_matches": len(allhits), "returned": len(hits), "truncated": len(allhits) > len(hits),
                "hits": [{"doc_id": c.doc_id, "company": self.meta[c.doc_id].company, "section": c.section,
                          "date": c.date, "snippet": c.text[:160]} for c, _ in hits]}

    def library_read(self, doc_id: str, section: Optional[str] = None) -> Any:
        d = self.meta.get(doc_id)
        if d is None:
            raise ValueError(f"no document {doc_id!r}; use library_list to find doc ids")
        if section is None:
            return {"doc_id": doc_id, "title": d.title, "date": d.date, "sections": [s for s, _ in d.sections]}
        for s, t in d.sections:
            if s == section:
                return {"doc_id": doc_id, "title": d.title, "date": d.date, "section": s, "text": t}
        raise ValueError(f"no section {section!r} in {doc_id}; sections: {[s for s, _ in d.sections]}")


def agentic_answer(client: Any, tools: LibraryTools, q: Query, *, ledger: Any = None, model: str = MODEL,
                   max_turns: int = 10, pattern: str = "agentic") -> Answer:
    """Agentic search: the model decides what to list, search and read. stop_reason drives the loop (M03.2)."""
    t0 = time.perf_counter()
    msgs: list = [{"role": "user", "content": q.text}]
    a = Answer(pattern, q.qid, "")
    for turn in range(max_turns):
        t1 = time.perf_counter()
        m = client.messages.create(model=model, max_tokens=4000, system=AGENT_SYSTEM, tools=AGENT_TOOLS,
                                   output_config={"effort": "low"}, messages=list(msgs))
        a.cost += _record(ledger, m, pattern, q.qid, t1)
        a.calls += 1
        a.input_tokens += _in_tokens(m)
        msgs.append({"role": "assistant", "content": m.content})
        if m.stop_reason == "tool_use":
            results = []
            for b in m.content:
                if b.type == "tool_use":
                    a.retrieved.append((b.name, dict(b.input)))
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": tools.run(b.name, dict(b.input))})
            msgs.append({"role": "user", "content": results})
            continue
        if m.stop_reason == "pause_turn":
            continue
        a.text = _text(m)
        if m.stop_reason != "end_turn":
            a.error = f"stop_reason={m.stop_reason}"
        break
    else:
        a.error = "turn_limit"
    a.seconds = time.perf_counter() - t0
    a.ok = q.check(a.text) and not a.error
    return a


# ---- full-corpus context ---------------------------------------------------------------------------
FULL_SYSTEM = ("You answer questions for a bank's credit research team from the document library below. Use only "
               "the library. Name companies and cite doc ids. Prefer the most recent dated document for current "
               "figures. If the library does not contain the answer, say so. Answer in at most 80 words.")


def full_corpus_request(lib: Library, question: str, *, model: str = MODEL, ttl: str = "5m") -> dict:
    cc = {"type": "ephemeral", **({"ttl": "1h"} if ttl == "1h" else {})}
    return dict(model=model, max_tokens=1200, output_config={"effort": "low"},
                system=[{"type": "text", "text": FULL_SYSTEM},
                        {"type": "text", "text": f"<library>\n{lib.render()}\n</library>", "cache_control": cc}],
                messages=[{"role": "user", "content": question}])


def full_corpus_answer(client: Any, lib: Library, q: Query, *, ledger: Any = None, model: str = MODEL,
                       pattern: str = "full_corpus") -> Answer:
    t0 = time.perf_counter()
    m = client.messages.create(**full_corpus_request(lib, q.text, model=model))
    cost = _record(ledger, m, pattern, q.qid, t0)
    a = Answer(pattern, q.qid, _text(m), calls=1, cost=cost, seconds=time.perf_counter() - t0, input_tokens=_in_tokens(m))
    u = m.usage
    a.retrieved = [("cache_read", getattr(u, "cache_read_input_tokens", 0) or 0),
                   ("cache_write", getattr(u, "cache_creation_input_tokens", 0) or 0)]
    a.ok = q.check(a.text)
    return a


# --------------------------------------------------------------------------- #
# 6. Fallback configuration: RAG first, agentic search when a trigger fires
# --------------------------------------------------------------------------- #
_EXHAUSTIVE = re.compile(r"\b(every|all|each|list)\b|\bwhich\b.*\b(companies|borrowers|issuers)\b|"
                         r"\b(largest|smallest|highest|lowest|most|least|rank|compare|below|above)\b", re.I)


def query_pattern(text: str) -> str:
    """Cheap, deterministic routing signal. Production would use a small classifier (M02.3) and measure it."""
    return "exhaustive" if _EXHAUSTIVE.search(text) else "lookup"


@dataclass
class FallbackConfig:
    route_patterns: tuple = ("exhaustive",)      # query patterns a top-k index cannot answer completely
    min_top_score: float = 6.0                   # BM25 floor: below it the index has nothing convincing
    stale_check: bool = True                     # a hit's company has a document newer than the index
    trust_insufficient: bool = True              # the model says the sources are not enough
    k: int = 20


def routed_answer(client: Any, index: BM25Index, tools: LibraryTools, lib: Library, q: Query, *,
                  cfg: FallbackConfig = FallbackConfig(), ledger: Any = None, model: str = MODEL) -> Answer:
    """RAG for what an index answers well; agentic search over the live store for the rest."""
    pre = []
    if query_pattern(q.text) in cfg.route_patterns:
        pre.append("pattern")
    hits = index.search(q.text, cfg.k)
    if hits and hits[0][1] < cfg.min_top_score:
        pre.append("low_score")
    if not hits:
        pre.append("no_hits")
    if cfg.stale_check:
        stale = sorted({c.company_id for c, _ in hits[:5] if c.company_id and lib.newer_than(c.company_id)})
        if stale:
            pre.append("stale:" + ",".join(stale))
    if pre:                                       # route before spending a RAG call
        a = agentic_answer(client, tools, q, ledger=ledger, model=model, pattern="routed")
        a.route, a.triggers = "agentic", pre
        return a
    r = rag_answer(client, index, q, k=cfg.k, ledger=ledger, model=model, pattern="routed")
    if cfg.trust_insufficient and "insufficient" in r.triggers:
        a = agentic_answer(client, tools, q, ledger=ledger, model=model, pattern="routed")
        a.route, a.triggers = "rag→agentic", ["insufficient"]
        a.calls += r.calls; a.cost += r.cost; a.seconds += r.seconds; a.input_tokens += r.input_tokens
        return a
    r.arch, r.route = "routed", "rag"
    return r


# --------------------------------------------------------------------------- #
# 7. Running and summarising
# --------------------------------------------------------------------------- #
def run_all(fn: Callable[[Query], Answer], queries: Sequence[Query], *, trials: int = 2, workers: int = 6,
            timeout_s: float = 600) -> list[Answer]:
    jobs = [q for q in queries for _ in range(trials)]
    out = []
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, q): q for q in jobs}
        for f in cf.as_completed(futs, timeout=timeout_s):
            q = futs[f]
            try:
                out.append(f.result())
            except Exception as e:              # a failed call is a failed trial, not a crash
                out.append(Answer("?", q.qid, "", ok=False, error=f"{type(e).__name__}: {e}"[:200]))
    order = {q.qid: i for i, q in enumerate(queries)}
    return sorted(out, key=lambda a: order.get(a.qid, 99))


def summarize(answers: Sequence[Answer], queries: Sequence[Query]) -> dict:
    pat = {q.qid: q.pattern for q in queries}
    by = defaultdict(list)
    for a in answers:
        by[pat.get(a.qid, "?")].append(bool(a.ok))
    n = max(len(answers), 1)
    return {"accuracy": sum(bool(a.ok) for a in answers) / n,
            "by_pattern": {p: f"{sum(v)}/{len(v)}" for p, v in sorted(by.items())},
            "p50_s": round(statistics.median([a.seconds for a in answers]), 1) if answers else 0.0,
            "calls_per_q": round(sum(a.calls for a in answers) / n, 1),
            "in_tokens_per_q": round(sum(a.input_tokens for a in answers) / n),
            "usd_per_q": round(sum(a.cost for a in answers) / n, 5)}


def comparison_table(results: dict, queries: Sequence[Query]) -> str:
    pats = sorted({q.pattern for q in queries})
    head = f"{'architecture':<26}{'acc':>6}" + "".join(f"{p:>12}" for p in pats) + f"{'p50 s':>8}{'calls/q':>9}{'in tok/q':>10}{'$/q':>10}"
    rows = [head]
    for name, ans in results.items():
        s = summarize(ans, queries)
        rows.append(f"{name:<26}{s['accuracy']:>6.0%}" + "".join(f"{s['by_pattern'].get(p, '-'):>12}" for p in pats)
                    + f"{s['p50_s']:>8}{s['calls_per_q']:>9}{s['in_tokens_per_q']:>10,}{s['usd_per_q']:>10.5f}")
    return "\n".join(rows)


# --------------------------------------------------------------------------- #
# 8. Selection: corpus shape + query pattern + latency + cost
# --------------------------------------------------------------------------- #
FULL_CORPUS_GUIDE = 200_000       # Anthropic: below ~200K tokens (~500 pages), include the whole knowledge base


@dataclass
class CorpusProfile:
    tokens: int
    change: str = "weekly"        # static | weekly | daily | realtime
    navigable: bool = False       # has structure a tool can walk (tables, ids, folders, sections)
    per_user_acl: bool = False    # different users may see different documents


@dataclass
class Workload:
    name: str
    queries_per_day: int
    mix: dict                     # {"lookup": .6, "exhaustive": .25, "fresh": .15}
    p50_latency_s: float
    max_usd_per_query: float
    needs_current: bool = False   # answers must reflect documents published minutes ago


@dataclass
class Decision:
    workload: str
    choice: str
    reasons: list
    rejected: dict
    config: dict = field(default_factory=dict)

    def explain(self) -> str:
        lines = [f"■ {self.workload}", f"  -> {self.choice}"] + [f"     because {r}" for r in self.reasons]
        lines += [f"  x {k}: {v}" for k, v in self.rejected.items()]
        if self.config:
            lines.append("  config: " + json.dumps(self.config))
        return "\n".join(lines)


def full_corpus_usd(tokens: int, *, model: str = MODEL, output_tokens: int = 150) -> float:
    """Per query with the corpus cached (cache read) and the question uncached."""
    from claudekit.token_budget import PRICE_BOOK
    r = PRICE_BOOK[model].rates_for(tokens)
    return (tokens * r.cache_read + 60 * r.input + output_tokens * r.output) / 1e6


def index_config(cp: CorpusProfile, wl: Workload) -> dict:
    """The configuration to specify once indexing is chosen (built in M04.8)."""
    fb = {"exhaustive_or_multi_hop": "agentic search over the live store",
          "low_score_or_no_hits": "agentic search, else answer 'not in the library'",
          "model_reports_insufficient": "agentic search",
          "source_newer_than_index": "agentic search / live read, and queue a re-index",
          "index_unavailable": "agentic search over the live store (degraded), never an ungrounded answer"}
    if wl.mix.get("exhaustive", 0) + wl.mix.get("multi_hop", 0) == 0:
        fb.pop("exhaustive_or_multi_hop")
    if not (wl.needs_current or cp.change in ("daily", "realtime")):
        fb.pop("source_newer_than_index")
    return {"chunking": "a few hundred tokens, on section boundaries",
            "contextual_retrieval": "Claude-generated 50-100 token context per chunk (document cached), "
                                    "used for BOTH the embedding and the BM25 index",
            "retrieval": "hybrid: contextual embeddings + contextual BM25", "rerank": "yes, then top-20 to the model",
            "acl": "filter by the caller's entitlements before ranking" if cp.per_user_acl else "none needed",
            "fallback": fb}


def select_architecture(cp: CorpusProfile, wl: Workload, *, measured: Optional[dict] = None,
                        model: str = MODEL, window: int = 1_000_000) -> Decision:
    """Rules from this lesson. `measured` may carry {"rag": {"usd_per_q", "p50_s"}, "agentic": {...}} from section 7."""
    m = measured or {}
    rag_usd = m.get("rag", {}).get("usd_per_q", 0.001)
    rag_s = m.get("rag", {}).get("p50_s", 3.0)
    ag_usd = m.get("agentic", {}).get("usd_per_q", 0.01)
    ag_s = m.get("agentic", {}).get("p50_s", 15.0)
    full_usd = full_corpus_usd(cp.tokens, model=model)
    broad = wl.mix.get("exhaustive", 0) + wl.mix.get("multi_hop", 0)
    rejected, reasons = {}, []

    # full corpus
    full_ok = True
    if cp.tokens > window * 0.8:
        rejected["full corpus"] = f"{cp.tokens:,} tokens do not fit the {window:,}-token window with headroom"
        full_ok = False
    elif cp.per_user_acl:
        rejected["full corpus"] = "every user would see every document (entitlements need per-user retrieval)"
        full_ok = False
    elif cp.tokens > FULL_CORPUS_GUIDE:
        rejected["full corpus"] = (f"{cp.tokens:,} tokens is above the ~200K guidance: paid on every call "
                                   f"(${full_usd:.4f}/query cached) and long material buries facts (M02.5)")
        full_ok = False
    elif cp.change == "realtime":
        rejected["full corpus"] = "the cached corpus would be re-written on every change"
        full_ok = False
    elif full_usd > wl.max_usd_per_query:
        rejected["full corpus"] = f"${full_usd:.4f}/query cached exceeds the ${wl.max_usd_per_query}/query budget"
        full_ok = False
    if full_ok:
        reasons.append(f"{cp.tokens:,} tokens fits in context below the ~200K guidance; cached it costs "
                       f"${full_usd:.5f}/query and sees every document, so exhaustive questions work")
        if cp.change in ("weekly", "daily"):
            reasons.append(f"a {cp.change} change re-writes the cache once per change; volume amortizes it")
        rejected["pre-built RAG"] = "an index adds a pipeline to build and keep fresh, for a corpus that already fits"
        rejected["agentic search"] = f"more calls and latency (~{ag_s:.0f}s p50) for no gain on a corpus in context"
        return Decision(wl.name, "full-corpus context (prompt cached)", reasons, rejected)

    agentic_ok = wl.p50_latency_s >= ag_s and wl.max_usd_per_query >= ag_usd
    rag_ok = wl.p50_latency_s >= rag_s and wl.max_usd_per_query >= rag_usd

    if (cp.change == "realtime" or (wl.needs_current and broad >= 0.4) or (cp.navigable and broad >= 0.5)) and agentic_ok:
        reasons.append("the corpus changes faster than an index can be rebuilt, or most questions are exhaustive/"
                       "multi-hop over navigable structure: the model must search the live source")
        rejected["pre-built RAG"] = "a top-k index answers lookups; it cannot know what it did not retrieve, and goes stale"
        return Decision(wl.name, "agentic search with tools", reasons, rejected)

    if rag_ok:
        cfg = index_config(cp, wl)
        if broad > 0 or wl.needs_current:
            choice = "pre-built RAG (contextual retrieval) + fallback to agentic search"
            reasons.append(f"lookups dominate ({wl.mix.get('lookup', 0):.0%}) and need ~{rag_s:.0f}s single-call "
                           f"latency; the {broad:.0%} exhaustive/multi-hop share and stale sources go to agentic search")
            if not agentic_ok:
                choice = "pre-built RAG (contextual retrieval) + honest 'not in the index' fallback"
                reasons[-1] = (f"lookups dominate ({wl.mix.get('lookup', 0):.0%}) and need ~{rag_s:.0f}s single-call "
                               f"latency; the {broad:.0%} exhaustive/multi-hop share cannot be answered within budget")
                cfg["fallback"] = {k: (v if "agentic" not in v else "answer 'not in the index' and offer an offline "
                                       "deep search") for k, v in cfg["fallback"].items()}
                reasons.append("agentic search is too slow for this latency budget, so the fallback degrades honestly")
        else:
            choice = "pre-built RAG (contextual retrieval)"
            reasons.append("lookup-only traffic at volume: one retrieval and one call per query")
        rejected["agentic search"] = (f"~{ag_s:.0f}s p50 and ${ag_usd:.4f}/query as the default path; "
                                      "kept only as the fallback" if agentic_ok else
                                      f"~{ag_s:.0f}s p50 exceeds the {wl.p50_latency_s}s budget")
        return Decision(wl.name, choice, reasons, rejected, cfg)

    if agentic_ok:
        reasons.append("only agentic search fits the constraints")
        return Decision(wl.name, "agentic search with tools", reasons, rejected)
    rejected["agentic search"] = f"~{ag_s:.0f}s p50 / ${ag_usd:.4f} exceeds the budget"
    rejected["pre-built RAG"] = f"~{rag_s:.0f}s p50 / ${rag_usd:.4f} exceeds the budget"
    return Decision(wl.name, "no architecture meets the constraints: relax latency or cost, or shrink the corpus",
                    ["every option violates a stated limit"], rejected)


def write_memo(path: Any, decisions: Sequence[Decision], *, results_table: str, recall_table: str, date: str) -> Any:
    from pathlib import Path
    p = Path(path)
    lines = [f"# Project A: retrieval architecture decision ({date})", "",
             "Generated by `M0406_RetrievalArchitecture.ipynb` from measured runs. Re-run the notebook to regenerate.", "",
             "## Measured on Project A's research library", "", "```", results_table, "```", "",
             "## Index quality (BM25, recall@k)", "", "```", recall_table, "```", "", "## Decisions", ""]
    for d in decisions:
        lines += [f"### {d.workload}", "", f"**Choice:** {d.choice}", ""] + [f"* {r}" for r in d.reasons]
        if d.rejected:
            lines += ["", "Rejected:"] + [f"* **{k}**: {v}" for k, v in d.rejected.items()]
        if d.config:
            lines += ["", "Index configuration (built in M04.8):", "", "```json", json.dumps(d.config, indent=1), "```"]
        lines.append("")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines))
    return p
