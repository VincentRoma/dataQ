"""Domo client behaviour that must hold without a live instance."""

from __future__ import annotations

import json

import httpx
import pytest

from api.domo_client import DomoAuthError, DomoClient, DomoError, _parse_search, quote_ident

# The verbatim body Domo returns when it rejects a `part` value it doesn't know.
BAD_PART_BODY = {
    "status": 400,
    "statusReason": "Bad Request",
    "message": (
        "Method parameter 'part': Failed to convert value of type 'java.lang.String' "
        "to required type 'java.util.List'; Failed to convert from type "
        "[java.lang.String] to type [DataSourcePart] for value [schema]"
    ),
    "toe": "47ZGJIR62R-TUAW3-E6S5X",
}

DATASET_ID = "2967e691-e253-432a-a59d-d6e574af7dd4"


def build_client(handler):
    return DomoClient("acme", "token", transport=httpx.MockTransport(handler))


def test_dataset_falls_back_when_a_part_value_is_rejected():
    """Regression: `part=schema` 400s on some instances and must not be fatal."""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/datasources/" in request.url.path:
            part = request.url.params.get("part")
            seen.append(part)
            # This instance only accepts `core`; anything richer is rejected.
            if part and part != "core":
                return httpx.Response(400, json=BAD_PART_BODY)
            return httpx.Response(200, json={"id": DATASET_ID, "name": "Orders", "rowCount": 12})

        # Metadata carried no columns, so the client probes the query API.
        return httpx.Response(
            200,
            json={
                "columns": ["Order Id", "Amount"],
                "metadata": [{"type": "LONG"}, {"type": "DOUBLE"}],
                "rows": [[1, 10.5]],
            },
        )

    dataset = build_client(handler).get_dataset(DATASET_ID)

    assert seen[0] == "core,columns"  # richest attempt first
    assert "core" in seen  # then narrowed until accepted
    assert dataset.name == "Orders"
    assert dataset.row_count == 12
    assert [(c.name, c.type) for c in dataset.columns] == [("Order Id", "LONG"), ("Amount", "DOUBLE")]


def test_dataset_uses_metadata_columns_when_present():
    """The query probe is a fallback, not the default — don't spend a query."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "id": DATASET_ID,
                "name": "Orders",
                "rowCount": 12,
                "columns": [{"name": "Order Id", "type": "LONG"}],
            },
        )

    dataset = build_client(handler).get_dataset(DATASET_ID)

    assert [c.name for c in dataset.columns] == ["Order Id"]
    assert not any("/query/" in path for path in calls)


def test_dataset_reports_a_clear_error_when_schema_is_undiscoverable():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/datasources/" in request.url.path:
            return httpx.Response(200, json={"id": DATASET_ID, "name": "Orders"})
        return httpx.Response(200, json={"columns": [], "rows": []})

    with pytest.raises(DomoError, match="Could not determine the schema"):
        build_client(handler).get_dataset(DATASET_ID)


def test_expired_session_is_not_retried_as_a_shape_problem():
    """An auth failure must surface immediately, not burn through fallbacks."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "/auth/index"})

    with pytest.raises(DomoAuthError, match="expired"):
        build_client(handler).get_dataset(DATASET_ID)
    assert len(calls) == 1


def test_html_login_page_is_reported_as_an_auth_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<!DOCTYPE html><html><body>Log in</body></html>")

    with pytest.raises(DomoAuthError):
        build_client(handler).check_auth()


def test_query_reads_types_from_parallel_metadata():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"columns": ["A", "B"], "metadata": [{"type": "STRING"}, {"type": "DATE"}], "rows": []},
        )

    result = build_client(handler).query("ds", "SELECT * FROM table")
    assert result.columns == ["A", "B"]
    assert result.types == ["STRING", "DATE"]


def test_search_falls_back_to_the_second_endpoint():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/search/v1/query":
            return httpx.Response(404, text=json.dumps({"message": "not here"}))
        return httpx.Response(200, json={"dataSources": [{"id": "abc", "name": "Orders"}]})

    datasets = build_client(handler).search_datasets("ord")

    assert len(paths) == 2
    assert [d.id for d in datasets] == ["abc"]


def test_parse_search_handles_both_response_shapes():
    modern = _parse_search({"searchObjects": [{"databaseId": "abc", "name": "Orders", "rowCount": 5}]})
    legacy = _parse_search({"dataSources": [{"id": "abc", "name": "Orders", "rowCount": 5}]})

    assert modern is not None and legacy is not None
    assert modern[0].id == legacy[0].id == "abc"
    assert modern[0].row_count == 5


def test_parse_search_signals_an_unrecognised_shape():
    """`None` is what makes the endpoint fallback work — empty list is not the same."""
    assert _parse_search({"unexpected": []}) is None
    assert _parse_search("nope") is None
    assert _parse_search({"searchObjects": []}) == []


def test_instance_is_normalised():
    client = DomoClient("acme.domo.com/", "token")
    assert client.base_url == "https://acme.domo.com"
    client.close()


def test_missing_credentials_are_rejected_early():
    with pytest.raises(DomoError):
        DomoClient("", "token")
    with pytest.raises(DomoAuthError):
        DomoClient("acme", "")


def test_identifier_quoting_escapes_backticks():
    assert quote_ident("Order Date") == "`Order Date`"
    assert quote_ident("we`ird") == "`we``ird`"
