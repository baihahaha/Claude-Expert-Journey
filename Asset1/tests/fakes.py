"""Stand-ins for the two connectors, so that the tools can be tested without accounts. They read the files in data/."""
import csv
import datetime as dt
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAST = {"text": str, "integer": int, "numeric": Decimal, "date": dt.date.fromisoformat, "boolean": lambda v: v == "true"}


class FileNeon:
    def __init__(self, tables):
        self.tables = tables

    def select(self, table, columns, where=(), order=()):
        meta = self.tables[table]
        with (ROOT / "data" / meta["data"] / "tables" / f"{table}.csv").open() as fh:
            rows = [{k: (CAST[meta["columns"][k]["type"]](v) if v else None) for k, v in r.items()} for r in csv.DictReader(fh)]
        test = {"in": lambda a, b: a in b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, "is stated": lambda a, b: a is not None}
        rows = [r for r in rows if all(test[op](r[c], v) for c, op, v in where)]
        rows.sort(key=lambda r: [r[c] for c in order])
        return [{c: r[c] for c in columns} for r in rows]


class FileAstra:
    def __init__(self, docs):
        self.docs = docs

    def search(self, vector, where=None, limit=8):
        ok = [d for d in self.docs if all(d[k] in v["$in"] for k, v in (where or {}).items())]
        sim = lambda d: (1 + sum(a * b for a, b in zip(vector, d["$vector"]))) / 2      # same scale as Astra DB
        top = sorted(ok, key=sim, reverse=True)[:limit]
        return [{**{k: v for k, v in d.items() if k not in ("_id", "$vector")}, "similarity": sim(d)} for d in top]
