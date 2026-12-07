# domo-qa

Compare Domo datasets against Snowflake tables — and copy Domo datasets into
Snowflake — from a local web UI. Search both catalogs, pick what to pair up,
choose which checks to run, and watch results stream in live.

Everything runs on your machine. Credentials live in a local `.env` and are
never sent anywhere except to Domo and Snowflake themselves.

## Quick start

```bash
./run.sh          # builds the UI and serves everything on http://127.0.0.1:8787
./run.sh dev      # hot-reload mode: API on :8787, UI on :5173 (open this one)
```

First launch creates the Python venv and installs UI dependencies. The app opens
on **Settings** until Domo and Snowflake are configured.

Requirements: macOS (for the Chrome cookie import), Python 3.11+ via [uv](https://docs.astral.sh/uv/),
and Node 18+.

## Setup

### Domo — browser session token

1. Log in to your Domo instance in Chrome.
2. In **Settings**, enter your instance (just the subdomain — `acme` for
   `acme.domo.com`) and pick the Chrome profile you logged in with.
3. Click **Import session from browser**.

macOS will prompt once for Keychain access — Chrome's cookie encryption key is
stored there, and the tool needs it to decrypt the `DA-SID` cookie. Approving
"Always Allow" avoids repeat prompts.

Session tokens expire. When a run fails with *"the session token is expired"*,
re-import. If the Keychain route is blocked (managed device, etc.), paste the
token manually instead: DevTools → Application → Cookies → `DA-SID`.

Chrome, Chrome Beta, Chromium, Edge, and Brave profiles are all detected.

### Snowflake — key-pair auth

If you don't have a key pair yet:

```bash
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out ~/.snowflake/rsa_key.p8 -nocrypt
openssl rsa -in ~/.snowflake/rsa_key.p8 -pubout -out ~/.snowflake/rsa_key.pub
```

Register the public key on your user (strip the header/footer lines):

```sql
ALTER USER my_user SET RSA_PUBLIC_KEY='MIIBIjANBgkq...';
```

Then fill in account, user, warehouse and the **path** to the `.p8` file in
Settings. Only the path is stored — the key never leaves disk. Encrypted keys
work too; supply the passphrase.

Hit **Test Snowflake connection** to confirm before running anything.

## Comparisons

On the **Compare** tab, search both catalogs, select one dataset and one table,
and click **Add comparison pair**. Columns are matched across naming
conventions — `Order Id`, `order_id`, and `ORDER_ID` are treated as the same
column — so Domo's title-case names line up with Snowflake's upper-snake ones
without manual mapping.

| Check | What it does |
|---|---|
| **Row count** | `COUNT(*)` per side, with absolute and percentage delta. |
| **Column schema** | Names and types on both sides; flags one-sided columns as a failure and name-style-only differences as a warning. |
| **Date range** | `MIN`/`MAX` of a chosen date column, normalised so a Domo `DATE` and a Snowflake midnight `TIMESTAMP` compare equal. |
| **Null counts** | `NULL` count per shared column (all shared columns by default). |
| **ID set diff** | Distinct key comparison — counts plus browsable, searchable samples of the IDs missing from each side. Supports composite keys. |
| **Numeric aggregates** | `SUM`/`AVG`/`MIN`/`MAX` per numeric column, compared with a relative tolerance so float noise isn't reported as drift. |

Numeric columns are auto-detected from both schemas; override the selection, the
null-check column list, or add per-side `WHERE` filters under **Show column
scoping and filters**.

### A note on the ID set diff

It scans up to `QA_ID_SAMPLE_LIMIT` distinct keys per side (default 100,000). If
either side exceeds that, the check reports **warn**, not pass — a partial scan
is never presented as a clean result. Raise the limit for an exhaustive compare.

## Results

The **Results** tab streams progress over SSE: a live progress bar, the check
currently executing, and an activity log. Each finished check expands into a
detail table, and the exact SQL sent to each side is available under *SQL
executed* — useful when a mismatch turns out to be a query-shape difference
rather than a data one.

Filter the whole run by status, and search within an ID diff to find a specific
key. Runs are saved to `.runs/` so history survives a restart. Opening a past
run replays its full state.

### Exporting results

Once a run finishes, **↓ Excel** and **↓ PDF** appear in the run header.

- **Excel** (`.xlsx`) is the analysis format and carries *every* row: a Summary
  sheet, a Checks sheet with each check's status, summary and the SQL that ran,
  and one sheet per check type (row counts, column schema, date ranges, null
  counts, numeric aggregates, ID differences, ID key samples). Each sheet has a
  frozen header row and an autofilter.
- **PDF** is the shareable report: a summary, then a section per comparison pair
  with its check results and detail tables. Long detail tables are capped at 40
  rows per table and say how many rows were hidden — export to Excel for the
  full set.

Both are generated from the same normalised view of the run, so the numbers
can't drift between formats. Status is always colour *and* text, so the report
still reads correctly in greyscale. Exports are available for archived runs too,
and are refused while a run is still in flight.

## Transfer: Domo → Snowflake

The **Transfer** tab copies whole Domo datasets into Snowflake tables.

1. Paste Domo dataset IDs (one per line, or comma/space separated) and pick the
   target database and schema.
2. **Analyze datasets** reads each dataset's name and schema and proposes a
   normalised table name — `Sales — Québec (2024)` becomes `SALES_QUEBEC_2024`.
   Accents are folded rather than dropped, camelCase is split, reserved words
   are suffixed, and names that can't start with a digit get a leading
   underscore. Column names are normalised the same way.
3. Adjust any name inline, untick anything you don't want, choose a write mode,
   and start. Existing target tables are flagged before you commit.
4. Each dataset runs through five steps — read schema, export CSV, create table,
   load, delete CSV — streamed live.
5. On completion a **recap** lists every dataset, its final table name, rows
   loaded, CSV size, and confirms the local files were deleted.

**Bulk CSV upload.** Instead of pasting IDs, click **Upload CSV…** and pick a
file with `name` and `id` columns (header case doesn't matter; comma, semicolon
or tab separated):

```csv
name,id
Sales Orders,2967e691-e253-432a-a59d-d6e574af7dd4
CUSTOMERS,8f1c02aa-...
```

`name` is the Snowflake table to create and `id` is the Domo dataset to copy
into it. In this mode **any column in the transferred dataset whose name
contains a space is kept exactly as written and double-quoted** (`"Order
Date"`), so you don't have to fix columns table by table. Other columns, and the
table names themselves, are normalized as usual (`Sales Orders` →
`SALES_ORDERS`, `orderId` → `ORDER_ID`). A blank `name` falls
back to the name suggested from the Domo dataset. Duplicate IDs and rows with
no ID are skipped and listed.

Write modes: **Replace** drops and recreates the table, **Append** creates it
only if missing and adds rows, **Fail** stops that dataset if the table exists.

Guardrails worth knowing:

- **Local CSVs are deleted in a `finally`**, so a failed export or load never
  leaves exported data on disk. The temp directory is removed as well.
- **Collisions are never silent.** Two datasets normalising to the same name get
  `_2`, `_3` suffixes, and the API rejects a transfer with duplicate targets.
- **One dataset failing doesn't stop the rest** — it's marked failed and the run
  continues.
- **Row counts are cross-checked.** If Snowflake loads a different number of rows
  than were exported, the recap says so.
- Export prefers Domo's bulk CSV endpoint (one atomic snapshot). If that isn't
  available it pages the query API instead, and any **multi-page** export is
  flagged in the recap as a possibly inconsistent snapshot, since an unordered
  paged read can tear if the dataset changes mid-export.

Loading goes through the table stage (`PUT` then `COPY INTO ... PURGE`), so
nothing is left behind in a named stage.

## Configuration

Everything set in the UI is written to `.env` (chmod 600, gitignored). The API
never returns stored secrets to the browser — it returns a "set / not set" flag
and a masked hint. See `.env.example` for the full key list; environment
variables override the file if you'd rather inject values another way.

## Development

```bash
.venv/bin/python -m pytest      # 133 tests
cd web && npm run build         # type-check + bundle
```

The Domo and Snowflake clients are faked with SQLite in tests, so the SQL each
check generates is really parsed and executed — a malformed identifier or
aggregate fails a test instead of surfacing against a live warehouse.

```
api/
  main.py            FastAPI routes + SSE stream
  runner.py          run orchestration, progress events, history
  checks.py          the six comparisons and their SQL
  transfer.py        Domo -> Snowflake copy: plan, export, load, cleanup
  naming.py          Domo names -> legal Snowflake identifiers
  export.py          Excel + PDF report generation
  events.py          thread -> event-loop fan-out for SSE
  domo_client.py     internal Domo API (session-cookie auth)
  snowflake_client.py  key-pair auth, catalog + query
  chrome_cookies.py  Keychain + AES cookie decryption
  config.py          .env persistence, secret redaction
web/src/             React dashboard
```

## Caveats

- **macOS only** for the Chrome import (it shells out to `security` and uses
  macOS's Chrome key derivation). Manual token paste works anywhere.
- The Domo endpoints are the **internal** ones the web app uses, not the public
  OAuth Data API. They're what makes arbitrary SQL against a dataset possible,
  but they vary between Domo releases, so the client degrades rather than
  failing: dataset search tries both known endpoint shapes, and dataset
  metadata tries `part=core,columns` → `part=core` → no `part`, then falls back
  to reading the schema straight off the query API. That last step can't
  disagree with the instance — anything you can run checks against can answer
  it. If search still comes up empty, `search_datasets` in
  `api/domo_client.py` is the one place to adjust.
- Filters are inserted into the generated SQL verbatim, so they're written in
  each side's own dialect. This is a local single-user tool — don't expose the
  port to a network.
