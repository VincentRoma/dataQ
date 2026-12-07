"""FastAPI app: config, catalog search, run control, and the SSE progress feed."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import chrome_cookies, config, export, naming, runner, transfer
from .checks import CHECKS
from .config import REPO_ROOT
from .domo_client import DomoClient, DomoError
from .models import (
    ConfigUpdate,
    ImportCookieRequest,
    RunRequest,
    TransferCsvRequest,
    TransferPlanRequest,
    TransferRequest,
)
from .runner import store
from .snowflake_client import SnowflakeClient, SnowflakeError

WEB_DIST = REPO_ROOT / "web" / "dist"

@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Workers publish progress from threads; both stores need this loop.
    loop = asyncio.get_running_loop()
    store.bind_loop(loop)
    transfer.store.bind_loop(loop)
    yield


app = FastAPI(title="domo-qa", version="0.1.0", lifespan=lifespan)

# The Vite dev server runs on another port during development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------- helpers


def _domo_client() -> DomoClient:
    cfg = config.load()
    try:
        return DomoClient(cfg["DOMO_INSTANCE"], cfg["DOMO_SESSION_TOKEN"])
    except DomoError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _snowflake_client() -> SnowflakeClient:
    cfg = config.load()
    try:
        return SnowflakeClient(
            account=cfg["SNOWFLAKE_ACCOUNT"],
            user=cfg["SNOWFLAKE_USER"],
            private_key_path=cfg["SNOWFLAKE_PRIVATE_KEY_PATH"],
            private_key_passphrase=cfg["SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"],
            role=cfg["SNOWFLAKE_ROLE"],
            warehouse=cfg["SNOWFLAKE_WAREHOUSE"],
            database=cfg["SNOWFLAKE_DATABASE"],
            schema=cfg["SNOWFLAKE_SCHEMA"],
            timeout=int(cfg["QA_QUERY_TIMEOUT_SECONDS"] or 300),
        )
    except SnowflakeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _in_thread(fn: Any, *args: Any) -> Any:
    """Run blocking driver calls off the event loop, mapping errors to HTTP."""
    try:
        return await asyncio.to_thread(fn, *args)
    except (DomoError, SnowflakeError, chrome_cookies.CookieError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# -------------------------------------------------------------------- config


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    return config.redacted()


@app.put("/api/config")
async def put_config(update: ConfigUpdate) -> dict[str, Any]:
    config.save(update.updates())
    return config.redacted()


@app.get("/api/chrome/profiles")
async def chrome_profiles() -> dict[str, Any]:
    return {"profiles": chrome_cookies.list_profiles()}


@app.post("/api/chrome/import-cookie")
async def import_cookie(request: ImportCookieRequest) -> dict[str, Any]:
    instance = request.instance or config.get("DOMO_INSTANCE")

    def work() -> dict[str, Any]:
        hit = chrome_cookies.read_domo_cookie(instance, request.browser, request.profile)
        config.save(
            {
                "DOMO_SESSION_TOKEN": hit.value,
                "DOMO_INSTANCE": instance,
                "DOMO_CHROME_PROFILE": request.profile,
                "DOMO_AUTH_MODE": "chrome",
            }
        )
        return {"cookieName": hit.name, "host": hit.host, "length": len(hit.value)}

    result = await _in_thread(work)
    return {"ok": True, **result, "config": config.redacted()}


@app.post("/api/test/domo")
async def test_domo() -> dict[str, Any]:
    client = _domo_client()
    try:
        identity = await _in_thread(client.check_auth)
    finally:
        client.close()
    return {"ok": True, "identity": identity}


@app.post("/api/test/snowflake")
async def test_snowflake() -> dict[str, Any]:
    client = _snowflake_client()
    try:
        identity = await _in_thread(client.check_auth)
    finally:
        await asyncio.to_thread(client.close)
    return {"ok": True, "identity": identity}


# ------------------------------------------------------------------- catalog


@app.get("/api/domo/datasets")
async def domo_datasets(q: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    client = _domo_client()
    try:
        datasets = await _in_thread(client.search_datasets, q, limit, offset)
    finally:
        client.close()
    return {"datasets": [d.to_dict() for d in datasets]}


@app.get("/api/domo/datasets/{dataset_id}")
async def domo_dataset(dataset_id: str) -> dict[str, Any]:
    client = _domo_client()
    try:
        dataset = await _in_thread(client.get_dataset, dataset_id)
    finally:
        client.close()
    return dataset.to_dict()


@app.get("/api/snowflake/databases")
async def snowflake_databases() -> dict[str, Any]:
    client = _snowflake_client()
    try:
        databases = await _in_thread(client.list_databases)
    finally:
        await asyncio.to_thread(client.close)
    return {"databases": databases}


@app.get("/api/snowflake/schemas")
async def snowflake_schemas(database: str = "") -> dict[str, Any]:
    client = _snowflake_client()
    target = database or config.get("SNOWFLAKE_DATABASE")
    if not target:
        raise HTTPException(status_code=400, detail="Pick a database first.")
    try:
        schemas = await _in_thread(client.list_schemas, target)
    finally:
        await asyncio.to_thread(client.close)
    return {"schemas": schemas}


@app.get("/api/snowflake/tables")
async def snowflake_tables(q: str = "", database: str = "", limit: int = 100) -> dict[str, Any]:
    client = _snowflake_client()
    try:
        tables = await _in_thread(client.search_tables, q, database, limit)
    finally:
        await asyncio.to_thread(client.close)
    return {"tables": [t.to_dict() for t in tables]}


@app.get("/api/snowflake/tables/{database}/{schema}/{table}")
async def snowflake_table(database: str, schema: str, table: str) -> dict[str, Any]:
    client = _snowflake_client()
    try:
        result = await _in_thread(client.get_table, database, schema, table)
    finally:
        await asyncio.to_thread(client.close)
    return result.to_dict()


@app.get("/api/checks")
async def list_checks() -> dict[str, Any]:
    return {
        "checks": [
            {"id": c.id, "label": c.label, "description": c.description, "requires": c.requires}
            for c in CHECKS
        ]
    }


# ----------------------------------------------------------------------- runs


@app.post("/api/runs")
async def create_run(request: RunRequest) -> dict[str, Any]:
    if not request.pairs:
        raise HTTPException(status_code=400, detail="Add at least one dataset/table pair.")
    for pair in request.pairs:
        if not pair.checks:
            raise HTTPException(
                status_code=400, detail=f"No checks selected for {pair.label}."
            )
    run = runner.start(request)
    return run.summary()


@app.get("/api/runs")
async def list_runs() -> dict[str, Any]:
    return {"runs": store.list()}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    run = store.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return run.to_dict()


@app.get("/api/runs/{run_id}/export.{extension}")
async def export_run(run_id: str, extension: str) -> Response:
    run = store.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    data = run.to_dict()
    if data.get("status") in ("queued", "running"):
        raise HTTPException(status_code=409, detail="Wait for the run to finish before exporting.")

    if extension == "xlsx":
        payload = await asyncio.to_thread(export.build_excel, data)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif extension == "pdf":
        payload = await asyncio.to_thread(export.build_pdf, data)
        media_type = "application/pdf"
    else:
        raise HTTPException(status_code=400, detail="Export format must be 'xlsx' or 'pdf'.")

    return Response(
        content=payload,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{export.filename(data, extension)}"'},
    )


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str) -> dict[str, Any]:
    if not store.cancel(run_id):
        raise HTTPException(status_code=409, detail="Run is not cancellable.")
    return {"ok": True}


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str, request_heartbeat: int = Query(15, alias="heartbeat")) -> StreamingResponse:
    run = store.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    async def stream() -> AsyncIterator[str]:
        queue = store.subscribe(run_id)
        try:
            # Replay current state so a late subscriber renders immediately.
            snapshot = run.to_dict()
            yield _sse({"type": "snapshot", "result": snapshot})

            # The run may already be over (history view, or it finished between
            # the POST and this GET). Close now rather than idling on heartbeats.
            if snapshot.get("status") in ("completed", "failed", "cancelled"):
                yield _sse({"type": "run_finished", "run": run.summary(), "result": snapshot})
                return

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=request_heartbeat)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(event)
                if event.get("type") == "run_finished":
                    break
        finally:
            store.unsubscribe(run_id, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"


# ----------------------------------------------------------------- transfers


@app.post("/api/transfer/plan")
async def transfer_plan(request: TransferPlanRequest) -> dict[str, Any]:
    ids = [i.strip() for i in request.dataset_ids if i.strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="Provide at least one Domo dataset ID.")
    if len(ids) > 200:
        raise HTTPException(status_code=400, detail="Plan at most 200 datasets at a time.")
    return await _in_thread(
        transfer.build_plan,
        ids,
        request.database,
        request.schema_name,
        request.table_names,
        request.quote_spaces,
    )


@app.post("/api/transfer/parse-csv")
async def transfer_parse_csv(request: TransferCsvRequest) -> dict[str, Any]:
    try:
        return transfer.parse_mapping_csv(request.csv)
    except transfer.MappingCsvError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/transfers")
async def create_transfer(request: TransferRequest) -> dict[str, Any]:
    if not request.items:
        raise HTTPException(status_code=400, detail="Nothing selected to transfer.")
    if not request.database or not request.schema_name:
        raise HTTPException(status_code=400, detail="A target database and schema are required.")
    if request.mode not in ("replace", "append", "fail"):
        raise HTTPException(status_code=400, detail=f"Unknown write mode {request.mode!r}.")

    names = [i.table_name for i in request.items]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        raise HTTPException(
            status_code=400,
            detail=f"Duplicate target table name(s): {', '.join(sorted(duplicates))}.",
        )
    invalid = [i.table_name for i in request.items if naming.normalize_identifier(i.table_name) != i.table_name]
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"Not valid unquoted Snowflake identifiers: {', '.join(invalid)}.",
        )

    return transfer.start(request).summary()


@app.get("/api/transfers")
async def list_transfers() -> dict[str, Any]:
    return {"transfers": transfer.store.list()}


@app.get("/api/transfers/{transfer_id}")
async def get_transfer(transfer_id: str) -> dict[str, Any]:
    found = transfer.store.get(transfer_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Transfer not found.")
    return found.to_dict()


@app.post("/api/transfers/{transfer_id}/cancel")
async def cancel_transfer(transfer_id: str) -> dict[str, Any]:
    if not transfer.store.cancel(transfer_id):
        raise HTTPException(status_code=409, detail="Transfer is not cancellable.")
    return {"ok": True}


@app.get("/api/transfers/{transfer_id}/events")
async def transfer_events(transfer_id: str, heartbeat: int = Query(15)) -> StreamingResponse:
    found = transfer.store.get(transfer_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Transfer not found.")

    async def stream() -> AsyncIterator[str]:
        queue = transfer.store.subscribe(transfer_id)
        try:
            snapshot = found.to_dict()
            yield _sse({"type": "snapshot", "result": snapshot})
            if snapshot.get("status") in ("completed", "failed", "cancelled"):
                yield _sse({"type": "transfer_finished", "transfer": found.summary(), "result": snapshot})
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=heartbeat)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(event)
                if event.get("type") == "transfer_finished":
                    break
        finally:
            transfer.store.unsubscribe(transfer_id, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "envPath": str(config.ENV_PATH), "uiBuilt": WEB_DIST.exists()}


# ------------------------------------------------------------------ frontend

if WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> Any:
        candidate = WEB_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html")

else:

    @app.get("/")
    async def dev_hint() -> dict[str, str]:
        return {
            "message": "UI not built. Run `npm install && npm run dev` in web/ "
            "and open http://localhost:5173, or `npm run build` to serve it from here."
        }
