"""Run orchestration.

A run executes on a worker thread and publishes progress events. The HTTP layer
turns those events into a Server-Sent Events stream so the dashboard updates
live. Completed runs are persisted under `.runs/` so history survives a restart.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .checks import CHECKS_BY_ID, CheckContext, CheckResult, run_check
from .config import REPO_ROOT
from .domo_client import DomoClient, DomoError
from .models import ComparisonPair, RunRequest, RunSettings
from .snowflake_client import SnowflakeClient, SnowflakeError

RUNS_DIR = Path(REPO_ROOT) / ".runs"
MAX_RUNS_IN_MEMORY = 50

QUEUED, RUNNING, COMPLETED, FAILED, CANCELLED = "queued", "running", "completed", "failed", "cancelled"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class PairState:
    index: int
    pair: ComparisonPair
    status: str = QUEUED
    results: list[CheckResult] = field(default_factory=list)
    error: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    domo_meta: dict[str, Any] = field(default_factory=dict)
    snowflake_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "id": self.pair.id or str(self.index),
            "label": self.pair.label,
            "domoDatasetId": self.pair.domo_dataset_id,
            "domoDatasetName": self.pair.domo_dataset_name,
            "snowflakeTable": f"{self.pair.snowflake_database}.{self.pair.snowflake_schema}.{self.pair.snowflake_table}",
            "status": self.status,
            "error": self.error,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "checks": [r.to_dict() for r in self.results],
            "domoMeta": self.domo_meta,
            "snowflakeMeta": self.snowflake_meta,
        }


@dataclass
class Run:
    id: str
    name: str
    settings: RunSettings
    pairs: list[PairState]
    status: str = QUEUED
    error: str = ""
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    total_steps: int = 0
    completed_steps: int = 0
    current: str = ""

    def totals(self) -> dict[str, int]:
        counts = {"pass": 0, "fail": 0, "warn": 0, "error": 0, "skipped": 0}
        for pair in self.pairs:
            for result in pair.results:
                if result.status in counts:
                    counts[result.status] += 1
        return counts

    def summary(self) -> dict[str, Any]:
        """Lightweight shape for the run list and progress ticks."""
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "error": self.error,
            "createdAt": self.created_at,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "totalSteps": self.total_steps,
            "completedSteps": self.completed_steps,
            "progress": (self.completed_steps / self.total_steps) if self.total_steps else 0.0,
            "current": self.current,
            "pairCount": len(self.pairs),
            "totals": self.totals(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.summary(), "pairs": [p.to_dict() for p in self.pairs]}


class RunStore:
    """In-memory runs plus a fan-out bus for progress events."""

    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        self._cancels: dict[str, threading.Event] = {}
        self._subscribers: dict[str, list[asyncio.Queue]] = {}
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # ------------------------------------------------------------ pub/sub

    def subscribe(self, run_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._subscribers.setdefault(run_id, []).append(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue) -> None:
        with self._lock:
            queues = self._subscribers.get(run_id, [])
            if queue in queues:
                queues.remove(queue)
            if not queues:
                self._subscribers.pop(run_id, None)

    def publish(self, run_id: str, event: dict[str, Any]) -> None:
        event = {**event, "ts": _now()}
        with self._lock:
            queues = list(self._subscribers.get(run_id, []))
        if not queues or self._loop is None:
            return

        def deliver() -> None:
            for queue in queues:
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    pass  # A stalled browser tab must not block the worker.

        try:
            self._loop.call_soon_threadsafe(deliver)
        except RuntimeError:
            pass  # Loop is shutting down.

    # -------------------------------------------------------------- runs

    def create(self, request: RunRequest) -> Run:
        run_id = uuid.uuid4().hex[:12]
        pairs = [PairState(index=i, pair=p) for i, p in enumerate(request.pairs)]
        # +1 step per pair for the metadata fetch that precedes its checks.
        total = sum(len(p.pair.checks) + 1 for p in pairs)
        run = Run(
            id=run_id,
            name=request.name or f"Run {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            settings=request.settings,
            pairs=pairs,
            total_steps=total,
        )
        with self._lock:
            self._runs[run_id] = run
            self._cancels[run_id] = threading.Event()
            self._trim()
        return run

    def _trim(self) -> None:
        if len(self._runs) <= MAX_RUNS_IN_MEMORY:
            return
        finished = [r for r in self._runs.values() if r.status in (COMPLETED, FAILED, CANCELLED)]
        finished.sort(key=lambda r: r.created_at)
        for run in finished[: len(self._runs) - MAX_RUNS_IN_MEMORY]:
            self._runs.pop(run.id, None)
            self._cancels.pop(run.id, None)

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            run = self._load_from_disk(run_id)
        return run

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            live = [r.summary() for r in self._runs.values()]
        seen = {r["id"] for r in live}
        for path in sorted(RUNS_DIR.glob("*.json"), reverse=True)[:100]:
            if path.stem in seen:
                continue
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            live.append({k: v for k, v in data.items() if k != "pairs"})
        live.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
        return live

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            event = self._cancels.get(run_id)
            run = self._runs.get(run_id)
        if event is None or run is None or run.status not in (QUEUED, RUNNING):
            return False
        event.set()
        self.publish(run_id, {"type": "log", "level": "warn", "message": "Cancellation requested…"})
        return True

    def _cancel_event(self, run_id: str) -> threading.Event:
        with self._lock:
            return self._cancels.setdefault(run_id, threading.Event())

    # ------------------------------------------------------------ persist

    def persist(self, run: Run) -> None:
        try:
            RUNS_DIR.mkdir(exist_ok=True)
            (RUNS_DIR / f"{run.id}.json").write_text(json.dumps(run.to_dict(), default=str))
        except OSError:
            pass  # History is a convenience; never fail a run over it.

    def _load_from_disk(self, run_id: str) -> Run | None:
        path = RUNS_DIR / f"{run_id}.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return _ArchivedRun(data)  # type: ignore[return-value]


class _ArchivedRun:
    """A finished run rehydrated from disk; only `to_dict`/`summary` are used."""

    def __init__(self, data: dict[str, Any]):
        self._data = data
        self.id = data.get("id", "")
        self.status = data.get("status", COMPLETED)

    def to_dict(self) -> dict[str, Any]:
        return self._data

    def summary(self) -> dict[str, Any]:
        return {k: v for k, v in self._data.items() if k != "pairs"}


store = RunStore()


# ------------------------------------------------------------------ execution


def _build_settings_from_config(settings: RunSettings) -> RunSettings:
    cfg = config.load()
    try:
        return RunSettings(
            id_sample_limit=settings.id_sample_limit or int(cfg["QA_ID_SAMPLE_LIMIT"]),
            numeric_tolerance=settings.numeric_tolerance or float(cfg["QA_NUMERIC_TOLERANCE"]),
            query_timeout_seconds=settings.query_timeout_seconds or int(cfg["QA_QUERY_TIMEOUT_SECONDS"]),
        )
    except (KeyError, ValueError):
        return settings


def start(request: RunRequest) -> Run:
    run = store.create(request)
    thread = threading.Thread(target=_execute, args=(run,), name=f"qa-run-{run.id}", daemon=True)
    thread.start()
    return run


def _execute(run: Run) -> None:
    cancel = store._cancel_event(run.id)
    run.status = RUNNING
    run.started_at = _now()
    settings = _build_settings_from_config(run.settings)
    run.settings = settings

    store.publish(run.id, {"type": "run_started", "run": run.summary()})

    domo: DomoClient | None = None
    snowflake: SnowflakeClient | None = None
    try:
        cfg = config.load()
        domo = DomoClient(
            instance=cfg["DOMO_INSTANCE"],
            session_token=cfg["DOMO_SESSION_TOKEN"],
            timeout=float(settings.query_timeout_seconds),
        )
        snowflake = SnowflakeClient(
            account=cfg["SNOWFLAKE_ACCOUNT"],
            user=cfg["SNOWFLAKE_USER"],
            private_key_path=cfg["SNOWFLAKE_PRIVATE_KEY_PATH"],
            private_key_passphrase=cfg["SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"],
            role=cfg["SNOWFLAKE_ROLE"],
            warehouse=cfg["SNOWFLAKE_WAREHOUSE"],
            database=cfg["SNOWFLAKE_DATABASE"],
            schema=cfg["SNOWFLAKE_SCHEMA"],
            timeout=settings.query_timeout_seconds,
        )
        snowflake.connect()

        for state in run.pairs:
            if cancel.is_set():
                state.status = CANCELLED
                continue
            _run_pair(run, state, domo, snowflake, settings, cancel)

        run.status = CANCELLED if cancel.is_set() else COMPLETED

    except (DomoError, SnowflakeError) as exc:
        run.status = FAILED
        run.error = str(exc)
        store.publish(run.id, {"type": "log", "level": "error", "message": str(exc)})
    except Exception as exc:  # pragma: no cover - defensive
        run.status = FAILED
        run.error = f"{type(exc).__name__}: {exc}"
        store.publish(run.id, {"type": "log", "level": "error", "message": run.error})
    finally:
        if domo is not None:
            domo.close()
        if snowflake is not None:
            snowflake.close()
        run.finished_at = _now()
        run.current = ""
        run.completed_steps = run.total_steps
        store.persist(run)
        store.publish(run.id, {"type": "run_finished", "run": run.summary(), "result": run.to_dict()})


def _run_pair(
    run: Run,
    state: PairState,
    domo: DomoClient,
    snowflake: SnowflakeClient,
    settings: RunSettings,
    cancel: threading.Event,
) -> None:
    pair = state.pair
    state.status = RUNNING
    state.started_at = _now()
    run.current = f"{pair.label} — loading metadata"
    store.publish(run.id, {"type": "pair_started", "pairIndex": state.index, "run": run.summary(), "pair": state.to_dict()})

    try:
        dataset = domo.get_dataset(pair.domo_dataset_id)
        table = snowflake.get_table(pair.snowflake_database, pair.snowflake_schema, pair.snowflake_table)
        state.domo_meta = dataset.to_dict()
        state.snowflake_meta = table.to_dict()
    except (DomoError, SnowflakeError) as exc:
        state.status = FAILED
        state.error = str(exc)
        state.finished_at = _now()
        run.completed_steps += len(pair.checks) + 1
        store.publish(run.id, {"type": "pair_finished", "pairIndex": state.index, "run": run.summary(), "pair": state.to_dict()})
        return

    run.completed_steps += 1
    store.publish(run.id, {"type": "progress", "run": run.summary()})

    ctx = CheckContext(
        domo=domo,
        snowflake=snowflake,
        pair=pair,
        settings=settings,
        domo_columns=[c.name for c in dataset.columns],
        domo_column_types={c.name: c.type for c in dataset.columns},
        sf_columns=[c.name for c in table.columns],
        sf_column_types={c.name: c.type for c in table.columns},
    )

    for check_id in pair.checks:
        if cancel.is_set():
            break
        label = CHECKS_BY_ID[check_id].label if check_id in CHECKS_BY_ID else check_id
        run.current = f"{pair.label} — {label}"
        store.publish(
            run.id,
            {"type": "check_started", "pairIndex": state.index, "checkId": check_id, "run": run.summary()},
        )

        result = run_check(check_id, ctx)
        state.results.append(result)
        run.completed_steps += 1
        store.publish(
            run.id,
            {
                "type": "check_finished",
                "pairIndex": state.index,
                "checkId": check_id,
                "result": result.to_dict(),
                "run": run.summary(),
            },
        )

    state.finished_at = _now()
    if cancel.is_set():
        state.status = CANCELLED
    elif any(r.status == "error" for r in state.results):
        state.status = FAILED
    else:
        state.status = COMPLETED
    store.publish(run.id, {"type": "pair_finished", "pairIndex": state.index, "run": run.summary(), "pair": state.to_dict()})
