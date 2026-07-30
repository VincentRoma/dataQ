"""Configuration backed by a local .env file.

Everything the web UI configures lands here and survives restarts. Secrets are
never sent back to the browser in full -- see `redacted()`.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = Path(os.environ.get("DOMO_QA_ENV_FILE", REPO_ROOT / ".env"))

# key -> (default, is_secret). Only these keys are readable/writable through the API.
FIELDS: dict[str, tuple[str, bool]] = {
    # --- Domo ---
    "DOMO_INSTANCE": ("", False),  # e.g. "acme" for acme.domo.com
    "DOMO_SESSION_TOKEN": ("", True),  # DA-SID cookie value
    "DOMO_CHROME_PROFILE": ("Default", False),
    "DOMO_AUTH_MODE": ("chrome", False),  # "chrome" | "manual"
    # --- Snowflake ---
    "SNOWFLAKE_ACCOUNT": ("", False),
    "SNOWFLAKE_USER": ("", False),
    "SNOWFLAKE_ROLE": ("", False),
    "SNOWFLAKE_WAREHOUSE": ("", False),
    "SNOWFLAKE_DATABASE": ("", False),
    "SNOWFLAKE_SCHEMA": ("", False),
    "SNOWFLAKE_PRIVATE_KEY_PATH": ("", False),
    "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": ("", True),
    # --- Run defaults ---
    "QA_ID_SAMPLE_LIMIT": ("100000", False),
    "QA_NUMERIC_TOLERANCE": ("0.0001", False),
    "QA_QUERY_TIMEOUT_SECONDS": ("300", False),
}

SECRET_KEYS = {k for k, (_, secret) in FIELDS.items() if secret}

_lock = threading.Lock()


def _read_raw() -> dict[str, str]:
    if not ENV_PATH.exists():
        return {}
    return {k: (v or "") for k, v in dotenv_values(ENV_PATH).items()}


def load() -> dict[str, str]:
    """Full config, defaults filled in. Env vars win over the .env file."""
    raw = _read_raw()
    out: dict[str, str] = {}
    for key, (default, _) in FIELDS.items():
        out[key] = os.environ.get(key) or raw.get(key) or default
    return out


def get(key: str) -> str:
    return load().get(key, "")


def save(updates: dict[str, Any]) -> dict[str, str]:
    """Merge `updates` into the .env file.

    A value of `None` means "leave whatever is stored alone" -- the UI sends that
    for secret fields the user did not retype.
    """
    with _lock:
        current = _read_raw()
        for key, value in updates.items():
            if key not in FIELDS:
                continue
            if value is None:
                continue
            current[key] = "" if value is False else str(value)
        _write(current)
    return load()


def _write(values: dict[str, str]) -> None:
    lines = [
        "# domo-qa configuration -- written by the local web UI.",
        "# This file holds credentials. It is gitignored; keep it that way.",
        "",
    ]
    for key in FIELDS:
        value = values.get(key, "")
        lines.append(f"{key}={_quote(value)}")
    extras = sorted(set(values) - set(FIELDS))
    if extras:
        lines += ["", "# Unmanaged keys preserved from a previous edit."]
        lines += [f"{k}={_quote(values[k])}" for k in extras]
    ENV_PATH.write_text("\n".join(lines) + "\n")
    ENV_PATH.chmod(0o600)


def _quote(value: str) -> str:
    if value == "" or any(c in value for c in ' #"\'\n\\'):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return value


def redacted() -> dict[str, Any]:
    """Config shaped for the browser: secrets become a `*_set` boolean."""
    cfg = load()
    out: dict[str, Any] = {}
    for key, value in cfg.items():
        if key in SECRET_KEYS:
            out[key] = ""
            out[f"{key}__set"] = bool(value)
            out[f"{key}__hint"] = _hint(value)
        else:
            out[key] = value
    out["__env_path"] = str(ENV_PATH)
    return out


def _hint(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}…{value[-4:]} ({len(value)} chars)"
