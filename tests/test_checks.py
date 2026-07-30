"""Each built-in check, exercised against real SQL execution."""

from __future__ import annotations

import pytest

from api.checks import CheckContext, run_check
from api.models import ComparisonPair, RunSettings
from tests.fakes import (
    DOMO_COLUMNS,
    MATCHING_ROWS,
    SF_COLUMNS,
    FakeDomoClient,
    FakeSnowflakeClient,
)


def build_context(domo_rows, sf_rows, domo_columns=DOMO_COLUMNS, sf_columns=SF_COLUMNS, **pair_kwargs):
    domo = FakeDomoClient("Orders", domo_columns, domo_rows)
    snowflake = FakeSnowflakeClient(sf_columns, sf_rows)
    pair = ComparisonPair(
        domoDatasetId="ds-1",
        domoDatasetName="Orders",
        snowflakeDatabase="ANALYTICS",
        snowflakeSchema="PUBLIC",
        snowflakeTable="ORDERS",
        checks=[],
        **pair_kwargs,
    )
    return CheckContext(
        domo=domo,  # type: ignore[arg-type]
        snowflake=snowflake,  # type: ignore[arg-type]
        pair=pair,
        settings=RunSettings(),
        domo_columns=[c[0] for c in domo_columns],
        domo_column_types={c[0]: c[2] for c in domo_columns},
        sf_columns=[c[0] for c in sf_columns],
        sf_column_types={c[0]: c[2] for c in sf_columns},
    )


# ---------------------------------------------------------------- row_count


def test_row_count_matches():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    result = run_check("row_count", ctx)
    assert result.status == "pass", result.summary
    assert result.details["rows"][0]["domo"] == 4


def test_row_count_reports_delta():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS[:2])
    result = run_check("row_count", ctx)
    assert result.status == "fail"
    row = result.details["rows"][0]
    assert (row["domo"], row["snowflake"], row["delta"]) == (4, 2, 2)


def test_row_count_honours_filters():
    ctx = build_context(
        MATCHING_ROWS,
        MATCHING_ROWS,
        domoFilter="`Region` = 'East'",
        snowflakeFilter='"REGION" = \'East\'',
    )
    result = run_check("row_count", ctx)
    assert result.status == "pass"
    assert result.details["rows"][0]["domo"] == 2


# ------------------------------------------------------------ column_schema


def test_column_schema_matches_across_naming_styles():
    """`Order Id` and ORDER_ID are the same column; flag the style, not a miss."""
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    result = run_check("column_schema", ctx)
    assert result.status == "warn"
    assert result.details["onlyDomo"] == []
    assert result.details["onlySnowflake"] == []
    assert len(result.details["renamed"]) == 4


def test_column_schema_detects_missing_column():
    sf_columns = SF_COLUMNS[:-1]
    rows = [r[:-1] for r in MATCHING_ROWS]
    ctx = build_context(MATCHING_ROWS, rows, sf_columns=sf_columns)
    result = run_check("column_schema", ctx)
    assert result.status == "fail"
    assert result.details["onlyDomo"] == ["Region"]


# --------------------------------------------------------------- date_range


def test_date_range_matches():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS, dateColumn="Order Date")
    result = run_check("date_range", ctx)
    assert result.status == "pass", result.summary
    assert [r["domo"] for r in result.details["rows"]] == ["2024-01-01", "2024-03-31"]


def test_date_range_normalises_midnight_timestamps():
    """A Domo DATE and a Snowflake TIMESTAMP at midnight are the same instant."""
    sf_rows = [(r[0], f"{r[1]} 00:00:00", r[2], r[3]) for r in MATCHING_ROWS]
    ctx = build_context(MATCHING_ROWS, sf_rows, dateColumn="Order Date")
    result = run_check("date_range", ctx)
    assert result.status == "pass", result.summary


def test_date_range_detects_shifted_window():
    sf_rows = MATCHING_ROWS[:-1]
    ctx = build_context(MATCHING_ROWS, sf_rows, dateColumn="Order Date")
    result = run_check("date_range", ctx)
    assert result.status == "fail"
    assert result.details["rows"][1]["snowflake"] == "2024-02-15"


def test_date_range_skipped_without_column():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    assert run_check("date_range", ctx).status == "skipped"


def test_date_range_errors_on_unknown_column():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS, dateColumn="Nope")
    assert run_check("date_range", ctx).status == "error"


# -------------------------------------------------------------- null_counts


def test_null_counts_match():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    result = run_check("null_counts", ctx)
    assert result.status == "pass", result.summary
    region = next(r for r in result.details["rows"] if r["column"] == "Region")
    assert region["domo"] == 1


def test_null_counts_detects_difference():
    sf_rows = [(r[0], r[1], r[2], r[3] or "Unknown") for r in MATCHING_ROWS]
    ctx = build_context(MATCHING_ROWS, sf_rows)
    result = run_check("null_counts", ctx)
    assert result.status == "fail"
    region = next(r for r in result.details["rows"] if r["column"] == "Region")
    assert (region["domo"], region["snowflake"], region["delta"]) == (1, 0, 1)


# -------------------------------------------------------------- id_set_diff


def test_id_set_diff_matches():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS, keyColumns=["Order Id"])
    result = run_check("id_set_diff", ctx)
    assert result.status == "pass", result.summary
    assert result.details["inBoth"] == 4


def test_id_set_diff_lists_both_directions():
    domo_rows = MATCHING_ROWS + [(9, "2024-04-01", 1.0, "North")]
    sf_rows = MATCHING_ROWS[1:] + [(7, "2024-04-02", 2.0, "South")]
    ctx = build_context(domo_rows, sf_rows, keyColumns=["Order Id"])
    result = run_check("id_set_diff", ctx)

    assert result.status == "fail"
    assert result.details["onlyDomoCount"] == 2  # 1 and 9
    assert result.details["onlySnowflakeCount"] == 1  # 7
    assert ["1"] in result.details["onlyDomo"]
    assert ["7"] in result.details["onlySnowflake"]


def test_id_set_diff_composite_key():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS, keyColumns=["Order Id", "Order Date"])
    result = run_check("id_set_diff", ctx)
    assert result.status == "pass", result.summary
    assert result.details["keyColumns"] == ["Order Id", "Order Date"]


def test_id_set_diff_warns_when_truncated():
    """A partial scan must never be reported as a clean pass."""
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS, keyColumns=["Order Id"])
    ctx.settings = RunSettings(idSampleLimit=2)
    result = run_check("id_set_diff", ctx)
    assert result.status == "warn"
    assert result.details["truncated"] is True


def test_id_set_diff_skipped_without_key():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    assert run_check("id_set_diff", ctx).status == "skipped"


# ------------------------------------------------------- numeric_aggregates


def test_numeric_aggregates_auto_detects_columns():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    result = run_check("numeric_aggregates", ctx)
    assert result.status == "pass", result.summary
    # Order Id (LONG/NUMBER) and Amount (DOUBLE/FLOAT); never Region or the date.
    assert set(result.details["columns"]) == {"Order Id", "Amount"}
    assert len(result.details["rows"]) == 8  # 2 columns x 4 aggregates


def test_numeric_aggregates_detects_drift():
    sf_rows = [(r[0], r[1], r[2] + 5, r[3]) for r in MATCHING_ROWS]
    ctx = build_context(MATCHING_ROWS, sf_rows, numericColumns=["Amount"])
    result = run_check("numeric_aggregates", ctx)
    assert result.status == "fail"
    total = next(r for r in result.details["rows"] if r["aggregate"] == "SUM")
    assert total["delta"] == pytest.approx(-20.0)


def test_numeric_aggregates_respects_tolerance():
    """A rounding-scale difference passes; a real one does not."""
    sf_rows = [(r[0], r[1], r[2] * 1.00001, r[3]) for r in MATCHING_ROWS]
    ctx = build_context(MATCHING_ROWS, sf_rows, numericColumns=["Amount"])
    ctx.settings = RunSettings(numericTolerance=0.001)
    assert run_check("numeric_aggregates", ctx).status == "pass"

    ctx.settings = RunSettings(numericTolerance=0.0000001)
    assert run_check("numeric_aggregates", ctx).status == "fail"


# ------------------------------------------------------------------- errors


def test_check_error_is_captured_not_raised():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS, domoFilter="this is not sql")
    result = run_check("row_count", ctx)
    assert result.status == "error"
    assert result.summary


def test_unknown_check_id():
    ctx = build_context(MATCHING_ROWS, MATCHING_ROWS)
    assert run_check("nope", ctx).status == "error"
