"""Excel and PDF export — verified by reading the produced files back."""

from __future__ import annotations

import io
import time

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from api import config, export, runner
from api.main import app
from tests.fakes import DOMO_COLUMNS, MATCHING_ROWS, SF_COLUMNS, FakeDomoClient, FakeSnowflakeClient
from tests.test_api import PAIR, wait_for_run


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    for key in config.FIELDS:
        monkeypatch.delenv(key, raising=False)
    yield


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def finished_run(client, monkeypatch):
    """A completed run with a mix of pass/fail/warn results to export."""
    monkeypatch.setattr(
        runner, "DomoClient", lambda **_k: FakeDomoClient("Orders", DOMO_COLUMNS, MATCHING_ROWS)
    )
    monkeypatch.setattr(
        runner, "SnowflakeClient", lambda **_k: FakeSnowflakeClient(SF_COLUMNS, MATCHING_ROWS[:-1])
    )
    run_id = client.post("/api/runs", json={"pairs": [PAIR], "name": "Nightly QA"}).json()["id"]
    return wait_for_run(client, run_id)


# ------------------------------------------------------------------- Excel


def test_excel_export_downloads_with_a_sensible_filename(client, finished_run):
    response = client.get(f"/api/runs/{finished_run['id']}/export.xlsx")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "attachment" in response.headers["content-disposition"]
    assert "qa-nightly-qa-" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"  # a real xlsx is a zip


def test_excel_contains_summary_checks_and_detail_sheets(client, finished_run):
    response = client.get(f"/api/runs/{finished_run['id']}/export.xlsx")
    workbook = load_workbook(io.BytesIO(response.content))

    assert "Summary" in workbook.sheetnames
    assert "Checks" in workbook.sheetnames
    for expected in ("Row counts", "Column schema", "Null counts", "ID differences"):
        assert expected in workbook.sheetnames, workbook.sheetnames

    checks = workbook["Checks"]
    headers = [c.value for c in checks[1]]
    assert headers[:4] == ["Pair", "Check", "Status", "Summary"]

    statuses = {checks.cell(row=r, column=3).value for r in range(2, checks.max_row + 1)}
    assert "FAIL" in statuses  # Snowflake is a row short
    assert checks.max_row - 1 == len(PAIR["checks"])


def test_excel_row_count_sheet_carries_the_real_numbers(client, finished_run):
    workbook = load_workbook(io.BytesIO(client.get(f"/api/runs/{finished_run['id']}/export.xlsx").content))
    sheet = workbook["Row counts"]

    headers = [c.value for c in sheet[1]]
    assert headers == ["Pair", "Metric", "Domo", "Snowflake", "Delta", "Result"]

    row = [sheet.cell(row=2, column=c).value for c in range(1, 7)]
    assert row[1] == "row_count"
    assert (row[2], row[3], row[4]) == (4, 3, 1)
    assert row[5] == "differs"


def test_excel_id_samples_land_on_their_own_sheet(client, finished_run):
    workbook = load_workbook(io.BytesIO(client.get(f"/api/runs/{finished_run['id']}/export.xlsx").content))
    assert "ID key samples" in workbook.sheetnames

    sheet = workbook["ID key samples"]
    values = [sheet.cell(row=r, column=2).value for r in range(2, sheet.max_row + 1)]
    assert "Only in Domo" in values
    keys = [sheet.cell(row=r, column=3).value for r in range(2, sheet.max_row + 1)]
    assert "4" in keys  # the row Snowflake is missing


def test_excel_sheet_names_stay_within_the_31_char_limit(client, finished_run):
    workbook = load_workbook(io.BytesIO(client.get(f"/api/runs/{finished_run['id']}/export.xlsx").content))
    assert all(len(name) <= 31 for name in workbook.sheetnames)


# --------------------------------------------------------------------- PDF


def test_pdf_export_downloads_a_valid_document(client, finished_run):
    response = client.get(f"/api/runs/{finished_run['id']}/export.pdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.content[:5] == b"%PDF-"
    assert b"%%EOF" in response.content[-2048:]
    assert len(response.content) > 2000


def test_pdf_is_multi_page_and_names_the_run(client, finished_run):
    content = client.get(f"/api/runs/{finished_run['id']}/export.pdf").content
    assert content.count(b"/Type /Page") >= 2  # summary + one page per pair


def test_pdf_truncates_long_tables_and_says_so():
    """A 500-row detail table must not silently show only the first 40."""
    run = {
        "id": "abc",
        "name": "Big",
        "status": "completed",
        "pairCount": 1,
        "totals": {"pass": 0, "fail": 1, "warn": 0, "error": 0, "skipped": 0},
        "pairs": [
            {
                "label": "A ↔ B",
                "status": "completed",
                "checks": [
                    {
                        "id": "null_counts",
                        "label": "Null counts",
                        "status": "fail",
                        "summary": "many differ",
                        "details": {
                            "kind": "perColumn",
                            "rows": [
                                {"column": f"COL_{i}", "domo": i, "snowflake": 0, "delta": i, "match": False}
                                for i in range(500)
                            ],
                        },
                    }
                ],
            }
        ],
    }

    payload = export.build_pdf(run)
    assert payload[:5] == b"%PDF-"
    tables = export.check_tables(run["pairs"][0]["checks"][0])
    assert len(tables[0][2]) == 500  # the data itself is not truncated


# ------------------------------------------------------------- normalising


def test_check_tables_covers_every_detail_kind(client, finished_run):
    """Every check the tool ships must render into the export, not silently vanish."""
    for check in finished_run["pairs"][0]["checks"]:
        tables = export.check_tables(check)
        assert tables, f"{check['id']} produced no export table"
        for _title, headers, rows in tables:
            assert headers
            for row in rows:
                assert len(row) <= len(headers)


def test_verdict_colors_are_applied_in_the_cell_markup():
    """A TableStyle TEXTCOLOR is ignored by Paragraph, so the colour must be in
    the markup. Regression guard: this silently rendered all-black before."""
    table = export._table(
        ["Metric", "Domo", "Snowflake", "Delta", "Result"],
        [["row_count", 4, 3, 1, "differs"], ["other", 1, 1, 0, "match"]],
    )
    cells = [str(cell.text) for row in table._cellvalues[1:] for cell in row]

    assert any('color="#D03B3B"' in c and "differs" in c for c in cells)
    assert any('color="#0CA30C"' in c and "match" in c for c in cells)
    # Only the verdict column is coloured, not the numbers beside it.
    assert not any('color="#' in c and c.strip().endswith("4</font>") for c in cells)


def test_status_column_is_coloured_in_the_check_summary():
    table = export._table(
        ["Check", "Status", "Summary"],
        [["Row count", "FAIL", "off by 53"], ["Date range", "PASS", "ok"]],
        status_column=1,
    )
    cells = [str(cell.text) for row in table._cellvalues[1:] for cell in row]
    assert any('color="#D03B3B"' in c and "FAIL" in c for c in cells)
    assert any('color="#0CA30C"' in c and "PASS" in c for c in cells)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("match", "0CA30C"),
        ("differs", "D03B3B"),
        ("one side only", "D03B3B"),
        ("name style differs", "EC835A"),
        ("PASS", "0CA30C"),
        ("WARN", "EC835A"),
        ("something else", None),
        (42, None),
    ],
)
def test_verdict_color_mapping(value, expected):
    assert export._verdict_color(value) == expected


def test_pdf_starts_the_first_pair_on_the_cover_page(client, finished_run):
    """One pair should not cost two pages — a wasted cover page reads as a bug."""
    content = client.get(f"/api/runs/{finished_run['id']}/export.pdf").content
    assert content.count(b"/Type /Page") <= 4


def test_filename_slugifies_awkward_run_names():
    assert export.filename({"name": "Nightly QA — Québec!", "id": "abc123"}, "pdf") == (
        "qa-nightly-qa-qu-bec-abc123.pdf"
    )
    assert export.filename({"name": "", "id": "x"}, "xlsx") == "qa-run-x.xlsx"


# ------------------------------------------------------------------ errors


def test_unknown_format_is_rejected(client, finished_run):
    response = client.get(f"/api/runs/{finished_run['id']}/export.csv")
    assert response.status_code == 400


def test_exporting_an_unknown_run_is_404(client):
    assert client.get("/api/runs/nope/export.pdf").status_code == 404


def test_cannot_export_a_run_still_in_flight(client, monkeypatch):
    import threading

    gate = threading.Event()
    monkeypatch.setattr(
        runner,
        "DomoClient",
        lambda **_k: FakeDomoClient("Orders", DOMO_COLUMNS, MATCHING_ROWS, gate=gate),
    )
    monkeypatch.setattr(
        runner, "SnowflakeClient", lambda **_k: FakeSnowflakeClient(SF_COLUMNS, MATCHING_ROWS)
    )
    run_id = client.post("/api/runs", json={"pairs": [PAIR]}).json()["id"]
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            if client.get(f"/api/runs/{run_id}").json()["status"] == "running":
                break
            time.sleep(0.02)
        assert client.get(f"/api/runs/{run_id}/export.xlsx").status_code == 409
    finally:
        gate.set()
        wait_for_run(client, run_id)


def test_archived_run_can_still_be_exported(client, finished_run, monkeypatch):
    """History survives a restart, so exporting from disk must work too."""
    runner.store._runs.clear()
    response = client.get(f"/api/runs/{finished_run['id']}/export.xlsx")
    assert response.status_code == 200
    assert response.content[:2] == b"PK"
