"""Entry point: `domo-qa` / `python -m api.cli`."""

from __future__ import annotations

import argparse
import webbrowser

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(prog="domo-qa", description="Local Domo vs Snowflake QA tool")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes")
    parser.add_argument("--no-open", action="store_true", help="Do not open a browser")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"\n  domo-qa → {url}\n")
    if not args.no_open and not args.reload:
        webbrowser.open(url)

    uvicorn.run("api.main:app", host=args.host, port=args.port, reload=args.reload, log_level="info")


if __name__ == "__main__":
    main()
