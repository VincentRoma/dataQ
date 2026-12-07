"""Identifier normalisation — the thing that decides real table names."""

from __future__ import annotations

import pytest

from api.naming import (
    MAX_IDENTIFIER_LENGTH,
    RESERVED_WORDS,
    dedupe,
    is_already_valid,
    normalize_columns,
    normalize_identifier,
    snowflake_type,
    suggest_table_names,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Sales Orders", "SALES_ORDERS"),
        ("Sales — Québec (2024) #1", "SALES_QUEBEC_2024_1"),
        ("orderDate", "ORDER_DATE"),
        ("  padded  ", "PADDED"),
        ("multiple___underscores", "MULTIPLE_UNDERSCORES"),
        ("dots.and-dashes", "DOTS_AND_DASHES"),
        ("100% Margin", "_100_MARGIN"),  # cannot start with a digit
        ("naïve café", "NAIVE_CAFE"),  # accents folded, not dropped
        ("emoji 🎉 name", "EMOJI_NAME"),
        ("ALREADY_VALID", "ALREADY_VALID"),
    ],
)
def test_normalize_identifier(raw, expected):
    assert normalize_identifier(raw) == expected


def test_empty_names_fall_back():
    assert normalize_identifier("") == "UNNAMED"
    assert normalize_identifier("!!!") == "UNNAMED"
    assert normalize_identifier("###", fallback="DATASET_1") == "DATASET_1"


def test_reserved_words_are_escaped():
    assert normalize_identifier("select") == "SELECT_"
    assert normalize_identifier("Order") == "ORDER_"
    for word in list(RESERVED_WORDS)[:20]:
        assert normalize_identifier(word) not in RESERVED_WORDS


def test_long_names_are_truncated_without_a_trailing_underscore():
    result = normalize_identifier("a b " * 200)
    assert len(result) <= MAX_IDENTIFIER_LENGTH
    assert not result.endswith("_")


def test_dedupe_suffixes_collisions():
    assert dedupe(["A", "B", "A", "A"]) == ["A", "B", "A_2", "A_3"]


def test_dedupe_does_not_collide_with_an_existing_suffix():
    """`A_2` already present must not be handed out twice."""
    assert dedupe(["A", "A_2", "A"]) == ["A", "A_2", "A_3"]


def test_normalization_collisions_are_resolved_not_silently_merged():
    """`Order Date` and `order-date` both fold to ORDER_DATE — that must not overwrite."""
    assert normalize_columns(["Order Date", "order-date"]) == ["ORDER_DATE", "ORDER_DATE_2"]


def test_unnamed_columns_get_positional_fallbacks():
    assert normalize_columns(["ok", "", "!!"]) == ["OK", "COLUMN_2", "COLUMN_3"]


def test_suggest_table_names_dedupes_across_the_batch():
    assert suggest_table_names(["Sales Orders", "sales-orders", "Other"]) == [
        "SALES_ORDERS",
        "SALES_ORDERS_2",
        "OTHER",
    ]


def test_is_already_valid_flags_only_changed_names():
    assert is_already_valid("SALES_ORDERS")
    assert not is_already_valid("Sales Orders")


@pytest.mark.parametrize(
    "domo,expected",
    [
        ("STRING", "VARCHAR"),
        ("LONG", "NUMBER(38,0)"),
        ("DOUBLE", "FLOAT"),
        ("DECIMAL", "NUMBER(38,9)"),
        ("DATE", "DATE"),
        ("DATETIME", "TIMESTAMP_NTZ"),
        ("", "VARCHAR"),
        ("something-unknown", "VARCHAR"),
    ],
)
def test_type_mapping(domo, expected):
    assert snowflake_type(domo) == expected


# ------------------------------------------------- quoted names (CSV bulk mode)

from api.naming import quote_spaced_columns, quote_spaced_identifier


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Order Date", "Order Date"),  # spaced: kept verbatim, quoted later
        ("  Order Date  ", "Order Date"),  # outer whitespace never survives
        ("Sales — Québec (2024)", "Sales — Québec (2024)"),
        ("orderId", "ORDER_ID"),  # no space: normalised as usual
        ("Amount", "AMOUNT"),
        ("", "UNNAMED"),
    ],
)
def test_quote_spaced_identifier(raw, expected):
    assert quote_spaced_identifier(raw) == expected


def test_quote_spaced_columns_mixes_quoted_and_normalised():
    assert quote_spaced_columns(["Order Id", "amount", "AMOUNT"]) == ["Order Id", "AMOUNT", "AMOUNT_2"]

