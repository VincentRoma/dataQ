"""Request/response shapes shared by the API and the runner."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ComparisonPair(BaseModel):
    id: str = ""
    domo_dataset_id: str = Field(alias="domoDatasetId")
    domo_dataset_name: str = Field(default="", alias="domoDatasetName")
    snowflake_database: str = Field(alias="snowflakeDatabase")
    snowflake_schema: str = Field(alias="snowflakeSchema")
    snowflake_table: str = Field(alias="snowflakeTable")

    checks: list[str] = Field(default_factory=list)
    key_columns: list[str] = Field(default_factory=list, alias="keyColumns")
    date_column: str = Field(default="", alias="dateColumn")
    numeric_columns: list[str] = Field(default_factory=list, alias="numericColumns")
    null_check_columns: list[str] = Field(default_factory=list, alias="nullCheckColumns")
    domo_filter: str = Field(default="", alias="domoFilter")
    snowflake_filter: str = Field(default="", alias="snowflakeFilter")

    model_config = {"populate_by_name": True}

    @property
    def label(self) -> str:
        domo = self.domo_dataset_name or self.domo_dataset_id
        return f"{domo} ↔ {self.snowflake_database}.{self.snowflake_schema}.{self.snowflake_table}"


class RunSettings(BaseModel):
    id_sample_limit: int = Field(default=100_000, alias="idSampleLimit")
    numeric_tolerance: float = Field(default=0.0001, alias="numericTolerance")
    query_timeout_seconds: int = Field(default=300, alias="queryTimeoutSeconds")

    model_config = {"populate_by_name": True}


class RunRequest(BaseModel):
    pairs: list[ComparisonPair]
    settings: RunSettings = Field(default_factory=RunSettings)
    name: str = ""

    model_config = {"populate_by_name": True}


class ConfigUpdate(BaseModel):
    """All fields optional; `None` means "keep the stored value"."""

    DOMO_INSTANCE: str | None = None
    DOMO_SESSION_TOKEN: str | None = None
    DOMO_CHROME_PROFILE: str | None = None
    DOMO_AUTH_MODE: str | None = None
    SNOWFLAKE_ACCOUNT: str | None = None
    SNOWFLAKE_USER: str | None = None
    SNOWFLAKE_ROLE: str | None = None
    SNOWFLAKE_WAREHOUSE: str | None = None
    SNOWFLAKE_DATABASE: str | None = None
    SNOWFLAKE_SCHEMA: str | None = None
    SNOWFLAKE_PRIVATE_KEY_PATH: str | None = None
    SNOWFLAKE_PRIVATE_KEY_PASSPHRASE: str | None = None
    QA_ID_SAMPLE_LIMIT: str | None = None
    QA_NUMERIC_TOLERANCE: str | None = None
    QA_QUERY_TIMEOUT_SECONDS: str | None = None

    def updates(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


class TransferPlanRequest(BaseModel):
    dataset_ids: list[str] = Field(default_factory=list, alias="datasetIds")
    database: str = ""
    schema_name: str = Field(default="", alias="schema")
    # From a CSV upload: dataset ID -> requested Snowflake table name.
    table_names: dict[str, str] = Field(default_factory=dict, alias="tableNames")
    # Keep table/column names that contain spaces verbatim, double-quoted.
    quote_spaces: bool = Field(default=False, alias="quoteSpaces")

    model_config = {"populate_by_name": True}


class TransferItem(BaseModel):
    dataset_id: str = Field(alias="datasetId")
    dataset_name: str = Field(default="", alias="datasetName")
    table_name: str = Field(alias="tableName")

    model_config = {"populate_by_name": True}


class TransferRequest(BaseModel):
    items: list[TransferItem] = Field(default_factory=list)
    database: str
    schema_name: str = Field(alias="schema")
    mode: str = "replace"  # replace | append | fail
    name: str = ""
    quote_spaces: bool = Field(default=False, alias="quoteSpaces")

    model_config = {"populate_by_name": True}


class TransferCsvRequest(BaseModel):
    csv: str


class ImportCookieRequest(BaseModel):
    browser: str = "Chrome"
    profile: str = "Default"
    instance: str = ""
