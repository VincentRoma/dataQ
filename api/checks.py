"""Built-in Domo vs Snowflake comparisons.

Every check takes a `CheckContext`, runs one query per side, and returns a
`CheckResult` whose `details` payload is what the dashboard renders.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterable

from .domo_client import DomoClient, quote_ident as domo_ident
from .models import ComparisonPair, RunSettings
from .snowflake_client import SnowflakeClient, quote_ident as sf_ident

# Domo's query API always refers to the dataset under test as `table`.
DOMO_TABLE = "table"

PASS, FAIL, WARN, ERROR, SKIPPED = "pass", "fail", "warn", "error", "skipped"


@dataclass
class CheckResult:
    id: str
    label: str
    status: str
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    queries: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "summary": self.summary,
            "details": self.details,
            "durationMs": self.duration_ms,
            "queries": self.queries,
        }


@dataclass
class CheckContext:
    domo: DomoClient
    snowflake: SnowflakeClient
    pair: ComparisonPair
    settings: RunSettings
    domo_columns: list[str] = field(default_factory=list)
    domo_column_types: dict[str, str] = field(default_factory=dict)
    sf_columns: list[str] = field(default_factory=list)
    sf_column_types: dict[str, str] = field(default_factory=dict)

    @property
    def sf_table(self) -> str:
        p = self.pair
        return f"{sf_ident(p.snowflake_database)}.{sf_ident(p.snowflake_schema)}.{sf_ident(p.snowflake_table)}"

    def domo_where(self) -> str:
        return f" WHERE {self.pair.domo_filter}" if self.pair.domo_filter.strip() else ""

    def sf_where(self) -> str:
        return f" WHERE {self.pair.snowflake_filter}" if self.pair.snowflake_filter.strip() else ""

    def common_columns(self) -> list[tuple[str, str]]:
        """(domo_name, snowflake_name) pairs matched case/format-insensitively."""
        return match_columns(self.domo_columns, self.sf_columns)

    def resolve(self, name: str) -> tuple[str, str] | None:
        """Map a user-supplied column name onto both sides."""
        target = _norm_key(name)
        domo_hit = next((c for c in self.domo_columns if _norm_key(c) == target), None)
        sf_hit = next((c for c in self.sf_columns if _norm_key(c) == target), None)
        if domo_hit is None or sf_hit is None:
            return None
        return domo_hit, sf_hit


# --------------------------------------------------------------------- helpers


def _norm_key(name: str) -> str:
    """`Order Date`, `order_date` and `ORDERDATE` all collapse to the same key."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def match_columns(left: Iterable[str], right: Iterable[str]) -> list[tuple[str, str]]:
    right_index = {_norm_key(c): c for c in right}
    return [(c, right_index[_norm_key(c)]) for c in left if _norm_key(c) in right_index]


def _to_number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def numbers_match(a: Any, b: Any, tolerance: float) -> bool:
    left, right = _to_number(a), _to_number(b)
    if left is None or right is None:
        return left is None and right is None
    if left == right:
        return True
    scale = max(abs(left), abs(right))
    if scale == 0:
        return True
    return abs(left - right) / scale <= Decimal(str(tolerance))


def norm_temporal(value: Any) -> str | None:
    """Normalise a date/datetime to a comparable ISO string.

    Midnight timestamps collapse to a plain date so a Domo DATE and a Snowflake
    TIMESTAMP of the same day compare equal.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()

    text = str(value).strip()
    if not text:
        return None
    text = text.replace("T", " ")
    text = re.sub(r"\.\d+$", "", text)
    text = re.sub(r"\s*(Z|[+-]\d{2}:?\d{2})$", "", text)
    if text.endswith(" 00:00:00"):
        text = text[: -len(" 00:00:00")]
    return text


def norm_value(value: Any) -> str:
    """Canonical string form for set membership (ID comparison)."""
    if value is None:
        return "\x00NULL"
    if isinstance(value, (datetime, date)):
        return norm_temporal(value) or ""
    number = _to_number(value)
    if number is not None:
        return format(number.normalize(), "f")
    return str(value).strip()


def _status(ok: bool) -> str:
    return PASS if ok else FAIL


def _chunks(items: list[Any], size: int) -> Iterable[list[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


# ---------------------------------------------------------------------- checks


def check_row_count(ctx: CheckContext) -> CheckResult:
    domo_sql = f"SELECT COUNT(*) AS row_count FROM {DOMO_TABLE}{ctx.domo_where()}"
    sf_sql = f"SELECT COUNT(*) AS ROW_COUNT FROM {ctx.sf_table}{ctx.sf_where()}"

    domo_value = _to_number(ctx.domo.query(ctx.pair.domo_dataset_id, domo_sql).scalar()) or Decimal(0)
    sf_value = _to_number(ctx.snowflake.scalar(sf_sql)) or Decimal(0)

    delta = domo_value - sf_value
    pct = float(abs(delta) / sf_value * 100) if sf_value else (0.0 if delta == 0 else 100.0)
    ok = delta == 0

    return CheckResult(
        id="row_count",
        label="Row count",
        status=_status(ok),
        summary=(
            f"{int(domo_value):,} rows on both sides"
            if ok
            else f"Domo {int(domo_value):,} vs Snowflake {int(sf_value):,} ({delta:+,} / {pct:.4g}%)"
        ),
        details={
            "kind": "scalar",
            "rows": [
                {
                    "metric": "row_count",
                    "domo": int(domo_value),
                    "snowflake": int(sf_value),
                    "delta": int(delta),
                    "deltaPct": round(pct, 6),
                    "match": ok,
                }
            ],
        },
        queries={"domo": domo_sql, "snowflake": sf_sql},
    )


def check_column_schema(ctx: CheckContext) -> CheckResult:
    domo_index = {_norm_key(c): c for c in ctx.domo_columns}
    sf_index = {_norm_key(c): c for c in ctx.sf_columns}

    rows: list[dict[str, Any]] = []
    for key in sorted(set(domo_index) | set(sf_index)):
        domo_name, sf_name = domo_index.get(key), sf_index.get(key)
        rows.append(
            {
                "column": domo_name or sf_name,
                "domo": domo_name,
                "domoType": ctx.domo_column_types.get(domo_name or "", None),
                "snowflake": sf_name,
                "snowflakeType": ctx.sf_column_types.get(sf_name or "", None),
                "match": bool(domo_name and sf_name),
                "exactName": domo_name == sf_name,
            }
        )

    only_domo = [r["column"] for r in rows if not r["snowflake"]]
    only_sf = [r["column"] for r in rows if not r["domo"]]
    renamed = [r["column"] for r in rows if r["match"] and not r["exactName"]]

    if only_domo or only_sf:
        status, summary = FAIL, (
            f"{len(only_domo)} column(s) only in Domo, {len(only_sf)} only in Snowflake"
        )
    elif renamed:
        status, summary = WARN, f"All {len(rows)} columns present; {len(renamed)} differ only in naming style"
    else:
        status, summary = PASS, f"All {len(rows)} columns match"

    return CheckResult(
        id="column_schema",
        label="Column schema",
        status=status,
        summary=summary,
        details={
            "kind": "columns",
            "rows": rows,
            "onlyDomo": only_domo,
            "onlySnowflake": only_sf,
            "renamed": renamed,
        },
    )


def check_date_range(ctx: CheckContext) -> CheckResult:
    if not ctx.pair.date_column:
        return CheckResult("date_range", "Date range", SKIPPED, "No date column selected.")

    resolved = ctx.resolve(ctx.pair.date_column)
    if resolved is None:
        return CheckResult(
            "date_range",
            "Date range",
            ERROR,
            f"Column '{ctx.pair.date_column}' is not present on both sides.",
        )
    domo_col, sf_col = resolved

    domo_sql = (
        f"SELECT MIN({domo_ident(domo_col)}) AS min_value, MAX({domo_ident(domo_col)}) AS max_value "
        f"FROM {DOMO_TABLE}{ctx.domo_where()}"
    )
    sf_sql = (
        f"SELECT MIN({sf_ident(sf_col)}) AS MIN_VALUE, MAX({sf_ident(sf_col)}) AS MAX_VALUE "
        f"FROM {ctx.sf_table}{ctx.sf_where()}"
    )

    domo_row = (ctx.domo.query(ctx.pair.domo_dataset_id, domo_sql).rows or [[None, None]])[0]
    _, sf_rows = ctx.snowflake.query(sf_sql)
    sf_row = (sf_rows or [[None, None]])[0]

    rows = []
    for label, domo_raw, sf_raw in (
        ("min", domo_row[0], sf_row[0]),
        ("max", domo_row[1], sf_row[1]),
    ):
        domo_norm, sf_norm = norm_temporal(domo_raw), norm_temporal(sf_raw)
        rows.append(
            {
                "metric": f"{label}({domo_col})",
                "domo": domo_norm,
                "snowflake": sf_norm,
                "match": domo_norm == sf_norm,
            }
        )

    mismatches = [r for r in rows if not r["match"]]
    return CheckResult(
        id="date_range",
        label="Date range",
        status=_status(not mismatches),
        summary=(
            f"{rows[0]['domo']} → {rows[1]['domo']} on both sides"
            if not mismatches
            else f"{len(mismatches)} bound(s) differ: " + ", ".join(r["metric"] for r in mismatches)
        ),
        details={"kind": "scalar", "rows": rows, "column": domo_col},
        queries={"domo": domo_sql, "snowflake": sf_sql},
    )


def check_null_counts(ctx: CheckContext) -> CheckResult:
    pairs = (
        [p for p in (ctx.resolve(c) for c in ctx.pair.null_check_columns) if p]
        if ctx.pair.null_check_columns
        else ctx.common_columns()
    )
    if not pairs:
        return CheckResult("null_counts", "Null counts", SKIPPED, "No shared columns to check.")

    domo_counts: dict[str, Decimal] = {}
    sf_counts: dict[str, Decimal] = {}
    domo_sql_parts: list[str] = []
    sf_sql_parts: list[str] = []

    # One query per batch of columns keeps the SELECT list a sane size.
    for batch in _chunks(pairs, 40):
        domo_select = ", ".join(
            f"SUM(CASE WHEN {domo_ident(d)} IS NULL THEN 1 ELSE 0 END) AS n{i}"
            for i, (d, _) in enumerate(batch)
        )
        sf_select = ", ".join(
            f"SUM(CASE WHEN {sf_ident(s)} IS NULL THEN 1 ELSE 0 END) AS N{i}"
            for i, (_, s) in enumerate(batch)
        )
        domo_sql = f"SELECT {domo_select} FROM {DOMO_TABLE}{ctx.domo_where()}"
        sf_sql = f"SELECT {sf_select} FROM {ctx.sf_table}{ctx.sf_where()}"
        domo_sql_parts.append(domo_sql)
        sf_sql_parts.append(sf_sql)

        domo_row = (ctx.domo.query(ctx.pair.domo_dataset_id, domo_sql).rows or [[]])[0]
        _, sf_result = ctx.snowflake.query(sf_sql)
        sf_row = (sf_result or [[]])[0]

        for i, (domo_col, _) in enumerate(batch):
            domo_counts[domo_col] = _to_number(domo_row[i] if i < len(domo_row) else None) or Decimal(0)
            sf_counts[domo_col] = _to_number(sf_row[i] if i < len(sf_row) else None) or Decimal(0)

    rows = []
    for domo_col, _ in pairs:
        domo_value, sf_value = domo_counts[domo_col], sf_counts[domo_col]
        rows.append(
            {
                "column": domo_col,
                "domo": int(domo_value),
                "snowflake": int(sf_value),
                "delta": int(domo_value - sf_value),
                "match": domo_value == sf_value,
            }
        )

    mismatches = [r for r in rows if not r["match"]]
    return CheckResult(
        id="null_counts",
        label="Null counts",
        status=_status(not mismatches),
        summary=(
            f"Null counts agree across {len(rows)} columns"
            if not mismatches
            else f"{len(mismatches)} of {len(rows)} columns differ"
        ),
        details={"kind": "perColumn", "rows": rows},
        queries={"domo": "\n\n".join(domo_sql_parts), "snowflake": "\n\n".join(sf_sql_parts)},
    )


def check_id_set_diff(ctx: CheckContext) -> CheckResult:
    if not ctx.pair.key_columns:
        return CheckResult("id_set_diff", "ID set diff", SKIPPED, "No key column(s) selected.")

    resolved = [ctx.resolve(c) for c in ctx.pair.key_columns]
    missing = [c for c, r in zip(ctx.pair.key_columns, resolved) if r is None]
    if missing:
        return CheckResult(
            "id_set_diff",
            "ID set diff",
            ERROR,
            f"Key column(s) not on both sides: {', '.join(missing)}",
        )
    key_pairs = [r for r in resolved if r]
    limit = max(1, ctx.settings.id_sample_limit)

    domo_select = ", ".join(domo_ident(d) for d, _ in key_pairs)
    sf_select = ", ".join(sf_ident(s) for _, s in key_pairs)
    domo_sql = (
        f"SELECT DISTINCT {domo_select} FROM {DOMO_TABLE}{ctx.domo_where()} LIMIT {limit + 1}"
    )
    sf_sql = f"SELECT DISTINCT {sf_select} FROM {ctx.sf_table}{ctx.sf_where()} LIMIT {limit + 1}"

    domo_rows = ctx.domo.query(ctx.pair.domo_dataset_id, domo_sql).rows
    _, sf_rows = ctx.snowflake.query(sf_sql)

    domo_truncated = len(domo_rows) > limit
    sf_truncated = len(sf_rows) > limit
    domo_keys = {tuple(norm_value(v) for v in row) for row in domo_rows[:limit]}
    sf_keys = {tuple(norm_value(v) for v in row) for row in sf_rows[:limit]}

    only_domo = sorted(domo_keys - sf_keys)
    only_sf = sorted(sf_keys - domo_keys)
    sample = 200

    truncated = domo_truncated or sf_truncated
    if truncated:
        status = WARN
        summary = (
            f"Compared the first {limit:,} distinct keys per side — one or both were "
            "truncated, so the diff is partial. Raise the ID sample limit for a full check."
        )
    elif only_domo or only_sf:
        status = FAIL
        summary = f"{len(only_domo):,} key(s) only in Domo, {len(only_sf):,} only in Snowflake"
    else:
        status = PASS
        summary = f"All {len(domo_keys):,} distinct keys match"

    return CheckResult(
        id="id_set_diff",
        label="ID set diff",
        status=status,
        summary=summary,
        details={
            "kind": "idDiff",
            "keyColumns": [d for d, _ in key_pairs],
            "domoDistinct": len(domo_keys),
            "snowflakeDistinct": len(sf_keys),
            "inBoth": len(domo_keys & sf_keys),
            "onlyDomoCount": len(only_domo),
            "onlySnowflakeCount": len(only_sf),
            "onlyDomo": [list(k) for k in only_domo[:sample]],
            "onlySnowflake": [list(k) for k in only_sf[:sample]],
            "sampleLimit": sample,
            "truncated": truncated,
            "scanLimit": limit,
        },
        queries={"domo": domo_sql, "snowflake": sf_sql},
    )


_NUMERIC_SF_TYPES = ("NUMBER", "DECIMAL", "NUMERIC", "INT", "BIGINT", "SMALLINT", "TINYINT", "BYTEINT", "FLOAT", "DOUBLE", "REAL")
_NUMERIC_DOMO_TYPES = ("LONG", "DOUBLE", "DECIMAL", "FLOAT", "INTEGER", "NUMBER")


def _infer_numeric_columns(ctx: CheckContext) -> list[tuple[str, str]]:
    out = []
    for domo_col, sf_col in ctx.common_columns():
        domo_type = (ctx.domo_column_types.get(domo_col) or "").upper()
        sf_type = (ctx.sf_column_types.get(sf_col) or "").upper()
        domo_numeric = any(t in domo_type for t in _NUMERIC_DOMO_TYPES)
        sf_numeric = any(sf_type.startswith(t) for t in _NUMERIC_SF_TYPES)
        if domo_numeric and sf_numeric:
            out.append((domo_col, sf_col))
    return out


def check_numeric_aggregates(ctx: CheckContext) -> CheckResult:
    if ctx.pair.numeric_columns:
        pairs = [p for p in (ctx.resolve(c) for c in ctx.pair.numeric_columns) if p]
    else:
        pairs = _infer_numeric_columns(ctx)

    if not pairs:
        return CheckResult(
            "numeric_aggregates",
            "Numeric aggregates",
            SKIPPED,
            "No shared numeric columns found.",
        )

    tolerance = ctx.settings.numeric_tolerance
    aggregates = ("SUM", "AVG", "MIN", "MAX")
    rows: list[dict[str, Any]] = []
    domo_sql_parts: list[str] = []
    sf_sql_parts: list[str] = []

    for batch in _chunks(pairs, 15):
        domo_select = ", ".join(
            f"{agg}({domo_ident(d)}) AS a{i}_{j}"
            for i, (d, _) in enumerate(batch)
            for j, agg in enumerate(aggregates)
        )
        sf_select = ", ".join(
            f"{agg}({sf_ident(s)}) AS A{i}_{j}"
            for i, (_, s) in enumerate(batch)
            for j, agg in enumerate(aggregates)
        )
        domo_sql = f"SELECT {domo_select} FROM {DOMO_TABLE}{ctx.domo_where()}"
        sf_sql = f"SELECT {sf_select} FROM {ctx.sf_table}{ctx.sf_where()}"
        domo_sql_parts.append(domo_sql)
        sf_sql_parts.append(sf_sql)

        domo_row = (ctx.domo.query(ctx.pair.domo_dataset_id, domo_sql).rows or [[]])[0]
        _, sf_result = ctx.snowflake.query(sf_sql)
        sf_row = (sf_result or [[]])[0]

        for i, (domo_col, _) in enumerate(batch):
            for j, agg in enumerate(aggregates):
                index = i * len(aggregates) + j
                domo_value = domo_row[index] if index < len(domo_row) else None
                sf_value = sf_row[index] if index < len(sf_row) else None
                match = numbers_match(domo_value, sf_value, tolerance)
                domo_num, sf_num = _to_number(domo_value), _to_number(sf_value)
                rows.append(
                    {
                        "column": domo_col,
                        "aggregate": agg,
                        "domo": float(domo_num) if domo_num is not None else None,
                        "snowflake": float(sf_num) if sf_num is not None else None,
                        "delta": float(domo_num - sf_num) if domo_num is not None and sf_num is not None else None,
                        "match": match,
                    }
                )

    mismatches = [r for r in rows if not r["match"]]
    return CheckResult(
        id="numeric_aggregates",
        label="Numeric aggregates",
        status=_status(not mismatches),
        summary=(
            f"SUM/AVG/MIN/MAX agree for {len(pairs)} column(s) within {tolerance:g} relative tolerance"
            if not mismatches
            else f"{len(mismatches)} of {len(rows)} aggregate(s) differ beyond {tolerance:g} tolerance"
        ),
        details={
            "kind": "aggregates",
            "rows": rows,
            "tolerance": tolerance,
            "columns": [d for d, _ in pairs],
        },
        queries={"domo": "\n\n".join(domo_sql_parts), "snowflake": "\n\n".join(sf_sql_parts)},
    )


@dataclass(frozen=True)
class CheckDefinition:
    id: str
    label: str
    description: str
    runner: Callable[[CheckContext], CheckResult]
    requires: str = ""


CHECKS: list[CheckDefinition] = [
    CheckDefinition(
        "row_count",
        "Row count",
        "COUNT(*) on both sides, with absolute and percentage delta.",
        check_row_count,
    ),
    CheckDefinition(
        "column_schema",
        "Column schema",
        "Column names and types; flags columns present on only one side.",
        check_column_schema,
    ),
    CheckDefinition(
        "date_range",
        "Date range",
        "MIN and MAX of a date column, normalised across dialects.",
        check_date_range,
        requires="dateColumn",
    ),
    CheckDefinition(
        "null_counts",
        "Null counts",
        "NULL count per shared column (all shared columns by default).",
        check_null_counts,
    ),
    CheckDefinition(
        "id_set_diff",
        "ID set diff",
        "Distinct key comparison with samples of missing and extra IDs.",
        check_id_set_diff,
        requires="keyColumns",
    ),
    CheckDefinition(
        "numeric_aggregates",
        "Numeric aggregates",
        "SUM/AVG/MIN/MAX per numeric column, compared with a relative tolerance.",
        check_numeric_aggregates,
    ),
]

CHECKS_BY_ID = {c.id: c for c in CHECKS}


def run_check(check_id: str, ctx: CheckContext) -> CheckResult:
    definition = CHECKS_BY_ID.get(check_id)
    if definition is None:
        return CheckResult(check_id, check_id, ERROR, f"Unknown check '{check_id}'.")

    started = time.monotonic()
    try:
        result = definition.runner(ctx)
    except Exception as exc:
        result = CheckResult(definition.id, definition.label, ERROR, str(exc))
    result.duration_ms = int((time.monotonic() - started) * 1000)
    return result
