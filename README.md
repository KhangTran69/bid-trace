# BidTrace

BidTrace turns a small bid document into structured, traceable PostgreSQL records. It imports one synthetic bid, links each line item to its source, lets a reviewer correct and approve the values, records each change, and exports only fully approved rows.

## Run the demo

Requirements: Docker Desktop with Compose, and a browser.

```sh
cp .env.example .env
docker compose up --build
docker compose exec app python scripts/create_user.py reviewer
```

Open <http://127.0.0.1:8000> and sign in with the reviewer account you created. Try `fixtures/bid-demo.pdf`, `fixtures/bid-demo.csv`, or `fixtures/bid-demo.xlsx`. Enter a project and vendor, inspect the source excerpt for each item, save any correction, and approve each row. The CSV export becomes available after every row is approved. The bid list supports search (`?q=`) and status (`?status=needs_review|approved`) filtering, the header links to a `/dashboard` progress view, and `/exports/all.csv` downloads a one-row-per-bid summary. Set `AUTH_ENABLED=0` in `.env` to restore anonymous demo access.

To stop the app and keep its local demo data:

```sh
docker compose down
```

To remove the Compose database and uploaded files, use `docker compose down -v`. This permanently deletes the local demo data.

## Supported input layouts

- **PDF:** text-based documents with one item per line in the form `ITEM|description|quantity|unit|unit_price`. OCR and arbitrary bid layouts are outside this demo.
- **CSV/XLSX:** first row has exactly `description,quantity,unit,unit_price`; data starts on row 2. XLSX reads the first worksheet. CSV rows support up to 64 columns, including quoted commas and newlines; nonempty cells after the fourth column are rejected.
- **Limits:** PDF, CSV, and XLSX up to 10 MiB; CSV/XLSX support at most 10,000 data rows and PDF supports at most 10,000 item lines. Use synthetic data only; do not upload real bids, customer records, personal data, or credentials.

The per-file limit is checked after multipart form parsing and spooling. Keep this local demo on the loopback-only deployment shown below; it is not designed for untrusted upload traffic.

Each source reference shows the PDF page, CSV row, or XLSX sheet and cell range plus the exact extracted row text. Extraction is a draft: a human must review each line.

## Data model and integrity

- `bids` records project, vendor, and review status.
- `source_documents` stores the sanitized filename, parser version, SHA-256, and content-addressed local storage key. A unique SHA-256 makes retries idempotent.
- `bid_line_items` keeps original extracted values beside reviewed values, with exact source location, status, and optimistic-lock version.
- `audit_events` records the reviewer, timestamp, action, and before/after JSONB values. Review updates and their audit rows commit together. A PostgreSQL trigger rejects audit-row updates and deletes.

Import writes the source file and creates the bid, source document, items, and import audit record transactionally. PostgreSQL serializes imports by content hash, and failed-import cleanup rechecks the database under that lock before removing a newly staged file. Re-uploading identical bytes returns the existing bid. If an unsupported SQLite import fails, its staged file is retained because this code path has no cross-process SQLite lock. Review forms submit a row version; stale forms receive a conflict rather than overwriting a newer edit. The final item approval and bid status update commit together. CSV export checks approval in PostgreSQL and prefixes formula-leading text to prevent spreadsheet formula execution.

Sign-in is required by default: reviewer accounts are created with `scripts/create_user.py` (bcrypt-hashed passwords), sign-in state lives in a signed session cookie, and the signed-in username is recorded as the `audit_events` actor. With `AUTH_ENABLED=0` the app returns to the original single hardcoded `demo-reviewer`. Set a unique `SESSION_SECRET` for any deployment shared beyond one machine. Compose binds the app and PostgreSQL ports to loopback. This is not a production security boundary or a backup policy.

State-changing browser submissions (sign-ins, bid imports, and line-item reviews) reject requests marked cross-site by Fetch Metadata and requests whose `Origin` header is present but invalid, different, or outside the allowed origins. Allowed origins default to the loopback URLs of ports 8000 and 8001 and can be overridden with a comma-separated `REVIEW_ORIGINS` environment variable. Non-browser clients that omit both headers remain usable. Responses also carry `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and a `Content-Security-Policy` that blocks inline scripts while allowing the inline styles used by the progress meters. This check limits cross-site browser submissions; it does not make the demo suitable for deployment on an untrusted network.

## Database checks

Compose starts PostgreSQL 16, waits for its health check, applies Alembic migrations, then starts the app. To inspect the applied revision:

```sh
docker compose exec app alembic current
```

The plan demo creates 100,000 synthetic rows in a temporary table and prints `EXPLAIN (ANALYZE, BUFFERS)` before and after an index. It drops the table at commit and never touches the app tables:

```sh
docker compose exec app python scripts/explain_query.py
```

The backup/restore demo exports one repeatable-read database snapshot, restores it to a uniquely named scratch database, and compares the four table counts. It then archives only the source files referenced by that restored snapshot, restores them to a temporary directory, and checks that every file exists and matches its recorded SHA-256. Missing or damaged files fail the demo. The scratch database and all temporary files are removed on success or failure; the working database and upload directory are not changed:

```sh
docker compose exec app python scripts/backup_restore_demo.py
```

This demonstrates local database-and-file integrity for BidTrace's content-addressed, immutable source files. It is not a production backup system or point-in-time recovery procedure.

See the [backup/restore reviewer evidence guide](docs/backup-restore-evidence.md) for the isolated synthetic run command, expected outcomes, cleanup evidence, and current CI status.

## Tests and local checks

The tests target a disposable PostgreSQL database named `bidtrace_test`; they truncate only its application tables. Start Compose first, then run:

```sh
uv sync --extra dev
DATABASE_URL='postgresql+psycopg://bidtrace:bidtrace-local-demo@127.0.0.1:55439/bidtrace_test' uv run alembic upgrade head
TEST_DATABASE_URL='postgresql+psycopg://bidtrace:bidtrace-local-demo@127.0.0.1:55439/bidtrace_test' uv run pytest
DATABASE_URL='postgresql+psycopg://bidtrace:bidtrace-local-demo@127.0.0.1:55439/bidtrace_test' uv run alembic check
uv run ruff check .
```

CI installs the locked dependencies with uv, runs the migration, schema-drift check, Ruff, and the same PostgreSQL-backed tests with a coverage summary on Python 3.12 and 3.13.

To check the synthetic upload, correction, approval, and CSV download in Chromium,
use the same disposable, migrated PostgreSQL database as the tests above.

```bash
uv sync --locked --extra dev --extra browser
uv run --locked --extra dev --extra browser playwright install chromium
BIDTRACE_BROWSER_TEST=1 uv run --locked --extra dev --extra browser pytest tests/test_browser_review.py
```

## Change-area map

| Change area | Owning code | Focused evidence |
|-------------|-------------|------------------|
| Parse and import a source document; preserve source locations and avoid partial records | [`app/parsers.py`](app/parsers.py), [`app/services/imports.py`](app/services/imports.py), import route in [`app/routes/imports.py`](app/routes/imports.py) | [`tests/test_parsers.py`](tests/test_parsers.py), [idempotency](tests/test_workflow.py#L28), and [rollback cleanup](tests/test_workflow.py#L139) |
| Correct or approve a line, retain audit history, reject stale edits, and gate CSV export | [`app/services/reviews.py`](app/services/reviews.py), [`app/services/exports.py`](app/services/exports.py), [review](app/routes/reviews.py) and [export](app/routes/exports.py) routes | Review and audit workflow cases in [`tests/test_workflow.py`](tests/test_workflow.py#L331); approval-only export at [`test_only_fully_approved_bid_can_be_exported`](tests/test_workflow.py#L428) |
| Serve a stored source document only when its content hash matches | Document route in [`app/routes/documents.py`](app/routes/documents.py) | Exact-byte, mismatch, missing-file, and path-containment cases in [`tests/test_source_document_download.py`](tests/test_source_document_download.py#L48) |
| Review-progress analytics and cross-bid reporting | [`app/services/analytics.py`](app/services/analytics.py), [`app/routes/dashboard.py`](app/routes/dashboard.py), [summary export](app/services/exports.py) | [`tests/test_dashboard.py`](tests/test_dashboard.py), [`tests/test_reporting.py`](tests/test_reporting.py) |
| Change persisted tables, types, or audit immutability | [`app/models.py`](app/models.py), [`app/migrations/versions/`](app/migrations/versions/) | [`tests/test_schema.py`](tests/test_schema.py); CI also runs Alembic's schema-drift check |
| Change the isolated database-and-file restore demonstration | [`scripts/backup_restore_demo.py`](scripts/backup_restore_demo.py), [`app/services/source_backup.py`](app/services/source_backup.py) | [`tests/test_backup_restore_demo.py`](tests/test_backup_restore_demo.py), then follow the [restore evidence guide](docs/backup-restore-evidence.md) for the real local run and current CI status |

The PostgreSQL-backed workflow tests need the disposable test database described above. The restore guide distinguishes mocked failure-cleanup coverage from a real PostgreSQL restore run and links the current hosted CI evidence.

## Demo limits

This repository intentionally demonstrates a narrow and auditable ingestion path. It does not implement OCR, generalized construction takeoff, tenant accounts, role-based permissions, real ERP/CRM integrations, cloud hosting, replication, or production recovery guarantees. PDF extraction supports only the documented text fixture layout.
