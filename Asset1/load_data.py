"""Load step 2: puts the tables and the report text into Neon and Astra DB. Can be repeated at any time: it replaces only Asset1's own tables.

    python load_data.py            both
    python load_data.py neon       or astra: only one of them
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

from connectors import AstraConnector, ConnectorError, NeonConnector
from data_layer import DataLayer, Embedder

HERE = Path(__file__).resolve().parent
TYPES = {"text": "text", "integer": "integer", "numeric": "numeric", "date": "date", "boolean": "boolean"}


def table_rows(table: str, meta: dict) -> list[list]:
    with (HERE / "data" / meta["data"] / "tables" / f"{table}.csv").open() as fh:
        return [[v or None for v in r.values()] for r in csv.DictReader(fh)]


def load_neon(layer: DataLayer) -> dict[str, int]:
    from psycopg import sql
    schema, counts = layer.neon_meta["schema"], {}
    conn = NeonConnector(schema, read_only=False).connection()
    with conn, conn.cursor() as cur:             # one transaction: everything or nothing
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
        for t, meta in layer.tables.items():
            name = sql.Identifier(schema, t)
            cols = [sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL(TYPES[m["type"]])) for c, m in meta["columns"].items()]
            key = sql.SQL("PRIMARY KEY ({})").format(sql.SQL(", ").join(map(sql.Identifier, meta["key"])))
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(name))
            cur.execute(sql.SQL("CREATE TABLE {} ({})").format(name, sql.SQL(", ").join([*cols, key])))
            rows = table_rows(t, meta)
            with cur.copy(sql.SQL("COPY {} FROM STDIN").format(name)) as copy:
                for r in rows:
                    copy.write_row(r)
            counts[t] = len(rows)
    return counts


def english_lines(text: str) -> list[str]:
    """One report prints Chinese next to English, and the Chinese comes out of the PDF as loose signs. Keep the English lines."""
    out = []
    for line in text.translate({0xA7: "'", 0xA8: '"', 0xA9: '"'}).splitlines():      # quotation marks of the same report
        latin = re.sub(r"[^\x20-\x7e\u00a0-\u024f\u2013\u2014\u2018-\u201d\u2022\u20ac]+", " ", line)
        words = re.findall(r"[A-Za-z]{3,}", latin)
        loose = re.findall(r"(?<![A-Za-z0-9(])[b-zB-HJ-Z](?![A-Za-z0-9).&])", latin)
        if latin.strip() and (len(words) >= 2 or not loose and (words or re.search(r"\d{2}", latin))):
            out.append(" ".join(latin.split()))
    return out


def cut(text: str, length: int) -> list[str]:
    """Passages that end at the end of a sentence if possible."""
    out, now = [], ""
    for s in re.split(r"(?<=[.;:])\s+(?=[A-Z0-9(])", text):
        for part in [s[i:i + length] for i in range(0, len(s), length)]:
            if now and len(now) + len(part) > length:
                out.append(now)
                now = ""
            now = f"{now} {part}".strip()
    return [*out, now] if now else out


def passages(layer: DataLayer) -> list[dict]:
    """The text of the kept report pages in short passages."""
    from read_reports import REPORTS, YEAR, page_texts
    out = []
    for key, report in REPORTS.items():
        for page, text in page_texts(key).items():
            kind = next((t for t in layer.passages["page_types"] if page in report["pages"][t]), None)
            for n, part in enumerate(cut(" ".join(english_lines(text)), layer.passages["passage_length"]) if kind else [], 1):
                doc = f"{key}-AR-{YEAR}"
                out.append({"_id": f"{doc}#{page}-{n}", "document_id": doc, "company_id": key, "company": report["name"], "fiscal_year": YEAR,
                            "page_type": kind, "page": page, "text": part})
    return out


def with_vectors(docs: list[dict], embedder: Embedder) -> list[dict]:
    vectors = embedder.embed([f"{d['company']}. {d['page_type'].replace('_', ' ')}. {d['text']}" for d in docs])
    return [{**d, "$vector": v} for d, v in zip(docs, vectors)]


def load_astra(layer: DataLayer) -> int:
    from astrapy.constants import VectorMetric
    from astrapy.info import CollectionDefinition
    name = layer.passages["collection"]
    db = AstraConnector(name).database()
    if name in db.list_collection_names():
        col = db.get_collection(name)
        col.delete_many({})
    else:
        col = db.create_collection(name, definition=CollectionDefinition.builder().with_vector_dimension(Embedder.dim)
                                   .with_vector_metric(VectorMetric.DOT_PRODUCT).build())
    docs = with_vectors(passages(layer), layer.embedder)
    col.insert_many(docs)
    return len(docs)


def main(what: list[str]) -> int:
    layer, failed = DataLayer(), 0
    for name, load in (("neon", load_neon), ("astra", load_astra)):
        if what and name not in what:
            continue
        try:
            print(f"{name}: loaded", load(layer))
        except ConnectorError as e:
            print(f"{name}: {e}")
            failed = 1
        except Exception as e:                   # no full message: it could contain connection details
            print(f"{name}: failed ({type(e).__name__})")
            failed = 1
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
