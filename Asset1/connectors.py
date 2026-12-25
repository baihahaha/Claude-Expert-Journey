"""Layer 4, part 2: data source connectors. They connect and read; they know no banking terms.

Connection details come from environment variables or from Asset1/.env, which git ignores. They are never printed.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
for _name in ("httpx", "httpx2", "astrapy"):      # their log lines show the address of the database
    logging.getLogger(_name).setLevel(logging.WARNING)
Filter = tuple[str, str, Any]                    # (column, "in" | ">=" | "<=" | "is stated", value)


class ConnectorError(Exception):
    """A data source can't be reached or refused the request. The message never contains connection details."""


def setting(name: str) -> str:
    load_dotenv(HERE / ".env")
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConnectorError(f"{name} is empty. Please fill it in in Asset1/.env.")
    return value


class NeonConnector:
    """Reads from Neon PostgreSQL. read_only=True (the default) makes the database refuse every change in this session."""

    def __init__(self, schema: str, *, read_only: bool = True):
        self.schema, self.read_only, self._conn = schema, read_only, None
        self._lock = threading.Lock()            # several questions at the same time share one connection

    def connection(self):
        import psycopg
        if self._conn is None or self._conn.closed:
            url = setting("NEON_DATABASE_URL")
            try:
                self._conn = psycopg.connect(url, connect_timeout=20)
                self._conn.read_only = self.read_only      # works only without autocommit: every transaction starts as READ ONLY
            except psycopg.Error as e:
                raise ConnectorError(f"Neon: no connection ({type(e).__name__}).") from None
        return self._conn

    def select(self, table: str, columns: Sequence[str], where: Iterable[Filter] = (), order: Sequence[str] = ()) -> list[dict]:
        import psycopg
        from psycopg import sql
        parts, values = [], []
        for col, op, val in where:
            if op == "in":
                parts.append(sql.SQL("{} = ANY(%s)").format(sql.Identifier(col)))
                values.append(list(val))
            elif op == "is stated":
                parts.append(sql.SQL("{} IS NOT NULL").format(sql.Identifier(col)))
            elif op in (">=", "<="):
                parts.append(sql.SQL("{} " + op + " %s").format(sql.Identifier(col)))
                values.append(val)
            else:
                raise ValueError(f"unknown filter {op}")
        q = sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Identifier(self.schema, table))
        if parts:
            q += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(parts)
        if order:
            q += sql.SQL(" ORDER BY ") + sql.SQL(", ").join(map(sql.Identifier, order))
        for attempt in (1, 2):                   # Neon sleeps after 5 minutes and closes the connection
            try:
                with self._lock, (conn := self.connection()).transaction(), conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                    return cur.execute(q, values).fetchall()
            except psycopg.OperationalError as e:
                self.close()
                if attempt == 2:
                    raise ConnectorError(f"Neon: connection lost ({type(e).__name__}).") from None
            except psycopg.Error as e:
                raise ConnectorError(f"Neon: query refused ({type(e).__name__}). Is the data loaded?") from None
        raise AssertionError("not reached")

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class AstraConnector:
    """Finds text by meaning in Astra DB."""

    def __init__(self, collection: str):
        self.name, self._db = collection, None

    def database(self):
        from astrapy import DataAPIClient
        if self._db is None:
            self._db = DataAPIClient(setting("ASTRA_DB_APPLICATION_TOKEN")).get_database(setting("ASTRA_DB_API_ENDPOINT"))
        return self._db

    def search(self, vector: Sequence[float], where: Optional[dict] = None, limit: int = 5) -> list[dict]:
        from astrapy.exceptions import DataAPIException
        from httpx import HTTPError
        try:
            found = self.database().get_collection(self.name).find(
                where or {}, sort={"$vector": list(vector)}, limit=limit, include_similarity=True, projection={"$vector": False})
            return [{("similarity" if k == "$similarity" else k): v for k, v in d.items() if k != "_id"} for d in found]
        except (DataAPIException, HTTPError, ValueError) as e:
            raise ConnectorError(f"Astra DB: search failed ({type(e).__name__}).") from None
