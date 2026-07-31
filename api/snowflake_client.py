"""Snowflake access via key-pair (JWT) authentication."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any



import snowflake.connector
from cryptography.hazmat.primitives import serialization


class SnowflakeError(RuntimeError):
    pass


@dataclass
class SnowflakeColumn:
    name: str
    type: str


@dataclass
class SnowflakeTable:
    database: str
    schema: str
    name: str
    kind: str = "TABLE"
    row_count: int | None = None
    bytes: int | None = None
    columns: list[SnowflakeColumn] = field(default_factory=list)

    @property
    def fqn(self) -> str:
        return f"{quote_ident(self.database)}.{quote_ident(self.schema)}.{quote_ident(self.name)}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": f"{self.database}.{self.schema}.{self.name}",
            "database": self.database,
            "schema": self.schema,
            "name": self.name,
            "kind": self.kind,
            "rowCount": self.row_count,
            "bytes": self.bytes,
            "columns": [{"name": c.name, "type": c.type} for c in self.columns],
        }


def load_private_key(path: str, passphrase: str = "") -> bytes:
    key_path = Path(path).expanduser()
    if not key_path.exists():
        raise SnowflakeError(f"Private key not found at {key_path}.")
    try:
        data = key_path.read_bytes()
    except OSError as exc:
        raise SnowflakeError(f"Could not read {key_path}: {exc}") from exc

    try:
        private_key = serialization.load_pem_private_key(
            data, password=passphrase.encode() if passphrase else None
        )
    except TypeError as exc:
        raise SnowflakeError(
            "This private key is encrypted — set the passphrase in Settings."
        ) from exc
    except ValueError as exc:
        if passphrase:
            raise SnowflakeError(
                "Could not decrypt the private key — check the passphrase."
            ) from exc
        raise SnowflakeError(f"{key_path} is not a valid PEM private key.") from exc

    return private_key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


class SnowflakeClient:
    def __init__(
        self,
        account: str,
        user: str,
        private_key_path: str,
        private_key_passphrase: str = "",
        role: str = "",
        warehouse: str = "",
        database: str = "",
        schema: str = "",
        timeout: int = 300,
    ):
        missing = [
            label
            for label, value in (
                ("account", account),
                ("user", user),
                ("private key path", private_key_path),
            )
            if not value
        ]
        if missing:
            raise SnowflakeError(f"Snowflake config incomplete: missing {', '.join(missing)}.")

        self.database = database
        self.schema = schema
        self._params: dict[str, Any] = {
            "account": account.strip(),
            "user": user.strip(),
            "private_key": load_private_key(private_key_path, private_key_passphrase),
            "client_session_keep_alive": True,
            "network_timeout": timeout,
            "login_timeout": 60,
        }
        for key, value in (
            ("role", role),
            ("warehouse", warehouse),
            ("database", database),
            ("schema", schema),
        ):
            if value:
                self._params[key] = value.strip()
        self._conn: Any = None

    def connect(self) -> Any:
        if self._conn is None or self._conn.is_closed():
            try:
                self._conn = snowflake.connector.connect(**self._params)
            except Exception as exc:  # snowflake raises many subclasses
                raise SnowflakeError(f"Snowflake connection failed: {exc}") from exc
        return self._conn

    def close(self) -> None:
        if self._conn is not None and not self._conn.is_closed():
            self._conn.close()
        self._conn = None

    def __enter__(self) -> "SnowflakeClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ----------------------------------------------------------------- query

    def query(self, sql: str, params: Any = None) -> tuple[list[str], list[list[Any]]]:
        conn = self.connect()
        cursor = conn.cursor()
        try:
            cursor.execute(sql, params)
            columns = [d[0] for d in (cursor.description or [])]
            rows = [list(r) for r in cursor.fetchall()]
            return columns, rows
        except SnowflakeError:
            raise
        except Exception as exc:
            raise SnowflakeError(f"Snowflake query failed: {exc}\nSQL: {sql[:500]}") from exc
        finally:
            cursor.close()

    def scalar(self, sql: str) -> Any:
        _, rows = self.query(sql)
        return rows[0][0] if rows and rows[0] else None

    def check_auth(self) -> dict[str, Any]:
        _, rows = self.query(
            "SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_WAREHOUSE(), "
            "CURRENT_DATABASE(), CURRENT_VERSION()"
        )
        user, role, warehouse, database, version = (rows[0] + [None] * 5)[:5] if rows else [None] * 5
        return {
            "user": user,
            "role": role,
            "warehouse": warehouse,
            "database": database,
            "version": version,
        }

    # --------------------------------------------------------------- catalog

    def list_databases(self) -> list[str]:
        _, rows = self.query(
            "SELECT DATABASE_NAME FROM SNOWFLAKE.INFORMATION_SCHEMA.DATABASES ORDER BY 1"
        )
        return [r[0] for r in rows]

    def search_tables(self, query: str = "", database: str = "", limit: int = 100) -> list[SnowflakeTable]:
        """Search tables and views by name/schema across a database."""
        db = (database or self.database or "").strip()
        if not db:
            raise SnowflakeError(
                "Set a default Snowflake database in Settings, or pick one in the search bar."
            )

        term = f"%{query.strip().upper()}%" if query.strip() else "%"
        sql = f"""
            SELECT TABLE_CATALOG, TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, ROW_COUNT, BYTES
            FROM {quote_ident(db)}.INFORMATION_SCHEMA.TABLES
            WHERE TABLE_SCHEMA <> 'INFORMATION_SCHEMA'
              AND (UPPER(TABLE_NAME) LIKE %s OR UPPER(TABLE_SCHEMA) LIKE %s)
            ORDER BY TABLE_SCHEMA, TABLE_NAME
            LIMIT {int(limit)}
        """
        _, rows = self.query(sql, (term, term))
        return [
            SnowflakeTable(
                database=r[0],
                schema=r[1],
                name=r[2],
                kind="VIEW" if str(r[3]).upper().endswith("VIEW") else "TABLE",
                row_count=r[4],
                bytes=r[5],
            )
            for r in rows
        ]

    def table_exists(self, database: str, schema: str, name: str) -> bool:
        sql = f"""
            SELECT COUNT(*)
            FROM {quote_ident(database)}.INFORMATION_SCHEMA.TABLES
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
        """
        _, rows = self.query(sql, (schema, name))
        return bool(rows and rows[0][0])

    def list_schemas(self, database: str) -> list[str]:
        _, rows = self.query(
            f"SELECT SCHEMA_NAME FROM {quote_ident(database)}.INFORMATION_SCHEMA.SCHEMATA "
            "WHERE SCHEMA_NAME <> 'INFORMATION_SCHEMA' ORDER BY 1"
        )
        return [r[0] for r in rows]

    # ------------------------------------------------------------- ingestion

    def create_table(
        self,
        database: str,
        schema: str,
        name: str,
        columns: list[tuple[str, str]],
        mode: str = "replace",
    ) -> str:
        """Create the destination table. Returns the DDL that was executed.

        mode: "replace" drops any existing table, "append" reuses it (creating
        it only if absent), "fail" errors when it already exists.
        """
        if not columns:
            raise SnowflakeError(f"Refusing to create {name} with no columns.")

        fqn = f"{quote_ident(database)}.{quote_ident(schema)}.{quote_ident(name)}"
        body = ",\n  ".join(f"{quote_ident(col)} {col_type}" for col, col_type in columns)

        if mode == "replace":
            ddl = f"CREATE OR REPLACE TABLE {fqn} (\n  {body}\n)"
        elif mode == "append":
            ddl = f"CREATE TABLE IF NOT EXISTS {fqn} (\n  {body}\n)"
        elif mode == "fail":
            if self.table_exists(database, schema, name):
                raise SnowflakeError(
                    f"{database}.{schema}.{name} already exists. "
                    "Choose Replace or Append, or rename the target."
                )
            ddl = f"CREATE TABLE {fqn} (\n  {body}\n)"
        else:
            raise SnowflakeError(f"Unknown write mode {mode!r}.")

        self.query(ddl)
        return ddl

    def load_csv(self, database: str, schema: str, name: str, csv_path: Path | str) -> dict[str, Any]:
        """PUT a local CSV to the table stage, then COPY INTO the table.

        The table stage is used so nothing is left behind in a named stage, and
        PURGE removes the staged file once the load succeeds.
        """
        path = Path(csv_path).expanduser().resolve()
        if not path.exists():
            raise SnowflakeError(f"Export file missing: {path}")

        fqn = f"{quote_ident(database)}.{quote_ident(schema)}.{quote_ident(name)}"
        stage = f"@{quote_ident(database)}.{quote_ident(schema)}.%{quote_ident(name)}"

        put_sql = (
            f"PUT {quote_literal(f'file://{path}')} {stage} "
            "AUTO_COMPRESS=TRUE OVERWRITE=TRUE PARALLEL=4"
        )
        put_columns, put_rows = self.query(put_sql)
        put_status = dict(zip(put_columns, put_rows[0])) if put_rows else {}
        if str(put_status.get("status", "UPLOADED")).upper() not in ("UPLOADED", "SKIPPED"):
            raise SnowflakeError(f"Upload to the Snowflake stage failed: {put_status}")

        copy_sql = f"""
            COPY INTO {fqn}
            FROM {stage}
            FILE_FORMAT = (
                TYPE = CSV
                SKIP_HEADER = 1
                FIELD_OPTIONALLY_ENCLOSED_BY = '"'
                EMPTY_FIELD_AS_NULL = TRUE
                NULL_IF = ('', 'NULL', 'null')
                TRIM_SPACE = FALSE
                ESCAPE_UNENCLOSED_FIELD = NONE
            )
            ON_ERROR = ABORT_STATEMENT
            PURGE = TRUE
        """
        copy_columns, copy_rows = self.query(copy_sql)
        loaded = 0
        errors = 0
        for row in copy_rows:
            record = dict(zip(copy_columns, row))
            loaded += int(record.get("rows_loaded") or 0)
            errors += int(record.get("errors_seen") or 0)

        # PURGE only runs on success; sweep the stage so a retry starts clean.
        try:
            self.query(f"REMOVE {stage}")
        except SnowflakeError:
            pass

        return {"rowsLoaded": loaded, "errors": errors, "fqn": f"{database}.{schema}.{name}"}

    def get_table(self, database: str, schema: str, name: str) -> SnowflakeTable:
        sql = f"""
            SELECT COLUMN_NAME, DATA_TYPE
            FROM {quote_ident(database)}.INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
            ORDER BY ORDINAL_POSITION
        """
        _, rows = self.query(sql, (schema, name))
        if not rows:
            raise SnowflakeError(f"{database}.{schema}.{name} has no visible columns.")

        meta_sql = f"""
            SELECT TABLE_TYPE, ROW_COUNT, BYTES
            FROM {quote_ident(database)}.INFORMATION_SCHEMA.TABLES
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
        """
        _, meta = self.query(meta_sql, (schema, name))
        kind, row_count, size = (meta[0] if meta else ["TABLE", None, None])

        return SnowflakeTable(
            database=database,
            schema=schema,
            name=name,
            kind="VIEW" if str(kind).upper().endswith("VIEW") else "TABLE",
            row_count=row_count,
            bytes=size,
            columns=[SnowflakeColumn(name=r[0], type=str(r[1]).upper()) for r in rows],
        )


def quote_ident(name: str) -> str:
    """Double-quote an identifier for Snowflake, preserving case."""
    return '"' + str(name).replace('"', '""') + '"'


def quote_literal(value: str) -> str:
    """Single-quote a string literal (stage paths, file names)."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"
