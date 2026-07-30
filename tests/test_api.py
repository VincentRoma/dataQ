"""Config persistence and the full run lifecycle, including the SSE feed."""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from api import config, runner
from api.main import app
from tests.fakes import MATCHING_ROWS, SF_COLUMNS, FakeDomoClient, FakeSnowflakeClient


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Point config at a scratch .env so tests never touch the real one."""
    env_file = tmp_path / ".env"
    monkeypatch.setattr(config, "ENV_PATH", env_file)
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    for key in config.FIELDS:
        monkeypatch.delenv(key, raising=False)
    yield env_file


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


# ------------------------------------------------------------------- config


def test_config_roundtrip_persists_to_env_file(client, isolated_env):
    response = client.put(
        "/api/config",
        json={"DOMO_INSTANCE": "acme", "SNOWFLAKE_ACCOUNT": "xy12345", "DOMO_SESSION_TOKEN": "secret-token"},
    )
    assert response.status_code == 200

    written = isolated_env.read_text()
    assert "DOMO_INSTANCE=acme" in written
    assert "secret-token" in written

    # A fresh read picks the values back up.
    assert config.load()["DOMO_INSTANCE"] == "acme"


def test_config_never_returns_secrets_to_the_browser(client):
    client.put("/api/config", json={"DOMO_SESSION_TOKEN": "abcdefghijklmnop"})
    body = client.get("/api/config").json()

    assert body["DOMO_SESSION_TOKEN"] == ""
    assert body["DOMO_SESSION_TOKEN__set"] is True
    assert "abcdefghijklmnop" not in json.dumps(body)
    assert body["DOMO_SESSION_TOKEN__hint"] == "abcd…mnop (16 chars)"


def test_omitted_secret_keeps_the_stored_value(client):
    client.put("/api/config", json={"DOMO_SESSION_TOKEN": "keep-me"})
    client.put("/api/config", json={"DOMO_INSTANCE": "acme"})
    assert config.load()["DOMO_SESSION_TOKEN"] == "keep-me"


def test_env_file_is_owner_only(client, isolated_env):
    client.put("/api/config", json={"DOMO_INSTANCE": "acme"})
    assert oct(isolated_env.stat().st_mode)[-3:] == "600"


def test_values_with_spaces_survive_a_roundtrip(client):
    client.put("/api/config", json={"SNOWFLAKE_PRIVATE_KEY_PATH": "/Users/me/My Keys/rsa key.p8"})
    assert config.load()["SNOWFLAKE_PRIVATE_KEY_PATH"] == "/Users/me/My Keys/rsa key.p8"


def test_checks_are_advertised(client):
    ids = [c["id"] for c in client.get("/api/checks").json()["checks"]]
    assert ids == [
        "row_count",
        "column_schema",
        "date_range",
        "null_counts",
        "id_set_diff",
        "numeric_aggregates",
    ]


# --------------------------------------------------------------------- runs


@pytest.fixture
def fake_backends(monkeypatch):
    """Swap the live drivers for SQLite-backed fakes inside the runner."""
    from tests.fakes import DOMO_COLUMNS

    sf_rows = MATCHING_ROWS[:-1]  # one row short, so row_count/id_diff fail
    state: dict[str, object] = {}

    def make_domo(**_kwargs):
        client = FakeDomoClient("Orders", DOMO_COLUMNS, MATCHING_ROWS)
        state["domo"] = client
        return client

    def make_snowflake(**_kwargs):
        client = FakeSnowflakeClient(SF_COLUMNS, sf_rows)
        state["snowflake"] = client
        return client

    monkeypatch.setattr(runner, "DomoClient", make_domo)
    monkeypatch.setattr(runner, "SnowflakeClient", make_snowflake)
    return state


PAIR = {
    "domoDatasetId": "ds-1",
    "domoDatasetName": "Orders",
    "snowflakeDatabase": "ANALYTICS",
    "snowflakeSchema": "PUBLIC",
    "snowflakeTable": "ORDERS",
    "checks": ["row_count", "column_schema", "date_range", "null_counts", "id_set_diff", "numeric_aggregates"],
    "keyColumns": ["Order Id"],
    "dateColumn": "Order Date",
}


def wait_for_run(client, run_id, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish within {timeout}s")


def test_run_executes_every_check_and_reports_mismatches(client, fake_backends):
    started = client.post("/api/runs", json={"pairs": [PAIR], "name": "smoke"})
    assert started.status_code == 200, started.text

    run = wait_for_run(client, started.json()["id"])
    assert run["status"] == "completed"
    assert run["completedSteps"] == run["totalSteps"]

    checks = {c["id"]: c for c in run["pairs"][0]["checks"]}
    assert set(checks) == set(PAIR["checks"])

    # Snowflake is missing one row, so these must fail — not pass, not error.
    assert checks["row_count"]["status"] == "fail"
    assert checks["row_count"]["details"]["rows"][0]["delta"] == 1
    assert checks["id_set_diff"]["status"] == "fail"
    assert checks["id_set_diff"]["details"]["onlyDomo"] == [["4"]]

    # These are unaffected by the missing row.
    assert checks["column_schema"]["status"] == "warn"  # naming style only
    assert checks["null_counts"]["status"] == "pass"
    assert checks["date_range"]["status"] == "fail"  # max date moved

    assert run["totals"]["fail"] >= 3
    assert all(c["status"] != "error" for c in checks.values()), checks


def test_run_appears_in_history_and_persists(client, fake_backends):
    run_id = client.post("/api/runs", json={"pairs": [PAIR], "name": "history"}).json()["id"]
    wait_for_run(client, run_id)

    runs = client.get("/api/runs").json()["runs"]
    assert any(r["id"] == run_id and r["name"] == "history" for r in runs)
    assert (runner.RUNS_DIR / f"{run_id}.json").exists()


def test_run_requires_pairs_and_checks(client):
    assert client.post("/api/runs", json={"pairs": []}).status_code == 400
    assert client.post("/api/runs", json={"pairs": [{**PAIR, "checks": []}]}).status_code == 400


def test_connection_failure_fails_the_run_with_a_message(client, monkeypatch):
    from api.snowflake_client import SnowflakeError
    from tests.fakes import DOMO_COLUMNS

    def explode(**_kwargs):
        raise SnowflakeError("Snowflake config incomplete: missing account.")

    monkeypatch.setattr(runner, "SnowflakeClient", explode)
    monkeypatch.setattr(
        runner, "DomoClient", lambda **_k: FakeDomoClient("Orders", DOMO_COLUMNS, MATCHING_ROWS)
    )

    run_id = client.post("/api/runs", json={"pairs": [PAIR]}).json()["id"]
    run = wait_for_run(client, run_id)
    assert run["status"] == "failed"
    assert "missing account" in run["error"]


def test_sse_streams_progress_to_completion(client, monkeypatch):
    """The dashboard's live view depends on this event sequence."""
    from tests.fakes import DOMO_COLUMNS

    # Hold the run at its first step until the stream is connected, so the test
    # observes real live events rather than racing to a finished snapshot.
    gate = threading.Event()
    monkeypatch.setattr(
        runner, "DomoClient", lambda **_k: FakeDomoClient("Orders", DOMO_COLUMNS, MATCHING_ROWS, gate=gate)
    )
    monkeypatch.setattr(
        runner, "SnowflakeClient", lambda **_k: FakeSnowflakeClient(SF_COLUMNS, MATCHING_ROWS[:-1])
    )

    run_id = client.post("/api/runs", json={"pairs": [PAIR], "name": "sse"}).json()["id"]

    events = []
    with client.stream("GET", f"/api/runs/{run_id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            events.append(json.loads(line[6:]))
            if events[-1]["type"] == "snapshot":
                gate.set()  # connected — let the run proceed
            if events[-1]["type"] == "run_finished":
                break

    types = [e["type"] for e in events]
    assert types[0] == "snapshot"
    assert types[-1] == "run_finished"
    assert "check_finished" in types

    # Progress is monotonic and ends complete.
    progress = [e["run"]["progress"] for e in events if e.get("run")]
    assert progress == sorted(progress)
    assert events[-1]["run"]["progress"] == 1.0

    finished = [e for e in events if e["type"] == "check_finished"]
    assert len(finished) == len(PAIR["checks"])
    assert events[-1]["result"]["pairs"][0]["status"] == "completed"


def test_sse_snapshot_lets_a_late_subscriber_catch_up(client, fake_backends):
    run_id = client.post("/api/runs", json={"pairs": [PAIR]}).json()["id"]
    wait_for_run(client, run_id)

    with client.stream("GET", f"/api/runs/{run_id}/events") as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                snapshot = json.loads(line[6:])
                break

    assert snapshot["type"] == "snapshot"
    assert snapshot["result"]["status"] == "completed"
    assert len(snapshot["result"]["pairs"][0]["checks"]) == len(PAIR["checks"])


def test_unknown_run_is_404(client):
    assert client.get("/api/runs/deadbeef").status_code == 404
    assert client.get("/api/runs/deadbeef/events").status_code == 404
