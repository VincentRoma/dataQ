"""Domo client speaking the same internal APIs the Domo web app uses.

Auth is the browser session cookie (DA-SID). Domo accepts it either as a Cookie
header or as `X-DOMO-Authentication`; we send both so the client works against
instances that only honour one.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date as date_cls
from datetime import datetime as datetime_cls
from pathlib import Path
from typing import Any, Callable

import httpx


class DomoError(RuntimeError):
    pass


class DomoAuthError(DomoError):
    pass


@dataclass
class DomoColumn:
    name: str
    type: str


@dataclass
class DomoDataset:
    id: str
    name: str
    row_count: int | None = None
    column_count: int | None = None
    owner: str = ""
    last_updated: str | None = None
    columns: list[DomoColumn] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "rowCount": self.row_count,
            "columnCount": self.column_count,
            "owner": self.owner,
            "lastUpdated": self.last_updated,
            "columns": [{"name": c.name, "type": c.type} for c in self.columns],
        }


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    types: list[str] = field(default_factory=list)

    def scalar(self) -> Any:
        if not self.rows or not self.rows[0]:
            return None
        return self.rows[0][0]

    def dicts(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, row)) for row in self.rows]


class DomoClient:
    def __init__(
        self,
        instance: str,
        session_token: str,
        timeout: float = 300.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if not instance:
            raise DomoError("Domo instance is not configured.")
        if not session_token:
            raise DomoAuthError("Domo session token is missing.")
        self.instance = instance.strip().replace(".domo.com", "").strip("/")
        self.base_url = f"https://{self.instance}.domo.com"
        self.token = session_token.strip()
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
            headers={
                "Cookie": f"DA-SID={self.token}",
                "X-DOMO-Authentication": self.token,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "domo-qa/0.1 (local QA tool)",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "DomoClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ core

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise DomoError(f"Could not reach {self.base_url}: {exc}") from exc

        # An expired session redirects to the login page rather than 401ing.
        if response.status_code in (301, 302, 303, 307, 308):
            raise DomoAuthError(
                "Domo redirected to login — the session token is expired. "
                "Re-import it from Chrome."
            )
        if response.status_code in (401, 403):
            raise DomoAuthError(
                f"Domo rejected the session token ({response.status_code}). "
                "Log in to Domo in Chrome and re-import."
            )
        if response.status_code >= 400:
            raise DomoError(
                f"Domo {method} {path} failed ({response.status_code}): {response.text[:400]}"
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            body = response.text[:200].lstrip().lower()
            if body.startswith("<!doctype html") or body.startswith("<html"):
                raise DomoAuthError(
                    "Domo returned an HTML login page — the session token is not valid."
                ) from exc
            raise DomoError(f"Domo returned a non-JSON response for {path}.") from exc

    def check_auth(self) -> dict[str, Any]:
        """Cheap identity probe used by the UI's "Test connection" button."""
        data = self._request("GET", "/api/content/v2/users/me")
        return {
            "id": data.get("id"),
            "displayName": data.get("displayName") or data.get("name"),
            "email": data.get("email"),
            "instance": self.instance,
        }

    # --------------------------------------------------------------- catalog

    def search_datasets(self, query: str = "", limit: int = 50, offset: int = 0) -> list[DomoDataset]:
        """Search the dataset catalog.

        Domo instances expose one of two internal search endpoints depending on
        their release track, so try the newer one and fall back. Auth errors are
        re-raised immediately — only a shape/availability problem falls through.
        """
        attempts = (
            (
                "POST",
                "/api/search/v1/query",
                {
                    "entities": ["DATASET"],
                    "filters": [],
                    "combineResults": True,
                    "query": query or "",
                    "count": limit,
                    "offset": offset,
                },
            ),
            (
                "POST",
                "/api/data/ui/v3/datasources/search",
                {
                    "entities": ["DATASET"],
                    "filters": [],
                    "combineResults": True,
                    "query": query or "",
                    "count": limit,
                    "offset": offset,
                },
            ),
        )

        last_error: DomoError | None = None
        for method, path, payload in attempts:
            try:
                data = self._request(method, path, json=payload)
            except DomoAuthError:
                raise
            except DomoError as exc:
                last_error = exc
                continue

            results = _parse_search(data)
            if results is not None:  # recognised shape, even if empty
                return results

        if last_error is not None:
            raise last_error
        return []

    # The valid `part` values differ between Domo releases -- asking for one the
    # instance doesn't know 400s the whole request. Try progressively simpler
    # variants and fall back to no `part` at all.
    _DATASET_PARTS = ("core,columns", "core", None)

    def _fetch_dataset_core(self, dataset_id: str) -> dict[str, Any]:
        last_error: DomoError | None = None
        for part in self._DATASET_PARTS:
            params = {"part": part} if part else None
            try:
                data = self._request("GET", f"/api/data/v3/datasources/{dataset_id}", params=params)
            except DomoAuthError:
                raise
            except DomoError as exc:
                last_error = exc
                continue
            if isinstance(data, dict):
                return data
        raise last_error or DomoError(f"Dataset {dataset_id} not found.")

    @staticmethod
    def _columns_from_core(data: dict[str, Any]) -> list[DomoColumn]:
        raw = ((data.get("schema") or {}).get("columns")) or data.get("columns") or []
        return [
            DomoColumn(name=c.get("name", ""), type=str(c.get("type") or "STRING").upper())
            for c in raw
            if isinstance(c, dict) and c.get("name")
        ]

    def _columns_from_query(self, dataset_id: str) -> list[DomoColumn]:
        """Last resort: ask the query API what the dataset looks like.

        Any dataset we can run checks against can answer this, so it holds even
        when the metadata endpoint's shape doesn't match what we expect.
        """
        # `table` is Domo's fixed alias for the dataset under query.
        result = self.query(dataset_id, "SELECT * FROM table LIMIT 1")
        return [
            DomoColumn(
                name=name,
                type=(result.types[i] if i < len(result.types) else "STRING") or "STRING",
            )
            for i, name in enumerate(result.columns)
        ]

    def get_dataset(self, dataset_id: str) -> DomoDataset:
        data = self._fetch_dataset_core(dataset_id)

        columns = self._columns_from_core(data)
        if not columns:
            columns = self._columns_from_query(dataset_id)
        if not columns:
            raise DomoError(
                f"Could not determine the schema of Domo dataset {dataset_id}. "
                "Check that your session has access to it."
            )

        return DomoDataset(
            id=str(data.get("id") or dataset_id),
            name=data.get("name") or str(dataset_id),
            row_count=_as_int(data.get("rowCount")),
            column_count=_as_int(data.get("columnCount")) or len(columns),
            owner=(data.get("owner") or {}).get("name", "") if isinstance(data.get("owner"), dict) else "",
            last_updated=_as_iso(data.get("lastUpdated")),
            columns=columns,
        )

    # ----------------------------------------------------------------- query

    def query(self, dataset_id: str, sql: str) -> QueryResult:
        """Run SQL against a dataset. The dataset is always referenced as `table`."""
        data = self._request(
            "POST",
            f"/api/query/v1/execute/{dataset_id}",
            params={"includeHeaders": "true"},
            json={"sql": sql},
        )
        if not isinstance(data, dict):
            raise DomoError("Unexpected response from the Domo query API.")
        if data.get("error"):
            raise DomoError(f"Domo query failed: {data['error']}")

        columns = data.get("columns") or []
        if columns and isinstance(columns[0], dict):
            # Some responses inline the type with the column name.
            types = [str(c.get("type") or "STRING").upper() for c in columns]
            columns = [c.get("name", "") for c in columns]
        else:
            # Otherwise `metadata` runs parallel to `columns`.
            types = [
                str((m or {}).get("type") or "STRING").upper()
                for m in (data.get("metadata") or [])
                if isinstance(m, dict) or m is None
            ]

        return QueryResult(
            columns=[str(c) for c in columns],
            rows=data.get("rows") or [],
            types=types,
        )

    # ---------------------------------------------------------------- export

    # Bulk CSV export endpoints, newest naming first.
    _EXPORT_PATHS = (
        ("GET", "/api/data/v1/data-sources/{id}/dataversions/latest"),
        ("POST", "/api/data/v1/data-sources/{id}/dataversions/latest"),
        ("GET", "/api/data/v3/datasources/{id}/dataversions/latest"),
    )

    def export_csv(
        self,
        dataset_id: str,
        destination: Path,
        expected_rows: int | None = None,
        page_size: int = 50_000,
        progress: Callable[[int], None] | None = None,
    ) -> ExportResult:
        """Write the whole dataset to `destination` as CSV.

        Prefers a single bulk export (one atomic snapshot). Falls back to paging
        the query API, which is the only path guaranteed to exist -- at the cost
        of a possibly torn read across pages, which `ExportResult` reports.
        """
        try:
            result = self._bulk_export(dataset_id, destination)
            if result is not None:
                if progress:
                    progress(result.rows)
                return result
        except DomoAuthError:
            raise
        except DomoError:
            pass  # fall through to the query path

        return self._export_via_query(dataset_id, destination, expected_rows, page_size, progress)

    def _bulk_export(self, dataset_id: str, destination: Path) -> ExportResult | None:
        params = {"includeHeader": "true", "fileName": "export.csv"}
        headers = {"Accept": "text/csv"}

        for method, template in self._EXPORT_PATHS:
            path = template.format(id=dataset_id)
            try:
                with self._client.stream(method, path, params=params, headers=headers) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        raise DomoAuthError(
                            "Domo redirected to login — the session token is expired."
                        )
                    if response.status_code in (401, 403):
                        raise DomoAuthError(
                            f"Domo rejected the session token ({response.status_code})."
                        )
                    if response.status_code >= 400:
                        continue

                    content_type = response.headers.get("content-type", "")
                    if "html" in content_type:
                        raise DomoAuthError("Domo returned a login page instead of the export.")
                    if "json" in content_type:
                        continue  # an error envelope, not the file

                    written = 0
                    with destination.open("wb") as handle:
                        for chunk in response.iter_bytes():
                            handle.write(chunk)
                            written += len(chunk)

                if written == 0:
                    continue
                return ExportResult(rows=_count_csv_rows(destination), bytes=written, method="bulk-export")

            except DomoAuthError:
                raise
            except httpx.HTTPError:
                continue
        return None

    def _export_via_query(
        self,
        dataset_id: str,
        destination: Path,
        expected_rows: int | None,
        page_size: int,
        progress: Callable[[int], None] | None,
    ) -> ExportResult:
        page_size = max(1, page_size)
        total = 0
        pages = 0
        offset = 0

        with destination.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, quoting=csv.QUOTE_MINIMAL)
            header_written = False

            while True:
                sql = f"SELECT * FROM table LIMIT {page_size} OFFSET {offset}"
                result = self.query(dataset_id, sql)
                pages += 1

                if not header_written:
                    writer.writerow(result.columns)
                    header_written = True

                for row in result.rows:
                    writer.writerow([_csv_value(v) for v in row])

                total += len(result.rows)
                if progress:
                    progress(total)

                if len(result.rows) < page_size:
                    break
                offset += page_size

                if expected_rows and total >= expected_rows:
                    break

        return ExportResult(
            rows=total,
            bytes=destination.stat().st_size,
            method="paged-query",
            pages=pages,
        )


def _count_csv_rows(path: Path) -> int:
    """Data rows in a CSV, excluding the header. Quote-aware, so embedded
    newlines inside a field are not miscounted as extra rows."""
    with path.open("r", newline="", encoding="utf-8", errors="replace") as handle:
        return max(0, sum(1 for _ in csv.reader(handle)) - 1)


def _csv_value(value: Any) -> str:
    """Render a query cell for CSV. Empty string means NULL on load."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (datetime_cls, date_cls)):
        return value.isoformat(sep=" ") if isinstance(value, datetime_cls) else value.isoformat()
    return str(value)


def _parse_search(data: Any) -> list[DomoDataset] | None:
    """Normalise a search response. `None` means the shape wasn't recognised."""
    if not isinstance(data, dict):
        return None

    objects = data.get("searchObjects")
    if objects is None:
        objects = data.get("dataSources") or data.get("results")
    if objects is None:
        return None

    results: list[DomoDataset] = []
    for obj in objects:
        if not isinstance(obj, dict):
            continue
        dataset_id = obj.get("databaseId") or obj.get("id") or obj.get("entityId")
        if not dataset_id:
            continue
        results.append(
            DomoDataset(
                id=str(dataset_id),
                name=obj.get("name") or obj.get("displayName") or str(dataset_id),
                row_count=_as_int(obj.get("rowCount")),
                column_count=_as_int(obj.get("columnCount")),
                owner=obj.get("ownedByName") or obj.get("owner") or "",
                last_updated=_as_iso(obj.get("lastUpdated") or obj.get("lastModified")),
            )
        )
    return results


@dataclass
class ExportResult:
    rows: int
    bytes: int
    method: str  # "bulk-export" | "paged-query"
    pages: int = 1

    @property
    def stable_snapshot(self) -> bool:
        """A multi-page unordered read can tear if the dataset changes mid-export."""
        return self.method == "bulk-export" or self.pages <= 1


def quote_ident(name: str) -> str:
    """Backtick-quote an identifier for Domo's MySQL-flavoured dialect."""
    return "`" + str(name).replace("`", "``") + "`"


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        from datetime import datetime, timezone

        # Domo returns epoch milliseconds.
        seconds = value / 1000 if value > 1e11 else value
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return str(value)
