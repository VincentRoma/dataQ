"""Fake Domo/Snowflake clients backed by SQLite.

The point is that the SQL the checks generate is really parsed and executed, so
a malformed identifier or aggregate shows up as a test failure rather than at
runtime against a live warehouse.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from api.domo_client import DomoColumn, DomoDataset, QueryResult
from api.snowflake_client import SnowflakeColumn, SnowflakeTable


def _connect(columns: list[tuple[str, str]], rows: list[tuple[Any, ...]], table: str) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    ddl = ", ".join(f'"{name}" {sql_type}' for name, sql_type in columns)
    conn.execute(f'CREATE TABLE "{table}" ({ddl})')
    placeholders = ", ".join("?" * len(columns))
    conn.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', rows)
    conn.commit()
    return conn


class FakeDomoClient:
    """Speaks the Domo dialect: backticks, and the dataset is named `table`."""

    def __init__(
        self,
        name: str,
        columns: list[tuple[str, str, str]],
        rows: list[tuple[Any, ...]],
        gate: Any = None,
    ):
        # columns: (name, sqlite_type, domo_type)
        self.name = name
        self._columns = columns
        self._conn = _connect([(c[0], c[1]) for c in columns], rows, "domo_data")
        self._row_count = len(rows)
        self._gate = gate  # optional threading.Event, to hold the run open
        self.queries: list[str] = []

    def get_dataset(self, dataset_id: str) -> DomoDataset:
        if self._gate is not None:
            self._gate.wait(timeout=10)
        return DomoDataset(
            id=dataset_id,
            name=self.name,
            row_count=self._row_count,
            column_count=len(self._columns),
            columns=[DomoColumn(name=c[0], type=c[2]) for c in self._columns],
        )

    def query(self, dataset_id: str, sql: str) -> QueryResult:
        del dataset_id
        self.queries.append(sql)
        translated = re.sub(r"\btable\b", '"domo_data"', sql)
        cursor = self._conn.execute(translated)
        columns = [d[0] for d in cursor.description]
        return QueryResult(columns=columns, rows=[list(r) for r in cursor.fetchall()])

    def close(self) -> None:
        self._conn.close()


class FakeSnowflakeClient:
    """Speaks the Snowflake dialect: double-quoted, fully-qualified names."""

    def __init__(self, columns: list[tuple[str, str, str]], rows: list[tuple[Any, ...]]):
        self._columns = columns
        self._conn = _connect([(c[0], c[1]) for c in columns], rows, "sf_data")
        self._row_count = len(rows)
        self.queries: list[str] = []

    def connect(self) -> Any:
        return self._conn

    def get_table(self, database: str, schema: str, name: str) -> SnowflakeTable:
        return SnowflakeTable(
            database=database,
            schema=schema,
            name=name,
            row_count=self._row_count,
            columns=[SnowflakeColumn(name=c[0], type=c[2]) for c in self._columns],
        )

    def query(self, sql: str, params: Any = None) -> tuple[list[str], list[list[Any]]]:
        del params
        self.queries.append(sql)
        # Collapse "DB"."SCHEMA"."TABLE" down to the local table.
        translated = re.sub(r'"[^"]+"\."[^"]+"\."[^"]+"', '"sf_data"', sql)
        cursor = self._conn.execute(translated)
        columns = [d[0] for d in cursor.description]
        return columns, [list(r) for r in cursor.fetchall()]

    def scalar(self, sql: str) -> Any:
        _, rows = self.query(sql)
        return rows[0][0] if rows and rows[0] else None

    def close(self) -> None:
        self._conn.close()


# ------------------------------------------------------------------- fixtures

# Domo-side naming uses spaces/title case; Snowflake uses UPPER_SNAKE. The
# checks must match them through the normalising column mapper.
DOMO_COLUMNS = [
    ("Order Id", "INTEGER", "LONG"),
    ("Order Date", "TEXT", "DATE"),
    ("Amount", "REAL", "DOUBLE"),
    ("Region", "TEXT", "STRING"),
]
SF_COLUMNS = [
    ("ORDER_ID", "INTEGER", "NUMBER"),
    ("ORDER_DATE", "TEXT", "DATE"),
    ("AMOUNT", "REAL", "FLOAT"),
    ("REGION", "TEXT", "VARCHAR"),
]

MATCHING_ROWS = [
    (1, "2024-01-01", 10.5, "East"),
    (2, "2024-01-02", 20.25, "West"),
    (3, "2024-02-15", 30.0, None),
    (4, "2024-03-31", 40.75, "East"),
]
