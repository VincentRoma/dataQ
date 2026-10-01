"""Export a finished QA run to Excel or PDF.

Both formats are built from the same normalised view of a run, so the numbers
can't drift between them. Excel carries every row for analysis; the PDF is a
readable report and truncates long tables, always saying how many rows it hid.
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Fixed status palette; every use is paired with a text label, never colour alone.
STATUS_COLORS = {
    "pass": "0CA30C",
    "completed": "0CA30C",
    "fail": "D03B3B",
    "failed": "D03B3B",
    "error": "D03B3B",
    "warn": "EC835A",
    "skipped": "898781",
    "cancelled": "898781",
    "running": "2A78D6",
    "queued": "898781",
}
STATUS_LABELS = {
    "pass": "PASS",
    "fail": "FAIL",
    "warn": "WARN",
    "error": "ERROR",
    "skipped": "SKIPPED",
}

HEADER_FILL = "E1E0D9"
PDF_MAX_DETAIL_ROWS = 40


def filename(run: dict[str, Any], extension: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(run.get("name") or "run")).strip("-").lower()
    return f"qa-{slug or 'run'}-{run.get('id', '')}.{extension}"


# --------------------------------------------------------------- normalising


def _fmt(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value


def _status_label(status: str) -> str:
    return STATUS_LABELS.get(status, str(status).upper())


def check_tables(check: dict[str, Any]) -> list[tuple[str, list[str], list[list[Any]]]]:
    """Flatten a check's details into printable tables.

    Returns (title, headers, rows). A check may produce more than one table --
    the ID diff yields both its counts and the differing keys.
    """
    details = check.get("details") or {}
    kind = details.get("kind")
    rows = details.get("rows") or []

    if kind == "scalar":
        return [
            (
                "Metrics",
                ["Metric", "Domo", "Snowflake", "Delta", "Result"],
                [
                    [
                        r.get("metric"),
                        _fmt(r.get("domo")),
                        _fmt(r.get("snowflake")),
                        _fmt(r.get("delta")),
                        "match" if r.get("match") else "differs",
                    ]
                    for r in rows
                ],
            )
        ]

    if kind == "columns":
        return [
            (
                "Columns",
                ["Column", "Domo name", "Domo type", "Snowflake name", "Snowflake type", "Result"],
                [
                    [
                        r.get("column"),
                        _fmt(r.get("domo")) or "— missing —",
                        _fmt(r.get("domoType")),
                        _fmt(r.get("snowflake")) or "— missing —",
                        _fmt(r.get("snowflakeType")),
                        "match"
                        if r.get("match") and r.get("exactName")
                        else ("name style differs" if r.get("match") else "one side only"),
                    ]
                    for r in rows
                ],
            )
        ]

    if kind == "perColumn":
        return [
            (
                "Null counts",
                ["Column", "Domo nulls", "Snowflake nulls", "Delta", "Result"],
                [
                    [
                        r.get("column"),
                        _fmt(r.get("domo")),
                        _fmt(r.get("snowflake")),
                        _fmt(r.get("delta")),
                        "match" if r.get("match") else "differs",
                    ]
                    for r in rows
                ],
            )
        ]

    if kind == "aggregates":
        return [
            (
                f"Numeric aggregates (tolerance {details.get('tolerance')})",
                ["Column", "Aggregate", "Domo", "Snowflake", "Delta", "Result"],
                [
                    [
                        r.get("column"),
                        r.get("aggregate"),
                        _fmt(r.get("domo")),
                        _fmt(r.get("snowflake")),
                        _fmt(r.get("delta")),
                        "match" if r.get("match") else "differs",
                    ]
                    for r in rows
                ],
            )
        ]

    if kind == "idDiff":
        keys = details.get("keyColumns") or []
        stats = (
            "ID comparison",
            ["Metric", "Value"],
            [
                ["Key columns", ", ".join(keys)],
                ["Distinct in Domo", _fmt(details.get("domoDistinct"))],
                ["Distinct in Snowflake", _fmt(details.get("snowflakeDistinct"))],
                ["In both", _fmt(details.get("inBoth"))],
                ["Only in Domo", _fmt(details.get("onlyDomoCount"))],
                ["Only in Snowflake", _fmt(details.get("onlySnowflakeCount"))],
                ["Partial scan", "yes" if details.get("truncated") else "no"],
                ["Scan limit", _fmt(details.get("scanLimit"))],
            ],
        )

        sample_rows: list[list[Any]] = []
        for key in details.get("onlyDomo") or []:
            sample_rows.append(["Only in Domo", *[_fmt(k) for k in key]])
        for key in details.get("onlySnowflake") or []:
            sample_rows.append(["Only in Snowflake", *[_fmt(k) for k in key]])

        tables = [stats]
        if sample_rows:
            tables.append(("Differing keys (sample)", ["Side", *keys], sample_rows))
        return tables

    return []


# -------------------------------------------------------------------- Excel


def build_excel(run: dict[str, Any]) -> bytes:
    workbook = Workbook()
    _excel_summary(workbook, run)
    _excel_checks(workbook, run)
    _excel_details(workbook, run)

    stream = io.BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _write_sheet(sheet: Any, headers: list[str], rows: list[list[Any]], status_column: int | None = None) -> None:
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor=HEADER_FILL)
        cell.alignment = Alignment(vertical="center")

    for row in rows:
        sheet.append(row)

    if status_column is not None:
        for index in range(2, sheet.max_row + 1):
            cell = sheet.cell(row=index, column=status_column)
            color = STATUS_COLORS.get(str(cell.value).lower())
            if color:
                cell.font = Font(bold=True, color=color)

    # Width from content, capped so a long SQL string can't blow out the sheet.
    for column in range(1, len(headers) + 1):
        longest = max(
            (len(str(sheet.cell(row=r, column=column).value or "")) for r in range(1, sheet.max_row + 1)),
            default=10,
        )
        sheet.column_dimensions[get_column_letter(column)].width = min(60, max(10, longest + 2))

    sheet.freeze_panes = "A2"
    if rows:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{sheet.max_row}"


def _excel_summary(workbook: Workbook, run: dict[str, Any]) -> None:
    sheet = workbook.active
    sheet.title = "Summary"

    totals = run.get("totals") or {}
    meta = [
        ["Run", run.get("name")],
        ["Run ID", run.get("id")],
        ["Status", _status_label(run.get("status", ""))],
        ["Started", run.get("startedAt")],
        ["Finished", run.get("finishedAt")],
        ["Comparison pairs", run.get("pairCount")],
        ["", ""],
        ["Passed", totals.get("pass", 0)],
        ["Failed", totals.get("fail", 0)],
        ["Warnings", totals.get("warn", 0)],
        ["Errors", totals.get("error", 0)],
        ["Skipped", totals.get("skipped", 0)],
    ]
    if run.get("error"):
        meta.append(["Run error", run["error"]])

    _write_sheet(sheet, ["Field", "Value"], meta)
    sheet.auto_filter.ref = None  # a key/value block, not a filterable table

    sheet.append([])
    start = sheet.max_row + 1
    sheet.append(["Pair", "Domo dataset", "Snowflake table", "Status", "Checks", "Failed"])
    for cell in sheet[start]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor=HEADER_FILL)

    for pair in run.get("pairs") or []:
        checks = pair.get("checks") or []
        sheet.append(
            [
                pair.get("label"),
                pair.get("domoDatasetName") or pair.get("domoDatasetId"),
                pair.get("snowflakeTable"),
                _status_label(pair.get("status", "")),
                len(checks),
                sum(1 for c in checks if c.get("status") in ("fail", "error")),
            ]
        )


def _excel_checks(workbook: Workbook, run: dict[str, Any]) -> None:
    sheet = workbook.create_sheet("Checks")
    rows = [
        [
            pair.get("label"),
            check.get("label"),
            _status_label(check.get("status", "")),
            check.get("summary"),
            round((check.get("durationMs") or 0) / 1000, 2),
            (check.get("queries") or {}).get("domo", ""),
            (check.get("queries") or {}).get("snowflake", ""),
        ]
        for pair in run.get("pairs") or []
        for check in pair.get("checks") or []
    ]
    _write_sheet(
        sheet,
        ["Pair", "Check", "Status", "Summary", "Duration (s)", "Domo SQL", "Snowflake SQL"],
        rows,
        status_column=3,
    )


# Detail tables are consolidated per check type so each sheet is analysable.
_DETAIL_SHEETS = {
    "row_count": "Row counts",
    "date_range": "Date ranges",
    "column_schema": "Column schema",
    "null_counts": "Null counts",
    "numeric_aggregates": "Numeric aggregates",
    "id_set_diff": "ID differences",
}


def _excel_details(workbook: Workbook, run: dict[str, Any]) -> None:
    grouped: dict[str, dict[str, Any]] = {}

    for pair in run.get("pairs") or []:
        for check in pair.get("checks") or []:
            sheet_name = _DETAIL_SHEETS.get(check.get("id", ""))
            if sheet_name is None:
                continue
            for title, headers, rows in check_tables(check):
                if not rows:
                    continue
                # ID diff produces two shapes; keep them on separate sheets.
                key = sheet_name if "key" not in title.lower() else "ID key samples"
                entry = grouped.setdefault(key, {"headers": ["Pair", *headers], "rows": []})
                if len(entry["headers"]) != len(headers) + 1:
                    # Different key arity between pairs — pad to the wider shape.
                    width = max(len(entry["headers"]), len(headers) + 1)
                    entry["headers"] += [""] * (width - len(entry["headers"]))
                for row in rows:
                    padded = [pair.get("label"), *row]
                    padded += [""] * (len(entry["headers"]) - len(padded))
                    entry["rows"].append(padded)

    for name, entry in grouped.items():
        sheet = workbook.create_sheet(name[:31])
        _write_sheet(sheet, entry["headers"], entry["rows"])


# ---------------------------------------------------------------------- PDF


def build_pdf(run: dict[str, Any]) -> bytes:
    stream = io.BytesIO()
    document = SimpleDocTemplate(
        stream,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title=f"QA report — {run.get('name')}",
        author="domo-qa",
    )

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=16, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=12, spaceBefore=10, spaceAfter=4)
    h3 = ParagraphStyle("h3", parent=styles["Heading3"], fontSize=10, spaceBefore=6, spaceAfter=2)
    body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=8.5, alignment=TA_LEFT)
    muted = ParagraphStyle("muted", parent=body, textColor=colors.HexColor("#52514E"), fontSize=8)

    story: list[Any] = []
    totals = run.get("totals") or {}

    story.append(Paragraph(f"QA report — {_escape(run.get('name'))}", h1))
    story.append(
        Paragraph(
            f"Run {_escape(run.get('id'))} · {_status_label(run.get('status',''))} · "
            f"{run.get('pairCount', 0)} comparison pair(s) · "
            f"finished {_escape(run.get('finishedAt') or '—')}",
            muted,
        )
    )
    story.append(Spacer(1, 8))

    story.append(
        _table(
            ["Passed", "Failed", "Warnings", "Errors", "Skipped"],
            [
                [
                    totals.get("pass", 0),
                    totals.get("fail", 0),
                    totals.get("warn", 0),
                    totals.get("error", 0),
                    totals.get("skipped", 0),
                ]
            ],
            col_widths=[24 * mm] * 5,
        )
    )

    if run.get("error"):
        story.append(Spacer(1, 6))
        story.append(Paragraph(f"<b>Run error:</b> {_escape(run['error'])}", body))

    for index, pair in enumerate(run.get("pairs") or []):
        # The first pair continues on the cover page; later ones start fresh.
        story.append(PageBreak() if index else Spacer(1, 10))
        story.append(Paragraph(_escape(pair.get("label")), h2))
        story.append(
            Paragraph(
                f"{_escape(pair.get('domoDatasetName'))} ({_escape(pair.get('domoDatasetId'))}) "
                f"→ {_escape(pair.get('snowflakeTable'))} · {_status_label(pair.get('status',''))}",
                muted,
            )
        )
        if pair.get("error"):
            story.append(Paragraph(f"<b>Error:</b> {_escape(pair['error'])}", body))

        checks = pair.get("checks") or []
        story.append(Spacer(1, 4))
        story.append(
            _table(
                ["Check", "Status", "Summary"],
                [
                    [c.get("label"), _status_label(c.get("status", "")), c.get("summary")]
                    for c in checks
                ],
                status_column=1,
                col_widths=[45 * mm, 22 * mm, None],
            )
        )

        for check in checks:
            tables = check_tables(check)
            if not tables:
                continue
            for title, headers, rows in tables:
                if not rows:
                    continue
                block: list[Any] = [
                    Paragraph(f"{_escape(check.get('label'))} — {_escape(title)}", h3)
                ]
                shown = rows[:PDF_MAX_DETAIL_ROWS]
                block.append(_table(headers, shown))
                if len(rows) > len(shown):
                    block.append(
                        Paragraph(
                            f"Showing {len(shown)} of {len(rows)} rows — "
                            "export to Excel for the full set.",
                            muted,
                        )
                    )
                story.append(KeepTogether(block))

    document.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return stream.getvalue()


def _escape(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _table(
    headers: list[str],
    rows: list[list[Any]],
    status_column: int | None = None,
    col_widths: list[Any] | None = None,
) -> Table:
    style = ParagraphStyle("cell", fontSize=7.5, leading=9)
    header_style = ParagraphStyle("cellhead", fontSize=7.5, leading=9, textColor=colors.white)

    # Which column carries the verdict. A TableStyle TEXTCOLOR would be ignored
    # by the Paragraph's own style, so the colour goes into the markup instead.
    status_index = status_column
    if status_index is None and rows:
        status_index = next(
            (i for i, cell in enumerate(rows[0]) if _verdict_color(cell) is not None),
            None,
        )

    data = [[Paragraph(f"<b>{_escape(h)}</b>", header_style) for h in headers]]
    for row in rows:
        cells = []
        for index, cell in enumerate(row):
            text = _escape(cell)
            color = _verdict_color(cell) if index == status_index else None
            if color:
                text = f'<font color="#{color}"><b>{text}</b></font>'
            cells.append(Paragraph(text, style))
        data.append(cells)

    table = Table(data, colWidths=col_widths, repeatRows=1, hAlign="LEFT")
    commands = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#52514E")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C3C2B7")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9F9F7")]),
    ]
    table.setStyle(TableStyle(commands))
    return table


# Verdict wording used across the detail tables. Colour is always paired with
# this text, so the report still reads correctly in greyscale.
_VERDICT_COLORS = {
    "match": "0CA30C",
    "differs": "D03B3B",
    "one side only": "D03B3B",
    "name style differs": "EC835A",
}


def _verdict_color(value: Any) -> str | None:
    key = str(value).strip().lower()
    return _VERDICT_COLORS.get(key) or STATUS_COLORS.get(key)


def _footer(canvas: Any, document: Any) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.HexColor("#898781"))
    canvas.drawString(
        14 * mm,
        8 * mm,
        f"domo-qa · generated {datetime.now().strftime('%Y-%m-%d %H:%M')}",
    )
    canvas.drawRightString(document.pagesize[0] - 14 * mm, 8 * mm, f"Page {canvas.getPageNumber()}")
    canvas.restoreState()
