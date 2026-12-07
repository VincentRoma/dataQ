"""Move Domo datasets into Snowflake tables.

Per dataset: read the Domo schema, export to a local CSV, create the target
table, load it through the table stage, then delete the CSV. The local file is
removed in a `finally` so a failure never leaves data on disk.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .config import REPO_ROOT
from .domo_client import DomoClient, DomoError
from .events import EventBus, now_iso
from .models import TransferItem, TransferRequest
from .naming import (
    has_space,
    normalize_columns,
    normalize_identifier,
    quote_spaced_columns,
    snowflake_type,
    suggest_table_names,
)
from .snowflake_client import SnowflakeClient, SnowflakeError

TRANSFERS_DIR = Path(REPO_ROOT) / ".runs" / "transfers"
MAX_IN_MEMORY = 50

QUEUED, RUNNING, COMPLETED, FAILED, CANCELLED, SKIPPED = (
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "skipped",
)

# The per-dataset pipeline, used for progress accounting and UI labels.
STEPS = ("schema", "export", "create", "load", "cleanup")


@dataclass
class ItemState:
    index: int
    item: TransferItem
    status: str = QUEUED
    step: str = ""
    error: str = ""
    started_at: str | None = None
    finished_at: str | None = None

    domo_name: str = ""
    source_rows: int | None = None
    exported_rows: int | None = None
    loaded_rows: int | None = None
    export_bytes: int | None = None
    export_method: str = ""
    stable_snapshot: bool = True
    column_mapping: list[dict[str, str]] = field(default_factory=list)
    target: str = ""
    csv_deleted: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "datasetId": self.item.dataset_id,
            "domoName": self.domo_name or self.item.dataset_name,
            "targetTable": self.item.table_name,
            "target": self.target,
            "status": self.status,
            "step": self.step,
            "error": self.error,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "sourceRows": self.source_rows,
            "exportedRows": self.exported_rows,
            "loadedRows": self.loaded_rows,
            "exportBytes": self.export_bytes,
            "exportMethod": self.export_method,
            "stableSnapshot": self.stable_snapshot,
            "columnMapping": self.column_mapping,
            "csvDeleted": self.csv_deleted,
            "warnings": self.warnings,
        }


@dataclass
class Transfer:
    id: str
    name: str
    database: str
    schema: str
    mode: str
    items: list[ItemState]
    quote_spaces: bool = False
    status: str = QUEUED
    error: str = ""
    created_at: str = field(default_factory=now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    total_steps: int = 0
    completed_steps: int = 0
    current: str = ""

    def totals(self) -> dict[str, int]:
        counts = {"completed": 0, "failed": 0, "skipped": 0, "pending": 0}
        for item in self.items:
            if item.status == COMPLETED:
                counts["completed"] += 1
            elif item.status in (FAILED, CANCELLED):
                counts["failed"] += 1
            elif item.status == SKIPPED:
                counts["skipped"] += 1
            else:
                counts["pending"] += 1
        return counts

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "database": self.database,
            "schema": self.schema,
            "mode": self.mode,
            "quoteSpaces": self.quote_spaces,
            "status": self.status,
            "error": self.error,
            "createdAt": self.created_at,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "totalSteps": self.total_steps,
            "completedSteps": self.completed_steps,
            "progress": (self.completed_steps / self.total_steps) if self.total_steps else 0.0,
            "current": self.current,
            "itemCount": len(self.items),
            "totals": self.totals(),
            "rowsLoaded": sum(i.loaded_rows or 0 for i in self.items),
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.summary(), "items": [i.to_dict() for i in self.items]}


class _Archived:
    def __init__(self, data: dict[str, Any]):
        self._data = data
        self.id = data.get("id", "")
        self.status = data.get("status", COMPLETED)

    def to_dict(self) -> dict[str, Any]:
        return self._data

    def summary(self) -> dict[str, Any]:
        return {k: v for k, v in self._data.items() if k != "items"}


class TransferStore:
    def __init__(self) -> None:
        self._transfers: dict[str, Transfer] = {}
        self._cancels: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._bus = EventBus()

    def bind_loop(self, loop: Any) -> None:
        self._bus.bind_loop(loop)

    def subscribe(self, transfer_id: str) -> Any:
        return self._bus.subscribe(transfer_id)

    def unsubscribe(self, transfer_id: str, queue: Any) -> None:
        self._bus.unsubscribe(transfer_id, queue)

    def publish(self, transfer_id: str, event: dict[str, Any]) -> None:
        self._bus.publish(transfer_id, event)

    def create(self, request: TransferRequest) -> Transfer:
        transfer_id = uuid.uuid4().hex[:12]
        items = [ItemState(index=i, item=item) for i, item in enumerate(request.items)]
        transfer = Transfer(
            id=transfer_id,
            name=request.name or f"Transfer {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            database=request.database,
            schema=request.schema_name,
            mode=request.mode,
            items=items,
            quote_spaces=request.quote_spaces,
            total_steps=len(items) * len(STEPS),
        )
        with self._lock:
            self._transfers[transfer_id] = transfer
            self._cancels[transfer_id] = threading.Event()
            self._trim()
        return transfer

    def _trim(self) -> None:
        if len(self._transfers) <= MAX_IN_MEMORY:
            return
        done = [t for t in self._transfers.values() if t.status in (COMPLETED, FAILED, CANCELLED)]
        done.sort(key=lambda t: t.created_at)
        for transfer in done[: len(self._transfers) - MAX_IN_MEMORY]:
            self._transfers.pop(transfer.id, None)
            self._cancels.pop(transfer.id, None)

    def get(self, transfer_id: str) -> Transfer | None:
        with self._lock:
            transfer = self._transfers.get(transfer_id)
        if transfer is not None:
            return transfer
        path = TRANSFERS_DIR / f"{transfer_id}.json"
        if not path.exists():
            return None
        try:
            return _Archived(json.loads(path.read_text()))  # type: ignore[return-value]
        except (OSError, ValueError):
            return None

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            live = [t.summary() for t in self._transfers.values()]
        seen = {t["id"] for t in live}
        for path in sorted(TRANSFERS_DIR.glob("*.json"), reverse=True)[:100]:
            if path.stem in seen:
                continue
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            live.append({k: v for k, v in data.items() if k != "items"})
        live.sort(key=lambda t: t.get("createdAt") or "", reverse=True)
        return live

    def cancel(self, transfer_id: str) -> bool:
        with self._lock:
            event = self._cancels.get(transfer_id)
            transfer = self._transfers.get(transfer_id)
        if event is None or transfer is None or transfer.status not in (QUEUED, RUNNING):
            return False
        event.set()
        self.publish(
            transfer_id,
            {"type": "log", "level": "warn", "message": "Cancellation requested — finishing the current dataset…"},
        )
        return True

    def cancel_event(self, transfer_id: str) -> threading.Event:
        with self._lock:
            return self._cancels.setdefault(transfer_id, threading.Event())

    def persist(self, transfer: Transfer) -> None:
        try:
            TRANSFERS_DIR.mkdir(parents=True, exist_ok=True)
            (TRANSFERS_DIR / f"{transfer.id}.json").write_text(
                json.dumps(transfer.to_dict(), default=str)
            )
        except OSError:
            pass


store = TransferStore()


# ------------------------------------------------------------------- planning


MAX_CSV_ROWS = 200


class MappingCsvError(ValueError):
    """The uploaded mapping CSV can't be used at all (bad header, empty)."""


def parse_mapping_csv(text: str) -> dict[str, Any]:
    """Read a bulk-transfer CSV with `id` and `name` columns.

    `id` is the Domo dataset ID, `name` the Snowflake table name wanted for it.
    Header matching ignores case and surrounding spaces; comma, semicolon and
    tab delimiters are accepted (Excel exports vary by locale). Row-level
    problems are returned as `errors` rather than failing the whole file.
    """
    text = (text or "").lstrip("\ufeff")  # Excel's UTF-8 BOM
    if not text.strip():
        raise MappingCsvError("The CSV file is empty.")

    try:
        dialect = csv.Sniffer().sniff(text.split("\n", 1)[0], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)

    header = next(reader, [])
    columns = [h.strip().lower() for h in header]
    if "id" not in columns or "name" not in columns:
        raise MappingCsvError(
            'The CSV needs an "id" column (Domo dataset ID) and a "name" column '
            f"(Snowflake table name). Found: {', '.join(h.strip() for h in header) or 'nothing'}."
        )
    id_at, name_at = columns.index("id"), columns.index("name")

    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    for line, record in enumerate(reader, start=2):
        if not any(cell.strip() for cell in record):
            continue
        dataset_id = record[id_at].strip() if id_at < len(record) else ""
        table_name = record[name_at].strip() if name_at < len(record) else ""
        if not dataset_id:
            errors.append(f"Line {line}: missing id.")
            continue
        if dataset_id in seen:
            errors.append(f"Line {line}: dataset {dataset_id} already listed on line {seen[dataset_id]}.")
            continue
        seen[dataset_id] = line
        rows.append({"datasetId": dataset_id, "tableName": table_name, "line": line})

    if len(rows) > MAX_CSV_ROWS:
        raise MappingCsvError(f"The CSV lists {len(rows)} datasets; transfer at most {MAX_CSV_ROWS} at a time.")
    if not rows:
        raise MappingCsvError("The CSV has no usable rows." + (f" {' '.join(errors)}" if errors else ""))

    return {"rows": rows, "errors": errors}


def target_columns(names: list[str], quote_spaces: bool) -> list[str]:
    return quote_spaced_columns(names) if quote_spaces else normalize_columns(names)


def build_plan(
    dataset_ids: list[str],
    database: str,
    schema: str,
    table_names: dict[str, str] | None = None,
    quote_spaces: bool = False,
) -> dict[str, Any]:
    """Inspect each dataset and propose a normalised Snowflake table name.

    Runs before anything is written, so the user confirms real names against
    real schemas rather than guesses.
    """
    cfg = config.load()
    database = database or cfg["SNOWFLAKE_DATABASE"]
    schema = schema or cfg["SNOWFLAKE_SCHEMA"]

    if not database or not schema:
        raise SnowflakeError(
            "Pick a target database and schema (or set defaults in Settings) before planning."
        )

    domo = DomoClient(
        instance=cfg["DOMO_INSTANCE"],
        session_token=cfg["DOMO_SESSION_TOKEN"],
        timeout=float(cfg["QA_QUERY_TIMEOUT_SECONDS"] or 300),
    )
    snowflake = SnowflakeClient(
        account=cfg["SNOWFLAKE_ACCOUNT"],
        user=cfg["SNOWFLAKE_USER"],
        private_key_path=cfg["SNOWFLAKE_PRIVATE_KEY_PATH"],
        private_key_passphrase=cfg["SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"],
        role=cfg["SNOWFLAKE_ROLE"],
        warehouse=cfg["SNOWFLAKE_WAREHOUSE"],
        database=database,
        schema=schema,
        timeout=int(cfg["QA_QUERY_TIMEOUT_SECONDS"] or 300),
    )

    entries: list[dict[str, Any]] = []
    try:
        resolved: list[tuple[str, Any, str]] = []
        for dataset_id in dataset_ids:
            dataset_id = dataset_id.strip()
            if not dataset_id:
                continue
            try:
                dataset = domo.get_dataset(dataset_id)
                resolved.append((dataset_id, dataset, ""))
            except DomoError as exc:
                resolved.append((dataset_id, None, str(exc)))

        # Suggest names across the whole batch so in-batch collisions are resolved.
        suggestions = suggest_table_names([d.name if d else i for i, d, _ in resolved])
        requested_names = table_names or {}

        for (dataset_id, dataset, error), suggested in zip(resolved, suggestions):
            # A name given in the CSV wins over the one derived from Domo. Table
            # names are always normalised; only columns are ever quoted.
            requested = (requested_names.get(dataset_id) or "").strip()
            if requested:
                suggested = normalize_identifier(requested)
            if dataset is None:
                entries.append(
                    {
                        "datasetId": dataset_id,
                        "ok": False,
                        "error": error,
                        "domoName": "",
                        "suggestedName": "",
                        "requestedName": requested,
                        "columns": [],
                    }
                )
                continue

            source_names = [c.name for c in dataset.columns]
            target_names = target_columns(source_names, quote_spaces)
            mapping = [
                {
                    "source": source,
                    "target": target,
                    "type": snowflake_type(column.type),
                    "renamed": source != target,
                    "quoted": quote_spaces and has_space(target),
                }
                for source, target, column in zip(source_names, target_names, dataset.columns)
            ]

            exists = False
            try:
                exists = snowflake.table_exists(database, schema, suggested)
            except SnowflakeError:
                pass  # a missing privilege here shouldn't block planning

            entries.append(
                {
                    "datasetId": dataset_id,
                    "ok": True,
                    "error": "",
                    "domoName": dataset.name,
                    "suggestedName": suggested,
                    "requestedName": requested,
                    "nameChanged": suggested != (requested or dataset.name),
                    "rowCount": dataset.row_count,
                    "columnCount": len(mapping),
                    "renamedColumns": sum(1 for m in mapping if m["renamed"]),
                    "quotedColumns": sum(1 for m in mapping if m["quoted"]),
                    "targetExists": exists,
                    "columns": mapping,
                }
            )
    finally:
        domo.close()
        snowflake.close()

    return {"database": database, "schema": schema, "items": entries}


# ------------------------------------------------------------------ execution


def start(request: TransferRequest) -> Transfer:
    transfer = store.create(request)
    thread = threading.Thread(
        target=_execute, args=(transfer,), name=f"transfer-{transfer.id}", daemon=True
    )
    thread.start()
    return transfer


def _execute(transfer: Transfer) -> None:
    cancel = store.cancel_event(transfer.id)
    transfer.status = RUNNING
    transfer.started_at = now_iso()
    store.publish(transfer.id, {"type": "transfer_started", "transfer": transfer.summary()})

    cfg = config.load()
    domo: DomoClient | None = None
    snowflake: SnowflakeClient | None = None
    workdir: Path | None = None

    try:
        domo = DomoClient(
            instance=cfg["DOMO_INSTANCE"],
            session_token=cfg["DOMO_SESSION_TOKEN"],
            timeout=float(cfg["QA_QUERY_TIMEOUT_SECONDS"] or 300),
        )
        snowflake = SnowflakeClient(
            account=cfg["SNOWFLAKE_ACCOUNT"],
            user=cfg["SNOWFLAKE_USER"],
            private_key_path=cfg["SNOWFLAKE_PRIVATE_KEY_PATH"],
            private_key_passphrase=cfg["SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"],
            role=cfg["SNOWFLAKE_ROLE"],
            warehouse=cfg["SNOWFLAKE_WAREHOUSE"],
            database=transfer.database,
            schema=transfer.schema,
            timeout=int(cfg["QA_QUERY_TIMEOUT_SECONDS"] or 300),
        )
        snowflake.connect()

        workdir = Path(tempfile.mkdtemp(prefix="domo-qa-transfer-"))

        for state in transfer.items:
            if cancel.is_set():
                state.status = SKIPPED
                state.error = "Cancelled before this dataset started."
                transfer.completed_steps += len(STEPS)
                continue
            _transfer_one(transfer, state, domo, snowflake, workdir)

        transfer.status = CANCELLED if cancel.is_set() else COMPLETED

    except (DomoError, SnowflakeError) as exc:
        transfer.status = FAILED
        transfer.error = str(exc)
        store.publish(transfer.id, {"type": "log", "level": "error", "message": str(exc)})
    except Exception as exc:  # pragma: no cover - defensive
        transfer.status = FAILED
        transfer.error = f"{type(exc).__name__}: {exc}"
        store.publish(transfer.id, {"type": "log", "level": "error", "message": transfer.error})
    finally:
        # Local CSVs must not outlive the transfer, successful or not.
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
            for state in transfer.items:
                if state.exported_rows is not None:
                    state.csv_deleted = True
        if domo is not None:
            domo.close()
        if snowflake is not None:
            snowflake.close()

        transfer.finished_at = now_iso()
        transfer.current = ""
        transfer.completed_steps = transfer.total_steps
        store.persist(transfer)
        store.publish(
            transfer.id,
            {"type": "transfer_finished", "transfer": transfer.summary(), "result": transfer.to_dict()},
        )


def _transfer_one(
    transfer: Transfer,
    state: ItemState,
    domo: DomoClient,
    snowflake: SnowflakeClient,
    workdir: Path,
) -> None:
    item = state.item
    state.status = RUNNING
    state.started_at = now_iso()
    state.target = f"{transfer.database}.{transfer.schema}.{item.table_name}"
    csv_path = workdir / f"{state.index}_{item.table_name}.csv"

    def step(name: str, message: str) -> None:
        state.step = name
        transfer.current = f"{state.domo_name or item.dataset_id} — {message}"
        store.publish(
            transfer.id,
            {
                "type": "item_progress",
                "index": state.index,
                "step": name,
                "transfer": transfer.summary(),
                "item": state.to_dict(),
            },
        )

    def advance() -> None:
        transfer.completed_steps += 1
        store.publish(transfer.id, {"type": "progress", "transfer": transfer.summary()})

    store.publish(
        transfer.id,
        {"type": "item_started", "index": state.index, "transfer": transfer.summary(), "item": state.to_dict()},
    )

    try:
        # 1. schema -------------------------------------------------------
        step("schema", "reading the Domo schema")
        dataset = domo.get_dataset(item.dataset_id)
        state.domo_name = dataset.name
        state.source_rows = dataset.row_count

        source_names = [c.name for c in dataset.columns]
        target_names = target_columns(source_names, transfer.quote_spaces)
        state.column_mapping = [
            {"source": s, "target": t, "type": snowflake_type(c.type)}
            for s, t, c in zip(source_names, target_names, dataset.columns)
        ]
        advance()

        # 2. export -------------------------------------------------------
        step("export", "downloading CSV from Domo")
        export = domo.export_csv(
            item.dataset_id,
            csv_path,
            expected_rows=dataset.row_count,
            progress=lambda n: step("export", f"downloaded {n:,} rows"),
        )
        state.exported_rows = export.rows
        state.export_bytes = export.bytes
        state.export_method = export.method
        state.stable_snapshot = export.stable_snapshot
        if not export.stable_snapshot:
            state.warnings.append(
                f"Exported over {export.pages} query pages because the bulk export was "
                "unavailable. If the dataset changed mid-export the snapshot may be inconsistent."
            )
        advance()

        # 3. create -------------------------------------------------------
        step("create", f"creating {state.target}")
        snowflake.create_table(
            transfer.database,
            transfer.schema,
            item.table_name,
            [(m["target"], m["type"]) for m in state.column_mapping],
            mode=transfer.mode,
        )
        advance()

        # 4. load ---------------------------------------------------------
        step("load", "uploading to Snowflake")
        load = snowflake.load_csv(transfer.database, transfer.schema, item.table_name, csv_path)
        state.loaded_rows = load["rowsLoaded"]
        if state.exported_rows is not None and state.loaded_rows != state.exported_rows:
            state.warnings.append(
                f"Exported {state.exported_rows:,} rows but Snowflake loaded {state.loaded_rows:,}."
            )
        advance()

        # 5. cleanup ------------------------------------------------------
        step("cleanup", "removing the local CSV")
        _delete(csv_path)
        state.csv_deleted = not csv_path.exists()
        advance()

        state.status = COMPLETED
        state.step = ""

    except (DomoError, SnowflakeError, OSError) as exc:
        state.status = FAILED
        state.error = str(exc)
        # Charge the remaining steps so the progress bar stays truthful.
        done = STEPS.index(state.step) + 1 if state.step in STEPS else 0
        transfer.completed_steps += len(STEPS) - done
        store.publish(transfer.id, {"type": "log", "level": "error", "message": f"{state.target}: {exc}"})
    finally:
        _delete(csv_path)
        state.csv_deleted = not csv_path.exists()
        state.finished_at = now_iso()
        store.publish(
            transfer.id,
            {
                "type": "item_finished",
                "index": state.index,
                "transfer": transfer.summary(),
                "item": state.to_dict(),
            },
        )


def _delete(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
