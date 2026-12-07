"""Transfer pipeline: planning, execution, and local-file cleanup."""

from __future__ import annotations

import csv
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from api import config, transfer
from api.domo_client import DomoClient
from api.main import app
from tests.fakes import DOMO_COLUMNS, MATCHING_ROWS

DATASET_ID = "ds-abc"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(transfer, "TRANSFERS_DIR", tmp_path / "transfers")
    for key in config.FIELDS:
        monkeypatch.delenv(key, raising=False)
    yield


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


# --------------------------------------------------------------- CSV export


def domo_with(handler) -> DomoClient:
    return DomoClient("acme", "token", transport=httpx.MockTransport(handler))


def test_bulk_export_streams_to_disk(tmp_path):
    body = 'Order Id,Amount\n1,10.5\n2,20.25\n'

    def handler(request: httpx.Request) -> httpx.Response:
        assert "dataversions/latest" in request.url.path
        return httpx.Response(200, text=body, headers={"content-type": "text/csv"})

    destination = tmp_path / "out.csv"
    result = domo_with(handler).export_csv(DATASET_ID, destination)

    assert result.method == "bulk-export"
    assert result.rows == 2
    assert result.stable_snapshot is True
    assert destination.read_text() == body


def test_export_falls_back_to_paged_query(tmp_path):
    """The bulk endpoints are internal and may not exist — the query path must cover."""
    pages = [
        {"columns": ["Order Id", "Amount"], "rows": [[1, 10.5], [2, 20.25]]},
        {"columns": ["Order Id", "Amount"], "rows": [[3, 30.0]]},
    ]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "dataversions" in request.url.path:
            return httpx.Response(404, json={"message": "no such endpoint"})
        page = pages[calls["n"]] if calls["n"] < len(pages) else {"columns": [], "rows": []}
        calls["n"] += 1
        return httpx.Response(200, json=page)

    destination = tmp_path / "out.csv"
    result = domo_with(handler).export_csv(DATASET_ID, destination, page_size=2)

    assert result.method == "paged-query"
    assert result.rows == 3
    assert result.pages == 2
    assert result.stable_snapshot is False  # multi-page reads can tear

    rows = list(csv.reader(destination.open()))
    assert rows[0] == ["Order Id", "Amount"]
    assert len(rows) == 4


def test_single_page_export_is_still_a_stable_snapshot(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if "dataversions" in request.url.path:
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(200, json={"columns": ["A"], "rows": [[1]]})

    result = domo_with(handler).export_csv(DATASET_ID, tmp_path / "out.csv", page_size=100)
    assert result.pages == 1
    assert result.stable_snapshot is True


def test_export_writes_nulls_and_quotes_safely(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if "dataversions" in request.url.path:
            return httpx.Response(404, json={})
        return httpx.Response(
            200,
            json={"columns": ["A", "B"], "rows": [[None, 'has "quotes", and, commas']]},
        )

    destination = tmp_path / "out.csv"
    domo_with(handler).export_csv(DATASET_ID, destination, page_size=10)

    rows = list(csv.reader(destination.open()))
    assert rows[1] == ["", 'has "quotes", and, commas']


def test_html_login_page_during_export_is_an_auth_error(tmp_path):
    from api.domo_client import DomoAuthError

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})

    with pytest.raises(DomoAuthError):
        domo_with(handler).export_csv(DATASET_ID, tmp_path / "out.csv")


# ------------------------------------------------------------------ fakes


class FakeTransferDomo:
    """Domo side of a transfer: schema plus a CSV export."""

    def __init__(self, name="Sales — Québec (2024)", rows=None, fail_on=None, gate=None):
        self.name = name
        self.rows = MATCHING_ROWS if rows is None else rows
        self.fail_on = fail_on
        self.gate = gate  # optional threading.Event, to hold the first step

    def get_dataset(self, dataset_id):
        from api.domo_client import DomoColumn, DomoDataset, DomoError

        if self.gate is not None:
            self.gate.wait(timeout=10)
        if self.fail_on == "schema":
            raise DomoError("dataset not found")
        return DomoDataset(
            id=dataset_id,
            name=self.name,
            row_count=len(self.rows),
            columns=[DomoColumn(name=c[0], type=c[2]) for c in DOMO_COLUMNS],
        )

    def export_csv(self, dataset_id, destination, expected_rows=None, page_size=50_000, progress=None):
        from api.domo_client import DomoError, ExportResult

        if self.fail_on == "export":
            raise DomoError("export refused")
        with Path(destination).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow([c[0] for c in DOMO_COLUMNS])
            for row in self.rows:
                writer.writerow(["" if v is None else v for v in row])
        if progress:
            progress(len(self.rows))
        return ExportResult(
            rows=len(self.rows), bytes=Path(destination).stat().st_size, method="bulk-export"
        )

    def close(self):
        pass


class FakeTransferSnowflake:
    def __init__(self, fail_on=None, exists=False):
        self.fail_on = fail_on
        self.exists = exists
        self.created: list[tuple] = []
        self.loaded: list[Path] = []
        self.csv_existed_at_load: list[bool] = []

    def connect(self):
        return self

    def table_exists(self, database, schema, name):
        return self.exists

    def list_schemas(self, database):
        return ["PUBLIC"]

    def create_table(self, database, schema, name, columns, mode="replace"):
        from api.snowflake_client import SnowflakeError

        if self.fail_on == "create":
            raise SnowflakeError("insufficient privileges to create table")
        self.created.append((database, schema, name, columns, mode))
        return "CREATE TABLE ..."

    def load_csv(self, database, schema, name, csv_path):
        from api.snowflake_client import SnowflakeError

        self.csv_existed_at_load.append(Path(csv_path).exists())
        if self.fail_on == "load":
            raise SnowflakeError("COPY INTO failed")
        self.loaded.append(Path(csv_path))
        rows = max(0, sum(1 for _ in Path(csv_path).open()) - 1)
        return {"rowsLoaded": rows, "errors": 0, "fqn": f"{database}.{schema}.{name}"}

    def close(self):
        pass


@pytest.fixture
def fake_transfer_backends(monkeypatch):
    state: dict[str, object] = {}

    def install(domo=None, snowflake=None):
        domo = domo or FakeTransferDomo()
        snowflake = snowflake or FakeTransferSnowflake()
        state["domo"], state["snowflake"] = domo, snowflake
        monkeypatch.setattr(transfer, "DomoClient", lambda **_k: domo)
        monkeypatch.setattr(transfer, "SnowflakeClient", lambda **_k: snowflake)
        return state

    install()
    return install


REQUEST = {
    "items": [{"datasetId": DATASET_ID, "tableName": "SALES_QUEBEC_2024"}],
    "database": "ANALYTICS",
    "schema": "PUBLIC",
    "mode": "replace",
    "name": "nightly move",
}


def wait_for(client, transfer_id, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get(f"/api/transfers/{transfer_id}").json()
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError("transfer did not finish")


# --------------------------------------------------------------- planning


def test_plan_suggests_normalised_names_and_flags_changes(client, fake_transfer_backends):
    response = client.post(
        "/api/transfer/plan",
        json={"datasetIds": [DATASET_ID], "database": "ANALYTICS", "schema": "PUBLIC"},
    )
    assert response.status_code == 200, response.text
    entry = response.json()["items"][0]

    assert entry["ok"] is True
    assert entry["domoName"] == "Sales — Québec (2024)"
    assert entry["suggestedName"] == "SALES_QUEBEC_2024"
    assert entry["nameChanged"] is True
    assert entry["renamedColumns"] == 4  # "Order Id" -> ORDER_ID etc.
    assert {c["target"] for c in entry["columns"]} == {"ORDER_ID", "ORDER_DATE", "AMOUNT", "REGION"}
    assert entry["columns"][0]["type"] == "NUMBER(38,0)"


def test_plan_reports_a_bad_id_without_failing_the_batch(client, fake_transfer_backends):
    fake_transfer_backends(domo=FakeTransferDomo(fail_on="schema"))
    body = client.post(
        "/api/transfer/plan", json={"datasetIds": ["bad"], "database": "D", "schema": "S"}
    ).json()

    assert body["items"][0]["ok"] is False
    assert "not found" in body["items"][0]["error"]


def test_plan_rejects_an_empty_id_list(client):
    assert client.post("/api/transfer/plan", json={"datasetIds": []}).status_code == 400


def test_plan_flags_an_existing_target_table(client, fake_transfer_backends):
    fake_transfer_backends(snowflake=FakeTransferSnowflake(exists=True))
    body = client.post(
        "/api/transfer/plan", json={"datasetIds": [DATASET_ID], "database": "D", "schema": "S"}
    ).json()
    assert body["items"][0]["targetExists"] is True


# -------------------------------------------------------------- execution


def test_transfer_moves_a_dataset_and_deletes_the_csv(client, fake_transfer_backends):
    state = fake_transfer_backends()
    transfer_id = client.post("/api/transfers", json=REQUEST).json()["id"]
    result = wait_for(client, transfer_id)

    assert result["status"] == "completed"
    item = result["items"][0]
    assert item["status"] == "completed"
    assert item["target"] == "ANALYTICS.PUBLIC.SALES_QUEBEC_2024"
    assert item["exportedRows"] == 4
    assert item["loadedRows"] == 4
    assert item["csvDeleted"] is True

    snowflake = state["snowflake"]
    assert snowflake.created[0][2] == "SALES_QUEBEC_2024"
    assert [c[0] for c in snowflake.created[0][3]] == ["ORDER_ID", "ORDER_DATE", "AMOUNT", "REGION"]
    assert snowflake.csv_existed_at_load == [True]  # CSV present during load…
    assert not snowflake.loaded[0].exists()  # …and gone afterwards


def test_local_csv_is_deleted_even_when_the_load_fails(client, fake_transfer_backends):
    """A failure must not leave exported data sitting on disk."""
    state = fake_transfer_backends(snowflake=FakeTransferSnowflake(fail_on="load"))
    transfer_id = client.post("/api/transfers", json=REQUEST).json()["id"]
    result = wait_for(client, transfer_id)

    item = result["items"][0]
    assert item["status"] == "failed"
    assert "COPY INTO failed" in item["error"]
    assert item["csvDeleted"] is True
    assert state["snowflake"].csv_existed_at_load == [True]


def test_a_failing_dataset_does_not_stop_the_others(client, monkeypatch):
    calls = {"n": 0}

    class Flaky(FakeTransferDomo):
        def export_csv(self, dataset_id, destination, **kwargs):
            from api.domo_client import DomoError

            calls["n"] += 1
            if dataset_id == "bad":
                raise DomoError("export refused")
            return super().export_csv(dataset_id, destination, **kwargs)

    snowflake = FakeTransferSnowflake()
    monkeypatch.setattr(transfer, "DomoClient", lambda **_k: Flaky())
    monkeypatch.setattr(transfer, "SnowflakeClient", lambda **_k: snowflake)

    request = {
        **REQUEST,
        "items": [
            {"datasetId": "bad", "tableName": "BAD_TABLE"},
            {"datasetId": DATASET_ID, "tableName": "GOOD_TABLE"},
        ],
    }
    result = wait_for(client, client.post("/api/transfers", json=request).json()["id"])

    statuses = [i["status"] for i in result["items"]]
    assert statuses == ["failed", "completed"]
    assert result["totals"] == {"completed": 1, "failed": 1, "skipped": 0, "pending": 0}
    assert result["completedSteps"] == result["totalSteps"]  # progress stays truthful
    assert [c[2] for c in snowflake.created] == ["GOOD_TABLE"]


def test_write_mode_is_passed_through(client, fake_transfer_backends):
    state = fake_transfer_backends()
    request = {**REQUEST, "mode": "append"}
    wait_for(client, client.post("/api/transfers", json=request).json()["id"])
    assert state["snowflake"].created[0][4] == "append"


def test_row_count_mismatch_is_surfaced_as_a_warning(client, fake_transfer_backends):
    class ShortLoad(FakeTransferSnowflake):
        def load_csv(self, database, schema, name, csv_path):
            super().load_csv(database, schema, name, csv_path)
            return {"rowsLoaded": 2, "errors": 0, "fqn": "x"}

    fake_transfer_backends(snowflake=ShortLoad())
    result = wait_for(client, client.post("/api/transfers", json=REQUEST).json()["id"])

    item = result["items"][0]
    assert item["status"] == "completed"
    assert any("Exported 4 rows but Snowflake loaded 2" in w for w in item["warnings"])


# -------------------------------------------------------------- validation


def test_duplicate_target_names_are_rejected(client):
    request = {
        **REQUEST,
        "items": [
            {"datasetId": "a", "tableName": "SAME"},
            {"datasetId": "b", "tableName": "SAME"},
        ],
    }
    response = client.post("/api/transfers", json=request)
    assert response.status_code == 400
    assert "SAME" in response.json()["detail"]


def test_illegal_table_names_are_rejected(client):
    request = {**REQUEST, "items": [{"datasetId": "a", "tableName": "not valid!"}]}
    response = client.post("/api/transfers", json=request)
    assert response.status_code == 400
    assert "not valid!" in response.json()["detail"]


def test_missing_target_is_rejected(client):
    assert client.post("/api/transfers", json={**REQUEST, "database": ""}).status_code == 400
    assert client.post("/api/transfers", json={**REQUEST, "mode": "nuke"}).status_code == 400
    assert client.post("/api/transfers", json={**REQUEST, "items": []}).status_code == 400


# ------------------------------------------------------------------- feed


def test_transfer_streams_progress_and_a_final_recap(client, monkeypatch):
    # Hold the worker at client construction — before the first step publishes —
    # so the test observes the live sequence instead of a finished snapshot.
    gate = threading.Event()

    def gated_domo(**_kwargs):
        gate.wait(timeout=10)
        return FakeTransferDomo()

    monkeypatch.setattr(transfer, "DomoClient", gated_domo)
    monkeypatch.setattr(transfer, "SnowflakeClient", lambda **_k: FakeTransferSnowflake())

    transfer_id = client.post("/api/transfers", json=REQUEST).json()["id"]

    events = []
    with client.stream("GET", f"/api/transfers/{transfer_id}/events") as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
                if events[-1]["type"] == "snapshot":
                    gate.set()
                if events[-1]["type"] == "transfer_finished":
                    break

    types = [e["type"] for e in events]
    assert types[0] == "snapshot"
    assert types[-1] == "transfer_finished"

    steps = [e["step"] for e in events if e["type"] == "item_progress"]
    for expected in ("schema", "export", "create", "load", "cleanup"):
        assert expected in steps

    final = events[-1]["result"]
    assert final["progress"] == 1.0
    assert final["rowsLoaded"] == 4
    assert final["items"][0]["csvDeleted"] is True


def test_transfer_history_persists(client, fake_transfer_backends):
    transfer_id = client.post("/api/transfers", json=REQUEST).json()["id"]
    wait_for(client, transfer_id)

    listed = client.get("/api/transfers").json()["transfers"]
    assert any(t["id"] == transfer_id for t in listed)
    assert (transfer.TRANSFERS_DIR / f"{transfer_id}.json").exists()


def test_unknown_transfer_is_404(client):
    assert client.get("/api/transfers/nope").status_code == 404
    assert client.get("/api/transfers/nope/events").status_code == 404


# ----------------------------------------------------------- CSV bulk mode


def test_parse_mapping_csv(client):
    text = '﻿Name,ID\n"Sales Orders",ds-1\nCUSTOMERS,ds-2\n\n,ds-3\nDup,ds-1\nNo id,\n'
    response = client.post("/api/transfer/parse-csv", json={"csv": text})
    assert response.status_code == 200, response.text
    body = response.json()

    assert [(r["datasetId"], r["tableName"]) for r in body["rows"]] == [
        ("ds-1", "Sales Orders"),
        ("ds-2", "CUSTOMERS"),
        ("ds-3", ""),  # blank name falls back to the Domo-derived suggestion
    ]
    assert any("already listed on line 2" in e for e in body["errors"])
    assert any("missing id" in e for e in body["errors"])


def test_parse_mapping_csv_accepts_semicolons():
    body = transfer.parse_mapping_csv("id;name\nds-1;My Table\n")
    assert body["rows"][0]["tableName"] == "My Table"


def test_parse_mapping_csv_requires_both_columns(client):
    response = client.post("/api/transfer/parse-csv", json={"csv": "dataset,table\na,b\n"})
    assert response.status_code == 400
    assert '"id"' in response.json()["detail"]


def test_plan_uses_csv_names_and_quotes_only_spaced_columns(client, fake_transfer_backends):
    body = client.post(
        "/api/transfer/plan",
        json={
            "datasetIds": [DATASET_ID],
            "database": "D",
            "schema": "S",
            "tableNames": {DATASET_ID: "Sales Orders"},
            "quoteSpaces": True,
        },
    ).json()
    entry = body["items"][0]

    assert entry["suggestedName"] == "SALES_ORDERS"  # table names are never quoted
    assert "quoted" not in entry
    targets = {c["source"]: c["target"] for c in entry["columns"]}
    assert targets["Order Id"] == "Order Id"
    assert targets["Amount"] == "AMOUNT"
    assert entry["quotedColumns"] == sum(1 for s in targets if " " in s)


def test_plan_normalises_a_csv_name_without_spaces(client, fake_transfer_backends):
    body = client.post(
        "/api/transfer/plan",
        json={"datasetIds": [DATASET_ID], "tableNames": {DATASET_ID: "orders"}, "quoteSpaces": True,
              "database": "D", "schema": "S"},
    ).json()
    assert body["items"][0]["suggestedName"] == "ORDERS"
    assert body["items"][0]["nameChanged"] is True


def test_quoted_transfer_keeps_spaced_column_names(client, fake_transfer_backends):
    state = fake_transfer_backends()
    request = {**REQUEST, "quoteSpaces": True, "items": [{"datasetId": DATASET_ID, "tableName": "SALES_ORDERS"}]}
    response = client.post("/api/transfers", json=request)
    assert response.status_code == 200, response.text
    result = wait_for(client, response.json()["id"])

    assert result["status"] == "completed"
    assert result["items"][0]["target"] == "ANALYTICS.PUBLIC.SALES_ORDERS"
    created = state["snowflake"].created[0]
    assert created[2] == "SALES_ORDERS"
    assert [c[0] for c in created[3]] == ["Order Id", "Order Date", "AMOUNT", "REGION"]


def test_spaced_table_names_are_rejected_even_in_quote_mode(client):
    request = {**REQUEST, "quoteSpaces": True, "items": [{"datasetId": "a", "tableName": "Sales Orders"}]}
    assert client.post("/api/transfers", json=request).status_code == 400
