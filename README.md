# Personal Reminder

Phase 2 adds a paginated reminder list, category filtering, and owner-scoped creation, editing, and deletion. Only title and scheduled date are required. Time is optional and represents Pacific wall-clock time. The available categories are Personal, Work, Bills, and Other.

Phase 3 adds the three-month dashboard calendar and year, month, week, and day views. Expand **Repeat** when editing a reminder to set an interval in days, weeks, months, or years and an optional inclusive end date. To manage one occurrence or change the future schedule from a particular date, open that occurrence from the calendar. Schedule rules are expanded only within the displayed date range. A skipped or edited occurrence has a stored identity based on its series and original date.

Phase 4 adds per-occurrence completion, undo, and paginated **History**. Complete an occurrence from a day or week view or from the dashboard. Day and week views accept optional completion notes. Past-due occurrences carry forward at midnight in `America/Los_Angeles`. The dashboard includes open overdue occurrences from before the visible calendar. Calendar views calculate carry-forward from stored facts through today, without writing daily copies. History shows completion, reversal, skip, reschedule, and schedule-change events in Pacific Time.

Phase 5 adds optional **Payment details** to the existing reminder form. An expected amount creates a one-time expense or recurring bill. Adding a total creates a capped installment plan. The schedule determines frequency. The supported currencies are USD (default), CAD, EUR, GBP, and AUD. Amounts are recorded in integer cents and summaries are grouped by currency.

Use **Record payment** on a calendar occurrence to log a payment made outside Reminder. The payment form offers **Record and complete** when the occurrence is open. Recording an independent payment leaves completion unchanged. Use the dashboard to add an extra installment payment without an occurrence. History shows original transactions and reversals, the expected amount at recording, and the installment balance after each transaction. Undoing completion reverses only money logged by that completion. A manual payment reversal leaves the completion unchanged.

Installment totals come from the ledger. Submitting a payment locks the series while validating the current balance, and an idempotency key protects retries. Paying the balance in full hides later unpaid payment occurrences and retains the schedule. A reversal restores eligible occurrences. Monthly summaries count each scheduled occurrence once, use Pacific month boundaries for ledger activity, and subtract reversals in the month they were recorded. An occurrence with a payment keeps its expected and effective-date snapshots for historical summaries. Changing future expected amounts uses a new recurrence segment.

Phase 6 adds **Details** links for reminder series and individual occurrences. Notes and website links can be maintained at either level. Occurrences display their own notes alongside the series notes. Website links open in a separate tab and Reminder never requests their contents. Use **Transaction attachments** in History to attach receipts to a specific payment, including a payment that has been reversed.

Uploads accept still JPEG, PNG, and WebP images and unencrypted PDFs. The per-file limit is 5 MiB, and the separate aggregate upload request limit defaults to 16 MiB. Set `ATTACHMENT_REQUEST_LIMIT` in bytes to configure the request limit, and permit the same upload size at any reverse proxy. Images can be up to 24 megapixels with a 10,000-pixel edge limit. PDFs can contain up to 1,000 pages. The details page lists metadata in pages of 15. Images open only when a preview is requested, and PDFs use download links.

The SQLite storage adapter stores original validated bytes in a separate BLOB table. Calendar counts and ordinary lists query only metadata. Explicit removal deletes the metadata and BLOB and writes a minimal event to History. The application enables SQLite secure deletion for the live database. Older backups can still contain removed files.

## Windows setup

Use standard x64 CPython 3.14.10. In this workspace, the signed official installer placed it in `.runtime`. On a fresh machine, install the same build from the [official release page](https://www.python.org/downloads/release/python-31410/) and use the full path to its interpreter in the first two commands.

```powershell
& ./.runtime/python.exe -c "import platform, sqlite3, struct; print(platform.python_version(), struct.calcsize('P') * 8, sqlite3.sqlite_version)"
& ./.runtime/python.exe -m venv .venv
& ./.venv/Scripts/python.exe -m pip install --only-binary=:all: -r requirements-dev.txt
& ./.venv/Scripts/python.exe -m pip check
$env:APP_ENV = 'development'
$env:SECRET_KEY = & ./.venv/Scripts/python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
& ./.venv/Scripts/python.exe -m flask --app app db upgrade
& ./.venv/Scripts/python.exe -m flask --app app set-account owner
& ./.venv/Scripts/python.exe -m flask --app app run
```

Run `set-account` again to reset the account and invalidate existing sessions. The command accepts the password through a hidden confirmation prompt. Keep a persistent secret in an untracked `.env` if sessions should survive shell restarts. Development is the explicit opt-in for HTTP session cookies. Production defaults to secure cookies and debug off. Sign-ins expire eight hours after authentication. Users with cookies issued before the session policy was added must sign in again.

In a second PowerShell terminal:

```powershell
curl.exe -i http://127.0.0.1:5000/healthz
curl.exe -i http://127.0.0.1:5000/login
curl.exe -i http://127.0.0.1:5000/
& ./.venv/Scripts/python.exe -m pytest -q
```

Expected responses are HTTP 200 with `{"status":"ok"}`, HTTP 200 with the login page, and HTTP 302 to login, respectively. Before upgrading the schema for the first time, readiness returns HTTP 503. After signing in, use **Add Reminder** to create a reminder.

For an existing database, keep its `DATABASE_PATH` and run `flask --app app db upgrade` with the pinned virtual environment. Existing accounts, reminders, and occurrence exceptions remain available. The Phase 4 migration imports stored Phase 3 exception facts into History with an unknown event date. Phase 3 did not store an event-by-event record of earlier schedule edits. Deletion hides a reminder from its owner while retaining its ID and audit history.

## Linux production

Use standard x64 CPython 3.14.10 and one application replica. Provision a writable persistent directory and configure the environment below from your secret store and deployment settings.

| Variable | Production value |
|---|---|
| `APP_ENV` | `production` |
| `SECRET_KEY` | Persistent random secret of at least 32 characters. Generate once with `python -c 'import secrets; print(secrets.token_urlsafe(48))'` and save the result privately. |
| `DATABASE_PATH` | Absolute SQLite file path on the mounted storage |
| `DATABASE_STORAGE_ROOT` | Mounted storage directory, or the database parent when omitted |
| `TRUSTED_HOSTS` | Comma-separated approved hostnames |
| `TRUSTED_PROXY_NETWORKS` | Comma-separated CIDRs of verified immediate reverse proxy peers |
| `TRUSTED_PROXY_HOPS` | Number of trusted entries appended on the right of the forwarding headers, default `1` |
| `PORT`, `BIND_HOST` | Listener port and optional bind address, default bind `0.0.0.0` |
| `PRE_MIGRATION_BACKUP_DIR` | Existing private directory (mode `0700`) outside the database storage root, required before an upgrade of an existing schema |

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: -r requirements.txt
python -m scripts.prepare_production --initialize  # Once, for a fresh database only
python -m flask --app app set-account owner        # Create account or reset its password
sh scripts/start.sh
```

The start script runs `pip check`, checks the exact runtime and database permissions, holds an exclusive migration lock, and starts Gunicorn after the database reaches the current revision. The normal start command fails when the database file is missing, the parent storage is unavailable, or the file fails preflight. SQLite uses DELETE rollback journaling, foreign keys, secure deletion, and a five-second busy timeout. Keep the database at mode `0600`. The readiness endpoint is `/healthz`. The proxy must enforce HTTPS and restrict direct access to the worker.

The limiter allows ten sign-in submissions per client address per five-minute window. The application accepts forwarded client and HTTPS information only from configured peer networks. Verify the actual proxy rewrites or appends its trusted header entries and test direct-header spoofing and IP separation on a private deployment before enabling public traffic. Sign-in expires after eight hours, and account reset invalidates existing sessions. Logout clears the browser cookie. A previously copied session cookie remains usable until expiry or account reset.

## Railway preparation

To create the first account in a browser, set `REGISTRATION_SETUP_CODE` to a private, randomly generated string of at least 32 characters. Deploy, open the sign-in page, and select **Create your account**. Enter the setup code and choose a password of at least 12 characters. Registration closes automatically once an account exists. Keep the setup code out of Git.

For a dedicated environment with only this service and no TCP proxy or other direct ingress, `TRUST_ISOLATED_HTTP_EDGE=1` uses the HTTPS and client-IP headers overwritten by the HTTP edge. Leave `TRUSTED_PROXY_NETWORKS` unset in this mode. Any service able to reach the listener directly can supply those headers. Keep workloads outside this trust boundary in a separate environment. [Railway ingress trust guidance](https://station.railway.com/questions/supported-proxy-trust-configuration-for-198549e9)

Use Railpack with the repository root as the source and set `RAILPACK_PYTHON_VERSION=3.14.10`. Attach one persistent volume, for example at `/data`, use one replica, and set `DATABASE_PATH=/data/reminder.sqlite3`. In the service settings, set the start command to `sh deploy/railway-start.sh` and health check path to `/healthz`. Add both the actual service hostname and `healthcheck.railway.app` to `TRUSTED_HOSTS`. Set the production secret and verify proxy peer networks before opening public access. Railway exposes the mounted volume path to the start adapter. Run database operations at startup or from a shell with the volume attached. [Railpack Python settings](https://railpack.com/languages/python/) · [Railway volumes](https://docs.railway.com/volumes) · [Railway health checks](https://docs.railway.com/deployments/healthchecks)

For a new empty volume, use `sh deploy/railway-start.sh --initialize` as an explicitly temporary first start command. After successful startup, restore the regular start command, then provision or reset the account in the running service with `python -m flask --app app set-account owner`. Test HTTPS health and sign-in on a private deployment. The local Railway adapter and instructions are separate from the Flask application. No live Railway deployment has been verified.

## Migrations and rollback

1. Before changing versions, make an off-volume backup with the running version and verify a restore into a separate file. Keep workers stopped during any manually invoked schema change.
2. Start the new version once. The launcher acquires one migration lock and backs up the old schema before upgrading. The app factory and Gunicorn workers never run migrations.
3. If startup or migration fails, inspect the release logs and stop retrying against the same database until the error is understood. Preserve the failed database for inspection. Restore the verified snapshot to a separate path and point the compatible application version at that file. A schema downgrade can lose newer data. Use the database snapshot that matches the application version instead of assuming an older app can read the upgraded database.

For Railway, export and verify the independent pre-release backup before redeploying. If the service has only its primary volume, the additional startup snapshot can use an explicitly created private temporary directory. Set `PRE_MIGRATION_BACKUP_DIR=/tmp/reminder-pre-migration` and temporarily use `umask 077; mkdir -p /tmp/reminder-pre-migration; exec sh deploy/railway-start.sh`. The temporary snapshot is supplemental. Use the independently exported copy for recovery after container replacement. [Railway volume file commands](https://docs.railway.com/cli/volume)

## Transfer a SQLite backup

Run the backup command from the source environment with the configured database path and secret. For example, in PowerShell:

```powershell
& ./.venv/Scripts/python.exe -m flask --app app backup-db ./instance/transfer.sqlite3
& ./.venv/Scripts/python.exe -m flask --app app restore-db ./instance/transfer.sqlite3 ./instance/restored.sqlite3
```

For retention, run `flask --app app backup-rotate /path/to/private/off-volume/backups --keep 7` on a scheduled job with access to both locations. It validates a new backup before pruning snapshots with its own managed filename pattern. Place at least one retained copy on independent storage. A different folder on the same volume does not provide independent recovery. Use mode `0700` for the backup directory on Linux and restrict the directory to the service user on Windows.

SQLite’s online backup API snapshots user accounts, recurrence and completion history, payment transactions, notes, links, metadata, and attachment BLOBs. Transfer backups privately. `restore-db` requires a new destination and checks SQLite integrity, foreign keys, record counts, ledger balances, and attachment SHA-256 values. To switch over, stop the service, set `DATABASE_PATH` to the verified restore, and start a compatible application version. Recover the production secret from its separate secret store.

## Health and troubleshooting

```powershell
curl.exe --fail-with-body -i https://reminder.example.test/healthz
curl.exe -i https://reminder.example.test/login
```

A 400 response may indicate an unapproved host or untrusted HTTPS forwarding. A 503 with `Retry-After: 5` indicates SQLite contention. The health endpoint returns 503 when it cannot query the database. Inspect storage availability, startup configuration, and migration logs before retrying. Error logs identify the endpoint and exception type without request bodies or SQL parameter values.

## PostgreSQL migration path

The models use portable SQLAlchemy types, explicit foreign keys, and Alembic revisions. SQLite connection settings and backup operations are isolated. A PostgreSQL migration will require approval and verification of a database driver, testing revisions and queries against PostgreSQL, and transferring and validating the data separately from the SQLite snapshot restore.

## Verification

Phase 1 and Phase 2 baseline, verified before Phase 3 on Windows x64 CPython 3.14.10: seven pytest tests passed and `pip check` found no broken requirements. The baseline covers account setup and reset, cookie flags and CSRF, Phase 1 migration and upgrade, reminder CRUD and validation, ownership checks, and SQLite backup and restore.

Windows x64 used CPython 3.14.10 with SQLite **3.50.4**. The database uses SQLite's default rollback journal, with foreign keys and a five-second busy timeout. WAL is disabled. SQLite's WAL-reset fix is available in 3.51.3 and later and in the 3.44.6 and 3.50.7 backports. [SQLite WAL documentation](https://sqlite.org/wal.html#the_wal_reset_bug)

The Windows dependency graph was resolved and installed using wheels and passed `pip check`. Seven pytest tests passed, including upgrade from Phase 1, reminder CRUD and ownership, and backup and restore from another path. Phase 1 loopback `curl.exe` checks returned the expected status codes for all three routes above. Linux x86-64 wheels were downloaded and checked against Linux dependency markers for all 23 pinned distributions, including the test dependencies. Flask-SQLAlchemy 3.1.2 is present in the development changelog but has no published PyPI release. The app pins 3.1.1, which passed the Windows integration tests with SQLAlchemy 2.1.9. [Changelog](https://github.com/pallets-eco/flask-sqlalchemy/blob/main/CHANGES.rst) · [PyPI release](https://pypi.org/project/Flask-SQLAlchemy/3.1.1/)

**UNKNOWN:** Live Linux startup, Linux `pip check` and tests, cross-OS restore, and the linked SQLite version on a Linux production host. No production hosting provider has been selected.

Phase 6 adds Pillow 13.0.0 for image decoding and pypdf 7.2.0 for structural PDF validation. Their Windows x64 packages installed from wheels under CPython 3.14.10. The Linux x86-64 wheels were also retrieved for that runtime. [Pillow release files](https://pypi.org/project/Pillow/13.0.0/#files) · [pypdf release files](https://pypi.org/project/pypdf/7.2.0/#files)

## Phase 7 performance and browser verification

Run the synthetic benchmark from the workspace root. It uses temporary migrated databases and an in-process Flask client with mixed one-time and repeating reminders, payment schedules, and audit history. Request measurements include SQLAlchemy and Jinja rendering. The script checks that measured requests perform no database writes or BLOB reads.

```powershell
& ./.venv/Scripts/python.exe -m scripts.benchmark --sizes 100 1000 10000 --runs 3
```

Windows 11 build 26200, Intel Core i7-13620H, CPython 3.14.10 x64, SQLite 3.50.4. Each cell shows median milliseconds and SQL statement counts before and after Phase 7, with one warm-up and three timed requests per route and dataset.

| Series | Dashboard ms / SQL | Monthly calendar ms / SQL | History ms / SQL |
|---:|---:|---:|---:|
| 100 | 85.7 / 42 → 28.4 / 14 | 26.5 / 16 → 16.5 / 9 | 6.9 / 6 → 7.7 / 6 |
| 1,000 | 771.7 / 42 → 94.4 / 14 | 441.9 / 16 → 51.3 / 9 | 24.9 / 5 → 6.7 / 5 |
| 10,000 | 11,102.2 / 42 → 792.6 / 14 | 860.4 / 16 → 420.1 / 9 | 7.7 / 5 → 8.6 / 5 |

At 10,000 series the dashboard response fell from 19,285,286 to 84,918 bytes. The monthly calendar fell from 2,293,716 to 40,377 bytes. Long-term backlog expansion and ledger aggregation still grow with the dataset. The measurements cover a single local request at a time.

Chrome 158 headless exercised dashboard, monthly calendar, reminder list, reminder creation, details, history, and settings at 360, 390, 768, 1024, and 1440 pixels. Checks covered overflow, calendar date target height, keyboard skip and focus, disclosure activation, and native required-field validation. Screenshots and browser metrics are under `instance/phase7-verification`. Physical touch devices and assistive technology remain unverified.

## Phase 8 local production checks

From a clean Windows virtual environment, run the complete application suite and dependency check:

```powershell
& ./.runtime/python.exe -m venv ./instance/phase8-clean
& ./instance/phase8-clean/Scripts/python.exe -m pip install --only-binary=:all: -r requirements-dev.txt
& ./instance/phase8-clean/Scripts/python.exe -m pytest -q
& ./instance/phase8-clean/Scripts/python.exe -m pip check
& ./instance/phase8-clean/Scripts/python.exe -m scripts.concurrent_probe --workers 8 --rounds 10
```

The mixed workload used one Windows Flask process, eight threads, a temporary SQLite database containing 120 synthetic reminders, and 60 measured requests. There were no SQLite lock errors in this run. The probe measured 39.39 requests per second including setup requests and a peak process working set of about 103 MiB. Median/p95 latency in milliseconds was dashboard 358.3/507.2, calendar 260.8/357.2, completion 79.0/706.8, payment 144.5/417.1, upload 91.3/267.4, and download 7.8/38.2. This measures in-process Flask behavior. Gunicorn, the proxy, and network traffic were outside the measurement.

PyPI advisory checks reported no known vulnerabilities for the Windows pins or the Linux-target wheel set at the time of the check. The Linux-target dependency metadata was checked after unpacking the wheels on Windows. Linux runtime execution, Gunicorn startup, linked Linux SQLite, Railway persistence across redeployments, proxy trust on Railway, and independently mounted backup recovery remain deployment gates.

# flask-life-tracker
