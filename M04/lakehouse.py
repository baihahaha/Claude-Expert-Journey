"""lakehouse: Project A seed data for M04, the credit-exposure mart plus the M03 filings mart.

`gold.credit_exposures` is a stand-in for the bank's exposure table: one row per facility, per
desk, for the six (fictional) companies in `agentkit.filings`. It is deterministic (seeded) so
notebook results and tests are reproducible. Amounts are USD millions.

Ember Analytics (EMBR) has NO exposure rows on purpose: a correct "zero" answer is an empty
result, which M04.1 uses to separate "no data" from "the query failed".

`CreditSystem` is the downstream system of record for credit-limit change requests. It applies
each request it receives, and it de-duplicates on an idempotency key when one is supplied.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Optional

from agentkit import filings  # noqa: F401  (re-exported: the filings mart lives in M03)

DESKS = ("corporate_lending", "trade_finance", "markets", "treasury_services")
PRODUCTS = {
    "corporate_lending": ("term_loan", "revolver"),
    "trade_finance": ("letter_of_credit", "supply_chain_finance"),
    "markets": ("fx_forward", "interest_rate_swap"),
    "treasury_services": ("overdraft", "cash_pooling"),
}
STATUSES = ("active", "active", "active", "watchlist", "closed")
RATINGS = {"ALDR": "BBB", "BRWF": "BB-", "CBGE": "A-", "DNMR": "B", "FNWK": "BBB-"}
EXPOSED = ("ALDR", "BRWF", "CBGE", "DNMR", "FNWK")     # EMBR: no exposure on purpose
ROWS_PER_COMPANY = 48                                   # 5 x 48 = 240 rows


def _build(seed: int = 7) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for cid in EXPOSED:
        for i in range(ROWS_PER_COMPANY):
            desk = DESKS[i % len(DESKS)]
            limit = round(rng.uniform(5, 120), 1)
            drawn = round(limit * rng.uniform(0.0, 0.95), 1)
            rows.append({
                "facility_id": f"FAC-{cid}-{i + 1:03d}",
                "company_id": cid,
                "desk": desk,
                "product": rng.choice(PRODUCTS[desk]),
                "status": rng.choice(STATUSES),
                "limit_musd": limit,
                "drawn_musd": drawn,
                "currency": rng.choice(("USD", "USD", "EUR", "GBP")),
                "rating": RATINGS[cid],
                "booking_entity": rng.choice(("London", "New York", "Singapore")),
                "relationship_manager": f"rm_{rng.randint(100, 999)}",
                "last_review": f"2026-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}",
                "maturity": f"20{rng.randint(27, 33)}-{rng.randint(1, 12):02d}-01",
            })
    return rows


EXPOSURES: list[dict] = _build()


def exposures(company_id: Optional[str] = None, *, desk: Optional[str] = None,
              status: Optional[str] = None) -> list[dict]:
    """Filter gold.credit_exposures. Closed facilities are included unless status filters them out."""
    return [r for r in EXPOSURES
            if (company_id is None or r["company_id"] == company_id)
            and (desk is None or r["desk"] == desk)
            and (status is None or r["status"] == status)]


def drawn_by_desk(company_id: str, *, open_only: bool = True) -> dict[str, float]:
    """Ground truth for grading: drawn USD m per desk (closed facilities excluded by default)."""
    out: dict[str, float] = {}
    for r in exposures(company_id):
        if open_only and r["status"] == "closed":
            continue
        out[r["desk"]] = round(out.get(r["desk"], 0.0) + r["drawn_musd"], 1)
    return out


# ---------------------------------------------------------------------------
# Downstream system of record for side-effecting calls
# ---------------------------------------------------------------------------
class KeyConflict(Exception):
    """The idempotency key was already used for a request with different material fields."""

    def __init__(self, existing: dict):
        super().__init__(existing["request_id"])
        self.existing = existing


@dataclass
class CreditSystem:
    """Applies limit-change requests. With an idempotency key, a repeat returns the original request
    (same fingerprint) or raises KeyConflict (different fingerprint). Without a key, every call is new."""
    requests: list[dict] = field(default_factory=list)
    by_key: dict[str, tuple[str, dict]] = field(default_factory=dict)

    def submit(self, request: dict, *, idempotency_key: Optional[str] = None,
               fingerprint: str = "") -> tuple[dict, bool]:
        """Returns (stored_request, replayed)."""
        if idempotency_key and idempotency_key in self.by_key:
            fp, stored = self.by_key[idempotency_key]
            if fp != fingerprint:
                raise KeyConflict(stored)
            return stored, True
        stored = {"request_id": f"LCR-{len(self.requests) + 1:04d}", **request, "status": "pending_approval"}
        self.requests.append(stored)
        if idempotency_key:
            self.by_key[idempotency_key] = (fingerprint, stored)
        return stored, False

    @property
    def effects(self) -> int:
        return len(self.requests)
