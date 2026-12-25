"""Layer 4, part 1: metadata. Describes the data, so that an ontology term leads to the right table and column.

The tools ask for terms of the ontology. This layer looks up in the metadata which data has this
meaning, and lets the connector read it. Every row comes back with its source.
"""
from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import yaml

HERE = Path(__file__).resolve().parent


class Embedder:
    """Local open-source embedding model from M04 (English, 512 numbers per text). Free, runs on this computer."""
    name, dim = "minishlab/potion-retrieval-32M", 512

    @cached_property
    def model(self):
        cache = HERE.parent / "M04" / ".models"
        if cache.exists():
            os.environ.setdefault("HF_HOME", str(cache))
            os.environ.setdefault("HF_HUB_OFFLINE", "1")         # the model is on this computer: no request to the internet
        from model2vec import StaticModel
        return StaticModel.from_pretrained(self.name)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for v in self.model.encode(list(texts)):
            length = float((v ** 2).sum()) ** .5 or 1.0
            out.append([float(x) / length for x in v])
        return out


def plain(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, dt.date) else v


class DataLayer:
    def __init__(self, neon: Any = None, astra: Any = None, embedder: Any = None, folder: Path = HERE / "metadata"):
        self.neon_meta = yaml.safe_load((folder / "neon.yaml").read_text())
        self.tables: dict[str, dict] = self.neon_meta["tables"]
        self.passages: dict = yaml.safe_load((folder / "astra.yaml").read_text())["collections"]["report_passage"]
        if neon is None or astra is None:
            from connectors import AstraConnector, NeonConnector
            neon, astra = neon or NeonConnector(self.neon_meta["schema"]), astra or AstraConnector(self.passages["collection"])
        self.neon, self.astra, self.embedder = neon, astra, embedder or Embedder()
        self.figure_table = next(t for t, m in self.tables.items() if m.get("term_group") == "figures")
        self._where: dict[str, str] = {}         # fact -> table
        for t, meta in self.tables.items():
            for term in meta.get("terms", {}):
                assert term not in self._where, f"two places for the term {term}"
                self._where[term] = t

    def describe(self, term: str) -> dict:
        """Metadata of the table that holds a term. Every term that is not a fact is a figure."""
        return self.tables[self._where.get(term, self.figure_table)]

    def is_internal(self, term: str) -> bool:
        return self.describe(term)["data"] == "internal"

    @staticmethod
    def _source(meta: dict, row: dict) -> str:
        page = row.get("pages") or row.get("page")
        return f"{meta['data']}: {meta['origin']} {row.get('document_id') or row.get('record_id')}" + (f", PDF page {page}" if page else "")

    def _clean(self, meta: dict, row: dict) -> dict:
        hide = ("document_id", "record_id", "page", "pages")
        unit = {"unit": f"{row['currency']} million"} if row.get("amount") is not None and row.get("currency") else {}      # all amounts are stored in million
        return {**{k: plain(v) for k, v in row.items() if k not in hide}, **unit, "source": self._source(meta, row)}

    def companies(self) -> list[dict]:
        return self.neon.select("company", list(self.tables["company"]["columns"]), order=["name"])

    def years(self) -> dict[str, set[int]]:
        """Fiscal years with figures, per company."""
        out: dict[str, set[int]] = {}
        for r in self.neon.select(self.figure_table, ["company_id", "fiscal_year"]):
            out.setdefault(r["company_id"], set()).add(r["fiscal_year"])
        return out

    def figures(self, terms: Iterable[str], company_ids: Sequence[str], years: Sequence[int]) -> dict[tuple, dict]:
        """(company, year, term) -> {amount, currency, labels, source}. A figure that the report doesn't state is not in the result."""
        meta = self.tables[self.figure_table]
        rows = self.neon.select(self.figure_table, list(meta["columns"]), [
            ("term", "in", list(terms)), ("company_id", "in", company_ids), ("fiscal_year", "in", years)])
        return {(r["company_id"], r["fiscal_year"], r["term"]): {
            "amount": plain(r["amount"]), "unit": f"{r['currency']} million", "line_in_report": r["labels"], "source": self._source(meta, r)} for r in rows}

    def records(self, term: str, company_ids: Sequence[str], years: Optional[Sequence[int]] = None, rule: Sequence = (),
                due_year: Optional[int] = None) -> list[dict]:
        """All rows that belong to a fact. rule = conditions of the ontology; the metadata adds its own."""
        t, meta = self._where[term], self.describe(term)
        where = [("company_id", "in", company_ids), *map(tuple, (meta["terms"][term] or {}).get("where", [])), *map(tuple, rule)]
        if years is not None and "fiscal_year" in meta["columns"]:
            where.append(("fiscal_year", "in", years))
        rows = self.neon.select(t, list(meta["columns"]), where, meta["key"])
        if due_year is not None:                 # a period can be longer than the year: say so instead of guessing
            first, last, (a, b) = dt.date(due_year, 1, 1), dt.date(due_year, 12, 31), meta["due"]
            rows = [{**r, "in_due_year": "completely" if r[a] >= first and r[b] and r[b] <= last else "period is longer than this year"}
                    for r in rows if r[a] <= last and (r[b] is None or r[b] >= first)]
        if "latest_by" in meta:
            newest: dict = {}
            for r in rows:
                newest[r["company_id"]] = max(r[meta["latest_by"]], newest.get(r["company_id"], r[meta["latest_by"]]))
            rows = [{**r, "is_current": r[meta["latest_by"]] == newest[r["company_id"]]} for r in rows]
        return [self._clean(meta, r) for r in rows]

    def search(self, query: str, company_ids: Sequence[str] = (), years: Sequence[int] = (), limit: int = 8) -> list[dict]:
        where: dict = {}
        if company_ids:
            where["company_id"] = {"$in": list(company_ids)}
        if years:
            where["fiscal_year"] = {"$in": list(years)}
        hits = self.astra.search(self.embedder.embed([query])[0], where, limit)
        return [{**self._clean(self.passages, {k: v for k, v in h.items() if k in self.passages["fields"]}),
                 "similarity": round(h["similarity"], 3)} for h in hits]
