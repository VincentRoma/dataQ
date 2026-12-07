"""Turn Domo names into legal Snowflake identifiers.

Domo dataset and column names are free text -- spaces, accents, punctuation,
emoji. Snowflake unquoted identifiers allow only A-Z, 0-9 and underscore, cannot
start with a digit, and are case-insensitive (folded to upper). We normalise to
that form rather than emitting quoted identifiers, so the resulting tables are
pleasant to query by hand.
"""

from __future__ import annotations

import re
import unicodedata

MAX_IDENTIFIER_LENGTH = 255

# Reserved words that cannot be used unquoted as a table or column name.
RESERVED_WORDS = {
    "ALL", "ALTER", "AND", "ANY", "AS", "ASC", "BETWEEN", "BY", "CASE", "CAST",
    "CHECK", "COLUMN", "CONNECT", "CREATE", "CROSS", "CURRENT", "CURRENT_DATE",
    "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURRENT_USER", "DATABASE", "DELETE",
    "DESC", "DISTINCT", "DROP", "ELSE", "EXISTS", "FALSE", "FOLLOWING", "FOR",
    "FROM", "FULL", "GRANT", "GROUP", "HAVING", "ILIKE", "IN", "INCREMENT",
    "INNER", "INSERT", "INTERSECT", "INTO", "IS", "ISSUE", "JOIN", "LATERAL",
    "LEFT", "LIKE", "LOCALTIME", "LOCALTIMESTAMP", "MINUS", "NATURAL", "NOT",
    "NULL", "OF", "ON", "OR", "ORDER", "ORGANIZATION", "QUALIFY", "REGEXP",
    "REVOKE", "RIGHT", "RLIKE", "ROW", "ROWS", "SAMPLE", "SCHEMA", "SELECT",
    "SET", "SOME", "START", "TABLE", "TABLESAMPLE", "THEN", "TO", "TRIGGER",
    "TRUE", "TRY_CAST", "UNION", "UNIQUE", "UPDATE", "USING", "VALUES", "VIEW",
    "WHEN", "WHENEVER", "WHERE", "WITH",
}


def normalize_identifier(raw: str, fallback: str = "UNNAMED") -> str:
    """Fold arbitrary text into a legal, unquoted Snowflake identifier.

    >>> normalize_identifier("Sales — Québec (2024) #1")
    'SALES_QUEBEC_2024_1'
    """
    text = str(raw or "").strip()

    # Strip accents rather than dropping the letters: Québec -> Quebec.
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))

    # Split camelCase so "orderDate" reads as ORDER_DATE.
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)

    text = re.sub(r"[^A-Za-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_").upper()

    if not text:
        return fallback

    # Identifiers cannot begin with a digit.
    if text[0].isdigit():
        text = f"_{text}"

    if len(text) > MAX_IDENTIFIER_LENGTH:
        text = text[:MAX_IDENTIFIER_LENGTH].rstrip("_")

    # A reserved word would need quoting everywhere it is referenced.
    if text in RESERVED_WORDS:
        text = f"{text}_"

    return text


def dedupe(names: list[str]) -> list[str]:
    """Make names unique in order, suffixing collisions with _2, _3, …

    Normalisation is lossy -- `Order Date` and `order-date` collapse to the same
    identifier -- so collisions are expected and must not silently overwrite.
    """
    seen: dict[str, int] = {}
    out: list[str] = []
    for name in names:
        if name not in seen:
            seen[name] = 1
            out.append(name)
            continue
        while True:
            seen[name] += 1
            candidate = f"{name}_{seen[name]}"
            if candidate not in seen:
                seen[candidate] = 1
                out.append(candidate)
                break
    return out


def normalize_columns(names: list[str]) -> list[str]:
    return dedupe([normalize_identifier(n, fallback=f"COLUMN_{i + 1}") for i, n in enumerate(names)])


def suggest_table_names(dataset_names: list[str]) -> list[str]:
    return dedupe([normalize_identifier(n, fallback=f"DATASET_{i + 1}") for i, n in enumerate(dataset_names)])


def is_already_valid(raw: str) -> bool:
    """True when the name needs no change -- lets the UI highlight what it altered."""
    return raw == normalize_identifier(raw)


# Domo column type -> Snowflake column type.
_TYPE_MAP = {
    "STRING": "VARCHAR",
    "TEXT": "VARCHAR",
    "LONG": "NUMBER(38,0)",
    "INTEGER": "NUMBER(38,0)",
    "INT": "NUMBER(38,0)",
    "DOUBLE": "FLOAT",
    "FLOAT": "FLOAT",
    "DECIMAL": "NUMBER(38,9)",
    "NUMBER": "NUMBER(38,9)",
    "DATE": "DATE",
    "DATETIME": "TIMESTAMP_NTZ",
    "TIMESTAMP": "TIMESTAMP_NTZ",
    "TIME": "TIME",
    "BOOLEAN": "BOOLEAN",
}


def snowflake_type(domo_type: str) -> str:
    return _TYPE_MAP.get(str(domo_type or "").upper().strip(), "VARCHAR")


# ------------------------------------------------- quoted names (CSV bulk mode)
#
# A bulk CSV upload keeps column names that contain spaces exactly as written,
# as double-quoted identifiers ("Order Date"), instead of folding them to
# ORDER_DATE. Columns without spaces, and all table names, are still normalised
# as above.

_WHITESPACE = re.compile(r"\s")


def has_space(raw: str) -> bool:
    return bool(_WHITESPACE.search(str(raw or "").strip()))


def quote_spaced_identifier(raw: str, fallback: str = "UNNAMED") -> str:
    """Keep a spaced name verbatim (it will be double-quoted); normalise the rest.

    >>> quote_spaced_identifier("Order Date")
    'Order Date'
    >>> quote_spaced_identifier("orderId")
    'ORDER_ID'
    """
    text = str(raw or "").strip()
    if has_space(text):
        return text[:MAX_IDENTIFIER_LENGTH].rstrip()
    return normalize_identifier(text, fallback=fallback)


def quote_spaced_columns(names: list[str]) -> list[str]:
    return dedupe([quote_spaced_identifier(n, fallback=f"COLUMN_{i + 1}") for i, n in enumerate(names)])

