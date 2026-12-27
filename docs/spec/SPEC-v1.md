# HomeSentinel v2 Technical Spec (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-12-24 (scope change 2) |
| **Implements** | [PRD v1](../prd/PRD-v1.md) and its component PRDs |
| **Decisions** | [ADRs 0001 to 0007](../adr/) |
| **Related** | [Migration spec v1](../migration/MIGRATION-SPEC-v1.md), [Acceptance test plan v1](../test-plan/TEST-PLAN-v1.md) |

This spec owns the concrete technical names that the PRDs defer: module paths, REST paths, table DDL, event names, CLI commands, MCP tools, settings keys and Keychain item names. Component PRDs, the migration spec and the test plan use these names verbatim. A name changes only through a new version of this spec.

Scope change 1 (2026-10-18): home security and smart home control are not in v2.0. The home security credentials are still migrated, as dormant Keychain items (section 8.4).

Scope change 2 (2026-12-24): Alexa is removed completely. FR-21 and FR-23 are removed and their ids are reserved; FR-22 stays as name sync between HomeSentinel and the Deco mesh only (section 5.5). HiBoost returns as an optional, read-only integration that is off by default (FR-20, section 4.11). Milestone M4 is now "Cutover". Section numbers, requirement ids, work unit ids and appendix item numbers are never renumbered or reused; a removed one keeps a one-line reserved entry.

v1 is the existing HomeSentinel at https://github.com/kennylhilljr/homesentinel. File names such as `services/deco_client.py` or `backend/CLAUDE.md`, when described as v1's, refer to that repository.

Conventions used throughout:

- Timestamps are stored in SQLite as `INTEGER` milliseconds since the Unix epoch (UTC) in columns ending `_at`. The API and CLI render them as RFC 3339 strings in UTC with millisecond precision (`2026-10-18T14:03:00.000Z`).
- MAC addresses are normalized to lowercase, colon separated (`aa:bb:cc:dd:ee:ff`) everywhere: database, API, events and fixtures.
- Identifiers are prefixed ULIDs (26 characters of Crockford base32): `dev_` device, `grp_` group, `alr_` alert, `act_` control action, `fnd_` finding, `sum_` model summary, `spd_` speed test, `mrg_` merge, `mrs_` merge suggestion, `sug_` suggestion, `syn_` name sync item, `mig_` migration run (migration spec 0.4), `req_` API request id. Event ids are integers (section 7).
- Integration names are fixed strings used in settings sections, Keychain accounts, health rows and events: `router`, `arp`, `oui`, `deco`, `hiboost`, `speedtest`, `alarmcom`, `ollama`. `alarmcom` names only its dormant Keychain items and `secret_refs` rows; v2.0 has no adapter, job, table or setting for it. The settings section of `hiboost` is `integrations.hiboost`; every other integration uses its own name as the settings section.

## 1. Overview and constraints

HomeSentinel v2 is one Python service plus a built single-page UI, a CLI (`hs`) and a stdio MCP server.

| Constraint | Value | Source |
|---|---|---|
| Host | macOS on the owner's always-on Mac. Linux is used only for CI. | PRD 3 non-goals, 8 |
| Process manager | one launchd **user agent**, label `com.homesentinel.v2`; runs as the logged-in user so the login Keychain is available | ADR 0003, ADR 0006 |
| Runtime | CPython 3.12, exact patch pinned in `.python-version`; `requires-python = "==3.12.*"` | NFR-9 |
| Build tool for UI | Node 22 LTS, exact version pinned in `.nvmrc` and `web/package.json` `engines`; Node is used only to build and test the UI and never runs in production | NFR-9, ADR 0006 |
| Process model | a single process serves the API and the built UI and runs every scheduled job; one database writer | ADR 0006 |
| Network listeners | `127.0.0.1` only: the local API listener (default port 8765) and the proxy listener for `tailscale serve` (a Unix socket in `$HS_HOME/run/` when the installed Tailscale supports it, otherwise TCP port 8766); identity headers are accepted only from the Tailscale daemon | ADR 0002, ADR 0007, FR-27 |
| Inbound internet | none; no tunnels, no Tailscale Funnel | ADR 0002 |
| Outbound | only to configured integration endpoints, the Ookla servers reached from the router, and `127.0.0.1` for Ollama | NFR-1 |
| Secrets | macOS login Keychain, service `homesentinel-v2`; never in the database, logs, fixtures or git | ADR 0003, FR-29 |
| Presence source | gateway router (OpenWrt) over SSH; ARP fallback only when the router is unreachable | ADR 0004 |
| Run modes | `shadow` (parallel run beside v1, no external writes, no Deco polling) and `primary` (after cutover) | PRD 12, FR-40 |

File system locations (all created with mode 0700 for directories and 0600 for files; the process sets `umask 077` at start):

| Path | Content |
|---|---|
| `~/Library/Application Support/HomeSentinel-v2/` | `HS_HOME`, the base directory (overridable with the `HS_HOME` environment variable, required for tests) |
| `$HS_HOME/settings.toml` | typed settings file (section 9) |
| `$HS_HOME/data/homesentinel.db` | SQLite database (plus `-wal` and `-shm`) |
| `$HS_HOME/backups/` | online backups and manifests |
| `$HS_HOME/releases/<version>-<git sha>/` | installed releases, each with its own venv and built UI; the plist points at one (`hs service install` and `hs service upgrade`, section 10.3) |
| `$HS_HOME/data/oui/` | OUI registry imported by `hs oui import` (current and previous); the bundled copy is used when absent |
| `$HS_HOME/data/archive/` | v1 history archives written by the migration (for example `hiboost_history`, migration spec 4.4); gzip JSON Lines, kept until the owner deletes them |
| `$HS_HOME/migration/` | migration state, plans, scrubbed snapshots and reports (migration spec 0.3) |
| `$HS_HOME/run/homesentinel.lock` | single-instance lock file |
| `$HS_HOME/run/proxy.sock` | proxy listener socket when `server.proxy_listener = "unix"` (the default) |
| `$HS_HOME/run/crash-counter.json` | start times of recent unclean starts, read at startup (section 3.2 step 0) |
| `$HS_HOME/run/startup-refused.json` | written when startup refuses to run (integrity failure or crash-loop hold); removed on a clean start |
| `~/Library/Logs/HomeSentinel-v2/homesentinel.log` | structured JSON log, rotated |
| `~/Library/Logs/HomeSentinel-v2/launchd.out.log`, `launchd.err.log` | launchd stdout and stderr |
| `~/Library/LaunchAgents/com.homesentinel.v2.plist` | rendered from `deploy/launchd/com.homesentinel.v2.plist.template` |
| the path in `router.ssh_key_path` | router SSH private key (v1's file, reused in place by default) |
| the path in `router.known_hosts_path` | pinned router host key (v1's file, reused in place by default) |

v1 is installed under `~/Library/Application Support/HomeSentinel/`, with its database, credential key and certificates in the `data` folder there. The migration reads from that folder, and its path is configurable (migration spec 0.1). v1's folder, its LaunchAgents (`com.homesentinel.backend`, `com.homesentinel.watchdog` and, on older installs, `com.homesentinel.frontend`) and its repository are never written by v2 (ADR 0001).

## 2. Repository layout and dependency policy

### 2.1 Layout

```
homesentinel-v2/
  pyproject.toml                 # package metadata, pinned deps, tool config (ruff, mypy, pytest)
  uv.lock                        # Python lockfile (uv), committed
  .python-version                # exact CPython 3.12.x
  .nvmrc                         # exact Node 22.x
  README.md
  src/homesentinel/
    __init__.py
    __main__.py                  # `python -m homesentinel serve`
    version.py
    ids.py                       # ULID generation, prefixed ids
    timeutil.py                  # ms clock, RFC 3339 formatting, injectable clock for tests
    config/
      schema.py                  # pydantic models for every settings key (section 9)
      loader.py                  # defaults < settings.toml < DB overrides < env
      mutability.py              # per-key mutability ("file", "api", "command")
    secrets/
      names.py                   # KEYCHAIN_ITEMS registry (section 8.4)
      store.py                   # SecretStore protocol
      keychain.py                # macOS Keychain via /usr/bin/security
      memory.py                  # MemorySecretStore (tests, fake mode)
      redact.py                  # redaction registry, log filter, scrubbers
      fingerprint.py             # HMAC fingerprints of secret values
    runtime/
      app.py                     # builds the FastAPI app and both listeners
      lifecycle.py               # startup and shutdown sequence (section 3.2)
      lockfile.py
      scheduler.py               # in-process asyncio scheduler
      jobs.py                    # job table registration (section 3.5)
      peer.py                    # proxy peer verification (section 6.4, ADR 0007)
      logging.py                 # JSON logging setup with redaction filter
      notify.py                  # macOS notifications (osascript)
    db/
      connection.py              # PRAGMAs, read-only pool
      writer.py                  # single writer thread and queue
      migrate.py                 # schema migration runner
      migrations/0001_init.sql   # section 5 DDL
      migrations/0002_v1_migration.sql  # migration-owned tables (migration spec 0.4)
      migrations/0003_hiboost.sql       # hiboost_samples only (section 4.11)
      repos/                     # one module per aggregate: devices.py, presence.py, events.py,
                                 # alerts.py, groups.py, mesh.py, cellular.py, speed.py,
                                 # hiboost.py, sync.py, findings.py, summaries.py, integrations.py,
                                 # actions.py, audit.py, settings.py, secret_refs.py, jobs.py
      retention.py               # retention and downsampling (section 5.4)
      backup.py                  # online backup, verify, restore
    adapters/
      base.py                    # Adapter protocol, Capability, Health, WriteResult, errors
      runner.py                  # AdapterRunner: budgets, backoff, breaker, timeouts, health
      budget.py
      breaker.py
      backoff.py
      fixtures.py                # recording transport, sanitizer, replay transport
      registry.py                # builds real or fake adapters from settings
      router/   adapter.py ssh.py jsonrpc.py commands.py parse.py fake.py
      arp/      adapter.py parse.py fake.py
      oui/      adapter.py importer.py data/oui.csv
      deco/     adapter.py session.py crypto.py fake.py
      speedtest/ adapter.py parse.py fake.py
      hiboost/  adapter.py v1_import.py fake.py   # optional, off by default (section 4.11)
      ollama/   adapter.py fake.py
    domain/
      registry.py                # devices, MAC aliases, merges, suggestions
      correlation.py             # cross-source correlation with confidence and evidence
      home.py                    # home or away check
      presence.py                # presence engine (one cycle)
      events.py                  # event catalog and in-process bus
      alerts.py                  # alert rules and lifecycle
      digest.py                  # daily digest
      health_score.py            # network health score
      mesh.py, cellular.py, speed.py
      hiboost.py                 # hiboost.poll handler (section 4.11)
      sync.py                    # name sync (section 5.5)
      actions.py                 # action catalog, prepare and confirm (PIN checks through pin.py)
      pin.py                     # security PIN: scrypt hash, constant-time check, shared lockout (section 6.6)
      audit.py                   # hash chain
      detectors/                 # speed_regression.py, signal_degradation.py,
                                 # new_device_burst.py, flapping.py, integration_errors.py,
                                 # unusual_absence.py
      summaries.py               # local model prompts and weekly summary
    api/
      auth.py                    # principals, token check, proxy identity, Origin and CSRF checks
      errors.py                  # error envelope
      pagination.py
      static.py                  # serves the built UI from a manifest
      v1/                        # status.py devices.py groups.py presence.py events.py alerts.py
                                 # digest.py mesh.py cellular.py speed.py sync.py hiboost.py
                                 # insights.py integrations.py settings.py secrets.py actions.py
                                 # audit.py export.py backups.py stream.py
    web_dist/                    # built UI copied here by tools/build_web.py (gitignored)
    cli/
      main.py                    # `hs` entry point
      client.py                  # local API client (bearer token)
      output.py                  # human and --json rendering, exit codes
      commands/                  # one module per command group (section 10)
    mcp/
      server.py                  # stdio JSON-RPC (MCP) loop
      tools.py                   # tool definitions (section 11)
    migration/                   # reserved for the migration spec (`hs migrate ...`)
  web/
    package.json  package-lock.json  tsconfig.json  vite.config.ts  vitest.config.ts
    playwright.config.ts  eslint.config.js  index.html
    src/  app/ api/ pages/ components/ ui/ styles/ test/
    e2e/
  tests/
    unit/ contract/ integration/ security/ migration/ perf/ conftest.py
  fixtures/
    <integration>/<scenario>/NNN-<operation>.json
    v1/                          # synthetic v1 database builder inputs (no real data)
  deploy/
    launchd/com.homesentinel.v2.plist.template
  tools/
    ci.sh  build_web.py  gen_openapi.py  gen_reference.py
    check_docs_truth.py  scan_secrets.py  record_fixtures.py  update_oui.py
  docs/
    prd/ adr/ spec/ migration/ test-plan/
    reference/                   # generated: openapi.json, cli.md, settings.md, events.md, actions.md,
                                 # health-score.md (formula, weights, thresholds; events FR-12.8)
  .github/workflows/ci.yml
```

Rules:

- No code imports from `homesentinel.migration` except `cli/commands/migrate.py`; the migration package may import anything.
- `domain/` never imports `api/` or `cli/`. `adapters/` never imports `domain/` or `db/`; adapters return plain dataclasses and the domain layer persists them.
- `domain/detectors/` and `domain/actions.py` never import `domain/summaries.py`, so model output cannot reach detection or controls (insights FR-26.4); `tests/unit/test_import_graph.py` enforces these rules.
- Each adapter package has a `fake.py` with the same public interface as `adapter.py`.

### 2.2 Dependency policy

- Prefer the standard library. Every runtime dependency is listed below with its reason; adding one needs a line in this table in a new spec version.
- Exact pins (`==`) in `pyproject.toml`; full transitive lock in `uv.lock`; installs use `uv sync --frozen`. UI uses exact versions in `web/package.json` and `npm ci` with `web/package-lock.json`.
- Dependency upgrades are their own work units with the full test suite green.

Python runtime dependencies:

| Package | Why it is needed | Notes |
|---|---|---|
| `fastapi` | HTTP API with generated OpenAPI (NFR-10) | brings `starlette`, `pydantic`, `anyio` |
| `pydantic` | typed settings and API models | pinned explicitly, not only through FastAPI |
| `uvicorn` | ASGI server; two `uvicorn.Server` instances in one event loop (local and proxy listeners) | installed without the `[standard]` extra; uses `h11` |
| `httpx` | outbound HTTP (router JSON-RPC, Deco, HiBoost, Ollama); ASGI transport in tests; CLI and MCP client | single HTTP client library |
| `asyncssh` | router SSH: key auth, pinned `known_hosts`, one persistent connection, asyncio native | chosen over `paramiko`, which is blocking |
| `cryptography` | Deco login (RSA, AES), v1 Fernet decryption during credential migration | already required by `asyncssh` |

Development dependencies: `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`.

Explicitly not used: SQLAlchemy (raw `sqlite3` with small repository modules), APScheduler (in-house scheduler), `networkx` and `matplotlib` (topology is laid out in the browser), `requests` and `aiohttp` (httpx only), `paramiko`, `pycryptodome` (covered by `cryptography`), `keyring` (section 8.4 explains the Keychain approach), `python-dotenv` and `pydantic-settings` (own loader), the MCP Python SDK (the stdio tools-only protocol is implemented in about 300 lines in `mcp/server.py`).

UI dependencies (section 13): `react`, `react-dom`, `react-router`, `@tanstack/react-query`, `uplot`, `d3-force`, `@radix-ui/react-dialog`, `lucide-react`. Dev: `typescript`, `vite`, `@vitejs/plugin-react`, `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/user-event`, `@testing-library/jest-dom`, `msw`, `@playwright/test`, `eslint`, `typescript-eslint`, `openapi-typescript`.

## 3. Runtime architecture

### 3.1 Process model

One process, started by launchd as `<venv>/bin/python -m homesentinel serve`. Inside it, one asyncio event loop runs:

- two `uvicorn.Server` instances sharing one FastAPI app: the **local listener** (`127.0.0.1:<server.port>`) and the **proxy listener** (`127.0.0.1:<server.proxy_port>` or the Unix socket `server.proxy_socket`);
- the scheduler (section 3.5);
- the SSE broadcaster.

Blocking work runs off the loop: SQLite reads in a thread pool (`anyio.to_thread`), SQLite writes in the single writer thread (section 3.3), subprocesses (`security`, `arp`, `ping`, `osascript`) through `asyncio.create_subprocess_exec` with argument lists (never a shell).

### 3.2 Startup sequence

`runtime/lifecycle.py` runs these steps in order. A failure in steps 1 to 7 stops the process with the given exit code; launchd restarts it after `ThrottleInterval` (30 s), except after step 0's hold.

| Step | Action | On failure |
|---|---|---|
| 0 | Crash-loop guard: read `run/crash-counter.json` (start times of starts that did not end in a clean shutdown) and append this start (a start while another instance holds the lock is not counted). The lock of step 3 is taken here already, because only its holder may change the files of this step; a start that does not get it goes on to step 3, which refuses it. If this is the fourth start within 600 s, that is, after three crashes in 10 minutes (platform FR-27.4), hold. | hold: write `run/startup-refused.json` (reason `crash_loop`), post a macOS notification, exit 0 so that launchd (`KeepAlive = {SuccessfulExit = false}`) does not restart it; the hold stays, also after the 600 s, until `hs service start` clears the counter and the hold. Exit 73 if the files in `run/` cannot be used, for example because the lock file is a link |
| 1 | Load and validate settings (section 9). `site.subnet` and `router.host` have no default and must be set. | exit 78 (`EX_CONFIG`), error to stderr. A missing required key is named, for example `site.subnet is not set; add it to $HS_HOME/settings.toml` (with the resolved path); if both are missing, one line each |
| 2 | Set `umask 077`; create `HS_HOME` subdirectories; check modes (section 8.8). | exit 73 (`EX_CANTCREAT`) |
| 3 | Hold `run/homesentinel.lock`, taken in step 0 with `fcntl.flock(LOCK_EX \| LOCK_NB)`, with the PID in it. | exit 75 (`EX_TEMPFAIL`), log "another instance is running" |
| 4 | Open the database (create it if absent). Run `PRAGMA quick_check`. | on anything but `ok`: write `run/startup-refused.json` with the reason and the `hs restore` hint, post a macOS notification, exit 70 (`EX_SOFTWARE`) |
| 5 | `PRAGMA wal_checkpoint(TRUNCATE)`. | log a warning, continue |
| 6 | Apply pending schema migrations. Before applying any, take an online backup named `pre-upgrade-<from>-<to>-<timestamp>.db`. | exit 70, database left at the previous version |
| 7 | Verify the last 100 audit entries chain correctly (section 8.6). | raise alert `audit_chain_broken`, continue (the audit log never blocks startup) |
| 8 | Start the writer thread and the read pool. | exit 70 |
| 9 | Build `SecretStore`; resolve which Keychain items exist (names only, no values yet); update `secret_refs.status`. | items missing: the dependent integration starts in health `auth_failed` with reason `secret_missing`; dormant items (section 8.4) belong to no integration and are only listed |
| 10 | Build adapters from settings (`adapters/registry.py`); restore breaker state and the login-attempt ledger from the database. No network calls yet. | an adapter that fails to construct is marked `failing` with `construct_error`; others continue |
| 11 | Start both listeners. `/api/v1/status` reports `service.state = "starting"`. | exit 70 if a port is in use |
| 12 | Start the scheduler; first runs of interval jobs are spread with a random 0 to 10 s jitter. | n/a |
| 13 | Set `service.state = "running"`; emit `system.started`. | n/a |

### 3.3 Single writer (ADR 0006)

- `db/writer.py` owns the only read-write `sqlite3.Connection`, in a dedicated thread. Callers submit a `WriteOp` (a function `(conn) -> WriteResult[T]`) and await its future.
- Each `WriteOp` runs in its own `BEGIN IMMEDIATE` transaction. The function may emit domain events by appending them to the result; the writer inserts them into `events` inside the same transaction.
- After `COMMIT`, the writer hands the committed events (now with integer ids) to the event bus, in id order. Events are never published for a rolled-back transaction.
- The one exception to the transaction is the WAL checkpoint of the `db.checkpoint` job, which SQLite cannot run inside one; the writer thread runs it on its own (`Writer.checkpoint`).
- Queue: `queue.Queue(maxsize=10000)`. A submit that would block longer than 5 s raises `WriterBusy` (API returns 503 `writer_busy`).
- Budget: an op that runs longer than 250 ms is logged as `slow_write` with its name. Jobs compute first and submit batches of at most 500 rows per op.
- PRAGMAs on the writer connection: `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`, `busy_timeout=5000`, `wal_autocheckpoint=1000`, `temp_store=MEMORY`.

Read connections: a pool of 4 connections opened with the URI `file:<path>?mode=ro`, `PRAGMA query_only=ON`, `foreign_keys=ON`, `busy_timeout=5000`. The CLI, when the service is not running, opens one such read-only connection directly (ADR 0006).

### 3.4 Scheduler

`runtime/scheduler.py` is an in-process asyncio scheduler:

- Job kinds: `interval` (every N seconds, with up to 10 percent random jitter), `daily` (local time `HH:MM`), `weekly` (day and `HH:MM`) and `monthly` (day of month and `HH:MM`).
- Single flight: a job never overlaps itself; a tick that falls while the previous run is still going is skipped, not queued.
- Catch-up (platform FR-27.7): after sleep, a restart or any gap, an `interval` job runs once at its next tick (missed ticks are not replayed), and a `daily`, `weekly` or `monthly` job whose latest slot passed without a run (per `job_runs`) runs once on wake or start, not once per missed slot. A run that the process did not let finish (cancelled at shutdown, or left `running` by a crash) is recorded as `failed`, raises no alert and does not count for this rule, so the job runs again.
- Each run has a timeout (per job, below). A timed-out run is cancelled and recorded as `timeout`.
- Every run is recorded in `job_runs` (status `ok`, `failed`, `timeout`, `skipped_mode`, `skipped_backoff`, `skipped_busy`, `skipped_paused`). A `failed` or `timeout` run of a `daily`, `weekly` or `monthly` job raises alert `job_failed`.
- A job whose adapter is disabled, breaker-open or in backoff is recorded as `skipped_backoff` without calling the adapter.
- `hs status` and `/api/v1/status` show each job's last run, status and next run.

### 3.5 Job table

| Job id | Schedule (setting) | Adapter(s) | Timeout | Shadow mode | Writes |
|---|---|---|---|---|---|
| `presence.cycle` | interval `presence.interval_s` (60); `skipped_paused` while `presence.paused` | router, arp, oui | 30 s | runs | `presence_cycles`, `presence_observations`, `presence_state`, `devices`, `device_macs`, `device_ip_history`, events |
| `router.radio_poll` | interval `router.radio_poll_interval_s` (300) | router | 20 s | runs | `router_radio_samples` |
| `router.dhcp_sync` | interval `router.dhcp_sync_interval_s` (900) | router | 20 s | runs | `dhcp_reservations` |
| `speedtest.scheduled` | interval `speedtest.interval_s` (1800), not during `speedtest.quiet_hours`; `skipped_busy` when another test runs on the router | speedtest | `speedtest.timeout_s` + 30 | runs only if `speedtest.run_in_shadow` (false; v1 keeps testing during the parallel run) | `speed_tests`, `router_radio_samples` |
| `mesh.poll` | interval `deco.poll_interval_s` (120) | deco | 60 s | skipped (`deco.enabled` is false until cutover) | `mesh_nodes`, `mesh_clients`, `mesh_node_samples`, `deco_client_names`, suggestions, events |
| `hiboost.poll` | interval `integrations.hiboost.poll_interval_s` (300); registered only while `integrations.hiboost.enabled` is true | hiboost | 60 s | skipped (`skipped_mode`), so polling starts at cutover (section 4.11) | `hiboost_samples` |
| `alerts.maintain` | interval 60 s | none | 10 s | runs | `alerts` (offline thresholds, snooze expiry), `control_actions` (expiry) |
| `rollup.hourly` | interval 3600 s at minute 5 | none | 120 s | runs | `rollup_*` (hourly rollups, and daily rollups after local midnight) |
| `health_score.hourly` | interval 3600 s at minute 10 | none | 30 s | runs | `health_scores_hourly` (events FR-12.7) |
| `retention.daily` | daily `retention.run_at` ("02:00") | none | 600 s | runs | deletes per section 5.4, or a dry-run report (section 5.4) |
| `backup.nightly` | daily `backup.run_at` ("03:15") | none | 600 s | runs | files in `backups/`, `job_runs` |
| `backup.restore_drill` | monthly `backup.restore_drill_at` (day 1, "04:30") | none | 600 s | runs | restores the latest backup into a temporary folder, runs `PRAGMA integrity_check`, compares row counts with its manifest, never touches the live database; audit entry (category `backup`); alert `restore_drill_failed` on failure |
| `db.checkpoint` | interval 600 s | none | 30 s | runs | `PRAGMA wal_checkpoint(PASSIVE)` |
| `detectors.run` | interval `insights.detector_interval_s` (300), and after `speedtest.scheduled`, `router.radio_poll` and `presence.cycle` when new data arrived | none | 60 s | runs | `findings`, alerts |
| `digest.daily` | daily `digest.run_at` ("07:00") | none | 60 s | runs | `daily_digests`, notification |
| `insights.weekly_summary` | weekly `insights.weekly_summary_day` ("sun") at `insights.weekly_summary_at` ("18:00") | ollama | `ollama.weekly_timeout_s` + 30 | runs | `model_summaries` |
| `integrations.capability_probe` | daily "04:10" | each enabled adapter | 120 s | runs (reads only); leaves out hiboost | `integration_health.capabilities` |
| `sync.drift_check` | daily `sync.drift_check_at` ("06:45"), and on `POST /sync/check` | none (stored data only; never calls an adapter) | 60 s | runs (Deco applies are refused in shadow mode) | `sync_items`, events, alert `sync_drift`; auto-apply actions when enabled (section 5.5) |
| `audit.anchor` | daily "00:05" | none | 10 s | runs | log line with the audit head hash (section 8.6) |
| `security.posture_check` | daily "04:20", and at startup | none | 30 s | runs | alert `funnel_detected` when `tailscale funnel status --json` (when the CLI exists) shows a Funnel for the local listener or the configured proxy listener (platform FR-28.1) |

### 3.6 Shutdown

On `SIGTERM` or `SIGINT` the process exits within 10 s in total (platform FR-27.7; launchd `ExitTimeOut` is 30 s as a safety net):

1. Set `service.state = "stopping"`; new `prepare` and `confirm` calls return 503 `stopping`; emit `system.stopping`.
2. Stop the scheduler from starting new runs; wait up to 4 s for running jobs, then cancel them.
3. Close SSE streams (clients reconnect later with `Last-Event-ID`).
4. Drain the writer queue (up to 4 s), then `PRAGMA wal_checkpoint(PASSIVE)` and close all connections.
5. Close adapter sessions (SSH connection, HTTP clients); no logout calls that would count against login budgets.
6. Record a clean shutdown in `run/crash-counter.json`; release the lock file; exit 0.

The limit counts from the signal, also during startup, which then stops at its next step. If a database write still runs at the end, the process exits with 1 and records no clean shutdown; the lock stays held until the process is gone, and SQLite rolls the write back.

## 4. Adapter contract and adapters (ADR 0005)

### 4.1 Interfaces

`adapters/base.py` defines:

```python
class HealthState(StrEnum):
    UNKNOWN = "unknown"; OK = "ok"; DEGRADED = "degraded"; FAILING = "failing"
    AUTH_FAILED = "auth_failed"; DISABLED = "disabled"

class BreakerState(StrEnum):
    CLOSED = "closed"; OPEN = "open"; HALF_OPEN = "half_open"; LOCKED = "locked"

class VerifyStatus(StrEnum):
    VERIFIED = "verified"; UNVERIFIED = "unverified"; FAILED = "failed"

@dataclass(frozen=True)
class Capability:
    name: str                  # e.g. "mesh.client_steering.write"
    kind: Literal["read", "write"]
    supported: bool
    reason: str | None         # why unsupported, e.g. "firmware lacks client_list"
    probed_at: int | None      # ms

@dataclass(frozen=True)
class Health:
    integration: str
    enabled: bool
    state: HealthState
    breaker: BreakerState
    last_success_at: int | None
    last_failure_at: int | None
    last_error_code: str | None
    last_error: str | None     # redacted, at most 300 characters
    consecutive_failures: int
    consecutive_auth_failures: int
    logins_last_hour: int
    requests_last_hour: int
    next_attempt_at: int | None

@dataclass(frozen=True)
class WriteResult:
    status: VerifyStatus
    expected: dict             # what the write intended (no secrets)
    observed: dict | None      # what the read-back showed
    detail: str | None
    error_code: str | None

class AdapterError(Exception):
    code: str                  # stable snake_case code
    retryable: bool
class AuthError(AdapterError): ...          # credentials rejected; retryable False
class SessionExpired(AdapterError): ...     # re-login allowed (consumes login budget)
class TransientError(AdapterError): ...     # timeouts, 5xx, connection reset; retryable
class RateLimited(AdapterError): ...        # vendor said slow down; retryable with server hint
class ProtocolError(AdapterError): ...      # response shape changed; not retryable
class Unsupported(AdapterError): ...        # capability missing
class SecretMissing(AdapterError): ...      # a needed secret is absent; not a vendor failure
class CallRefused(AdapterError): ...        # raised by the runner, never by an adapter; never a failure
class BudgetExceeded(CallRefused): ...
class CircuitOpen(CallRefused): ...
class BackoffActive(CallRefused): ...       # before next_attempt_at

class Adapter(Protocol):
    name: ClassVar[str]
    async def start(self, ctx: AdapterContext) -> None: ...
    async def stop(self) -> None: ...
    async def login(self) -> None: ...                  # called only through ctx
    async def probe(self) -> None: ...                  # cheapest authenticated read
    async def capabilities(self) -> list[Capability]: ...
```

`AdapterContext` gives an adapter: its typed settings section, `async secret(field) -> str` (reads `<integration>/<field>` from the `SecretStore` in a worker thread, so that a slow Keychain blocks no other call, and registers the value with the redactor), an `httpx.AsyncClient` built with the adapter's timeouts and the fixture transport when recording, and `ensure_login()`, which the adapter must call instead of calling `login()` directly.

Every adapter operation is invoked through `AdapterRunner.call(integration, op, fn, kind)` where `kind` is `read`, `write` or `login`. The runner, not the adapter, enforces budgets, the breaker, backoff, timeouts and health bookkeeping, and redacts every error before it is stored or logged. An error code that is not registered in `ERROR_SUMMARIES` (`runtime/logging.py`) becomes `invalid_code`, because it could be a secret or upstream text. The adapter's `login` runs only as a login of the runner: the runner replaces the method on the adapter object by a guarded one that works once per attempt in the ledger, and any other call of it, wrapped or not, is refused without reaching the vendor.

### 4.2 Budgets

| Budget | Window | Enforcement |
|---|---|---|
| Login budget `<integration>.login_budget_per_hour` | sliding 3600 s | Before every login the runner, in one transaction of the writer, counts the rows of the last hour in `adapter_login_attempts` and adds one (write-ahead). If the count would exceed the budget, it adds no row, raises `BudgetExceeded` and does not call the vendor; a row for a refused login would use up the next hour without any login. Because the ledger is persisted, restarts and crash loops cannot exceed the budget. |
| Request budget `<integration>.request_budget_per_hour` | sliding 3600 s, in memory | Counted per outbound request (HTTP request or SSH exec). Exceeding it raises `BudgetExceeded`; the job records `skipped_backoff`. |

Defaults are in section 9. A budget of 0 disables that kind of call (for example `arp.login_budget_per_hour = 0`, because the ARP adapter never logs in).

### 4.3 Backoff

After a failure that counts (retryable or not), the runner sets `next_attempt_at = now + delay` with jitter, and never less than the minimum backoff (platform NFR-5.61):

`delay = max(min(<integration>.backoff_base_s, <integration>.backoff_max_s), uniform(0, min(<integration>.backoff_max_s, <integration>.backoff_base_s * 2 ** (consecutive_failures - 1))))`

Defaults: base 5 s, max 900 s. `RateLimited` with a server hint uses `max(hint, delay)`. Calls before `next_attempt_at` are refused locally (`BackoffActive`, not `CircuitOpen`; the job records `skipped_backoff`, as for every `CallRefused`). "Retry now" and the connection test may end a backoff early, but not before the minimum backoff after the last failure or the server hint, and they never pass the breaker or a budget. When calls overlap, a success that began before a failure does not end the backoff of that failure, and a later failure never shortens a wait. A late `RateLimited` extends the wait even after the breaker has moved, without changing the breaker or the counters; only a reset ends it. There is no retry loop inside a single call except a single retry after `SessionExpired`.

### 4.4 Circuit breaker

| From | Event | To |
|---|---|---|
| `closed` | `consecutive_failures` reaches `<integration>.breaker_failure_threshold` (5) | `open`, `open_until = now + breaker_open_s` |
| `open` | `now >= open_until` | `half_open` (one trial call allowed) |
| `half_open` | trial succeeds | `closed`, counters reset, `breaker_open_s` reset to its setting |
| `half_open` | trial fails | `open`, open duration doubled up to 3600 s |
| any | `AuthError` and `consecutive_auth_failures` reaches `<integration>.max_failed_logins` | `locked` |
| `locked` | owner runs `hs integrations reset <name>` or `POST /api/v1/integrations/{name}/reset`, or the integration's secret is changed | `closed` |

- `locked` never transitions on its own. Entering `locked` raises alert `integration_auth_locked` (or `host_key_mismatch` when the reason is `host_key_mismatch`) and emits `integration.health_changed`.
- Breaker state, counters and `open_until` are persisted in `integration_health` and restored at startup.
- `SessionExpired` is not an authentication failure; it triggers at most one re-login (within the login budget) and one retry of the call.

Health state is derived, in this order: `disabled` if not enabled; `auth_failed` if `locked` or a required secret is missing; `failing` if `open` or `half_open`; `degraded` if the last call failed or a capability the UI needs is unsupported; `ok` after a successful call; `unknown` before the first call. A missing required secret stays the reason until the secret is there: neither a reset nor a successful call that does not need it clears `secret_missing`.

Reason codes. `integration_health.last_error_code` carries a stable reason next to the state. The PRDs name a health condition as "state X with reason Y" using these codes:

| Reason (`last_error_code`) | State | Set when |
|---|---|---|
| `secret_missing` | `auth_failed` | a required Keychain item is absent (section 3.2 step 9) |
| `construct_error` | `failing` | the adapter could not be built (section 3.2 step 10) |
| `host_key_mismatch` | `auth_failed` (breaker `locked`) | the router presents a host key that is not pinned (section 4.7) |
| `key_rejected` | `auth_failed` | the router refuses the SSH key, for example after firmware wiped `authorized_keys` |
| `key_permissions` | `auth_failed` | `router.ssh_key_path` is group or world readable (section 8.8) |
| `lockout_guard` | `auth_failed` (breaker `locked`) | `max_failed_logins` reached, or the vendor reported the account locked (Deco, section 4.10) |
| `response_changed` | `degraded` | a response no longer parses (`ProtocolError`); no partial data is stored |
| `not_verified` | n/a (capability reason) | a capability exists on the firmware but has not been proven; it is reported `supported = false` |

### 4.5 Read-back verification

Every write operation returns `WriteResult`:

- `verified`: the read-back shows the intended state.
- `unverified`: the write call returned success but the read-back could not confirm it within the adapter's verify window, or the read-back is not possible on this firmware. The UI shows "not confirmed"; this is never reported as success.
- `failed`: the write call failed, or the read-back shows a state that contradicts the intended one.

For the health of the integration, `failed` counts as a failed call (reason: the `error_code` of the result, or `write_failed`), and `verified` and `unverified` count as successful calls, because the vendor answered. Like an error, the result leaves the runner without outside text: an `error_code` that is not registered becomes `invalid_code`, and `detail` becomes the summary of the code, or `null` when there is none.

Per-action verify windows are in the action catalog (section 6.9).

### 4.6 Fakes and fixtures

- **Fakes.** `adapters/<name>/fake.py` implements the same interface with programmable state (for example, `FakeRouter.add_neighbor(mac, ip, state)`) and can replay a fixture scenario. `runtime.adapters = "fake"` builds fakes for every integration. Fake mode refuses to start unless `HS_HOME` is set to a directory other than the default, so it can never touch production data.
- **Fixture files.** `fixtures/<integration>/<scenario>/NNN-<operation>.json`, one exchange per file: `{"meta": {"integration", "operation", "recorded_at", "adapter_version", "firmware"}, "request": {...}, "response": {...}}`. `meta.macs` lists the MAC pseudonyms of the file, because a pseudonym keeps the vendor part and the scanner of step 6 could not tell it from a real address; the scanner accepts the list only in a complete, not synthesized exchange under `fixtures/`; `fixtures/README.md` has the whole format. SSH exchanges record the command template id, parameters, exit status, stdout and stderr.
- **Fixtures without an adapter.** Detector golden sets live in `fixtures/insights/golden/<detector>/<case>.json` and weekly facts records in `fixtures/insights/weekly-facts/` (synthetic series only).
- **Recording.** `tools/record_fixtures.py <integration> --scenario <name>` runs the real adapter with a recording transport (httpx transport wrapper, SSH exec wrapper) on the Mac, sanitizes every exchange and writes the files. It never runs in CI. Each scenario of an adapter module says whether it reads or writes, and one that writes is refused in shadow mode before anything is contacted. An adapter module also declares in `LAYOUT` its fixed path parts, its field names and the maps that have device names as keys. The sanitizer replaces a learned device name everywhere else (one of one or two characters only as a whole value or a whole path part), and refuses a recording in which a JSON, form or query key is also a device name and is not declared.
- **Read fixtures without the Mac.** A work unit built where the real devices are not reachable synthesizes its read fixtures from v1's client code and tests, and marks each `"synthesized": true` in `meta`. The owner replaces them with recorded ones on the Mac, and the contract suites are run again. A synthesized fixture never proves a capability against a real device.
- **Write paths before cutover.** Shadow mode refuses every external write and keeps the Deco adapter off (section 6.6, run modes in section 1), so write exchanges (reservations, key install, steering, reboots, name sync renames) cannot be recorded before cutover. Until then the contract tests for writes run against the fakes and against fixtures synthesized from the read fixtures, each marked `"synthesized": true` in `meta`. Deco read fixtures are recorded only inside the one supervised verification login (mesh FR-16.12). After cutover, the first live control proofs (test plan LIVE-19) record the write fixtures, which replace the synthesized ones, and the contract suites are run again.
- **Sanitizing** (`adapters/fixtures.py`), applied before any byte reaches disk:
  1. every value registered with the redactor (all secrets read during the session, plus their base64, URL-encoded and hex forms) is replaced with `REDACTED`;
  2. fields named in the per-integration deny list (cookies, tokens, `stok`, `sysauth`, `sid`, `csrf`, `Authorization`, passwords, serial numbers) are replaced with `REDACTED`;
  3. MAC addresses are pseudonymized deterministically: the OUI (first three octets) is kept and the last three octets are replaced by the first three bytes of `sha256("hs-fixture:" + mac)`, so vendor lookup still works and the same MAC maps the same way across files;
  4. LAN IPv4 addresses in `site.subnet` are remapped into the fixture subnet `10.77.0.0/24`, preserving the host part; the gateway becomes `10.77.0.1`; public IPs become `203.0.113.x`, other private ones `198.51.100.x`, and IPv6 addresses `2001:db8::x`;
  5. hostnames, device names, SSIDs, account emails, cell ids, PCIs and device serials are replaced by stable placeholders (`host-07`, `ssid-1`, `user@example.invalid`, `cell-1`);
  6. the result is scanned by `tools/scan_secrets.py`; recording fails if anything matches.
- **Contract tests** (`tests/contract/test_<integration>.py`) run each adapter against its fixture replay transport and against its fake, through `AdapterRunner`, and assert parse results, capability detection, budget refusal, breaker transitions and `WriteResult` statuses.

### 4.7 router (OpenWrt gateway)

Transport and identity:

- The router SSH policy is owned by the cellular PRD (FR-17.5 to FR-17.7, FR-17.10) and applies to every router use, presence included.
- SSH via `asyncssh` to `router.host:router.ssh_port` as `router.ssh_username` (default `root`), client key `router.ssh_key_path`, `known_hosts=router.known_hosts_path`. Host keys not in that file are rejected (no trust on first use in v2). A host key mismatch raises `AuthError("host_key_mismatch")`, which locks the breaker and raises the security alert `host_key_mismatch` (critical, in the default `notifications.types`); the fix is a deliberate `hs router trust-host-key` (security class, PIN plus step-up) after a router reflash.
- One persistent SSH connection with keepalive every 30 s; a reconnect is a login and counts against `router.login_budget_per_hour` (default 30).
- Password authentication is never used for reads and there is no password fallback. Only the `router.ssh_key.install` handler logs in with a password, once per action, over SSH to the pinned host key (cellular FR-17.5): it uses `router/ssh_password` when that item exists (from v1's `CHESTER_SSH_PASSWORD`) and `router/password` otherwise.
- Status and radio reads go over SSH by default (templates `status_read` and `radio_read`; cellular FR-17.4). JSON-RPC over HTTP at `http://router.host:router.http_port/api` is used only for a read that capability detection finds unavailable over SSH: session login with `router/password` returning a session id, then calls for system info, cellular info, band configuration and traffic counters. JSON-RPC logins count against their own budget `router.jsonrpc_login_budget_per_hour` (6), separate from SSH. The exact module and method names are those used by v1's `services/chester_client.py`; work unit M2-03 fixes them in its fixtures. Session expiry raises `SessionExpired`.

SSH command allowlist (`adapters/router/commands.py`). The adapter can run only these templates; parameters are validated by type (MAC regex, IPv4 inside `site.subnet` excluding network, broadcast and `router.host`, interface name in `presence.lan_interfaces`, hostname `^[A-Za-z0-9-]{1,63}$`, uci section `^[A-Za-z0-9_]{1,64}$`) and inserted with `shlex.quote`:

| Template id | Command | Used by |
|---|---|---|
| `neigh_show` | `ip neigh show` | presence |
| `neigh_probe` | `ip neigh change {ip} dev {iface} lladdr {mac} nud probe` (batched, at most 64 per cycle, joined with `;`) | presence (STALE entries) |
| `leases_read` | `cat /tmp/dhcp.leases` | presence, hostnames |
| `uci_dhcp_show` | `uci show dhcp` | reservations read and read-back |
| `uci_changes` | `uci changes dhcp` | read-back (must be empty after commit) |
| `reservation_set` | `uci set dhcp.{section}=host; uci set dhcp.{section}.mac={mac}; uci set dhcp.{section}.ip={ip}; uci set dhcp.{section}.name={name}; uci commit dhcp; /etc/init.d/dnsmasq reload` | `router.dhcp_reservation.set` |
| `reservation_delete` | `uci delete dhcp.{section}; uci commit dhcp; /etc/init.d/dnsmasq reload` | `router.dhcp_reservation.remove` |
| `speedtest_run` | `speedtest --format=json --accept-license --accept-gdpr` plus `--server-id={id}` when `speedtest.server_id` is set | speedtest adapter |
| `authorized_keys_install` | append the public key of `router.ssh_key_path` to `{authorized_keys_path}` (setting `router.authorized_keys_path`, default `/etc/dropbear/authorized_keys` as on stock OpenWrt; M3-02 compares it with the path in v1's `scripts/setup-chester-ssh-key.sh`, Appendix A item 8) if the key is absent | `router.ssh_key.install` |
| `status_read` | read-only status command(s) chosen in M2-03 from what the router offers over SSH (Appendix A item 11) | cellular status |
| `radio_read` | read-only radio command(s) chosen in M2-03 (Appendix A item 11) | radio poll, speed test snapshot |
| `speedtest_running` | `pidof speedtest` (exit 0 when a test is running) | speedtest adapter (`skipped_busy`) |
| `whoami` | `true` | probe |

For `reservation_set`, `{section}` is the existing section name (named or anonymous, as printed by `uci show dhcp`, for example `cfg0a1b2c`) when a `host` section with that MAC exists; otherwise `hs_<12 hex of the MAC>`.

Parsing (`adapters/router/parse.py`):

- `ip neigh show` lines: `<ip> dev <iface> [lladdr <mac>] [router] <STATE>`. Only IPv4 entries on `presence.lan_interfaces` (default `["br-lan"]`) inside `site.subnet` are kept. States map to evidence: `REACHABLE`, `DELAY`, `PROBE`, `PERMANENT`, `NOARP` are **present evidence**; `STALE` is **stale evidence** (probed, then re-read); `FAILED` and `INCOMPLETE` are **absent evidence**. Lines without `lladdr` are ignored.
- `/tmp/dhcp.leases` lines: `<expiry epoch> <mac> <ip> <hostname or *> <client id or *>`. Leases supply hostname and IP. A lease alone is never present evidence (ADR 0004); it yields an observation with `evidence = 'info'`.
- `uci show dhcp` lines: `dhcp.<section>=host`, `dhcp.<section>.mac='<mac>'` (may hold several MACs separated by spaces), `.ip`, `.name`. Parsed into `Reservation(section, macs, ip, name)`.
- Malformed lines are counted in the cycle's `parse_errors` and skipped; more than 10 percent malformed raises `ProtocolError`.

Capabilities: `presence.neighbors.read`, `presence.leases.read`, `cellular.status.read`, `cellular.radio.read`, `dhcp.reservations.read`, `dhcp.reservations.write`, `speedtest.run`, `ssh.key_install.write`. For `cellular.status.read` and `cellular.radio.read` the capability records the transport in use (`ssh` or `jsonrpc`).

Capability names of the other adapters: arp `presence.arp.read`; oui `oui.lookup`; deco `mesh.nodes.read`, `mesh.clients.read`, `mesh.topology.read`, `mesh.wifi.read`, `mesh.client_steering.write`, `mesh.node.reboot`, `mesh.node.reboot_all`, `mesh.wifi.write`, `mesh.client_name.write`; hiboost `hiboost.status.read`; speedtest `speedtest.run`; ollama `model.generate`.

### 4.8 arp (fallback) and the home check

Used only when the router adapter is not `ok` or `degraded` for the current cycle (ADR 0004).

- Optional sweep (`arp.sweep_enabled`, default true): `ping -c 1 -W 300 <ip>` for every host in `site.subnet`, 32 concurrent, total cap 8 s (macOS `-W` is in milliseconds).
- Then `arp -an`, parsed as `? (<ip>) at <mac> on <iface> ...`. An entry for an address that answered the sweep in this cycle is `present` evidence; an entry without a reply this cycle (or with the sweep disabled) is `stale` evidence; `(incomplete)` entries are ignored (no evidence). Fallback never produces `absent` evidence (presence FR-8.7, ADR 0004).
- Evidence is labelled `source = "arp"`; presence cycles that used it record `presence_cycles.source = "arp_fallback"`.
- No login budget (local). Request budget: one sweep per cycle.

Home check (`domain/home.py`, presence FR-8.3), run at the start of every cycle:

- The Mac is `home` only when both hold: a local interface has an IPv4 address in `site.subnet`, and the MAC address of the default gateway (read from the Mac's ARP table for the default route's gateway IP) equals `presence.router_mac`. Otherwise it is `away`.
- `presence.router_mac` (mutability `command`) is empty after install. The first cycle that sees `router.host` as the default gateway records its MAC as a pending value; the owner confirms it once with `hs presence confirm-router-mac` (or in Settings), which writes the setting. Until then, the check uses the subnet plus a gateway round trip of at most `presence.home_check_max_rtt_ms`.
- The gateway round-trip time is measured every cycle and recorded in `presence_cycles.gateway_rtt_ms` as a supplementary signal; it never decides alone once `presence.router_mac` is set.

### 4.9 oui

- Bundled IEEE registry at `src/homesentinel/adapters/oui/data/oui.csv` (columns `assignment,organization`), covering MA-L, MA-M and MA-S with longest-prefix match. `tools/update_oui.py` downloads the IEEE files outside the service (a developer or owner tool, never run by the service). `hs oui import <dir>` (`adapters/oui/importer.py`) validates local files, writes them to `$HS_HOME/data/oui/` atomically (keeping the previous version), records the source date and re-resolves vendors on existing devices; the service makes no outbound request for it (presence FR-2.8, NFR-1). The imported copy, when present, replaces the bundled one. Loaded into a dict at startup and after an import.
- Locally administered MACs (bit 0x02 of the first octet set) return `vendor = None` and set `mac_is_random = 1`.
- Capability: `oui.lookup`. Health is `ok` once loaded.

### 4.10 deco (TP-Link Deco local API)

- One shared session object per process (`adapters/deco/session.py`) holding the session token (`stok`) and the AES key material; all Deco calls go through it. The login handshake (RSA key fetch, AES key exchange, password login) and the request encryption follow v1's protocol notes in `backend/CLAUDE.md` and `services/deco_client.py`; the wire details are fixed by the fixtures of M2-05.
- Endpoint: `deco.local_endpoint` (migrated from the main node endpoint that v1 discovered); if empty, discovery tries the router's lease table for Deco OUIs. The local API uses HTTP on the LAN, with the request encryption above; no cloud calls unless `deco.cloud_fallback_enabled = true` (default false).
- Budgets (mesh FR-15, NFR-5.20 to NFR-5.24): `deco.login_budget_per_hour = 3` combined local and cloud; cloud logins also within `deco.cloud_login_budget_per_hour = 1` and `deco.cloud_login_budget_per_day = 4`; at least `deco.min_login_gap_s = 300` between two logins; `deco.max_failed_logins = 2`; `deco.request_budget_per_hour = 240`. A failed login (wrong credentials) raises `AuthError`; two consecutive ones lock the breaker with reason `lockout_guard`. An "account locked" response locks the breaker at once, regardless of the count.
- Session expiry (`SessionExpired`) re-logs in at most once per call and only within the login budget.
- Reads: node list (`mesh_nodes`), client list (`mesh_clients`), per-node client list as a fallback when the global client list is unavailable on the firmware, topology (derived from nodes, backhaul and clients).
- Writes: per-client mesh steering (`mesh.client_steering.write`), single-node reboot (`mesh.node.reboot`) and reboot of all nodes (`mesh.node.reboot_all`, a separate capability and action). Wi-Fi settings writes (`mesh.wifi.write`) report `supported = false` unless `deco.wifi_write_enabled = true`, which is set only after the write path is proven against the real device (PRD 11 item 5). Client renames for name sync (`mesh.client_name.write`, section 5.5, mesh FR-16.14) report `supported = false` with reason `not_verified` unless `deco.client_name_write_enabled = true`, which is set only after a write path is proven persistent: the new name is read back on the next poll and again on the poll after it. Work unit M2-13 looks for the path (Appendix A item 13); the proof is a supervised apply after cutover, because no Deco write happens before cutover.
- Capability detection runs at first successful login, when the reported firmware version changes, and daily: each read form is tried once; a form error marks that capability unsupported with the reason; a write form that exists but has not been proven is reported unsupported with reason `not_verified`. A change emits `integration.capabilities_changed`.
- Every client list read upserts `deco_client_names` (client MAC, Deco name, `source = 'poll'`) for name sync.
- `GET /mesh/clients` reports the map method (`client_list` or `per_node`). A client seen on a different node than in the previous poll emits `mesh.client_roamed`; a node status change emits `mesh.node_changed`.
- Shadow mode: `deco.enabled` is false; `hs integrations test deco` performs one supervised login and one node-list read (PRD 12).

### 4.11 hiboost (optional, read-only)

Booster status and RF history from the vendor's cloud service (FR-20). The integration is off by default (`integrations.hiboost.enabled = false`) and has no controls: the adapter has no write operation, and no catalog action names it.

- **Off.** `hiboost.poll` is not registered, `adapters/registry.py` builds no adapter, no request is sent, the API routes below return 409 `integration_disabled`, and the page section is hidden. The Keychain item `hiboost/password` is kept with `secret_refs.status = 'dormant'`.
- **On.** `PUT /integrations/hiboost/enabled` or `hs integrations enable hiboost` turns it on live; the settings file turns it on at the next start. Each of them sets a stored `dormant` item to `present`. Turning it off reverses this and keeps the stored samples.
- **Shadow mode.** The integration can be enabled before cutover, which lets the import load v1's history. Nothing logs in until `runtime.mode` is `primary` (migration FR-39.8): `hiboost.poll` records `skipped_mode`, `POST /integrations/hiboost/test` returns 409 `shadow_mode`, `POST /secrets/verify` does not contact it (section 6.5), and `hs migrate verify` reports `postponed`, because it is not known whether v1 and v2 can hold vendor sessions at the same time (cellular PRD, open question 2).
- **Reads.** Each poll logs in when no session is held, reads the booster status and the per-band RF parameters, and writes one `hiboost_samples` row per booster and band with the reading time in `sampled_at`. Login, request signing and field decoding follow v1's `services/hiboost_client.py` and are fixed by the fixtures of M2-07 (Appendix A item 14). The base URL is `integrations.hiboost.base_url` and the account name is `secret_refs.username` of `hiboost/password`.
- **Missing and changed fields.** A field the booster does not report is stored as NULL, is `null` in the API, and reads "not reported" in the UI and in human CLI output. The adapter keeps the list of vendor field names recorded in the fixtures. If an expected field is absent and the same object holds a name that is not on that list, the shape has changed: the adapter raises `ProtocolError`, health becomes `degraded` with reason `response_changed`, nothing from that poll is stored, and the last reading stays visible with its time.
- **Capability:** `hiboost.status.read`. Budgets, backoff and breaker are the common ones, with the defaults of section 9.2. A failure changes only the health of `hiboost`.
- **Surfaces, all read-only:** `GET /hiboost` and `GET /hiboost/history` (section 6.5), one section on the Cellular and Speed page, `hs hiboost status | history` (section 10.3), and the MCP tools `hs_hiboost_status` and `hs_hiboost_history` (section 11.2, built in M5-03). While the integration is off, the CLI commands exit 6 and the MCP tools return an error result, both with code `integration_disabled`. MGC and RF switch values are shown as readings only. It has no event type, alert type or detector of its own; its health appears with the other integrations.
- **v1 history.** When the integration is enabled at import time, the migration loads v1's `hiboost_history` into `hiboost_samples` with `source = 'v1_import'`, through the row mapper `adapters/hiboost/v1_import.py`, which the importer finds in the adapter registry. When it is off, the rows go to an archive file instead (migration spec 4.4).
- **Self-contained.** Everything specific to it lives in `adapters/hiboost/`, `domain/hiboost.py` (the poll handler), `db/migrations/0003_hiboost.sql`, `db/repos/hiboost.py`, `api/v1/hiboost.py`, `cli/commands/hiboost.py` and `web/src/pages/Cellular/hiboost/`. Only `adapters/registry.py` and the Cellular page import any of these. The job table, the API router and the CLI entry point each hold one entry that names its module by dotted path and loads it with `importlib`; the settings schema, the retention list and the MCP tool list hold plain data. The detectors, the digest, the health score and the speed charts never read `hiboost_samples`. `tests/unit/test_hiboost_isolation.py` checks the imports and that no other module names the table, apart from the retention list.

### 4.12 speedtest (through the router)

- Runs the `speedtest_run` template over the router adapter's SSH connection (shares the router's login budget; its own request budget `speedtest.request_budget_per_hour = 6`). Timeout `speedtest.timeout_s` (120).
- Before each test, `speedtest_running` checks for another test on the router; if one is running, the run is recorded as `skipped_busy` and nothing starts (cellular FR-19.5). Scheduled tests do not start inside `speedtest.quiet_hours`. Requests from `agent_mcp` for `speedtest.run` are limited to `speedtest.agent_requests_per_hour` (4).
- Parses Ookla JSON: `download.bandwidth` and `upload.bandwidth` (bytes per second) to Mbps as `bandwidth * 8 / 1e6`; `ping.latency`, `ping.jitter`, `packetLoss`, `server.id`, `server.name`, `server.host`, `isp`, `interface.externalIp`, `download.bytes`, `upload.bytes`, elapsed times. `type = "log"` lines with `level = "error"` become `status = "failed"` with the message redacted.
- Immediately before each test the router's radio state is sampled and linked (`speed_tests.radio_sample_id`).
- A missing `speedtest` binary on the router marks capability `speedtest.run` unsupported (router firmware 2.4.0 or later is needed).

### 4.13 Reserved

Removed in scope change 2; number reserved.

### 4.14 Reserved

Removed in scope change 2; number reserved.

### 4.15 Reserved

Removed in scope change 2; number reserved.

### 4.16 alarmcom (removed in scope change 1)

v2.0 has no home security adapter, table, page, setting or optional dependency. The credential migration moves `alarmcom/password` and `alarmcom/twofa_cookie` into the Keychain as dormant items, and makes no home security login.

### 4.17 ollama (local model)

- `ollama.base_url` (default `http://127.0.0.1:11434`). Settings validation rejects any host that does not resolve to a loopback address.
- `POST /api/chat` with `stream: false`, `model = ollama.model`, `options.temperature = 0.2`; timeout `ollama.timeout_s` (60) for an explanation and `ollama.weekly_timeout_s` (300) for the weekly summary; one request at a time. Health probe: `GET /api/tags` and check the model is present.
- Disabled by default (`ollama.enabled = false`, PRD 11 item 7). Inputs are built from findings and aggregates only and pass through the redactor; no secret can reach a prompt.

## 5. Data model

### 5.1 Principles

- One SQLite file, WAL mode, schema version tracked in `schema_migrations`. Migrations are forward-only SQL files `db/migrations/NNNN_<name>.sql`, applied in order, each in one transaction, checksummed. The runner refuses to start if an applied migration's checksum changed.
- No secret values in any table (ADR 0003). The only secret-adjacent table is `secret_refs`, which stores names, non-secret metadata and HMAC fingerprints.
- JSON columns are `TEXT` holding compact JSON validated by the repository layer; names end in `_json`.
- Booleans are `INTEGER` with `CHECK (x IN (0,1))`.
- Merged devices are tombstoned, not deleted; history rows keep their original `device_id` and queries for a survivor include the ids merged into it.

### 5.2 DDL (`db/migrations/0001_init.sql`)

```sql
-- Created by the runner before any migration file:
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     INTEGER PRIMARY KEY,
  name        TEXT    NOT NULL,
  checksum    TEXT    NOT NULL,              -- sha256 hex of the file
  applied_at  INTEGER NOT NULL
);

-- ---------- Devices and registry ----------
CREATE TABLE devices (
  device_id              TEXT    PRIMARY KEY,                 -- dev_<ulid>
  primary_mac            TEXT    NOT NULL UNIQUE,
  mac_is_random          INTEGER NOT NULL DEFAULT 0 CHECK (mac_is_random IN (0,1)),
  merged_into            TEXT    REFERENCES devices(device_id),
  friendly_name          TEXT,
  device_type            TEXT    NOT NULL DEFAULT 'unknown',  -- validated against presence.device_types
  notes                  TEXT    NOT NULL DEFAULT '',
  vendor                 TEXT,
  hostname               TEXT,
  current_ip             TEXT,
  pinned_mesh_node_mac   TEXT,                                -- NULL = automatic
  offline_alert_after_s  INTEGER CHECK (offline_alert_after_s IS NULL OR offline_alert_after_s >= 60),
  watched                INTEGER NOT NULL DEFAULT 0 CHECK (watched IN (0,1)),         -- offline alerts on (events FR-10.2)
  always_on              INTEGER NOT NULL DEFAULT 0 CHECK (always_on IN (0,1)),       -- presence FR-4.7, insights D5 and D7
  roams                  INTEGER NOT NULL DEFAULT 0 CHECK (roams IN (0,1)),           -- excluded from D5
  is_infrastructure      INTEGER NOT NULL DEFAULT 0 CHECK (is_infrastructure IN (0,1)),
  origin                 TEXT    NOT NULL CHECK (origin IN ('router','arp','v1_import','manual')),
  first_seen_at          INTEGER NOT NULL,
  last_seen_at           INTEGER,
  created_at             INTEGER NOT NULL,
  updated_at             INTEGER NOT NULL
);
CREATE INDEX ix_devices_current_ip   ON devices(current_ip);
CREATE INDEX ix_devices_last_seen    ON devices(last_seen_at);
CREATE INDEX ix_devices_merged_into  ON devices(merged_into) WHERE merged_into IS NOT NULL;
CREATE INDEX ix_devices_name         ON devices(friendly_name COLLATE NOCASE);
CREATE INDEX ix_devices_hostname     ON devices(hostname COLLATE NOCASE);

CREATE TABLE device_macs (                                     -- every MAC ever seen, mapped to a device
  mac                 TEXT    PRIMARY KEY,
  device_id           TEXT    NOT NULL REFERENCES devices(device_id),
  original_device_id  TEXT    NOT NULL REFERENCES devices(device_id),  -- for unmerge
  is_random           INTEGER NOT NULL CHECK (is_random IN (0,1)),
  first_seen_at       INTEGER NOT NULL,
  last_seen_at        INTEGER,
  last_ip             TEXT
);
CREATE INDEX ix_device_macs_device ON device_macs(device_id);

CREATE TABLE device_merges (
  merge_id     TEXT    PRIMARY KEY,                          -- mrg_<ulid>
  survivor_id  TEXT    NOT NULL REFERENCES devices(device_id),
  merged_id    TEXT    NOT NULL REFERENCES devices(device_id),
  actor        TEXT    NOT NULL,                             -- principal id
  reason       TEXT,
  merged_at    INTEGER NOT NULL,
  undone_at    INTEGER
);
CREATE INDEX ix_device_merges_survivor ON device_merges(survivor_id);

CREATE TABLE device_ip_history (                             -- one row per contiguous IP stint
  id             INTEGER PRIMARY KEY,
  device_id      TEXT    NOT NULL REFERENCES devices(device_id),
  mac            TEXT    NOT NULL,
  ip             TEXT    NOT NULL,
  first_seen_at  INTEGER NOT NULL,
  last_seen_at   INTEGER NOT NULL,
  source         TEXT    NOT NULL CHECK (source IN ('router_neigh','router_lease','arp','v1_import'))
);
CREATE INDEX ix_ip_history_ip     ON device_ip_history(ip, last_seen_at);
CREATE INDEX ix_ip_history_device ON device_ip_history(device_id, last_seen_at);

CREATE TABLE device_tags (
  device_id  TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  kind       TEXT NOT NULL CHECK (kind IN ('owner','room','tag')),
  value      TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (device_id, kind, value)
);
CREATE INDEX ix_device_tags_value ON device_tags(kind, value);

CREATE TABLE device_suggestions (                            -- names and metadata never overwrite silently (FR-4)
  suggestion_id  TEXT    PRIMARY KEY,                        -- sug_<ulid>
  device_id      TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  source         TEXT    NOT NULL CHECK (source IN ('deco','hostname','agent','inferred','v1_import')),
  field          TEXT    NOT NULL CHECK (field IN ('friendly_name','device_type','notes','pinned_mesh_node_mac','always_on')),
  value          TEXT    NOT NULL,
  status         TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','rejected','superseded')),
  created_at     INTEGER NOT NULL,
  decided_at     INTEGER,
  decided_by     TEXT,
  UNIQUE (device_id, source, field, value)
);
CREATE INDEX ix_suggestions_pending ON device_suggestions(device_id) WHERE status = 'pending';

CREATE TABLE merge_suggestions (                             -- presence FR-3.2, FR-3.5
  merge_suggestion_id TEXT    PRIMARY KEY,                   -- mrs_<ulid>
  device_a            TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  device_b            TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  confidence          REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
  evidence_json       TEXT    NOT NULL,                      -- [{"kind":"client_id"|"hostname"|"deco_name"|"disjoint_timeline", ...}]
  status              TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','merged','dismissed')),
  created_at          INTEGER NOT NULL,
  decided_at          INTEGER,
  dismissed_at        INTEGER,
  dismissed_kinds_json TEXT,                                 -- evidence kinds present when dismissed; only a new kind re-suggests
  UNIQUE (device_a, device_b)
);

CREATE TABLE device_field_history (                          -- presence FR-4.6
  id          INTEGER PRIMARY KEY,
  device_id   TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  field       TEXT    NOT NULL,
  old_value   TEXT,
  new_value   TEXT,
  actor       TEXT    NOT NULL,                              -- principal id, or 'system'
  source      TEXT,                                          -- suggestion source when accepted from one
  at          INTEGER NOT NULL
);
CREATE INDEX ix_field_history_device ON device_field_history(device_id, at);

CREATE TABLE unmatched_observations (                        -- MACs seen only in mesh data (presence FR-2.2)
  mac            TEXT    NOT NULL,
  source         TEXT    NOT NULL CHECK (source IN ('deco')),
  name           TEXT,
  last_ip        TEXT,
  first_seen_at  INTEGER NOT NULL,
  last_seen_at   INTEGER NOT NULL,
  PRIMARY KEY (mac, source)
);

CREATE TABLE device_correlations (                           -- FR-5
  device_id     TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  source        TEXT    NOT NULL CHECK (source IN ('deco')),
  external_id   TEXT    NOT NULL,                            -- Deco client MAC
  confidence    REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
  evidence_json TEXT    NOT NULL,                            -- [{"kind":"mac_match","detail":...}, ...]
  status        TEXT    NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested','confirmed','rejected')),
  updated_at    INTEGER NOT NULL,
  PRIMARY KEY (device_id, source, external_id)
);
CREATE INDEX ix_correlations_external ON device_correlations(source, external_id);

CREATE TABLE groups (
  group_id     TEXT    PRIMARY KEY,                          -- grp_<ulid>
  name         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
  color        TEXT    NOT NULL DEFAULT '#3498db',
  description  TEXT    NOT NULL DEFAULT '',
  watched      INTEGER NOT NULL DEFAULT 0 CHECK (watched IN (0,1)),            -- events FR-10.2
  offline_alert_after_s INTEGER CHECK (offline_alert_after_s IS NULL OR offline_alert_after_s >= 60),
  created_at   INTEGER NOT NULL,
  updated_at   INTEGER NOT NULL
);
CREATE TABLE group_members (
  group_id   TEXT    NOT NULL REFERENCES groups(group_id) ON DELETE CASCADE,
  device_id  TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  added_at   INTEGER NOT NULL,
  PRIMARY KEY (group_id, device_id)
);
CREATE INDEX ix_group_members_device ON group_members(device_id);

-- ---------- Presence ----------
CREATE TABLE presence_cycles (
  cycle_id      INTEGER PRIMARY KEY,
  started_at    INTEGER NOT NULL,
  finished_at   INTEGER,
  location      TEXT    NOT NULL CHECK (location IN ('home','away','unknown')),
  source        TEXT    NOT NULL CHECK (source IN ('router','arp_fallback','skipped_away','failed')),
  devices_seen  INTEGER NOT NULL DEFAULT 0,
  present_count INTEGER NOT NULL DEFAULT 0,
  probed_count  INTEGER NOT NULL DEFAULT 0,
  parse_errors  INTEGER NOT NULL DEFAULT 0,
  gateway_rtt_ms REAL,                                       -- supplementary home signal (section 4.8)
  duration_ms   INTEGER,
  error_code    TEXT
);
CREATE INDEX ix_presence_cycles_started ON presence_cycles(started_at);

CREATE TABLE presence_observations (                         -- raw evidence, short retention
  id           INTEGER PRIMARY KEY,
  cycle_id     INTEGER NOT NULL REFERENCES presence_cycles(cycle_id) ON DELETE CASCADE,
  device_id    TEXT    NOT NULL,
  mac          TEXT    NOT NULL,
  ip           TEXT,
  source       TEXT    NOT NULL CHECK (source IN ('router_neigh','router_lease','arp','deco')),
  neigh_state  TEXT,                                         -- REACHABLE, STALE, FAILED, ... or NULL
  evidence     TEXT    NOT NULL CHECK (evidence IN ('present','stale','absent','info')),
  observed_at  INTEGER NOT NULL
);
CREATE INDEX ix_presence_obs_device ON presence_observations(device_id, observed_at);
CREATE INDEX ix_presence_obs_time   ON presence_observations(observed_at);

CREATE TABLE presence_state (                                -- current state, one row per device
  device_id            TEXT    PRIMARY KEY REFERENCES devices(device_id),
  state                TEXT    NOT NULL CHECK (state IN ('present','absent','unknown')),
  since_at             INTEGER NOT NULL,
  last_present_at      INTEGER,
  last_evidence_source TEXT,
  consecutive_misses   INTEGER NOT NULL DEFAULT 0,
  updated_at           INTEGER NOT NULL
);
CREATE INDEX ix_presence_state_state ON presence_state(state);

-- ---------- Events and alerts ----------
CREATE TABLE events (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,           -- SSE event id; never reused
  type          TEXT    NOT NULL,                            -- section 7 catalog
  occurred_at   INTEGER NOT NULL,
  severity      TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
  subject_kind  TEXT,                                        -- device, alert, integration, action, finding, ...
  subject_id    TEXT,
  device_id     TEXT,
  payload_json  TEXT    NOT NULL,
  evidence_json TEXT,
  imported      INTEGER NOT NULL DEFAULT 0 CHECK (imported IN (0,1))  -- v1 import (negative ids, migration spec 4.5); never published or replayed
);
CREATE INDEX ix_events_time    ON events(occurred_at);
CREATE INDEX ix_events_type    ON events(type, occurred_at);
CREATE INDEX ix_events_device  ON events(device_id, occurred_at) WHERE device_id IS NOT NULL;
CREATE INDEX ix_events_subject ON events(subject_kind, subject_id);

CREATE TABLE alerts (
  alert_id          TEXT    PRIMARY KEY,                     -- alr_<ulid>
  type              TEXT    NOT NULL CHECK (type IN (
                      'new_device','device_offline','integration_failure','integration_auth_locked',
                      'host_key_mismatch','finding','control_unverified','control_failed',
                      'sync_drift','action_request_pending','pin_lockout','header_spoof',
                      'funnel_detected',
                      'backup_failed','restore_drill_failed','audit_chain_broken','job_failed',
                      'keychain_access_failed')),
  severity          TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
  status            TEXT    NOT NULL CHECK (status IN ('open','acknowledged','snoozed','dismissed','resolved')),
  dedupe_key        TEXT    NOT NULL,                        -- e.g. 'device_offline:dev_...'
  subject_kind      TEXT,
  subject_id        TEXT,
  device_id         TEXT,
  title             TEXT    NOT NULL,
  detail            TEXT    NOT NULL DEFAULT '',
  raised_event_id   INTEGER REFERENCES events(id),
  first_raised_at   INTEGER NOT NULL,
  last_raised_at    INTEGER NOT NULL,
  occurrences       INTEGER NOT NULL DEFAULT 1,
  seen_at           INTEGER,
  acknowledged_at   INTEGER,
  snoozed_until     INTEGER,
  dismissed_at      INTEGER,
  resolved_at       INTEGER,
  updated_at        INTEGER NOT NULL
);
CREATE UNIQUE INDEX ux_alerts_active_dedupe ON alerts(dedupe_key)
  WHERE status IN ('open','acknowledged','snoozed');
CREATE INDEX ix_alerts_status ON alerts(status, last_raised_at);
CREATE INDEX ix_alerts_device ON alerts(device_id) WHERE device_id IS NOT NULL;
CREATE INDEX ix_alerts_unseen ON alerts(last_raised_at) WHERE seen_at IS NULL;

CREATE TABLE alert_transitions (
  id          INTEGER PRIMARY KEY,
  alert_id    TEXT    NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
  from_status TEXT,
  to_status   TEXT    NOT NULL,
  actor       TEXT    NOT NULL,                              -- principal id or 'system'
  note        TEXT,
  at          INTEGER NOT NULL
);
CREATE INDEX ix_alert_transitions_alert ON alert_transitions(alert_id, at);

-- ---------- Mesh (Deco) ----------
CREATE TABLE mesh_nodes (
  node_mac      TEXT    PRIMARY KEY,
  name          TEXT,
  model         TEXT,
  role          TEXT    CHECK (role IN ('main','satellite')),
  ip            TEXT,
  firmware      TEXT,
  backhaul      TEXT,                                        -- wired, wireless_2g, wireless_5g, ...
  parent_mac    TEXT,
  status        TEXT    NOT NULL CHECK (status IN ('online','degraded','offline','unknown')),
  status_reason TEXT,                                        -- e.g. internet_down, backhaul_weak, stale
  signal_level  INTEGER,
  client_count  INTEGER,
  last_seen_at  INTEGER,
  updated_at    INTEGER NOT NULL
);
CREATE TABLE mesh_clients (                                  -- latest client-to-node map
  client_mac       TEXT    PRIMARY KEY,
  node_mac         TEXT    REFERENCES mesh_nodes(node_mac),
  name             TEXT,
  band             TEXT,
  connection_type  TEXT,                                     -- wired, wireless
  steering_enabled INTEGER CHECK (steering_enabled IN (0,1)),
  online           INTEGER NOT NULL CHECK (online IN (0,1)),
  updated_at       INTEGER NOT NULL
);
CREATE INDEX ix_mesh_clients_node ON mesh_clients(node_mac);
CREATE TABLE mesh_node_samples (                             -- mesh PRD section 5
  id            INTEGER PRIMARY KEY,
  sampled_at    INTEGER NOT NULL,
  node_mac      TEXT    NOT NULL,
  status        TEXT    NOT NULL,
  uptime_s      INTEGER,
  client_count  INTEGER,
  backhaul      TEXT,
  signal_level  INTEGER
);
CREATE INDEX ix_mesh_node_samples ON mesh_node_samples(node_mac, sampled_at);
CREATE TABLE deco_client_names (                             -- Deco-side names for name sync (section 5.5)
  client_mac   TEXT    PRIMARY KEY,
  name         TEXT    NOT NULL,
  source       TEXT    NOT NULL CHECK (source IN ('poll','v1_import')),  -- v1_import: v1 deco_name, until the first poll
  observed_at  INTEGER NOT NULL
);

-- ---------- Name sync (FR-22) ----------
CREATE TABLE sync_items (                                    -- one row per Deco client name; rewritten by sync.drift_check
  item_id              TEXT    PRIMARY KEY,                  -- syn_<ulid>
  target               TEXT    NOT NULL CHECK (target IN ('deco')),
  target_ref           TEXT    NOT NULL,                     -- Deco client MAC
  device_id            TEXT    REFERENCES devices(device_id) ON DELETE CASCADE,  -- NULL when unmatched
  match_method         TEXT    NOT NULL CHECK (match_method IN ('mac','none')),
  kind                 TEXT    NOT NULL CHECK (kind IN ('in_sync','name_differs','canonical_missing','unmatched_target')),
  canonical_name       TEXT,                                 -- devices.friendly_name at check time
  target_name          TEXT,
  proposed_action      TEXT    NOT NULL CHECK (proposed_action IN ('sync.homesentinel_name.set','sync.deco_name.set',
                         'none')),
  write_supported      INTEGER NOT NULL CHECK (write_supported IN (0,1)),  -- capability of the proposed action at check time
  status               TEXT    NOT NULL CHECK (status IN ('open','ignored','closed')),  -- in_sync rows are closed
  ignored_names_sha256 TEXT,                                 -- sha256 of canonical and target name when ignored
  first_seen_at        INTEGER NOT NULL,
  last_checked_at      INTEGER NOT NULL,
  closed_at            INTEGER,
  UNIQUE (target, target_ref)
);
CREATE INDEX ix_sync_items_status ON sync_items(target, status);
CREATE INDEX ix_sync_items_device ON sync_items(device_id) WHERE device_id IS NOT NULL;

-- ---------- Router, cellular, speed ----------
CREATE TABLE dhcp_reservations (                             -- last read of the router's uci dhcp hosts
  mac           TEXT    PRIMARY KEY,
  uci_section   TEXT    NOT NULL,
  ip            TEXT    NOT NULL,
  name          TEXT,
  managed_by_hs INTEGER NOT NULL DEFAULT 0 CHECK (managed_by_hs IN (0,1)),  -- section name starts hs_
  observed_at   INTEGER NOT NULL
);

CREATE TABLE router_radio_samples (
  id               INTEGER PRIMARY KEY,
  sampled_at       INTEGER NOT NULL,
  source           TEXT    NOT NULL CHECK (source IN ('poll','speedtest','v1_import')),
  connection_type  TEXT,
  is_5g            INTEGER CHECK (is_5g IN (0,1)),
  band             TEXT,
  ca_bands_json    TEXT,
  ca_count         INTEGER,
  arfcn            INTEGER,
  pci              INTEGER,
  cell_id          TEXT,
  mcc              TEXT,
  mnc              TEXT,
  rsrp_dbm         REAL,
  rsrq_db          REAL,
  sinr_db          REAL,
  rssi_dbm         REAL
);
CREATE INDEX ix_radio_samples_time ON router_radio_samples(sampled_at);

CREATE TABLE speed_tests (
  test_id          TEXT    PRIMARY KEY,                      -- spd_<ulid>; v1 ids kept in v1_test_id
  started_at       INTEGER NOT NULL,
  finished_at      INTEGER,
  trigger          TEXT    NOT NULL CHECK (trigger IN ('schedule','manual','agent','v1_import')),
  status           TEXT    NOT NULL CHECK (status IN ('ok','failed','timeout')),
  download_mbps    REAL,
  upload_mbps      REAL,
  ping_ms          REAL,
  jitter_ms        REAL,
  packet_loss_pct  REAL,
  server_id        TEXT,
  server_name      TEXT,
  server_host      TEXT,
  isp              TEXT,
  external_ip      TEXT,
  bytes_sent       INTEGER,
  bytes_received   INTEGER,
  duration_s       REAL,
  error            TEXT,                                     -- redacted
  radio_sample_id  INTEGER REFERENCES router_radio_samples(id),
  action_id        TEXT,                                     -- set when run by a control action
  v1_test_id       TEXT UNIQUE
);
CREATE INDEX ix_speed_tests_time ON speed_tests(started_at);

-- ---------- Downsampled rollups ----------
CREATE TABLE rollup_radio_hourly (
  hour_at      INTEGER PRIMARY KEY,                          -- start of hour, ms
  n            INTEGER NOT NULL,
  rsrp_avg REAL, rsrp_min REAL, rsrp_max REAL,
  rsrq_avg REAL, rsrq_min REAL, rsrq_max REAL,
  sinr_avg REAL, sinr_min REAL, sinr_max REAL,
  dominant_band TEXT,
  ca_count_avg  REAL,
  cell_changes  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE rollup_radio_daily (                           -- same columns as rollup_radio_hourly, per local day
  day_at       INTEGER PRIMARY KEY,
  n            INTEGER NOT NULL,
  rsrp_avg REAL, rsrp_min REAL, rsrp_max REAL,
  rsrq_avg REAL, rsrq_min REAL, rsrq_max REAL,
  sinr_avg REAL, sinr_min REAL, sinr_max REAL,
  dominant_band TEXT,
  ca_count_avg  REAL,
  cell_changes  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE rollup_mesh_node_hourly (
  hour_at       INTEGER NOT NULL,
  node_mac      TEXT    NOT NULL,
  n             INTEGER NOT NULL,
  online_samples INTEGER NOT NULL,
  client_count_avg REAL,
  signal_level_avg REAL,
  PRIMARY KEY (hour_at, node_mac)
);
CREATE TABLE rollup_speed_daily (
  day_at        INTEGER PRIMARY KEY,                         -- local midnight, ms
  n             INTEGER NOT NULL,
  failures      INTEGER NOT NULL,
  download_avg REAL, download_min REAL, download_max REAL, download_p50 REAL,
  upload_avg   REAL, upload_min   REAL, upload_max   REAL, upload_p50   REAL,
  ping_avg     REAL, jitter_avg   REAL
);
CREATE TABLE rollup_presence_daily (
  day_at          INTEGER NOT NULL,
  device_id       TEXT    NOT NULL,
  present_seconds INTEGER NOT NULL,
  transitions     INTEGER NOT NULL,
  PRIMARY KEY (day_at, device_id)
);

-- ---------- Insights ----------
CREATE TABLE findings (
  finding_id      TEXT    PRIMARY KEY,                       -- fnd_<ulid>
  detector        TEXT    NOT NULL CHECK (detector IN ('speed_regression','signal_degradation',
                    'new_device_burst','flapping_device','integration_error_spike','unusual_absence')),
  rule_version    INTEGER NOT NULL,
  severity        TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
  status          TEXT    NOT NULL CHECK (status IN ('active','cleared')),
  dedupe_key      TEXT    NOT NULL,
  subject_kind    TEXT,
  subject_id      TEXT,
  title           TEXT    NOT NULL,
  summary         TEXT    NOT NULL,                          -- deterministic text from the rule
  window_start_at INTEGER NOT NULL,
  window_end_at   INTEGER NOT NULL,
  metrics_json    TEXT    NOT NULL,
  evidence_json   TEXT    NOT NULL,
  backfilled      INTEGER NOT NULL DEFAULT 0 CHECK (backfilled IN (0,1)),  -- post-import run; never alerted (insights FR-25.18)
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL,
  cleared_at      INTEGER
);
CREATE UNIQUE INDEX ux_findings_active ON findings(dedupe_key) WHERE status = 'active';
CREATE INDEX ix_findings_time ON findings(created_at);

CREATE TABLE model_summaries (
  summary_id     TEXT    PRIMARY KEY,                        -- sum_<ulid>
  kind           TEXT    NOT NULL CHECK (kind IN ('finding_explanation','weekly_summary')),
  subject_id     TEXT,                                       -- finding id, or the ISO week for weekly
  model          TEXT    NOT NULL,
  prompt_sha256  TEXT    NOT NULL,
  inputs_json    TEXT    NOT NULL,                           -- redacted inputs shown beside the output (FR-26)
  output         TEXT,
  status         TEXT    NOT NULL CHECK (status IN ('ok','failed')),
  error_code     TEXT,
  duration_ms    INTEGER,
  created_at     INTEGER NOT NULL
);
CREATE INDEX ix_summaries_kind ON model_summaries(kind, created_at);

CREATE TABLE health_scores_hourly (                         -- events FR-12.7
  hour_at         INTEGER PRIMARY KEY,
  score           REAL,                                      -- NULL when "insufficient data"
  components_json TEXT    NOT NULL,                          -- per component: fraction, inputs, weight, contribution, excluded
  created_at      INTEGER NOT NULL
);

CREATE TABLE notification_log (                              -- events FR-13; never secret text
  id          INTEGER PRIMARY KEY,
  alert_id    TEXT,
  alert_type  TEXT    NOT NULL,
  outcome     TEXT    NOT NULL CHECK (outcome IN ('sent','held','summarized','blocked','failed')),
  at          INTEGER NOT NULL
);
CREATE INDEX ix_notification_log ON notification_log(at);

CREATE TABLE daily_digests (
  day_at        INTEGER PRIMARY KEY,
  health_score  INTEGER NOT NULL CHECK (health_score BETWEEN 0 AND 100),
  components_json TEXT  NOT NULL,
  digest_json   TEXT    NOT NULL,
  created_at    INTEGER NOT NULL
);

-- ---------- Integrations ----------
CREATE TABLE integration_health (
  integration               TEXT    PRIMARY KEY,
  enabled                   INTEGER NOT NULL CHECK (enabled IN (0,1)),
  state                     TEXT    NOT NULL CHECK (state IN ('unknown','ok','degraded','failing','auth_failed','disabled')),
  breaker                   TEXT    NOT NULL CHECK (breaker IN ('closed','open','half_open','locked')),
  open_until_at             INTEGER,
  open_duration_s           INTEGER,
  next_attempt_at           INTEGER,
  consecutive_failures      INTEGER NOT NULL DEFAULT 0,
  consecutive_auth_failures INTEGER NOT NULL DEFAULT 0,
  last_success_at           INTEGER,
  last_failure_at           INTEGER,
  last_error_code           TEXT,
  last_error                TEXT,                            -- redacted
  capabilities_json         TEXT    NOT NULL DEFAULT '[]',
  updated_at                INTEGER NOT NULL
);
CREATE TABLE integration_health_log (
  id           INTEGER PRIMARY KEY,
  integration  TEXT    NOT NULL,
  from_state   TEXT,
  to_state     TEXT    NOT NULL,
  from_breaker TEXT,
  to_breaker   TEXT    NOT NULL,
  reason       TEXT,
  at           INTEGER NOT NULL
);
CREATE INDEX ix_health_log ON integration_health_log(integration, at);

CREATE TABLE adapter_login_attempts (                        -- persisted login budget ledger
  id           INTEGER PRIMARY KEY,
  integration  TEXT    NOT NULL,
  attempted_at INTEGER NOT NULL,
  outcome      TEXT    CHECK (outcome IN ('ok','auth_failed','error'))  -- NULL until the attempt finishes
);
CREATE INDEX ix_login_attempts ON adapter_login_attempts(integration, attempted_at);

-- ---------- Controls and audit ----------
CREATE TABLE control_actions (
  action_id               TEXT    PRIMARY KEY,               -- act_<ulid>
  action                  TEXT    NOT NULL,                  -- catalog name, section 6.9
  class                   TEXT    NOT NULL CHECK (class IN ('safe_write','disruptive','security')),
  target_kind             TEXT    NOT NULL,
  target_id               TEXT    NOT NULL,
  target_label            TEXT    NOT NULL,
  params_json             TEXT    NOT NULL,                  -- never secrets
  impact                  TEXT    NOT NULL,
  origin                  TEXT    NOT NULL CHECK (origin IN ('ui','cli','mcp','system')),
  requested_by            TEXT,                              -- principal that requested (MCP)
  prepared_by             TEXT,
  confirmed_by            TEXT,
  status                  TEXT    NOT NULL CHECK (status IN ('requested','prepared','executing',
                            'verified','unverified','failed','expired','rejected','cancelled')),
  request_reason          TEXT,
  request_expires_at      INTEGER,
  confirmation_hash       TEXT,                              -- sha256 of the confirmation id
  confirmation_expires_at INTEGER,
  idempotency_key         TEXT    UNIQUE,
  requested_at            INTEGER,
  prepared_at             INTEGER,
  confirmed_at            INTEGER,
  completed_at            INTEGER,
  result_json             TEXT,                              -- WriteResult
  error_code              TEXT
);
CREATE INDEX ix_actions_status ON control_actions(status, requested_at);
CREATE INDEX ix_actions_target ON control_actions(target_kind, target_id);
CREATE UNIQUE INDEX ux_actions_confirmation ON control_actions(confirmation_hash)
  WHERE confirmation_hash IS NOT NULL;

CREATE TABLE audit_log (                                     -- append-only, hash chained (FR-30)
  seq          INTEGER PRIMARY KEY,                          -- assigned by the writer, contiguous
  at           INTEGER NOT NULL,
  actor_kind   TEXT    NOT NULL CHECK (actor_kind IN ('owner_ui','owner_cli','agent_mcp','system','migration')),
  actor_id     TEXT    NOT NULL,                             -- overlay login, token id, or 'system'
  category     TEXT    NOT NULL CHECK (category IN ('control','credential','settings','auth','migration','backup','integration')),
  action       TEXT    NOT NULL,
  target       TEXT,
  outcome      TEXT    NOT NULL CHECK (outcome IN ('requested','prepared','confirmed','verified','unverified',
                 'failed','denied','rejected','expired','ok')),
  detail_json  TEXT    NOT NULL,                             -- redacted
  prev_hash    TEXT    NOT NULL,
  hash         TEXT    NOT NULL UNIQUE
);
CREATE INDEX ix_audit_time ON audit_log(at);
CREATE INDEX ix_audit_category ON audit_log(category, at);
CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-- ---------- Settings, secrets, jobs, misc ----------
CREATE TABLE settings (                                      -- runtime overrides of mutable keys only
  key         TEXT    PRIMARY KEY,                           -- dotted key from section 9
  value_json  TEXT    NOT NULL,
  updated_at  INTEGER NOT NULL,
  updated_by  TEXT    NOT NULL
);

CREATE TABLE secret_refs (                                   -- names and fingerprints only (ADR 0003)
  name             TEXT    PRIMARY KEY,                      -- '<integration>/<field>'
  integration      TEXT    NOT NULL,
  field            TEXT    NOT NULL,
  keychain_service TEXT    NOT NULL DEFAULT 'homesentinel-v2',
  username         TEXT,                                     -- non-secret account name or client id
  fingerprint      TEXT,                                     -- 'hmac256:' + 16 hex
  status           TEXT    NOT NULL CHECK (status IN ('present','missing','unverified','verified','failed','dormant')),  -- dormant: kept for a removed or disabled integration
  source           TEXT    NOT NULL CHECK (source IN ('migration','owner','generated')),
  last_set_at      INTEGER,
  last_verified_at INTEGER,
  UNIQUE (integration, field)
);

CREATE TABLE job_runs (
  id          INTEGER PRIMARY KEY,
  job         TEXT    NOT NULL,
  started_at  INTEGER NOT NULL,
  finished_at INTEGER,
  status      TEXT    NOT NULL CHECK (status IN ('running','ok','failed','timeout','skipped_mode','skipped_backoff',
                                                 'skipped_busy','skipped_paused')),
  detail      TEXT
);
CREATE INDEX ix_job_runs ON job_runs(job, started_at);
```

The optional HiBoost integration has its own migration file, `db/migrations/0003_hiboost.sql`, added by M2-07. The table is created whether or not the integration is enabled:

```sql
CREATE TABLE hiboost_samples (                               -- one row per booster and band per poll; NULL means not reported
  id                 INTEGER PRIMARY KEY,
  sampled_at         INTEGER NOT NULL,
  source             TEXT    NOT NULL CHECK (source IN ('poll','v1_import')),
  booster_id         TEXT    NOT NULL,                       -- vendor device id
  band               TEXT    NOT NULL,
  booster_status     TEXT,                                   -- as the vendor reports it; NULL for v1 rows
  output_power_dl_dbm REAL,
  output_power_ul_dbm REAL,
  gain_dl_db         REAL,
  gain_ul_db         REAL,
  mgc_dl_db          REAL,                                   -- manual gain attenuation, read only
  mgc_ul_db          REAL,
  rf_switch          TEXT,                                   -- as the vendor reports it
  rf_status          TEXT,
  iso_dl_db          REAL,                                   -- isolation
  iso_ul_db          REAL,
  overload_dl        TEXT,
  overload_ul        TEXT,
  temperature        REAL,                                   -- unit as the vendor reports it (Appendix A item 14)
  v1_id              INTEGER UNIQUE                          -- v1 row id, import idempotency key; NULL for polled rows
);
CREATE INDEX ix_hiboost_samples_time ON hiboost_samples(sampled_at);
CREATE INDEX ix_hiboost_samples_band ON hiboost_samples(booster_id, band, sampled_at);
```

Device types: the setting `presence.device_types` (extendable, never shortened while a device uses a type; presence FR-4.1). Its default (`domain/registry.py` `DEFAULT_DEVICE_TYPES`): `unknown`, `phone`, `tablet`, `computer`, `tv`, `streaming`, `speaker`, `camera`, `doorbell`, `light`, `plug`, `switch`, `thermostat`, `lock`, `appliance`, `printer`, `console`, `wearable`, `network`, `iot`, `other`.

### 5.3 Write rules that the DDL does not express

- **New MAC.** A MAC not in `device_macs` creates a `devices` row (`origin = 'router'` or `'arp'`), a `device_macs` row with `device_id = original_device_id`, a `presence_state` row, event `device.discovered`, and (unless `presence.new_device_alert = false`) alert `new_device`.
- **IP stint.** If a device's observed IP equals the latest `device_ip_history` row for that MAC, update `last_seen_at`; otherwise insert a new row, set `devices.current_ip`, and emit `device.ip_changed`.
- **Merge.** `merge(survivor, other)`: moves every `device_macs` row of `other` to `survivor` (keeping `original_device_id`), sets `other.merged_into = survivor`, fills survivor's empty metadata fields from `other`, moves tags and group memberships (union), inserts `device_merges`, emits `device.merged`. Unmerge reverses using `original_device_id` and sets `undone_at`.
- **Suggestions.** Deco names and hostnames become `device_suggestions`; accepting one writes the field and marks other pending suggestions for the same field `superseded`. An always-on device inferred by insights (at least `insights.always_on_presence_pct` of the last 14 days) becomes a suggestion with `field = 'always_on'`, `source = 'inferred'`; it never sets the flag on its own.
- **Field history.** Every change to a device's metadata fields or flags inserts a `device_field_history` row in the same writer op (presence FR-4.6).
- **Merge suggestions.** The registry inserts a `merge_suggestions` row (and emits `device.merge_suggested`) when a randomized MAC appears and another device matches on DHCP client id or exact hostname, or on the same Deco name with a disjoint presence timeline. A dismissed pair is suggested again only when evidence of a kind not in `dismissed_kinds_json` appears (presence FR-3.5).
- **Unmatched MACs.** A MAC seen only in Deco data upserts `unmatched_observations` and never creates a device (presence FR-2.2).
- **Name sync** rules are in section 5.5.
- **Display name** (presence FR-4.5): `friendly_name`, else the newest pending or accepted Deco name suggestion, else `hostname`, else `vendor` plus the last three MAC octets. Computed at read time; nothing is stored.
- **Alert dedupe and reopen.** Raising an alert whose `dedupe_key` matches an active alert increments `occurrences` and `last_raised_at` instead of inserting. If no active alert matches but the most recent closed alert (`dismissed` or `resolved`) with that key closed within `alerts.reopen_window_s` (3600), that row returns to `open`, `occurrences` increments, `seen_at` is cleared, and an `alert_transitions` row with actor `system` is written (events FR-10.3).
- **Offline alerts** (events FR-10.2, FR-10.7, FR-10.9). `alerts.maintain` raises `device_offline` for a device that is watched (its own `watched` flag, or membership of a group with `watched = 1`) and absent longer than its threshold: the device's `offline_alert_after_s`, else the smallest threshold among its watched groups, else `presence.offline_alert_after_s` (900). State `unknown` and location `away` never count as absent. A device with an active `flapping_device` finding gets no offline alert, and its `device.present` and `device.absent` events carry `suppressed = true`. Transitions marked `resync` open no alert except `new_device`.

### 5.4 Retention and downsampling

`retention.daily` applies these rules (all keys under `retention.` in section 9). The component PRDs own the values; conflicts between them are resolved as below. Deletes run in batches of 5000 rows per writer op. Rollups are computed by `rollup.hourly` before raw rows age out; retention never deletes raw rows whose hour has not been rolled up. `db/retention.py` exposes `rollup_range(kind, start_at, end_at)`, which recomputes one kind of rollup for a range; `rollup.hourly` and the v1 importer (migration spec 4.8) both use it.

Dry run (platform FR-34.4): the first run after a v1 import (marker setting `retention.dry_run_pending`, set by the importer) and any run that would delete more than 10 percent of a table's rows only record the would-delete counts in `job_runs.detail` and emit `retention.dry_run`. Deletes then wait for `hs retention run --confirm` (disruptive class, PIN), which clears the marker. `hs retention status` lists the effective policy per table and `hs retention run --dry-run` reports what a run would delete; `GET /retention` returns the same data.

| Table | Raw retention (default) | Downsampled into | Rollup retention |
|---|---|---|---|
| `presence_observations` | `presence_observations_days` = 30 | `rollup_presence_daily` (from `presence_state` transitions) | `presence_rollup_days` = 730 |
| `presence_cycles` | `presence_cycles_days` = 30 (observations reference their cycle) | none | n/a |
| `unmatched_observations` | `unmatched_days` = 30 after `last_seen_at` | none | n/a |
| `events` | `events_days` = 730; data event types (`presence.cycle_completed`, `speedtest.completed`, `cellular.updated`, `mesh.updated`, `device.updated`, `sync.checked`, `retention.completed`) `data_events_days` = 7; per-type overrides in `retention.event_type_days` (a map of type to days) | none | n/a |
| `alerts` (dismissed or resolved) and `alert_transitions` | `closed_alerts_days` = 730; open, acknowledged and snoozed alerts are kept | none | n/a |
| `device_ip_history` | kept, at most 500 rows per device; older rows collapse into one summary row (presence section 5) | none | n/a |
| `device_field_history`, `merge_suggestions` | kept while the device exists | none | n/a |
| `router_radio_samples` | `radio_raw_days` = 30 (rows linked from `speed_tests` are kept as long as the test) | `rollup_radio_hourly`, then `rollup_radio_daily` | hourly `radio_rollup_days` = 730; daily kept |
| `speed_tests` | `speed_tests_days` = 730 | `rollup_speed_daily` | kept |
| `mesh_node_samples` | `mesh_samples_days` = 30 | `rollup_mesh_node_hourly` | `mesh_rollup_days` = 365 |
| `findings` | `findings_days` = 730 | none | n/a |
| `model_summaries` | `summaries_days` = 365 | none | n/a |
| `health_scores_hourly` | `health_scores_days` = 400 | none | n/a |
| `daily_digests` | `digests_days` = 400 | none | n/a |
| `notification_log` | `notification_log_days` = 30 | none | n/a |
| `integration_health_log` | `health_log_days` = 90 | none | n/a |
| `adapter_login_attempts` | `login_attempts_days` = 30 (longer than any budget window; mesh PRD section 5) | none | n/a |
| `job_runs` | `job_runs_days` = 90 | none | n/a |
| `hiboost_samples` | `integrations.hiboost.history_days` = 365 (applies whether or not the integration is enabled) | none | n/a |
| `sync_items` | rows with `status = 'closed'` for `sync_closed_days` = 30 after `closed_at` (a closed row is recreated at the next check while the pair still exists); open and ignored rows are kept | none | n/a |
| `deco_client_names` | `deco_names_days` = 365 after `observed_at` | none | n/a |
| `control_actions` | kept (small) | none | n/a |
| `audit_log` | kept; never deleted (triggers enforce) | none | n/a |
| backups | `backup.keep_daily` = 7, `backup.keep_weekly` = 4 and `backup.keep_monthly` = 6 files (platform FR-33.2) | n/a | n/a |

Import note for the migration spec: v1 speed tests with cellular columns produce one `router_radio_samples` row each with `source = 'v1_import'` (v1 migrations 012 and 013). v1 `hiboost_history` is loaded into `hiboost_samples` when `integrations.hiboost.enabled` is true and goes to an archive file otherwise (section 4.11, migration spec 4.4).

### 5.5 Name sync (FR-22)

`domain/sync.py` compares the canonical name of each device (`devices.friendly_name`, presence FR-4.3) with its name on the Deco mesh and records the result in `sync_items`. It reads stored data only and never calls an adapter, so viewing or checking sync costs no login or request budget.

- **Items.** One item per `deco_client_names` row. Match: the device whose `device_macs` row holds `client_mac` (`match_method = 'mac'`); otherwise `unmatched_target` (the MAC is also an `unmatched_observations` row). In shadow mode the rows come from the v1 import (`source = 'v1_import'`, v1 `deco_name`) until the first Deco poll after cutover; `GET /sync` reports the source and its age.
- **Comparison.** Names are compared after Unicode NFC, trimming and collapsing inner whitespace, case-sensitively. Kinds: `in_sync` (equal), `name_differs` (both set, different), `canonical_missing` (no friendly name, target name set), `unmatched_target`.
- **Proposal.** `canonical_missing`: `sync.homesentinel_name.set` (adopt the target name). `name_differs`: `sync.deco_name.set`; `write_supported` records whether its capability `mesh.client_name.write` is supported. When it is not, the item is report-only: `GET /sync/items/{item_id}` returns `instructions` for renaming in the Deco app, and prepare returns 409 `capability_unsupported`. The owner may always choose `sync.homesentinel_name.set` instead (adopt the target name). `unmatched_target`: `none`.
- **Status.** Drift rows are `open` until they become `in_sync` (then `closed`, `closed_at` set) or the owner ignores them (`ignored`, with `ignored_names_sha256`); a later check reopens an ignored row when either name changes.
- **Check.** `sync.drift_check` recomputes every item, upserts `sync_items`, emits `sync.checked`, and, when there are open items that were not open before and `sync.alert_on_new_drift` is true, emits `sync.drift_detected` and raises alert `sync_drift` (severity `info`, dedupe key `sync_drift:deco`, resolved when no item is open).
- **Auto-apply** (off by default). For each target in `sync.auto_apply_targets`, after the check, at most `sync.max_applies_per_run` open items whose proposed action belongs to that target and has `write_supported = 1` are prepared and confirmed by principal `system` (section 6.6). For `homesentinel`, only `canonical_missing` items qualify, so a friendly name is never overwritten automatically. Otherwise nothing is renamed without the owner's confirmation.
- **Budgets and the parallel run.** Deco applies run one at a time (mesh FR-16.7), through `AdapterRunner` and the Deco login and request budgets; an apply refused by a budget leaves the item open for the next check. Deco applies are external writes and are refused in shadow mode (`409 shadow_mode`); `sync.homesentinel_name.set` is local and allowed.

## 6. API

### 6.1 Conventions

- Base path `/api/v1`. JSON request and response bodies (`application/json; charset=utf-8`), except SSE (`text/event-stream`) and exports (CSV or JSON files).
- Every response carries `X-Request-Id: req_<ulid>` and `Cache-Control: no-store`.
- `PATCH` semantics: an omitted field is unchanged; `null` clears a nullable field.
- `{device_id}` path parameters accept a device id only. A merged device id resolves to the survivor and the response includes `"resolved_from": "<id>"`. The CLI resolves MACs, IPs and names to ids before calling.
- Time-range parameters: `since`, `until` (RFC 3339), and `resolution` = `raw`, `hourly`, `daily` or `auto` (auto picks raw for ranges up to 48 h, hourly up to 60 days, daily beyond).
- Shared shapes used below: `Device`, `Alert`, `Event` (section 7.1 envelope), `Health` (section 4.1 rendered as JSON), `Action` (a `control_actions` row rendered as JSON without `confirmation_hash`), `Page<T>`.

### 6.2 Error envelope

```json
{"error": {"code": "not_found", "message": "Device not found", "details": {}, "request_id": "req_01J..."}}
```

| HTTP | Codes |
|---|---|
| 400 | `invalid_request` |
| 401 | `unauthenticated` |
| 403 | `forbidden`, `scope_denied`, `origin_rejected`, `csrf_required`, `pin_invalid`, `surface_not_allowed` |
| 404 | `not_found` |
| 409 | `conflict`, `shadow_mode`, `capability_unsupported`, `integration_disabled`, `integration_locked`, `confirmation_used`, `invalid_state` |
| 410 | `confirmation_expired`, `request_expired` |
| 412 | `pin_required`, `pin_not_set` |
| 422 | `validation_failed` (with `details.fields`) |
| 423 | `pin_locked` |
| 429 | `rate_limited`, `budget_exceeded` |
| 500 | `internal` |
| 502 | `adapter_error` (with `details.integration`, `details.adapter_code`) |
| 503 | `starting`, `stopping`, `writer_busy` |
| 504 | `adapter_timeout` |

A wrong method on an existing path gets 404 `not_found`, like an unknown path. Messages and details pass through the redactor. Stack traces never appear in responses.

### 6.3 Pagination

Cursor based. Query: `limit` (default 50, max 500; `/devices` max 1000) and `cursor` (opaque base64url of the last row's sort key and id). Response:

```json
{"items": [], "next_cursor": "eyJrIjoxNz...", "total": 32}
```

`total` is present only on `/devices`, `/alerts` and `/actions`. A changed sort or filter with an old cursor returns 400 `invalid_request`.

### 6.4 Authentication and principals

| Principal | Credential | Accepted on | Scope |
|---|---|---|---|
| `owner_ui` | `Tailscale-User-Login` header whose value is in `auth.overlay_allowed_logins`, on a connection whose peer is the Tailscale daemon | proxy listener only | everything; disruptive and security confirms need the PIN, and security confirms also the typed target (ADR 0007) |
| `owner_cli` | `Authorization: Bearer <platform/cli_token>` | local listener only | everything; disruptive and security confirms need the PIN typed at an interactive prompt, and security confirms also the typed target |
| `agent_mcp` | `Authorization: Bearer <platform/mcp_token>` | local listener only | `GET` endpoints, `POST /actions/requests`, `POST /actions/{id}/cancel` (own requests), `POST /devices/{id}/suggestions`; nothing else (403 `scope_denied`) |
| anonymous | none | local listener only | `GET /api/v1/healthz` only |

Listener rules (the "proxy marker" is the listener a connection arrives on):

- **Proxy listener** (ADR 0007). The Unix socket `$HS_HOME/run/proxy.sock` (mode 0600, in the 0700 `run/` directory) when `server.proxy_listener = "unix"`, the default; TCP `127.0.0.1:<server.proxy_port>` (8766) when it is `"tcp"`. `hs service install` probes whether the installed Tailscale accepts a Unix socket target and writes `"tcp"` when it does not. Only `tailscale serve` connects here: `tailscale serve --bg --https=443 unix:<socket path>` or `http://127.0.0.1:8766`.
- **Peer verification** (`runtime/peer.py`), once per connection, before any header is read. For the Unix socket the server reads the peer PID with `getsockopt(LOCAL_PEERPID)`; for TCP it finds the process that owns the peer's source port on `127.0.0.1` (the macOS `proc_pidinfo` socket list, falling back to `lsof -nP -iTCP@127.0.0.1:<peer port>`). It then requires the process's executable path to equal `auth.proxy_peer_path` and its code signature to be valid for the Apple team identifier `auth.proxy_peer_team_id`. `hs service install` resolves both from the running Tailscale daemon and writes them (mutability `command`). If verification fails, every `Tailscale-User-*` header is ignored, the request is unauthenticated (401), and the event is audited (category `auth`, at most once per minute per reason). On Linux CI and in the e2e harness the check is replaced by a test hook that names the allowed peer PID, the environment variable `HS_FAKE_PEER_PID`; the hook is honored only in fake mode (`runtime.adapters = "fake"`, which refuses the default `HS_HOME`, section 4.6), so a service running with real adapters never accepts it.
- Identity comes only from `Tailscale-User-Login` on a verified connection; requests without it (for example from tagged nodes) get 401, logins not in the allowlist get 403. Bearer tokens are rejected here (401) so a token can never be used from the overlay.
- **Local listener** (`127.0.0.1:8765`). Bearer tokens only. Any `Tailscale-User-*` header is ignored for authentication, logged as `auth.header_spoof`, and raises alert `header_spoof` (at most once per hour).
- **Host check.** Local listener: `Host` must be `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding defense). Proxy listener: `Host` must be `auth.overlay_hostname`, `127.0.0.1:<proxy_port>` or `localhost:<proxy_port>`. Any other value gets 403 `forbidden`.
- **Rate limit.** Authentication failures are limited to `auth.failure_rate_per_min` (10) per source; further attempts in that minute get 429 `rate_limited` without evaluation and are audited once (platform FR-28.6). A source is a listener and a peer process, and on a verified proxy connection also the overlay login: one daemon carries every overlay user, and a refused user must not lock the owner out. The audit log gets at most one entry per minute, listener and reason, whatever the number of processes; on the local listener the first `auth.failure_rate_per_min` authentication failures of a minute are also audited one by one.
- **Residual risk.** A process running as root is outside this boundary; a same-user process cannot pass peer verification, because it is not the signed Tailscale daemon. Same-user processes can still use the CLI token for reads and safe writes, but cannot confirm a disruptive or security action without the PIN (section 6.6). `hs doctor` warns if other interactive user accounts exist.

Browser protections on the proxy listener (section 8.3 gives the rationale):

- For `POST`, `PUT`, `PATCH`, `DELETE`: `Origin` must equal `https://<auth.overlay_hostname>` or one of `auth.extra_allowed_origins` (403 `origin_rejected`); header `X-HS-CSRF: 1` is required (403 `csrf_required`); a body must be `application/json`.
- Requests with `Sec-Fetch-Site: cross-site` are rejected on every method, including SSE.
- No CORS headers are ever sent; `OPTIONS` returns 403.

Tokens: `hs_cli_` or `hs_mcp_` followed by 43 base64url characters (32 random bytes), stored in the Keychain (section 8.4). The server reads both at startup and compares with `hmac.compare_digest`. The token id used as `actor_id` is `cli:<first 8 hex of sha256(token)>` or `mcp:<...>`. `hs token rotate --scope cli|mcp` replaces a token and the running service reloads it on `SIGHUP` (section 8.2).

### 6.5 Endpoints

Scope column: `R` = any authenticated principal including `agent_mcp`; `O` = owner principals only (`owner_ui`, `owner_cli`); `O+PIN` = owner with PIN; `O+PIN+step-up` = owner with PIN and the typed target (ADR 0007).

**System**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/healthz` | none | `{"ok": true}` | anonymous, local listener |
| GET | `/status` | none | `Status` (below) | R |
| GET | `/version` | none | `{version, schema_version, git_sha, python, ui_build}` | R |

`Status`:

```json
{
  "service": {"state": "running", "version": "2.0.0", "mode": "shadow", "started_at": "...", "uptime_s": 3600, "schema_version": 1},
  "presence": {"location": "home", "source": "router", "last_cycle_at": "...", "last_cycle_ms": 1840,
               "present": 20, "absent": 10, "unknown": 2},
  "integrations": [{"name": "router", "enabled": true, "state": "ok", "breaker": "closed", "last_success_at": "..."}],
  "alerts": {"open": 3, "unseen": 1},
  "actions": {"pending_requests": 0},
  "jobs": [{"job": "presence.cycle", "last_status": "ok", "last_run_at": "...", "next_run_at": "..."}],
  "health_score": {"score": 87, "computed_at": "..."},
  "database": {"size_bytes": 10485760, "writer_queue_depth": 0, "last_backup_at": "...", "last_integrity": "ok"}
}
```

A part that is not built yet, or has no data yet, is `null`.

**Devices and suggestions**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/devices` | `q`, `state`, `type`, `tag` (`kind:value`), `group`, `vendor`, `random` (bool), `watched`, `always_on`, `named` (bool), `source`, `mesh_node`, `ip` (current or historical), `seen_since`, `include_merged` (false), `sort` (`name`, `last_seen`, `first_seen`, `ip`, `state`), `order`, `limit`, `cursor` | `Page<Device>` | R |
| GET | `/devices/{device_id}` | none | `DeviceDetail` = `Device` plus `macs`, `ip_history` (latest 20), `correlations`, `suggestions` (pending), `recent_events` (20), `merged_ids` | R |
| PATCH | `/devices/{device_id}` | any of `friendly_name`, `device_type`, `notes`, `pinned_mesh_node_mac`, `offline_alert_after_s`, `watched`, `always_on`, `roams`, `is_infrastructure` | `Device` | O |
| GET | `/devices/{device_id}/field-history` | `limit`, `cursor` | `Page<{field, old_value, new_value, actor, source, at}>` | R |
| DELETE | `/devices/{device_id}` | none; allowed only when absent for more than 24 h | 204 | O |
| PUT | `/devices/{device_id}/tags` | `{"owner": [], "room": [], "tag": []}` | `Device` | O |
| GET | `/devices/{device_id}/presence` | `days` (1 to 90, default 7) | `{intervals: [{state, from, to}], uptime_pct, transitions}` | R |
| GET | `/devices/{device_id}/ip-history` | `limit`, `cursor` | `Page<{ip, mac, first_seen_at, last_seen_at, source}>` | R |
| GET | `/devices/{device_id}/events` | `type`, `limit`, `cursor` | `Page<Event>` | R |
| POST | `/devices/{device_id}/merge` | `{other_device_id, reason?}` | `Device` (survivor) | O |
| POST | `/devices/{device_id}/unmerge` | `{mac}` | `{survivor: Device, restored: Device}` | O |
| GET | `/devices/{device_id}/suggestions` | `status` | `{items: [Suggestion]}` | R |
| POST | `/devices/{device_id}/suggestions` | `{field, value, note?}`; the stored source is always `agent` (owner principals edit fields directly with `PATCH`) | `Suggestion` | R |
| POST | `/suggestions/{suggestion_id}/accept` | none | `Suggestion` | O |
| POST | `/suggestions/{suggestion_id}/reject` | none | `Suggestion` | O |
| POST | `/devices/scan` | none; at most one per 15 s; also runs while paused | 202 `{cycle_id}` | O |
| GET | `/merge-suggestions` | `status` (default `pending`) | `{items: [MergeSuggestion]}` | R |
| POST | `/merge-suggestions/{merge_suggestion_id}/dismiss` | none | `MergeSuggestion` | O |

`Device`:

```json
{
  "device_id": "dev_01J...", "primary_mac": "aa:bb:cc:dd:ee:ff", "mac_is_random": false,
  "display_name": "Kitchen speaker", "friendly_name": "Kitchen speaker", "hostname": "speaker-1",
  "vendor": "Example Audio Inc.", "device_type": "speaker", "notes": "",
  "current_ip": "192.0.2.50",
  "presence": {"state": "present", "since": "...", "last_present_at": "...", "source": "router_neigh"},
  "first_seen_at": "...", "last_seen_at": "...",
  "mesh": {"actual_node_mac": "11:22:33:44:55:66", "node_name": "Office", "pinned_node_mac": null,
           "pin_mode": "intent_only", "pin_match": "unknown"},
  "tags": {"owner": [], "room": ["kitchen"], "tag": []},
  "groups": [{"group_id": "grp_...", "name": "Speakers"}],
  "reservation": {"ip": "192.0.2.50", "managed_by_hs": true},
  "pending_suggestions": 1,
  "offline_alert_after_s": null, "watched": false, "always_on": false, "roams": false, "is_infrastructure": false
}
```

`display_name` follows the rule in section 5.3. `mesh.pin_mode` is `intent_only` or `applied_verified`; `applied_verified` needs a future `mesh.client_pin.set` action, which v2.0 does not have, so v2.0 always reports `intent_only`. `mesh.pin_match` is `match`, `mismatch` or `unknown` (no current node data, for example the device is absent or Deco is disabled in shadow mode); it is `null` when no pin is set (mesh FR-14.7).

**Groups**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/groups` | none | `{items: [{group_id, name, color, description, member_count}]}` | R |
| POST | `/groups` | `{name, color?, description?}` | `Group` | O |
| GET | `/groups/{group_id}` | none | `Group` plus `members: [Device]` | R |
| PATCH | `/groups/{group_id}` | `{name?, color?, description?, watched?, offline_alert_after_s?}` | `Group` | O |
| DELETE | `/groups/{group_id}` | none | 204 | O |
| PUT | `/groups/{group_id}/members` | `{device_ids: []}` | `Group` | O |
| POST | `/groups/{group_id}/members` | `{device_id}` | 204 | O |
| DELETE | `/groups/{group_id}/members/{device_id}` | none | 204 | O |

**Presence, events, alerts, digest**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/presence` | none | `{location, source, mode, paused, last_cycle, present, absent, unknown, router_mac: {confirmed, pending}}` | R |
| POST | `/presence/pause` | none | `{paused: true}`; audited | O |
| POST | `/presence/resume` | none | `{paused: false}`; audited | O |
| POST | `/presence/router-mac/confirm` | `{mac}` (must equal the pending value) | `{router_mac}`; writes `presence.router_mac`; audited | O |
| GET | `/presence/unmatched` | `source`, `limit`, `cursor` | `Page<{mac, source, name, last_ip, first_seen_at, last_seen_at}>` | R |
| GET | `/presence/cycles` | `limit`, `cursor` | `Page<PresenceCycle>` | R |
| GET | `/events` | `type` (exact or prefix such as `device.*`), `device_id`, `subject_kind`, `subject_id`, `since`, `until`, `after_id`, `limit`, `cursor` | `Page<Event>` | R |
| GET | `/events/stream` | header `Last-Event-ID` or query `last_event_id` | SSE (section 6.7) | R |
| GET | `/alerts` | `status` (default `open,acknowledged,snoozed`), `type`, `device_id`, `limit`, `cursor` | `Page<Alert>` | R |
| GET | `/alerts/summary` | none | `{open, acknowledged, snoozed, unseen}` | R |
| GET | `/alerts/{alert_id}` | none | `Alert` plus `transitions` | R |
| POST | `/alerts/{alert_id}/ack` | `{note?}` | `Alert` | O |
| POST | `/alerts/{alert_id}/snooze` | `{duration_s}` or `{until}` (max 30 days) | `Alert` | O |
| POST | `/alerts/{alert_id}/dismiss` | `{note?}` | `Alert` | O |
| POST | `/alerts/{alert_id}/reopen` | none | `Alert` | O |
| POST | `/alerts/seen` | `{alert_ids: []}` or `{all: true}` | `{updated}` | O |
| GET | `/digest/daily` | `date` (YYYY-MM-DD, default today) | `Digest` | R |
| GET | `/health-score` | none | `{score, formula_version, components: [{name, weight, value, score}], computed_at}` | R |

**Mesh, cellular, speed**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/mesh/nodes` | none | `{items: [MeshNode], updated_at}` | R |
| GET | `/mesh/clients` | `node_mac` | `{items: [MeshClient], method: "client_list"\|"per_node", updated_at}` | R |
| GET | `/mesh/topology` | none | `{nodes: [{id, kind: "gateway"\|"node"\|"client", label, status, device_id?}], edges: [{source, target, kind: "backhaul"\|"client", band?}], updated_at}` | R |
| GET | `/cellular` | none | `{gateway: {model, firmware, uptime_s, connection_type}, radio: RadioSample, updated_at}` | R |
| GET | `/cellular/radio` | `since`, `until`, `resolution` | `{resolution, items: [RadioSample or RadioHour]}` | R |
| GET | `/router/reservations` | none | `{items: [{mac, ip, name, uci_section, managed_by_hs, device_id?}], observed_at}` | R |
| GET | `/speedtests` | `since`, `until`, `status`, `limit`, `cursor` | `Page<SpeedTest>` | R |
| GET | `/speedtests/latest` | none | `SpeedTest` plus `delta: {download_mbps, upload_mbps, ping_ms}` vs the previous ok test | R |
| GET | `/speedtests/profile` | `days` (default 14) | `{hours: [{hour, n, download_avg, upload_avg, ping_avg}]}` | R |
| GET | `/speedtests/correlation` | `days` (default 30) | `{pairs: [{test_id, download_mbps, upload_mbps, rsrp_dbm, sinr_db, band, ca_count}], spearman: {download_rsrp, download_sinr, upload_rsrp, upload_sinr, download_ca_count}, n}`; `spearman` is `null` with `reason: "not_enough_data"` when `n` < 30 (cellular FR-19.9) | R |
| GET | `/speedtests/schedule` | none | `{enabled, interval_s, quiet_hours, last_run_at, next_run_at, monthly_bytes_estimate}` | R |

**HiBoost (optional)**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/hiboost` | none | `{boosters: [{booster_id, bands: [HiboostSample]}], updated_at}` (the latest sample per booster and band); 409 `integration_disabled` while the integration is off | R |
| GET | `/hiboost/history` | `booster_id`, `band`, `since`, `until`, `limit`, `cursor` | `Page<HiboostSample>` (a `hiboost_samples` row rendered as JSON); 409 `integration_disabled` while the integration is off | R |

**Name sync**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/sync` | none | `{checked_at, next_check_at, targets: [{target, matched, in_sync, open, ignored, unmatched, write_supported, write_reason, auto_apply, source, source_age_s}]}`; `target` is `homesentinel` or `deco` | R |
| GET | `/sync/items` | `target`, `kind`, `status` (default `open`), `device_id`, `limit`, `cursor` | `Page<SyncItem>` (a `sync_items` row rendered as JSON) | R |
| GET | `/sync/items/{item_id}` | none | `SyncItem` plus `instructions` (steps for the Deco app when the item is report-only) and `actions` (the catalog actions that apply to it) | R |
| POST | `/sync/check` | none; at most one per 60 s | 202 `{job_run_id}`; runs `sync.drift_check` (stored data only) | O |
| POST | `/sync/items/{item_id}/ignore` | `{note?}` | `SyncItem` (`ignored`); audited | O |
| POST | `/sync/items/{item_id}/unignore` | none | `SyncItem` (`open`); audited | O |

Applying a name goes through actions (`sync.homesentinel_name.set`, `sync.deco_name.set`, section 6.9); `hs sync apply` wraps prepare and confirm.

**Insights**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/findings` | `status`, `detector`, `limit`, `cursor` | `Page<Finding>` | R |
| GET | `/findings/{finding_id}` | none | `Finding` plus `explanations: [Summary]` | R |
| POST | `/findings/{finding_id}/explain` | none | 202 `{summary_id}`; 409 `capability_unsupported` if Ollama is disabled | O |
| GET | `/summaries` | `kind`, `limit`, `cursor` | `Page<Summary>` | R |
| GET | `/summaries/{summary_id}` | none | `Summary` (inputs and output) | R |
| POST | `/summaries/weekly` | none | 202 `{summary_id}` | O |

**Integrations, settings, secrets**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/integrations` | none | `{items: [Health plus budgets {login: {used, limit}, request: {used, limit}} and capabilities]}` | R |
| GET | `/integrations/{name}` | none | the same plus `health_log` (latest 50) | R |
| POST | `/integrations/{name}/test` | none | `Health`; performs `probe()` and, if needed, one login within budget; allowed while the integration is disabled (the supervised Deco verification in shadow mode uses this); for `router` it exercises SSH and, when a JSON-RPC read is in use, one JSON-RPC session; a success sets that integration's `secret_refs` rows to `verified` with `last_verified_at`, a failure to `failed` (migration spec 6.1); refused with 404 for `alarmcom`, which has no adapter, and for `hiboost` with 409 `integration_disabled` while it is off and 409 `shadow_mode` in shadow mode | O |
| POST | `/integrations/{name}/reset` | none | `Health`; closes an `open` or `locked` breaker; audited | O |
| PUT | `/integrations/{name}/enabled` | `{enabled}` | `Health`; audited; 409 `shadow_mode` for `deco` in shadow mode; for `hiboost` it writes `integrations.hiboost.enabled` (section 4.11) | O |
| GET | `/settings` | none | `{items: [{key, value, default, source: "default"\|"file"\|"db"\|"env", mutability, type, description}]}`; `default` is `null` for the required keys of section 9.1 | R |
| PATCH | `/settings` | `{values: {"<key>": <value>}}`; keys with mutability `api` only | the changed items; audited | O |
| DELETE | `/settings/{key}` | none; removes the database override | the item | O |
| GET | `/secrets` | none | `{items: [{name, integration, field, status, fingerprint, username, source, last_set_at, last_verified_at}]}` | O |
| PUT | `/secrets/{integration}/{field}` | `{value, username?, pin, typed_target}` (`typed_target` must equal `<integration>/<field>`) | the item (never the value); audited `credential`; resets that integration's breaker; security class (ADR 0007); a dormant item stays `dormant` | O+PIN+step-up |
| POST | `/secrets/verify` | `{integration?}` | `{items: [{integration, ok, health}]}`; runs the check of `POST /integrations/{name}/test`: with a name it gives the same refusals, without one it covers only enabled integrations that the check does not refuse, so in shadow mode it contacts neither the Deco nor HiBoost | O |

`agent_mcp` cannot read `/secrets` (names are low risk, but agents have no need for them).

**Actions, audit, export, backups**

| Method | Path | Request | Response | Scope |
|---|---|---|---|---|
| GET | `/actions/catalog` | none | `{items: [{action, class, target_kind, params_schema, description, available, reason}]}`; security class omitted for `agent_mcp` | R |
| POST | `/actions/prepare` | `{action, target_id, params, request_action_id?, idempotency_key?}` | `Prepared` (section 6.6) | O |
| POST | `/actions/confirm` | `{confirmation_id, pin?, typed_target?, wait_s?}` (`wait_s` 0 to 30) | `Action` | O (PIN and step-up per class) |
| POST | `/actions/requests` | `{action, target_id, params, reason}` | `Action` with `status = "requested"` | R |
| GET | `/actions` | `status`, `origin`, `action`, `limit`, `cursor` | `Page<Action>` | R |
| GET | `/actions/{action_id}` | none | `Action` | R |
| POST | `/actions/{action_id}/reject` | `{note?}` | `Action` | O |
| POST | `/actions/{action_id}/cancel` | none | `Action`; requester (own) or owner, only while `requested` or `prepared` | R |
| GET | `/audit` | `category`, `actor_kind`, `since`, `until`, `limit`, `cursor` | `Page<AuditEntry>` | R |
| GET | `/audit/verify` | `from_seq` | `{ok, checked, head_seq, head_hash, first_bad_seq}` | R |
| POST | `/audit/cli-events` | `{event, scope?}` | `{seq}`; see below | `owner_cli` only, local listener |
| GET | `/retention` | none | `{policies: [{table, raw_days, rollups}], last_run, dry_run_pending, would_delete}` | R |
| GET | `/export/devices` | `format` (`json`, `csv`) | file | O |
| GET | `/export/ip-history` | `format` | file | O |
| GET | `/export/presence` | `days`, `format` | file | O |
| GET | `/export/speedtests` | `since`, `until`, `format` | file | O |
| GET | `/export/events` | `since`, `until`, `format` | file | O |
| GET | `/backups` | none | `{items: [{file, created_at, size_bytes, sha256, schema_version, verified}]}` | O |
| POST | `/backups` | none | 202 `{job_run_id}` | O |

`AuditEntry` is `{seq, at, actor_kind, actor_id, category, action, target, outcome, detail, prev_hash, hash}`; `GET /audit` lists the latest first.

`POST /audit/cli-events` exists because some CLI commands check the PIN or rotate a token themselves, and only the service writes to the database (ADR 0006). `event` is one of this closed list; `scope` (`cli` or `mcp`) is required for `token_rotated`, becomes the entry's `target`, and is refused for every other event. Any other field is refused (422). The server sets the actor (`owner_cli`, the id of the token sent) and the time. `agent_mcp` gets 403 `scope_denied` and `owner_ui` gets 403 `forbidden`; both refusals are audited like every other one (section 8.6).

| `event` | `category` | `action` | `outcome` |
|---|---|---|---|
| `pin_failed` | `auth` | `pin.failed` | `denied` |
| `pin_set`, `pin_changed` | `credential` | `pin.set`, `pin.changed` | `ok` |
| `token_rotated` | `credential` | `token.rotated` | `ok` |
| `service_installed`, `service_upgraded`, `service_rolled_back`, `service_uninstalled` | `control` | `service.install`, `service.upgrade`, `service.rollback`, `service.uninstall` | `ok` |

While the service is stopped, the CLI writes the same entries itself: it takes the instance lock and appends through the repository function the service uses (`db/repos/audit.py`, `append_while_stopped`). It never creates the database for this.

Restore has no API; it is CLI only, and `hs restore` stops and starts the service itself (section 10).

### 6.6 Action classes and the confirmation protocol

Classes (shared vocabulary with the PRDs): `read` (no action record), `safe_write`, `disruptive`, `security`. Local metadata edits (names, tags, groups, alert state, sync ignores) are not control actions; they emit events but need no confirmation. The one exception is `sync.homesentinel_name.set`, a catalog action so that a name taken from Deco gets the same read-back, audit and auto-apply rules as the other name sync actions (section 5.5). Settings follow their mutability (section 9.1).

The confirmation rules follow ADR 0007: processes running as the owner's user (agents included) can hold the CLI token, so the token alone never approves a disruptive or security action.

| Class | Confirmation id TTL | PIN | Step-up (typed target) | Surfaces that may confirm | Surfaces that may request |
|---|---|---|---|---|---|
| `safe_write` | `auth.confirmation_ttl_s` (120 s) | no | no | `owner_ui`, `owner_cli` | also `agent_mcp` |
| `disruptive` | `auth.confirmation_ttl_s` (120 s) | yes, every surface | only when the action sets `requires_typed_target` | `owner_ui`, `owner_cli` | also `agent_mcp` |
| `security` | `auth.confirmation_ttl_s` (120 s) | yes, every surface, re-entered for this action | yes, always | `owner_ui`, `owner_cli` | none; never offered to `agent_mcp` |

Two names, two values, used everywhere: a **confirmation id** (issued by prepare for a UI or CLI action) expires after `auth.confirmation_ttl_s` (120 s, 2 minutes); a **pending request** (created by MCP) expires after `auth.pending_request_ttl_s` (600 s, 10 minutes). Step-up (security class): the PIN and `typed_target` are submitted in the confirm call itself, so the step-up is never older than the request and is valid for that one action; the server never caches a PIN success. If a later version adds passkeys or Touch ID, an assertion obtained before the confirm is valid for 60 s and one action.

There is one exception to "an owner surface confirms each action", and it is the only automatic confirmation in the system. Name sync auto-apply (section 5.5) covers only targets the owner listed in `sync.auto_apply_targets` (empty by default) and only `safe_write` sync actions whose capability is supported, at most `sync.max_applies_per_run` per check. They are prepared and confirmed by principal `system` with `origin = 'system'`, and audited like any action. Enabling auto-apply for a target is the owner's standing confirmation for that target.

Protocol:

1. **Prepare.** `POST /actions/prepare` validates the action, target and parameters, checks the capability (`409 capability_unsupported`), the run mode (`409 shadow_mode` for any external write in shadow mode, unless the catalog marks the action `shadow_allowed`) and the integration (`409 integration_locked` or `integration_disabled`). It inserts a `control_actions` row with `status = "prepared"` and returns:

   ```json
   {"action_id": "act_01J...", "confirmation_id": "cnf_<43 base64url chars>",
    "action": "mesh.node.reboot", "class": "disruptive",
    "target": {"kind": "mesh_node", "id": "11:22:33:44:55:66", "label": "Office node"},
    "params": {}, "impact": "Office node restarts; its 6 clients lose Wi-Fi for about 2 minutes.",
    "expires_at": "...", "requires_pin": true, "requires_typed_target": false, "verify_window_s": 300}
   ```

   Only `sha256(confirmation_id)` is stored. The confirmation id is bound to the principal that prepared it. `impact` is computed by the action's handler from current data (client counts, current values) and is shown verbatim in the UI and CLI. `requires_typed_target` is true for every security action, for actions whose catalog row says so, and when a handler requires it for the chosen target (for example `mesh.node.reboot` on the main node).

2. **Confirm.** `POST /actions/confirm` checks: the id exists (404), is not used (`409 confirmation_used`), is not expired (`410 confirmation_expired`), the caller is the preparing principal (`403 forbidden`), the surface may confirm this class (`403 surface_not_allowed`), the PIN when required (`412 pin_required`, `403 pin_invalid`, `423 pin_locked`), and `typed_target` when required (`422 validation_failed` unless it equals the target label exactly). It then sets `status = "executing"`, audits `confirmed`, runs the adapter write through `AdapterRunner` and records the `WriteResult` as `verified`, `unverified` or `failed`. `unverified` raises alert `control_unverified`; `failed` raises `control_failed`. With `wait_s > 0` the response waits for the terminal status up to that long; otherwise it returns `executing` and the result arrives as `control.completed`.
3. **Requests (MCP).** `POST /actions/requests` stores `status = "requested"` with `request_expires_at = now + auth.pending_request_ttl_s` (600 s), emits `control.requested`, and raises alert `action_request_pending` (with a macOS notification when that type is in `notifications.types`; it is not in the default list, per PRD 11 item 6). The owner approves by calling prepare with `request_action_id` (the same row moves to `prepared`, the owner sees the current impact, and a new 120 s confirmation id is issued), then confirm with the PIN as the class requires. `POST /actions/{id}/reject` sets `rejected`. Requests never execute without an owner confirm. `agent_mcp` requests for `speedtest.run` beyond `speedtest.agent_requests_per_hour` get 429 `rate_limited`.
4. **Idempotency.** An `idempotency_key` on prepare or request returns the existing row for the same key. A repeated confirm with the same confirmation id returns 409 `confirmation_used` with the action's current state in `details`.
5. **Expiry.** `alerts.maintain` moves `prepared` rows past `confirmation_expires_at` and `requested` rows past `request_expires_at` to `expired` and emits `control.expired`.

PIN (ADR 0007): stored only as an scrypt hash in Keychain item `platform/security_pin` (N=2^15, r=8, p=1, 16-byte salt; format `scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>`); at least 6 digits. `auth.pin_max_attempts` (5) wrong PINs within `auth.pin_lockout_s` (900 s) lock every PIN confirmation (disruptive and security) for that window, raise alert `pin_lockout`, and audit `denied`. `domain/pin.py` owns the hash, the constant-time check and the lockout. The failure count is read from the audit log's PIN failure entries (category `auth`, action `pin.failed`, outcome `denied`), so the service and the CLI commands that check the PIN themselves (`hs token rotate`, `hs restore`, `hs service upgrade` and `rollback`, and the `hs migrate` steps) share one lockout. If no PIN is set, disruptive and security actions return 412 `pin_not_set`; the owner sets one with `hs secrets set-pin` in a terminal (a new local value, not a vendor credential). Changing an existing PIN is security class. The one credential write without step-up is the first credential entry of platform FR-28.9: an interactive `hs migrate credentials` on the Mac while no PIN exists yet (migration spec 5.1).

State machine of `control_actions.status`:

```
requested -> prepared -> executing -> verified | unverified | failed
requested -> rejected | expired | cancelled
prepared  -> expired | cancelled
```

Every transition is written to `audit_log` (category `control`) in the same writer op.

### 6.7 Server-sent events

- `GET /api/v1/events/stream`. Each message:

  ```
  id: 18234
  event: device.present
  data: {"id":18234,"type":"device.present","occurred_at":"...","severity":"info","subject":{"kind":"device","id":"dev_..."},"payload":{...}}

  ```

- `retry: 5000` is sent once at connect. A comment line (`: keepalive`) is sent every 15 s.
- **Resume.** If the request carries `Last-Event-ID` (the browser sends it automatically on reconnect) or `last_event_id`, the server first replays persisted events with `id > last` in order, then switches to live delivery without a gap: the subscriber is registered before the replay query, live events with `id <= last replayed id` are dropped, so each event is delivered exactly once per connection. The replay window is the last 24 hours or the latest 10,000 events, whichever covers more (events FR-11.4). If the requested id is outside that window, or older than the oldest retained event, the server sends one `stream.reset` event and the client refetches its views. Events with `imported = 1` (the importer also gives them negative ids, migration spec 4.5) are never replayed or published.
- **Exactly once.** The broadcaster puts each committed event once into each subscriber's queue (`asyncio.Queue(maxsize=1000)`). A subscriber whose queue overflows is disconnected without `stream.reset`; it reconnects with its last id and resumes from storage (events FR-11.7). A test asserts one delivery.
- Filters: optional `types` query (comma-separated prefixes, for example `device.,alert.`).

### 6.8 OpenAPI

- FastAPI generates the schema at `GET /api/v1/openapi.json` (authenticated, scope R). Interactive docs routes are disabled.
- `tools/gen_openapi.py` writes `docs/reference/openapi.json` from the app without starting a server. CI fails if the committed file differs (NFR-10).
- `web/src/api/schema.d.ts` is generated from that file with `openapi-typescript`; CI fails if it is stale.

### 6.9 Action catalog

`domain/actions.py` `ACTIONS`. Target kinds: `device`, `mesh_node`, `mesh`, `gateway`, `router`. Flags: `shadow_allowed` (the action may run in shadow mode; only `speedtest.run`; `sync.homesentinel_name.set` is local and is not an external write), `requires_typed_target` (the confirm needs the target label typed; always true for security).

| Action | Class | Target | Params | Capability | Read-back and verify window |
|---|---|---|---|---|---|
| `router.dhcp_reservation.set` | safe_write | device | `{ip, name?}` | `dhcp.reservations.write` | `uci show dhcp` shows the section with the MAC and IP, and `uci changes dhcp` is empty; 10 s |
| `router.dhcp_reservation.remove` | safe_write | device | `{}` | `dhcp.reservations.write` | section absent; 10 s |
| `router.ssh_key.install` | security | router | `{}` | `ssh.key_install.write` | key-auth login succeeds on a fresh connection; 20 s |
| `router.host_key.trust` | security | router | `{fingerprint_sha256}` (must match the key the router presents now) | always | next connection succeeds with the new pin; 20 s |
| `speedtest.run` (`shadow_allowed`) | safe_write | gateway | `{server_id?}` | `speedtest.run` | a `speed_tests` row with `action_id` and `status = "ok"`; `speedtest.timeout_s` |
| `mesh.client_steering.set` | safe_write | device | `{enabled}` | `mesh.client_steering.write` | client list shows the flag; 30 s |
| `mesh.node.reboot` | disruptive (typed target for the main node) | mesh_node | `{}` | `mesh.node.reboot` | node goes offline and returns online within 300 s (`verified`); never seen offline, which a poll gap can hide (`unverified`); offline but not back within 300 s (`failed`, alert `control_failed`) (mesh FR-16.4) |
| `mesh.node.reboot_all` (`requires_typed_target`) | disruptive | mesh | `{}` | `mesh.node.reboot_all` | every node goes offline and returns within 300 s, with the same outcome rules per node; the result is the worst node outcome |
| `mesh.wifi.set` | disruptive | mesh_node (main) | `{band, enabled}` | `mesh.wifi.write` (unsupported unless `deco.wifi_write_enabled`) | settings read shows the value; 60 s |
| `sync.homesentinel_name.set` | safe_write | device | `{name, source: "deco", item_id}` | always | `devices.friendly_name` equals `name` on re-read and a `device_field_history` row with that source exists; 5 s |
| `sync.deco_name.set` | safe_write | device | `{client_mac, name, item_id}` | `mesh.client_name.write` (unsupported unless `deco.client_name_write_enabled`) | the client list shows the name on the next poll and again on the poll after it (`verified`); seen on one poll only (`unverified`); not seen, or reverted by the second poll (`failed`); window `2 * deco.poll_interval_s + 60` s (mesh FR-16.14) |

There are no booster, smart home or home security actions. Security-class actions are `router.ssh_key.install` and `router.host_key.trust`; credential and PIN changes are also security class but are not catalog actions. The catalog is the single source for the UI, CLI and MCP; `docs/reference/actions.md` is generated from it.

## 7. Events

### 7.1 Envelope

Persisted in `events` and sent over SSE:

```json
{"id": 18234, "type": "device.ip_changed", "occurred_at": "2026-10-18T14:03:00.000Z",
 "severity": "info", "subject": {"kind": "device", "id": "dev_01J..."},
 "device_id": "dev_01J...", "payload": {}, "evidence": null}
```

- `type` is from the catalog below (`domain/events.py` `EVENT_TYPES`); an unknown type fails a unit test.
- `evidence` (when present) lists what triggered the event, for example `[{"source": "router_neigh", "state": "REACHABLE", "ip": "...", "cycle_id": 912}]` (FR-9).
- Payloads never contain secrets; the writer runs the redactor over `payload` and `evidence` before insert.
- Payload schemas are pydantic models in `domain/events.py`; `docs/reference/events.md` is generated from them.

### 7.2 Catalog

| Type | Severity | Subject | Payload fields |
|---|---|---|---|
| `device.discovered` | notice | device | `mac`, `ip`, `vendor`, `hostname`, `mac_is_random`, `source` |
| `device.present` | info | device | `ip`, `previous_state`, `absent_for_s`, `resync` (bool; first cycle after returning home), `suppressed` (bool; flapping finding active, events FR-10.7) |
| `device.absent` | info | device | `last_present_at`, `present_for_s`, `resync`, `suppressed` |
| `device.ip_changed` | info | device | `mac`, `old_ip`, `new_ip` |
| `device.updated` | info | device | `changes: {field: {old, new}}`, `actor` |
| `device.merged` | notice | device (survivor) | `merged_id`, `macs`, `merge_id`, `actor` |
| `device.unmerged` | notice | device (survivor) | `restored_id`, `mac`, `merge_id`, `actor` |
| `device.merge_suggested` | info | device | `merge_suggestion_id`, `device_a`, `device_b`, `confidence`, `evidence_kinds` |
| `device.forgotten` | notice | device | `primary_mac`, `actor` |
| `device.suggestion_created` | info | device | `suggestion_id`, `source`, `field`, `value` |
| `device.suggestion_decided` | info | device | `suggestion_id`, `status`, `actor` |
| `group.changed` | info | group | `change: "created"\|"updated"\|"deleted"\|"members"`, `group_id`, `member_count` |
| `presence.cycle_completed` | info | presence | `cycle_id`, `source`, `duration_ms`, `present`, `absent`, `changes` |
| `presence.location_changed` | notice | presence | `from`, `to` (`home`, `away`, `unknown`), `source` (`router`, `arp_fallback`) |
| `presence.source_changed` | info | presence | `from`, `to` (`router`, `arp_fallback`) |
| `presence.paused` | info | presence | `paused` (bool), `actor` |
| `alert.raised` | per alert | alert | `alert_id`, `type`, `severity`, `title`, `device_id`, `occurrences` |
| `alert.updated` | info | alert | `alert_id`, `from_status`, `to_status`, `actor`, `snoozed_until` |
| `integration.health_changed` | warning when entering `failing` or `auth_failed`, else info | integration | `integration`, `from_state`, `to_state`, `from_breaker`, `to_breaker`, `error_code` (a reason code from section 4.4) |
| `integration.capabilities_changed` | info | integration | `integration`, `firmware`, `added`, `removed` |
| `integration.budget_exhausted` | warning | integration | `integration`, `budget` (`login`, `cloud_login`, `request`), `limit`, `window_s` |
| `control.requested` | notice | action | `action_id`, `action`, `class`, `target`, `origin`, `reason` |
| `control.confirmed` | notice | action | `action_id`, `action`, `class`, `target`, `actor` |
| `control.completed` | notice, or warning when not `verified` | action | `action_id`, `action`, `status` (`verified`, `unverified`, `failed`), `expected`, `observed`, `error_code` |
| `control.expired` | info | action | `action_id`, `from_status` |
| `control.rejected` | info | action | `action_id`, `actor` |
| `speedtest.completed` | info | speedtest | `test_id`, `status`, `download_mbps`, `upload_mbps`, `ping_ms`, `trigger` |
| `cellular.updated` | info | gateway | `radio_sample_id`, `band`, `rsrp_dbm`, `sinr_db`, `cell_changed` |
| `cellular.radio_changed` | notice | gateway | `change` (`band`, `cell`, `ca_count`, `connection_type`, `firmware`), `old`, `new` |
| `mesh.updated` | info | mesh | `nodes_online`, `nodes_total`, `clients`, `changes` |
| `mesh.node_changed` | notice | mesh_node | `node_mac`, `from_status`, `to_status`, `reason` |
| `mesh.client_roamed` | info | device | `client_mac`, `from_node_mac`, `to_node_mac` |
| `sync.checked` | info | sync | `targets: {<target>: {matched, in_sync, open, ignored, unmatched}}`, `auto_applied`, `duration_ms` |
| `sync.drift_detected` | notice | sync | `target`, `new_items`, `open_items` |
| `sync.item_changed` | info | sync_item | `item_id`, `target`, `from_status`, `to_status`, `actor` |
| `finding.created` | per finding | finding | `finding_id`, `detector`, `severity`, `title`, `subject`, `backfilled` |
| `finding.updated` | info | finding | `finding_id`, `detector`, `last_confirmed_at` |
| `finding.cleared` | info | finding | `finding_id`, `detector` |
| `summary.created` | info | summary | `summary_id`, `kind`, `status`, `model` |
| `settings.changed` | info | settings | `keys`, `actor` |
| `secret.changed` | notice | secret | `name`, `fingerprint`, `actor` (never the value) |
| `backup.completed` | info, or warning on failure | backup | `file`, `size_bytes`, `sha256`, `status` |
| `retention.completed` | info | system | `deleted: {table: count}`, `duration_ms` |
| `retention.dry_run` | notice | system | `would_delete: {table: count}`, `reason` (`after_import`, `over_10_percent`) |
| `system.started` | info | system | `version`, `mode`, `schema_version` |
| `system.stopping` | info | system | `reason` |
| `stream.reset` | info | stream | `reason` (SSE only; not persisted) |

Imported v1 events (migration spec 4.5) carry an optional `v1` object (`event_id`, `type`, `description`) in the payloads of `device.discovered`, `device.present` and `device.absent`, and `imported = 1`. Detectors and alert rules ignore rows with `imported = 1`; the insights backfill (insights FR-25.18) reads them explicitly. Listings ordered by time order imported rows by `occurred_at`.

## 8. Security

### 8.1 Threat model summary

| Threat | Examples | Controls |
|---|---|---|
| LAN attacker | a compromised IoT device, a guest device | nothing listens on the LAN (only `127.0.0.1`); router SSH host key pinned, no trust on first use; status and radio reads use SSH by default; Deco login uses its RSA and AES handshake; the JSON-RPC fallback is used for reads only, with at most 6 logins per hour, and over `router.http_scheme = "https"` with `router.https_cert_sha256` pinning when the firmware offers TLS; ARP or neighbor spoofing can only distort presence, which is informational |
| Overlay peer | another node or shared-in user on the tailnet | only `tailscale serve` on 443 reaches the service; identity must be in `auth.overlay_allowed_logins`; tagged nodes carry no user identity and are rejected; tokens are refused on the proxy listener; a Tailscale ACL restricting port 443 on this Mac to the owner is recommended and checked by `hs doctor` when the policy is readable |
| Malicious web page in the owner's browser | cross-site POST to the ts.net URL, DNS rebinding to `127.0.0.1`, injected markup in device names | `Origin` allowlist, `X-HS-CSRF` header (forces a CORS preflight that is always refused), `Sec-Fetch-Site` rejection, no CORS, `Host` checks, bearer tokens on the local listener, strict CSP (section 13.6), React text rendering only, no `dangerouslySetInnerHTML`, network-sourced strings (hostnames, Deco names) treated as untrusted text |
| Compromised or changed vendor API | Deco or the HiBoost cloud returning hostile data | every response is schema-validated by the adapter, size-capped (5 MB), never evaluated; unexpected shapes raise `ProtocolError`; a vendor response can never start an action |
| Agent overreach, or any local process | an agent calls tools beyond its remit, is steered by prompt injection in device names, or connects to the proxy listener and forges identity headers | MCP token scope (reads, requests, suggestions); MCP never confirms; security actions are not offered to MCP; identity headers are accepted only from the verified Tailscale daemon (section 6.4, ADR 0007); every disruptive and security confirmation needs the PIN on every surface, and security also the typed target; every action is attributed in the audit log; MCP results return network-sourced strings under keys ending in `_untrusted_text`. Residual risk: an agent running as the owner with shell and Keychain access can read the CLI token and perform safe writes, and could try to brute-force the PIN hash offline (a PIN longer than 6 digits is recommended); it cannot confirm a disruptive or security action without the PIN |
| Other local OS users | another account on the same Mac | proxy peer verification; Unix socket proxy listener (mode 0600) by default; data directory 0700; `hs doctor` warns when other interactive accounts exist |
| Theft of database or backups | copied `.db` file or backup | no secrets in the database (ADR 0003); fingerprints are keyed HMACs, so low-entropy passwords cannot be brute forced from them |
| Log or output leakage | tokens or passwords in logs or command output | redaction layer on every output path with planted canary tests (section 8.5) |

### 8.2 Identity and token handling

- Identity rules are in section 6.4. There are no sessions or cookies; the UI is authenticated per request by the proxy identity header.
- Tokens are generated with `secrets.token_urlsafe(32)` by `hs service install` (first run) and stored only in the Keychain. The CLI and MCP server read them from the Keychain at start; they are never printed, written to files or passed as arguments or environment variables. `hs token rotate --scope cli|mcp` writes a new value, then sends `SIGHUP` to the PID recorded in the lock file; on `SIGHUP` the service re-reads both tokens from the Keychain (and nothing else), so the old token stops working immediately. Rotation is audited (category `credential`).
- Principal ids recorded in the audit log: `ui:<overlay login>`, `cli:<token id>`, `mcp:<token id>`, `system`, `migration`.

### 8.3 CSRF and Origin checks for the browser

The proxy adds the owner's identity to every request the owner's browser sends to the ts.net URL, including requests triggered by other sites. Ambient authentication of this kind needs CSRF defenses, so the rules in section 6.4 apply to every state-changing request on the proxy listener: exact `Origin` match, the custom `X-HS-CSRF: 1` header (a cross-site page cannot send it without a preflight, and preflights are refused), JSON bodies only, and rejection of `Sec-Fetch-Site: cross-site`. `GET` handlers never change state. Tests: `tests/security/test_csrf.py` covers each rejection path.

### 8.4 Keychain access

- Every secret is a generic password item in the login Keychain, service `homesentinel-v2`, account `<integration>/<field>`, label `HomeSentinel v2 <integration>/<field>` (ADR 0003).
- Access goes through `/usr/bin/security` from `secrets/keychain.py`:
  - target: every command below ends with `<login keychain>`, the path that `security login-keychain` prints (asked once per store). Without it, `security` writes to the default keychain and searches every configured one. If the path cannot be found, no item is read or written;
  - read: `security find-generic-password -s homesentinel-v2 -a <account> -w <login keychain>` (value on stdout; exit status 44 means missing). `-w` prints a value with any byte outside printable ASCII as bare hex; when the output could be either, a second read with `-g` instead of `-w` tells hex (`password: 0x...`) from text (`password: "..."`). Both reads must show the same value; after three attempts that disagree, the read fails;
  - write: start `/usr/bin/security -i` and write one command line on its stdin: `add-generic-password -U -s homesentinel-v2 -a <account> -l "<label>" -X <hex of the UTF-8 value> "<login keychain>"`, with `\` and `"` in the path escaped by a backslash, then close stdin, so the value never appears in a process argument list or environment. There is no `quit` line: `security` does not know that command, and its error would replace the exit status of the write. `security -i` splits lines after 4096 bytes, so every store refuses values over 1800 bytes, and empty ones;
  - delete: `security delete-generic-password -s homesentinel-v2 -a <account> <login keychain>`.
- Rationale: items created by `/usr/bin/security` trust that binary in their access control list, so the service keeps reading them after a Python upgrade changes the interpreter path. An item trusted only by a specific Python binary would trigger an access prompt that a launchd agent cannot answer. This approach also avoids the `keyring` package and its fallback backends.
- Values are cached in process memory after the first read and dropped from the cache when the item changes. Every value read is registered with the redactor.
- `tests/integration/test_keychain_macos.py` (marker `macos`) verifies round trip, update, delete, values containing quotes, semicolons and newlines, and that `ps -axww` output during a write never contains the value. It uses the test-only service name `homesentinel-v2-test`, never `homesentinel-v2`, refuses to start if its items already exist there, and deletes every item it created when each test ends, so a run on the owner's Mac cannot touch production items. If `security -i` with `-X` proves unusable on the installed macOS, M0-03 falls back to `ctypes` calls to `SecItemAdd` and `SecItemCopyMatching` and records the change in a new spec version.
- `MemorySecretStore` implements the same protocol for tests and fake mode.

Complete list of Keychain items (`secrets/names.py` `KEYCHAIN_ITEMS`):

| Account | Holds | Source | Used by |
|---|---|---|---|
| `platform/cli_token` | local API token for `hs` | generated by `hs service install` | service, CLI |
| `platform/mcp_token` | local API token for the MCP server | generated by `hs service install` | service, MCP server |
| `platform/security_pin` | salted scrypt hash of the security PIN (never the PIN; ADR 0007) | v1 `SECURITY_PIN` if the credential migration finds one, hashed on import; otherwise set by `hs secrets set-pin` | service |
| `platform/fingerprint_key` | 32-byte key for secret fingerprints, as 43 characters of unpadded base64url | generated | service |
| `router/password` | router password, used only for JSON-RPC fallback reads and, when `router/ssh_password` is absent, once per `router.ssh_key.install` action | v1 `chester_credentials` | router |
| `router/ssh_password` | router SSH password, used only by the `router.ssh_key.install` handler, once per action; there is no general password fallback | v1 `CHESTER_SSH_PASSWORD`, only when it is set (v1 then uses it instead of the router password for SSH) | router (`router.ssh_key.install` only) |
| `router/ssh_key_passphrase` | passphrase of the router SSH key, only if it has one | v1 `CHESTER_SSH_KEY_PASSPHRASE` if set | router |
| `deco/password` | TP-Link account password for the Deco local API | v1 `deco_credentials` | deco |
| `hiboost/password` | Signal Supervisor account password for the optional HiBoost integration; `dormant` while `integrations.hiboost.enabled` is false (section 4.11) | v1 `hiboost_credentials` | hiboost (only when enabled) |
| `alarmcom/password` | Home security password; **dormant** (scope change 1) | v1 `alarm_com_credentials` | none |
| `alarmcom/twofa_cookie` | Home security 2FA device cookie; **dormant** (scope change 1) | v1 `alarm_com_credentials` | none |

Non-secret metadata lives in `secret_refs.username` (router SSH and JSON-RPC user, Deco account email, HiBoost account, home security user) or in settings (`deco.local_endpoint`). The mapping from each v1 field to these items is owned by the migration spec, which reads a v1 value whether it is stored encrypted or as plain JSON. Dormant items have `secret_refs.status = 'dormant'`; startup step 9 does not count them as missing for any integration, `hs doctor` lists them as dormant, and `hs secrets verify` skips them.

Fingerprint: `"hmac256:" + hex(HMAC-SHA256(platform/fingerprint_key, value))[:16]`, keyed with the 32 decoded bytes. Shown by `hs secrets list` and `GET /secrets` so the owner can tell whether a value changed without seeing it.

### 8.5 Redaction layer and canary tests

`secrets/redact.py`:

- **Registry.** Every secret value read from the `SecretStore` is registered with its derived forms: base64 (standard and URL-safe), percent-encoded, hex, and for cookie strings each cookie value of 8 or more characters.
- **Key-based scrubbing.** Mappings and query strings are scrubbed by key name (case-insensitive substring match): `password`, `passwd`, `secret`, `token`, `cookie`, `authorization`, `stok`, `sysauth`, `sid`, `csrf`, `session`, `pin`, `hmac`, `signature`, `api_key`, `passphrase`, `private_key`. Names in this spec that match by accident (`ping_ms`, `ping_avg`, `ssid`, `pin_mode`, `pin_max_attempts` and the others in `_NOT_SECRET`) are exempt by exact, complete name; in text, so is an exception class name in front of its message (`SessionExpired: reason`). Percent-encoded names are decoded first, and a query parameter name counts as a whole, up to its literal `=`, whatever punctuation or escapes it contains. The value of a query parameter ends at `&`, a space or a double quote, not at an apostrophe, unless the apostrophe closes a quoted value or the string around the URL (an escaped one does not), and an unquoted value that runs into another credential goes together with it. Text such as `token:'x=1'` can be a key with a quoted value or a parameter whose name contains the quote, so what either reading takes for the value is removed. The values of exempt names still pass the registry and the known shapes.
- **Known shapes.** Bearer and basic credentials, cookie headers, `stok` and `sysauth` values and private SSH keys are removed wherever they stand in a text. The log and error message sinks also remove confirmation ids (`confirmation_id` fields and `cnf_` values); the API and CLI responses that deliver them do not.
- **Replacement** is `[REDACTED]`, or `[REDACTED:<account>]` when the registry knows which item matched.
- **Applied at:** the logging filter (message, args and exception text), event payloads and evidence, `integration_health.last_error`, API error envelopes, audit `detail_json`, `model_summaries.inputs_json`, MCP tool results, CLI output, and the fixture sanitizer.

Canary tests (`tests/security/test_canaries.py`): a `MemorySecretStore` is filled with a unique canary (`HSCANARY-<uuid4>`) for every `KEYCHAIN_ITEMS` entry; the service runs in fake mode; each fake adapter is driven through success, `AuthError`, `TransientError` and `ProtocolError` paths whose exception messages embed the canary; every API endpoint, the SSE stream, every CLI command with `--json`, and every MCP tool are exercised. The test then scans the log file, the database file and its WAL as raw bytes, captured HTTP bodies, SSE output, CLI stdout and stderr, MCP stdout, the `fixtures/` tree and `$HS_HOME/backups/` for the canary and each derived form. Any hit fails the test (NFR-2).

### 8.6 Audit chain

- Each `audit_log` row stores `prev_hash` and `hash = sha256_hex(canonical_json(row without hash))`, where `canonical_json` is `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` over `seq`, `at`, `actor_kind`, `actor_id`, `category`, `action`, `target`, `outcome`, `detail_json` and `prev_hash`. The first row's `prev_hash` is 64 zeros.
- `seq` is contiguous; the writer assigns it as `max(seq) + 1` inside the transaction. Triggers forbid `UPDATE` and `DELETE`.
- Audited: every control action transition, every credential change (set, migrate, rotate, delete; names and fingerprints only), settings changes, integration enable, disable and reset, PIN failures and lockouts, token rotation, backups and restores, migration steps, auth denials on the proxy listener (rate limited to one entry per minute per reason).
- A refused request is an entry with category `auth`, action `auth.failed`, outcome `denied` and the detail `{listener, reason, code, peer_pid}`. Its actor is the sender when known (`ui:`, `cli:` or `mcp:`, with the matching `actor_kind`, also for a login that is not allowed or is over the failure limit), else `system`.
- Verification names the first bad `seq`: the altered entry, or the number of a missing one. A malformed value never stops the check or later entries; `head_hash` then shows it as text, with replacement characters. The chain alone cannot show that the latest entries were cut off; compare the head with the anchors.
- Anchoring: `audit.anchor` logs `{"audit_head_seq", "audit_head_hash"}` daily, and every backup manifest includes the head. `hs audit verify` (and `GET /audit/verify`) recomputes the chain and reports the first bad `seq`.

### 8.7 Socket test

`tests/security/test_sockets.py` starts the service (fake mode, temp `HS_HOME`, ports chosen free) and lists the process's listening sockets: on macOS with `lsof -nP -a -p <pid> -iTCP -sTCP:LISTEN` and `lsof -nP -a -p <pid> -iUDP`; on Linux from `/proc/<pid>/net/tcp`, `tcp6` and `udp` matched against the process's socket inodes. It asserts that the only TCP listeners are `127.0.0.1:<server.port>` and `127.0.0.1:<server.proxy_port>` (or the Unix socket), and that there are no UDP sockets bound to non-loopback addresses. Settings validation separately rejects any non-loopback `server.host` (NFR-1). `tests/security/test_proxy_peer.py` asserts that a connection from a process other than the allowed peer, carrying an allowlisted `Tailscale-User-Login`, gets 401 on both the Unix socket and the TCP proxy listener (ADR 0007).

Outbound allowlist: `adapters/registry.py` gives every `httpx.AsyncClient` a transport that refuses and logs (`host_not_allowed`, without the host, which can be a name on the home network) requests to hosts outside the allowlist derived from settings (`router.host`, the Deco endpoint, the `integrations.hiboost.base_url` host only while that integration is enabled, and loopback for Ollama). It is a transport and not an event hook of the client, so that an adapter cannot remove it. In fake mode the allowlist is empty. `tests/security/test_outbound.py` asserts the refusal.

### 8.8 File permissions

| Path | Mode | Check |
|---|---|---|
| `$HS_HOME` and its subdirectories | 0700 | at start; fixed if wider, with a warning |
| database, WAL, SHM, backups, manifests | 0600 | at start and after each backup |
| `settings.toml` | 0600 | at start; warning if wider (it holds no secrets but holds site details) |
| logs | 0600 | at handler creation |
| `router.ssh_key_path` | 0600 or stricter | refuse to use the key if group or world readable; health `auth_failed`, reason `key_permissions` |
| `router.known_hosts_path` | 0600 or 0644 | refuse if group or world writable |
| proxy Unix socket | 0600 | at bind |

### 8.9 Logging rules

- JSON lines with `ts`, `level`, `logger`, `component` (the first part of the logger name after `homesentinel.`), `correlation_id` (one per request, job run or, outside both, process), `msg`, and when relevant `request_id`, `principal`, `integration`, `job`, `action_id`, `duration_ms`, `code`, `error_type`, `error`, `traceback`, `stack`. Rotation: 10 MB, 10 files including the current one (platform NFR-6.60).
- Never logged: request or response bodies, headers other than `User-Agent` and `X-Request-Id`, query values for keys matching the scrub list, secret values in any form, PINs, confirmation ids.
- The log file is the only log output: configuring it detaches every handler that exists already, and uvicorn runs with `log_config=None`.
- Adapter errors are logged as `code` plus a redacted summary of at most 300 characters. The summary is a fixed sentence for the code (`ERROR_SUMMARIES` in `runtime/logging.py`, generic for a code that is not listed) and the HTTP status if there is one; the logging helper takes no free text. Of an upstream body only the size is logged. Tracebacks are logged only at `debug` level and pass through the redactor.
- Output to stderr, which launchd writes to `launchd.err.log`, follows the same rules: startup and settings validation errors name the key and never echo its value, and a top-level handler routes any uncaught exception through the redactor before anything is printed. The canary run (section 8.5) scans the captured stdout and stderr of `hs serve` as well as the log file.
- The access log records method, route template (not the raw path), status, duration and principal.

## 9. Configuration

### 9.1 File, precedence and validation

- File: `$HS_HOME/settings.toml` (override the path with `HS_SETTINGS`). Parsed with `tomllib`. The service never writes this file.
- Precedence, lowest to highest: built-in default, `settings.toml`, database override (`settings` table), environment variable.
- Environment overrides: `HS__<SECTION>__<KEY>` with a TOML literal value, for example `HS__PRESENCE__INTERVAL_S=30`. A nested section adds one part, for example `HS__INTEGRATIONS__HIBOOST__ENABLED=true`. A key overridden by the environment is shown as locked in the UI. Keys under `auth.` and `runtime.mode` can never come from the environment: an override of one of them stops startup with exit 78 naming the key (platform FR-35.3). Environment variables never carry secrets.
- Every key can be set in the file, and every key except those above in the environment. Mutability says who may write a database override: `file` (nobody; file or environment only, restart required), `api` (`PATCH /settings`, `hs config set` and the UI; applied live), `command` (only the named `hs` command or service routine; applied live).
- Required keys: `site.subnet` and `router.host` have no default. The settings file or the environment must set both. `hs serve` refuses to start without them (section 3.2 step 1), and `hs config validate` reports the same message. Every other `hs` command loads the settings without them, so `hs service install` and `hs migrate` can run before they are set; a command that needs a missing key exits 78 with that message. `hs service install` asks for them (section 10.3), and `hs migrate` proposes v1's values (migration spec 4.6). Tests and the generators in `tools/` pass the fixture values `10.77.0.0/24` and `10.77.0.1` explicitly.
- Validation: pydantic models with `extra = "forbid"` (unknown keys fail), types and ranges below, the two required keys above, and cross-field rules: `server.host` must be a loopback address; `ollama.base_url` must resolve to loopback; `router.host` must be inside `site.subnet`; `presence.absent_after_s >= 2 * presence.interval_s`; an enabled integration's required Keychain items must exist (warning at validation time, `auth_failed` at runtime).
- `hs config validate [--file PATH]` validates without starting the service (exit 78 on error). `hs config show [KEY]` prints effective values with their source.

Example (`site.subnet` and `router.host` are required, all other keys are optional; shown values are defaults unless noted):

```toml
[runtime]
mode = "shadow"

[site]
subnet = "192.0.2.0/24"                          # required, no default; example address, set your LAN

[server]
port = 8765
proxy_listener = "unix"
proxy_port = 8766                                # used only when proxy_listener = "tcp"

[auth]
overlay_allowed_logins = ["owner@example.com"]   # example; default is empty (UI denied)
overlay_hostname = "mac.example-tailnet.ts.net"  # example; default is empty

[router]
host = "192.0.2.1"                               # required, no default; example address, set your gateway

[deco]
enabled = false
login_budget_per_hour = 3
```

### 9.2 Keys

General keys:

| Key | Default | Type and range | Mutability |
|---|---|---|---|
| `runtime.mode` | `"shadow"` | `"shadow"` or `"primary"` | command (`hs migrate cutover`, `hs migrate rollback`) |
| `runtime.adapters` | `"real"` | `"real"` or `"fake"` | file |
| `runtime.timezone` | `"system"` | `"system"` or an IANA zone | file |
| `site.subnet` | none; required (section 9.1) | IPv4 CIDR, /16 to /30 | file |
| `server.host` | `"127.0.0.1"` | loopback only | file |
| `server.port` | `8765` | 1024 to 65535 | file |
| `server.proxy_listener` | `"unix"` | `"unix"` or `"tcp"` | command (`hs service install` writes `"tcp"` when the installed Tailscale cannot target a Unix socket) |
| `server.proxy_port` | `8766` | 1024 to 65535, different from `server.port` | file |
| `server.proxy_socket` | `"$HS_HOME/run/proxy.sock"` | path | file |
| `server.log_level` | `"info"` | `debug`, `info`, `warning`, `error` | api |
| `auth.overlay_allowed_logins` | `[]` | list of Tailscale login names | file |
| `auth.overlay_hostname` | `""` | DNS name | file |
| `auth.extra_allowed_origins` | `[]` | list of origins | file |
| `auth.proxy_peer_path` | `""` | absolute path of the Tailscale daemon's executable | command (`hs service install`) |
| `auth.proxy_peer_team_id` | `""` | Apple team identifier of the Tailscale daemon's code signature | command (`hs service install`) |
| `auth.confirmation_ttl_s` | `120` | fixed in v2.0 (a confirmation id lives 2 minutes) | file |
| `auth.pending_request_ttl_s` | `600` | fixed in v2.0 (a pending request lives 10 minutes) | file |
| `auth.failure_rate_per_min` | `10` | 3 to 100 | file |
| `auth.pin_max_attempts` | `5` | 3 to 10 | file |
| `auth.pin_lockout_s` | `900` | 60 to 86400 | file |
| `presence.interval_s` | `60` | 30 to 600; in shadow mode not below v1's imported `polling_config` interval | api |
| `presence.absent_after_s` | `300` | at least 2 x `interval_s` | api |
| `presence.weak_confirmations` | `2` | 1 to 10 | api |
| `presence.unknown_after_s` | `300` | at least 2 x `interval_s` | api |
| `presence.paused` | `false` | bool | command (`hs presence pause`, `hs presence resume`, `POST /presence/pause`, `/resume`) |
| `presence.router_mac` | `""` | MAC, or empty until confirmed | command (`hs presence confirm-router-mac`, `POST /presence/router-mac/confirm`) |
| `presence.device_types` | the default list in section 5.2 | list of type names; extend only | api |
| `presence.lan_interfaces` | `["br-lan"]` | list of interface names | file |
| `presence.probe_stale` | `true` | bool | api |
| `presence.max_probes_per_cycle` | `64` | 0 to 256 | api |
| `presence.home_check_max_rtt_ms` | `10` | 1 to 100; decides only until `presence.router_mac` is confirmed (section 4.8) | api |
| `presence.new_device_alert` | `true` | bool | api |
| `presence.offline_alert_after_s` | `900` | 300 to 604800 (applies to watched devices and groups; a device value overrides its groups, a group value overrides this default) | api |
| `router.host` | none; required (section 9.1) | IPv4 in `site.subnet` | file |
| `router.ssh_port` | `22` | port | file |
| `router.ssh_username` | `"root"` | string | file |
| `router.ssh_key_path` | `"~/.ssh/homesentinel_chester"` | path | file |
| `router.known_hosts_path` | `"~/.ssh/homesentinel_known_hosts"` | path | file |
| `router.authorized_keys_path` | `"/etc/dropbear/authorized_keys"` | path on the router | file |
| `router.http_scheme` | `"http"` | `"http"` or `"https"` | file |
| `router.http_port` | `80` | port | file |
| `router.https_cert_sha256` | `""` | hex fingerprint; required when scheme is https | file |
| `router.radio_poll_interval_s` | `300` | 60 to 3600 | api |
| `router.dhcp_sync_interval_s` | `900` | 300 to 86400 | api |
| `router.reservation_stale_days` | `90` | 7 to 3650 (a reservation whose MAC has not been seen this long is listed as stale, cellular FR-18.6) | api |
| `router.jsonrpc_login_budget_per_hour` | `6` | 0 to 10 (separate from the SSH login budget) | api |
| `arp.sweep_enabled` | `true` | bool | api |
| `arp.sweep_concurrency` | `32` | 1 to 128 | file |
| `arp.sweep_timeout_s` | `8` | 2 to 30 | file |
| `deco.local_endpoint` | `""` | `http://<ip>` in `site.subnet`, or empty for discovery | command (`hs migrate` writes v1's discovered endpoint; Deco endpoint discovery updates it) |
| `deco.poll_interval_s` | `120` | 60 to 3600 | api |
| `deco.cloud_login_budget_per_hour` | `1` | 0 to 10, inside `deco.login_budget_per_hour` | api |
| `deco.cloud_login_budget_per_day` | `4` | 0 to 24 | api |
| `deco.min_login_gap_s` | `300` | 60 to 3600 | api |
| `deco.cloud_fallback_enabled` | `false` | bool | file |
| `deco.wifi_write_enabled` | `false` | bool | file |
| `deco.client_name_write_enabled` | `false` | bool; set only after a persistent client rename is proven (section 4.10, M2-13) | file |
| `speedtest.interval_s` | `1800` | 900 to 86400 | api |
| `speedtest.quiet_hours` | `[]` | list of `"HH:MM-HH:MM"` local ranges | api |
| `speedtest.agent_requests_per_hour` | `4` | 0 to 12 | api |
| `speedtest.timeout_s` | `120` | 60 to 300 | file |
| `speedtest.server_id` | `""` | Ookla server id or empty | api |
| `speedtest.run_in_shadow` | `false` | bool | api |
| `integrations.hiboost.enabled` | `false` | bool (section 4.11) | api |
| `integrations.hiboost.base_url` | `"https://www.signalsupervisor.com/iot-service"` | https URL | file |
| `integrations.hiboost.poll_interval_s` | `300` | 300 to 86400 | api |
| `integrations.hiboost.history_days` | `365` | 1 to 3650 | api |
| `sync.drift_check_at` | `"06:45"` | `HH:MM` (before the digest) | api |
| `sync.alert_on_new_drift` | `true` | bool | api |
| `sync.auto_apply_targets` | `[]` | list of `"homesentinel"`, `"deco"`; changes are audited | api |
| `sync.max_applies_per_run` | `10` | 0 to 100 | api |
| `ollama.base_url` | `"http://127.0.0.1:11434"` | loopback URL | file |
| `ollama.model` | `"gemma3:27b"` | Ollama model tag (a 27B-class model, PRD 11 item 7) | api |
| `ollama.timeout_s` | `60` | 10 to 600 (one explanation) | api |
| `ollama.weekly_timeout_s` | `300` | 30 to 1800 (the weekly summary) | api |
| `ollama.max_input_chars` | `12000` | 1000 to 100000 | api |
| `insights.detector_interval_s` | `300` | 60 to 3600 (the sweep) | api |
| `insights.finding_cooldown_s` | `3600` | 0 to 86400 | api |
| `insights.speed_regression_drop_pct` | `30` | 5 to 90 | api |
| `insights.speed_regression_baseline_days` | `14` | 3 to 60 | api |
| `insights.speed_regression_bucket_hours` | `3` | 1 to 24 | api |
| `insights.signal_degradation_db` | `6` | 1 to 30 (RSRP drop) | api |
| `insights.signal_degradation_sinr_db` | `5` | 1 to 30 | api |
| `insights.new_device_burst_count` | `3` | 2 to 50 | api |
| `insights.new_device_burst_window_s` | `1800` | 60 to 86400 | api |
| `insights.new_device_burst_daily_count` | `8` | 2 to 500 (within 24 h) | api |
| `insights.flapping_transitions_per_hour` | `6` | 2 to 60 | api |
| `insights.integration_error_spike_count` | `5` | 2 to 1000 | api |
| `insights.integration_error_spike_window_s` | `900` | 60 to 3600 | api |
| `insights.integration_error_spike_baseline_factor` | `3` | 1 to 100 (times the 7-day average for the window) | api |
| `insights.unusual_absence_min_s` | `1800` | 300 to 86400 | api |
| `insights.always_on_presence_pct` | `98` | 50 to 100 | api |
| `insights.weekly_summary_day` | `"sun"` | `mon` to `sun` | api |
| `insights.weekly_summary_at` | `"18:00"` | `HH:MM` | api |
| `digest.run_at` | `"07:00"` | `HH:MM` | api |
| `digest.speed_baseline_mbps` | `100` | 1 to 10000 | api |
| `notifications.macos_enabled` | `true` | bool | api |
| `notifications.types` | `["new_device", "integration_failure", "integration_auth_locked", "host_key_mismatch"]` | list of alert types | api |
| `notifications.max_per_hour` | `6` | 1 to 60 | api |
| `alerts.reopen_window_s` | `3600` | 0 to 86400 | api |
| `mcp.calls_per_min` | `60` | 1 to 600 | file |
| `retention.run_at` | `"02:00"` | `HH:MM` | api |
| `retention.dry_run_pending` | `false` | bool | command (set by the importer, cleared by `hs retention run --confirm`) |
| `retention.*` | see section 5.4 | days, at least 1; `event_type_days` is a map of event type to days | api |
| `backup.dir` | `"$HS_HOME/backups"` | path | file |
| `backup.run_at` | `"03:15"` | `HH:MM` | api |
| `backup.keep_daily` | `7` | 1 to 365 | api |
| `backup.keep_weekly` | `4` | 0 to 104 | api |
| `backup.keep_monthly` | `6` | 0 to 120 | api |
| `backup.restore_drill_at` | `"1 04:30"` | day of month (1 to 28) and `HH:MM` | api |

Common adapter keys exist for every integration `<name>` in `router`, `arp`, `deco`, `hiboost`, `speedtest`, `ollama` (`oui` has only `enabled`; `alarmcom` has none). For `hiboost` the prefix is `integrations.hiboost`, so `<name>.enabled` is `integrations.hiboost.enabled`; the same holds wherever this spec writes `<integration>.<key>`. All have mutability `api` except `enabled` for `deco`, which is `command` in shadow mode (changed by `hs migrate cutover`) and `api` in primary mode:

| Key suffix | router | arp | deco | hiboost | speedtest | ollama |
|---|---|---|---|---|---|---|
| `.enabled` | true | true | false | false | true | false |
| `.login_budget_per_hour` | 30 | 0 | 3 | 4 | 0 | 0 |
| `.request_budget_per_hour` | 1200 | 120 | 240 | 120 | 6 | 60 |
| `.max_failed_logins` | 2 | 0 | 2 | 2 | 0 | 0 |
| `.timeout_s` | 8 | 10 | 20 | 20 | 120 | 60 |
| `.breaker_failure_threshold` | 5 | 5 | 5 | 5 | 3 | 3 |
| `.breaker_open_s` | 300 | 300 | 900 | 900 | 1800 | 300 |
| `.backoff_base_s` | 5 | 5 | 30 | 30 | 60 | 5 |
| `.backoff_max_s` | 900 | 900 | 1800 | 1800 | 3600 | 900 |

`max_failed_logins = 0` means the integration has no login. `speedtest.timeout_s` and `ollama.timeout_s` appear in both tables with the same default. `router.timeout_s` (8 s) bounds each router read so that a presence cycle can switch to fallback in the same cycle (presence NFR-3.2).

## 10. CLI `hs`

### 10.1 Conventions

- Entry point `hs` (`homesentinel.cli.main:main`), installed in the venv.
- Every command accepts `--json`. JSON output is one object on stdout: `{"ok": true, "schema_version": 1, "data": ...}` or `{"ok": false, "schema_version": 1, "error": {"code", "message", "details"}}` (`schema_version` changes only with a breaking change to that command's output; platform FR-32.1); human output goes to stdout and diagnostics to stderr. `--json` output is stable and documented in `docs/reference/cli.md` (generated).
- Global options: `--json`, `--home PATH` (sets `HS_HOME`), `--timeout SECONDS`, `--quiet`.
- Device arguments (`<device>`) accept a device id, a MAC, a current IP, or an exact friendly name; ambiguity exits 2 with candidates.
- Reads go to the running service's local API with the CLI token. If the service is not running, read commands open the database read-only (ADR 0006) and print a stderr warning; writes exit 5.
- Prompts (PIN, typed target, confirmations) read from the TTY with `getpass`; when stdin is not a TTY, commands that need a PIN exit 9 with code `pin_required`. PINs are never accepted as arguments or environment variables. Every disruptive and security confirmation prompts for the PIN; a security confirmation also asks for the target name (ADR 0007).
- This table is the single definition of exit codes; the platform PRD (FR-32.2) refers to it.

### 10.2 Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | unexpected error |
| 2 | usage error or ambiguous argument |
| 3 | not found |
| 4 | authentication failure (token missing or rejected) |
| 5 | service not running or unreachable (for commands that need it) |
| 6 | conflict or precondition failed (shadow mode, capability unsupported, integration locked or disabled, invalid state) |
| 7 | action failed (`failed`) or adapter error |
| 8 | action `unverified` |
| 9 | confirmation problem: expired, used, PIN required, invalid or locked |
| 10 | `hs doctor` found problems (warnings only exit 0 unless `--strict`) |
| 11 | integrity failure (backup verify, restore verify, audit verify, database check) |
| 12 | `hs status` only: the service runs but health is degraded (an enabled integration is not `ok`, or an alert of severity `critical` is active) |
| 70, 73, 75, 78 | service startup codes (section 3.2), returned by `hs serve`; 78 also from any command that finds the settings invalid or a key it needs missing |

### 10.3 Command tree

```
hs serve [--adapters real|fake] [--scenario NAME]       run the service in the foreground (launchd uses this)
hs status                                               same data as GET /api/v1/status
hs doctor [--strict]                                    checks below
hs devices list [--state S] [--q TEXT] [--type T] [--tag KIND:VALUE] [--group G] [--random] [--watched] [--always-on] [--unnamed] [--ip IP] [--limit N]
hs devices show <device>
hs devices set <device> [--name N] [--type T] [--notes N] [--pin-node MAC|auto]
                        [--offline-after SECONDS|default] [--watched on|off] [--always-on on|off] [--roams on|off]
                        [--infrastructure on|off]
hs devices field-history <device>
hs devices tag <device> [--add KIND:VALUE ...] [--remove KIND:VALUE ...]
hs devices history <device> [--days N] [--ips]
hs devices merge <survivor> <other> [--reason TEXT]
hs devices unmerge <device> <mac>
hs devices merge-suggestions ; hs devices dismiss-merge <merge_suggestion_id>
hs devices suggestions [<device>] ; hs devices accept <suggestion_id> ; hs devices reject <suggestion_id>
hs devices forget <device>
hs devices scan
hs groups list | show <group> | create <name> [--color C] [--description D] | update <group> [...]
hs groups delete <group> | add <group> <device>... | remove <group> <device>...
                                                        (update takes --watched on|off and --offline-after SECONDS|default)
hs presence [--cycles N] | pause | resume | unmatched [--source deco]
hs presence confirm-router-mac                          shows the pending gateway MAC and confirms it (presence FR-8.3)
hs oui import <dir>                                     import IEEE MA-L, MA-M, MA-S files from a local folder (no download)
hs events list [--type T] [--device D] [--since TIME] [--limit N]
hs events tail [--types PREFIXES]                        follows the SSE stream
hs alerts list [--status S] [--type T]
hs alerts show <alert> | ack <alert> | snooze <alert> --for DURATION | dismiss <alert> | reopen <alert>
hs alerts seen [--all | <alert>...]
hs digest [--date YYYY-MM-DD]
hs mesh nodes | clients [--node MAC] | topology
hs cellular status | radio [--since TIME] [--resolution R]
hs hiboost status | history [--booster ID] [--band B] [--since TIME] [--limit N]   read-only; exits 6 while the integration is off
hs router reservations
hs router install-key                                    prepares and confirms router.ssh_key.install (PIN)
hs router trust-host-key                                 shows the presented fingerprint, prepares router.host_key.trust (PIN)
hs speed list [--since TIME] | latest | profile [--days N] | correlation [--days N] | run [--server-id ID]
hs sync status                                          same data as GET /sync (per target: matched, in sync, open, write support)
hs sync list [--target deco] [--kind K] [--status open|ignored|closed|all] [--device D]
hs sync show <item_id>                                  includes the report-only instructions when the target cannot be written
hs sync check                                           runs sync.drift_check now (stored data only; no vendor call)
hs sync apply <item_id> [--to homesentinel|deco] [--yes]   prepares and confirms the item's action (safe write)
hs sync ignore <item_id> [--note TEXT] | unignore <item_id>
hs insights findings [--status S] | show <finding> | explain <finding> | summaries [--kind K] | weekly
hs insights run --since TIME --until TIME               run detectors over a range as a dry run (nothing stored, no hand-off)
hs insights eval [--model M]                            model evaluation over the golden set (insights FR-26.13 to FR-26.16; on the Mac)
hs integrations list | show <name> | test <name> | reset <name> | enable <name> | disable <name>
hs control catalog
hs control prepare <action> --target ID [--param KEY=VALUE ...]   prints action_id, confirmation_id, impact, expiry
hs control confirm <confirmation_id> [--wait SECONDS]             prompts for the PIN when the class needs it
hs control run <action> --target ID [--param KEY=VALUE ...]       prepare, show impact, ask y/N (and PIN), confirm
hs control request <action> --target ID [--param ...] --reason TEXT
hs control list [--status S] [--origin O]
hs control show <action_id>
hs control approve <action_id>                                    prepare from a request, show impact, confirm (PIN per class)
hs control reject <action_id> | cancel <action_id>
hs audit list [--category C] [--since TIME] | verify
hs config show [KEY] | set KEY VALUE | unset KEY | validate [--file PATH]
hs secrets list
hs secrets set <integration>/<field> [--username U]      value read from a hidden prompt or stdin pipe; PIN and typed-name prompts (security)
hs secrets verify [<integration>]
hs secrets set-pin                                        prompts for the current PIN (if set) and the new PIN twice
hs token rotate --scope cli|mcp                           PIN prompt (disruptive)
hs backup [--to DIR] | backup list | backup verify <file>
hs restore <file>                                         stops the service, keeps the current database as a pre-restore copy,
                                                          swaps in the backup, starts the service, reports counts (disruptive, PIN)
hs retention status | run [--dry-run | --confirm]         --confirm releases a pending dry run (disruptive, PIN)
hs import devices <file>                                  re-import a JSON export into an empty registry (presence NFR-8.2)
hs export devices|ip-history|presence|speedtests|events [--format json|csv] [--out FILE]
hs db check | upgrade | vacuum                            schema maintenance (not v1 migration)
hs service install | upgrade | rollback | uninstall | start | stop | restart
hs service logs [--follow] [--component C] [--level L]
hs mcp                                                    starts the MCP server on stdio (section 11)
hs migrate ...                                            reserved; subcommands defined by the migration spec
```

`hs speed run`, `hs sync apply`, `hs control run` and `hs control approve` are conveniences over prepare and confirm; they always show the impact and need an explicit `y` (or `--yes` for safe writes only; `--yes` is refused for disruptive and security classes, which always prompt for the PIN).

`hs migrate` is reserved for the [Migration spec v1](../migration/MIGRATION-SPEC-v1.md), which defines its subcommands (import, credentials, verify, compare, cutover, rollback and any others). `cli/commands/migrate.py` dispatches into `homesentinel.migration`. Schema maintenance uses `hs db`, never `hs migrate`.

`hs doctor` checks, each reported as `ok`, `warn` or `fail`: Python and venv version; settings validity; lock file and service state; launchd agent loaded; listeners bound to loopback only; `tailscale serve` configuration points at the proxy listener (via `tailscale serve status --json` when the CLI exists); allowlist non-empty; every enabled integration's Keychain items present; file permissions (section 8.8); database `quick_check`; last backup age under 36 h; audit chain head verifies; router host key pinned; proxy listener kind and the stored Tailscale daemon path and team identifier still match the running daemon (fail if not); no Tailscale Funnel for the service (fail); PIN set (warn); v1 services still running during shadow mode (informational); other interactive macOS accounts present (warn).

`hs service install` first checks the two required settings, `site.subnet` and `router.host`. If either is missing it asks for it on the TTY, offering the value in `$HS_HOME/migration/settings-proposed.toml` when `hs migrate` has written one, and validates the answers. When there is no `settings.toml` it creates one with both keys (mode 0600). When the file exists it does not rewrite it: it prints the lines to add and exits 78. Without a TTY it exits 78 naming the missing key. In both exit cases nothing is installed.

It then installs the current checkout as a release under `$HS_HOME/releases/<version>-<git sha>/` (its own venv and built UI), resolves the running Tailscale daemon's executable path and code-signing team identifier into `auth.proxy_peer_path` and `auth.proxy_peer_team_id`, probes whether `tailscale serve` accepts a Unix socket target (writing `server.proxy_listener = "tcp"` if not), and renders `deploy/launchd/com.homesentinel.v2.plist.template` into `~/Library/LaunchAgents/com.homesentinel.v2.plist` with the release's venv Python path, `RunAtLoad = true`, `KeepAlive = {SuccessfulExit = false}`, `ThrottleInterval = 30`, `ExitTimeOut = 30`, `ProcessType = Standard`, the log paths from section 1 and no secrets in `EnvironmentVariables`; generates the CLI and MCP tokens and the fingerprint key if absent; then runs `launchctl bootstrap gui/<uid>`.

`hs service upgrade` (disruptive, PIN) installs the current checkout as a new release, takes a backup, re-renders the plist to point at the new release and restarts the service; the previous release is kept. `hs service rollback` (disruptive, PIN) re-points the plist to the previous release and restarts; if the schema version changed in between, it first restores the `pre-upgrade-<from>-<to>-<timestamp>.db` backup (section 3.2 step 6), because migrations are forward-only. `hs service start` also clears a crash-loop hold (section 3.2 step 0). All are audited (platform FR-27.9).

## 11. MCP server

### 11.1 Transport

- `hs mcp` runs a Model Context Protocol server over stdio (JSON-RPC 2.0, newline-delimited), implementing `initialize`, `notifications/initialized`, `tools/list`, `tools/call` and `ping` (tools capability only). The agent client launches it, for example `{"command": "<venv>/bin/hs", "args": ["mcp"]}`.
- It reads `platform/mcp_token` from the Keychain and calls the local API on `127.0.0.1:<server.port>`. It never opens the database and never holds other secrets. Calls are limited to `mcp.calls_per_min` (60); further calls in that minute return `rate_limited` (platform FR-32.7).
- If the service is down, every tool returns an error result with code `service_unavailable`.
- Every tool result is JSON text; network-sourced strings (hostnames, vendor names, Deco names, notes) are returned inside objects whose keys end in `_untrusted_text` so agents can treat them as data, not instructions. Results pass through the redactor.

### 11.2 Tools

Read tools (no side effects):

| Tool | Input | Output |
|---|---|---|
| `hs_status` | `{}` | `Status` |
| `hs_list_devices` | `{query?, state?, type?, tag?, group?, ip?, limit? (default 100)}` | `{devices: [Device], total}` |
| `hs_get_device` | `{device}` (id, MAC, IP or name) | `DeviceDetail` |
| `hs_device_history` | `{device, days? (7)}` | `{presence: {...}, ip_history: [...]}` |
| `hs_list_groups` | `{}` | `{groups: [...]}` |
| `hs_list_alerts` | `{status?, type?, limit? (50)}` | `{alerts: [Alert]}` |
| `hs_list_events` | `{type?, device?, since?, limit? (100)}` | `{events: [Event]}` |
| `hs_mesh_topology` | `{}` | topology object |
| `hs_cellular_status` | `{}` | cellular object |
| `hs_radio_history` | `{hours? (24), resolution?}` | `{items}` |
| `hs_hiboost_status` | `{}` | the `GET /hiboost` object; error `integration_disabled` while HiBoost is off |
| `hs_hiboost_history` | `{booster_id?, band?, hours? (24), limit? (100)}` | `{items}`; error `integration_disabled` while HiBoost is off |
| `hs_speed_history` | `{days? (7), resolution?}` | `{items, latest}` |
| `hs_speed_profile` | `{days? (14)}` | `{hours}` |
| `hs_sync_status` | `{target?, status? ("open"), limit? (100)}` | `{summary, items}` (`GET /sync` and `/sync/items`; names under `_untrusted_text` keys) |
| `hs_list_findings` | `{status? ("active"), limit?}` | `{findings}` |
| `hs_get_summary` | `{kind ("weekly_summary" or "finding_explanation"), id?}` (latest when no id) | `Summary` |
| `hs_integrations` | `{}` | `{integrations: [Health]}` |
| `hs_digest` | `{date?}` | `Digest` |
| `hs_audit_log` | `{category?, since?, limit? (50)}` | `{entries}` |
| `hs_action_catalog` | `{}` | catalog without security-class actions |
| `hs_list_action_requests` | `{status? ("requested")}` | `{actions}` |
| `hs_list_unmatched` | `{source?, limit? (100)}` | `{items}` (presence FR-2.2) |

Request tools (create records that the owner reviews; they never change a device or network setting):

| Tool | Input | Output | Effect |
|---|---|---|---|
| `hs_request_action` | `{action, target, params, reason}` | `{action_id, status: "requested", expires_at, how_to_approve}` | `POST /actions/requests`; only `safe_write` and `disruptive` actions; a security-class name is rejected as unknown |
| `hs_cancel_action_request` | `{action_id}` | `{action_id, status}` | cancels the caller's own pending request |
| `hs_suggest_device_metadata` | `{device, field ("friendly_name", "device_type", "notes"), value, note?}` | `{suggestion_id, status: "pending"}` | creates a `device_suggestions` row with `source = "agent"` |

The owner approves requests in the UI (the Approvals panel on Overview or the Approvals tab of Alerts and Events) or with `hs control approve <action_id>`. Security-class actions are never listed, requested or executed through MCP, and no MCP tool can confirm, change settings, read secret metadata, reset integrations or run backups.

## 12. Reserved

Removed in scope change 2; section number reserved.

## 13. Frontend architecture

### 13.1 Stack

React with TypeScript (strict), built by Vite, exact versions pinned in `web/package.json` at M0 (current majors at that time; React 19 and Vite 7 are the expected baseline). Node 22 LTS from `.nvmrc`. No server-side rendering; no dev server in production (ADR 0006).

### 13.2 Routing

`react-router` in library mode with `createBrowserRouter`. The UI has the nine pages of FR-36; tabs are sub-routes of their page and are not separate pages (dashboard FR-36.1). Each page or tab is registered by the work unit that builds it (section 15), so the registry is complete from M3 and the Findings tab joins in M5-04. A test enumerates the route table and asserts that every page has a navigation entry except Device detail (reached from links), and that every tab is reachable from its page.

| Route | Page (FR-36 name) |
|---|---|
| `/` | Overview (status strip, health score, digest, open alerts, Approvals panel for pending action requests, latest speed, name sync summary, recent findings (top 5), latest weekly summary) |
| `/devices` | Devices (table with search and filters, group filter) |
| `/devices/groups` | Devices: Groups tab (create, edit, membership; FR-7) |
| `/devices/:deviceId` | Device detail (metadata editing, suggestions, presence history, IP history, mesh pin, reservation, events) |
| `/topology` | Topology (mesh graph, nodes, client map) |
| `/cellular` | Cellular and Speed (radio now and history, speed history, hourly profile, correlation, run test; the HiBoost section is shown only while `integrations.hiboost.enabled` is true) |
| `/sync` | Sync (name sync between HomeSentinel and the Deco mesh: summary, drift items, proposed actions, apply, ignore, report-only instructions) |
| `/alerts` | Alerts and Events: Alerts tab |
| `/alerts/events` | Alerts and Events: Events tab |
| `/alerts/findings` | Alerts and Events: Findings tab (detector findings and explanations) |
| `/alerts/approvals` | Alerts and Events: Approvals tab (pending action requests from MCP: approve or reject, with impact) |
| `/integrations` | Integrations and Settings: Integrations tab (health, budgets, capabilities, test, reset) |
| `/integrations/settings` | Integrations and Settings: Settings tab (mutable settings, secret names and fingerprints) |
| `/audit` | Audit log (entries, chain verification) |

### 13.3 Data fetching

- `web/src/api/client.ts`: a `fetch` wrapper with relative base `/api/v1`, `credentials: "same-origin"`, header `X-HS-CSRF: 1` and `Content-Type: application/json` on writes, and mapping of the error envelope to a typed `ApiError`. Types come from `web/src/api/schema.d.ts` (generated, section 6.8).
- Server state uses TanStack Query. Query keys mirror paths (`["devices", filters]`, `["device", id]`, ...). Default `staleTime` 30 s. No polling of data that has events; the only timers are a consistency refetch of the visible page's queries every 5 minutes (dashboard FR-36.10) and `/status` every 60 s as a fallback when the stream is down. When the tab has been hidden for 5 minutes the stream is closed, and it resumes from its last event id when the tab is visible again.

### 13.4 SSE client

- `web/src/api/stream.ts` opens one `EventSource("/api/v1/events/stream")` for the app. The browser resends `Last-Event-ID` on reconnect.
- It keeps the highest event id seen and ignores any event with an id at or below it (defensive; the server already guarantees once).
- An event-to-query map invalidates queries: `device.*` invalidates `devices` and the affected `device`; `alert.*` invalidates `alerts` and `alertSummary`; `control.*` invalidates `actions` and the action; `integration.health_changed` invalidates `integrations` and `status`; `speedtest.completed`, `cellular.updated`, `mesh.updated`, `sync.*`, `finding.*`, `summary.created` invalidate their pages. `stream.reset` invalidates everything.
- Connection state (live, reconnecting, down) is shown in the status strip.

### 13.5 State and components

- No global store. Server state lives in TanStack Query; filters and tabs live in URL search parameters; theme and layout preferences live in a React context persisted to `localStorage`.
- Component kit in `web/src/ui/`: `Button`, `Table` (virtualized above 200 rows), `Badge`, `Tabs`, `Toast`, `Dialog` (wrapping `@radix-ui/react-dialog` for focus management), `ConfirmActionDialog` (renders the prepared target, impact, expiry countdown and, for security class, a PIN field), `TimeSeriesChart` (wrapping `uplot`), `TopologyGraph` (`d3-force` layout rendered as SVG), icons from `lucide-react`.
- Styling: CSS modules with CSS custom properties for light and dark themes. Layout works from 360 px wide (FR-37); tables collapse to cards below 640 px.

### 13.6 Build output and serving

- `npm --prefix web run build` writes `web/dist/`. `tools/build_web.py` copies it into `src/homesentinel/web_dist/` and writes `manifest.json` (path to SHA-256).
- `api/static.py` serves only paths listed in the manifest (no file system path resolution). `/assets/*` gets `Cache-Control: public, max-age=31536000, immutable`; any other non-API `GET` returns `index.html` with `Cache-Control: no-cache`.
- Headers on UI responses: `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`.
- Performance budget (NFR-4): initial JavaScript at most 250 KB gzip; routes other than Overview are lazy-loaded.

### 13.7 Tests

- Unit and component tests: Vitest with `jsdom`, Testing Library and `msw` for API mocks; files `web/src/**/*.test.ts(x)`; coverage with `@vitest/coverage-v8`.
- End to end: Playwright against the real backend in fake mode. `web/playwright.config.ts`:

```ts
import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: "http://127.0.0.1:18766",            // proxy listener, as tailscale serve would connect
    extraHTTPHeaders: { "Tailscale-User-Login": "e2e-owner@example.invalid" },
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "desktop-webkit", use: { ...devices["Desktop Safari"] } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
    { name: "iphone", use: { ...devices["iPhone 13"] } },     // WebKit (dashboard FR-37.5)
  ],
  webServer: {
    command: "uv run --project .. hs serve --adapters fake --scenario e2e",
    url: "http://127.0.0.1:18765/api/v1/healthz",
    reuseExistingServer: false,
    timeout: 60_000,
    env: { HS_HOME: "../.e2e-home", HS_SETTINGS: "./e2e/settings.e2e.toml" },
  },
});
```

`web/e2e/settings.e2e.toml` sets `site.subnet = "10.77.0.0/24"`, `router.host = "10.77.0.1"`, ports 18765 and 18766, `runtime.adapters = "fake"`, `auth.overlay_allowed_logins = ["e2e-owner@example.invalid"]` and `auth.extra_allowed_origins = ["http://127.0.0.1:18766"]`. Apart from the fake-mode peer-verification hook of section 6.4, there is no test-only authentication bypass: the e2e browser sends the identity header exactly as `tailscale serve` would, and every other check (allowlist, `Origin`, CSRF header, PIN) applies. The `e2e` fake scenario includes devices joining and leaving, a locked Deco breaker, Deco name drift and a pending MCP request, and a test-only fake PIN set in the `MemorySecretStore`.

Fake scenarios (`hs serve --adapters fake --scenario <name>`): `e2e` (above); `perf-500` (500 devices with tags, groups, presence and IP history, for the performance checks of section 14.2); `states-matrix` (every integration health state and reason, for the dashboard state tests); `parallel-run` (shadow mode with Deco names from a v1 import, for the parallel-run banner and the Sync page); `canary` (a canary in every `KEYCHAIN_ITEMS` entry, section 8.5).

## 14. Testing strategy and CI

### 14.1 Layers

| Layer | Location | What it covers | Runs in CI |
|---|---|---|---|
| Unit | `tests/unit/` | pure functions and domain logic with an injected clock: parsers, presence state machine, alert rules, budgets, breaker, backoff, redaction, audit hashing, settings validation | yes |
| Contract | `tests/contract/` | each adapter through `AdapterRunner` against recorded fixtures and against its fake: parsing, capabilities, budget refusal (for Deco, the fourth login in an hour is refused without a network call), breaker locking on auth failures, `WriteResult` statuses | yes |
| Integration | `tests/integration/` | the app with a temp `HS_HOME`, a temp database and fake adapters, via `httpx.ASGITransport` or real listeners: API endpoints, SSE resume and exactly-once, lifecycle (lock, integrity refusal, migrations), retention, backup and restore, CLI commands, MCP stdio | yes |
| Security | `tests/security/` | sockets, outbound allowlist, canaries, CSRF and Origin, proxy peer verification (ADR 0007), header spoofing on the local listener, scope enforcement for `agent_mcp`, PIN on every disruptive and security confirmation, step-up, PIN lockout | yes |
| Migration | `tests/migration/` | importer and credential migration against a synthetic v1 database built by `tests/migration/v1_builder.py` from the v1 schema (19 migrations, `001_init_devices.sql` to number 019, which deletes old integration credentials) with synthetic rows and a test Fernet key; never real data. The importer accepts any v1 schema up to 019 and refuses a newer one | yes |
| Performance | `tests/perf/` | NFR-4 checks below | yes |
| Web unit | `web/src/**/*.test.tsx` | components, hooks, SSE client dedupe, confirm dialog | yes |
| E2E | `web/e2e/` | full flows in desktop and phone viewports against fake mode | yes |
| macOS | marker `macos` | `lsof` socket listing, `osascript` notifications, Keychain round trip (only with `HS_KEYCHAIN_TESTS=1`) | macOS job; Keychain tests run on the owner's Mac |
| Live | marker `live` | real router and Deco, and HiBoost when enabled; one supervised call each | never in CI; run by the owner with `HS_LIVE=1` |

pytest configuration: `asyncio_mode = "auto"`, markers `macos`, `live`, `perf`, `slow`; default run excludes `live`. Tests never sleep on real time; they use the injected clock.

### 14.2 Performance checks (NFR-4)

- `tests/perf/test_device_list.py`: 500 seeded devices with tags, groups and presence; 50 sequential `GET /api/v1/devices?limit=500` calls over a real local listener; p95 under 200 ms.
- `tests/perf/test_presence_cycle.py`: fake router with 500 neighbor entries, 60 STALE entries to probe, and 100 ms simulated SSH latency per exec; one full cycle including writes completes in under 15 s (target under 5 s).
- `web/e2e/perf.spec.ts`: Overview first load against the built UI on the local proxy listener with an empty cache and the network throttled to the dashboard's overlay profile (20 Mbit/s, 60 ms round trip); the presence summary and the health score are visible within 2 s, median of 5 runs (dashboard NFR-4.70); initial JS bundle within the 250 KB gzip budget (checked from the Vite manifest).

### 14.3 CI workflow

`.github/workflows/ci.yml`, triggered on `push` to `main` and on `pull_request`. Jobs run in parallel; the whole workflow stays under 10 minutes (NFR-7).

| Job | Runner | Steps |
|---|---|---|
| `python` | ubuntu-latest | `uv sync --frozen`; `uv run ruff check .`; `uv run ruff format --check .`; `uv run mypy --strict src`; `uv run pytest -m "not macos and not live" --cov=homesentinel --cov-fail-under=85` |
| `web` | ubuntu-latest | `npm ci` in `web/`; `npm run lint`; `npm run typecheck`; `npm run test -- --run --coverage`; `npm run build` |
| `e2e` | ubuntu-latest | after `python` and `web`: build UI, `npx playwright install --with-deps chromium webkit`, `npx playwright test` |
| `docs-truth` | ubuntu-latest | `uv run python tools/gen_openapi.py --check`; `uv run python tools/gen_reference.py --check` (CLI, settings, events, actions and health-score references); `uv run python tools/check_docs_truth.py` (README generated blocks: route count, CLI commands, settings key count, event types, schema migrations); `uv run python tools/scan_secrets.py .` |
| `macos` | macos-latest | `uv sync --frozen`; `uv run pytest -m macos -q` |

A job, or a step inside one, whose folder or tool does not exist yet passes with a notice instead of failing: `web` and `e2e` until M0-15 adds `web/`, each `docs-truth` tool until the unit that creates it (M0-09 or M0-16), and a pytest run that collects no tests (exit code 5). The complete workflow is therefore written once, in M0-01, and later units do not edit it.

`tools/ci.sh` runs the same steps locally (all jobs except `macos` on Linux; all on the Mac), with the same rule for missing parts.

Coverage targets: Python line coverage at least 85 percent overall; at least 95 percent branch coverage for `adapters/runner.py`, `adapters/budget.py`, `adapters/breaker.py`, `api/auth.py`, `domain/actions.py`, `domain/audit.py`, `domain/presence.py` and `secrets/redact.py`; web statement coverage at least 70 percent (Vitest thresholds).

## 15. Work breakdown

Foreman builds the project from this section. Each active unit becomes one GitHub issue and one pull request, and a pull request merges only when CI (section 14.3) passes. A unit starts after every unit in its "Depends on" column has merged. Reserved ids become no issue.

Each unit is small, touches the listed files (plus their tests), and is done when its acceptance commands pass and `bash tools/ci.sh` stays green. Acceptance commands marked "on the Mac" are run by the owner after the merge and do not block the pull request. Where real devices are not reachable, read fixtures are synthesized as section 4.6 describes. Paths under `src/homesentinel/` are abbreviated by dropping that prefix. Units that implement the migration spec name it as their source of detail. Units with external writes (M3-02, M3-04, M3-09) test them against the fakes and synthesized fixtures until cutover (section 4.6); their live proofs and the recorded write fixtures come after cutover, at the M4 gate.

### M0 Foundations

| Unit | Title | Files in scope | Depends on | Acceptance | Risk |
|---|---|---|---|---|---|
| M0-01 | Repository scaffold, pins, CI workflow and local CI script | `pyproject.toml`, `uv.lock`, `.python-version`, `.nvmrc`, `__init__.py`, `version.py`, `ids.py`, `timeutil.py`, `tools/ci.sh`, `.github/workflows/ci.yml` (the complete workflow of section 14.3; **the owner must push this file by hand**, so the pull request gives its full content and waits for that push) | none | `uv sync --frozen && uv run pytest tests/unit/test_ids.py -q && bash tools/ci.sh --python-only` | low |
| M0-02 | Typed settings and loader | `config/schema.py`, `config/loader.py`, `config/mutability.py` | M0-01 | `uv run pytest tests/unit/config -q` (includes: a missing `site.subnet` or `router.host` fails naming the key) | low |
| M0-03 | Secret store, Keychain, item registry, fingerprints | `secrets/store.py`, `secrets/keychain.py`, `secrets/memory.py`, `secrets/names.py`, `secrets/fingerprint.py` | M0-01 | `uv run pytest tests/unit/secrets -q`; on the Mac: `HS_KEYCHAIN_TESTS=1 uv run pytest -m macos tests/integration/test_keychain_macos.py -q` | medium |
| M0-04 | Redaction layer and JSON logging | `secrets/redact.py`, `runtime/logging.py` | M0-03 | `uv run pytest tests/unit/test_redact.py tests/unit/test_logging.py -q` | medium |
| M0-05 | Connections and single writer | `db/connection.py`, `db/writer.py` | M0-01 | `uv run pytest tests/unit/db/test_writer.py -q` | medium |
| M0-06 | Migration runner and full initial schema | `db/migrate.py`, `db/migrations/0001_init.sql` | M0-05 | `uv run pytest tests/unit/db/test_schema.py -q` (tables, indexes, triggers, CHECKs, checksum refusal) | medium |
| M0-07 | Lock file, lifecycle, scheduler, `hs serve` | `runtime/lockfile.py`, `runtime/lifecycle.py`, `runtime/scheduler.py`, `runtime/jobs.py`, `db/repos/jobs.py`, `__main__.py` | M0-02, M0-06 | `uv run pytest tests/integration/test_lifecycle.py tests/unit/test_scheduler.py -q` (includes: `hs serve` without a required key exits 78 naming it) | medium |
| M0-08 | Adapter contract and runner | `adapters/base.py`, `adapters/runner.py`, `adapters/budget.py`, `adapters/breaker.py`, `adapters/backoff.py`, `db/repos/integrations.py` | M0-04, M0-05 | `uv run pytest tests/contract/test_runner.py -q` | high |
| M0-09 | Fixture recorder, sanitizer, secret scanner, fake registry | `adapters/fixtures.py`, `adapters/registry.py`, `tools/record_fixtures.py`, `tools/scan_secrets.py` | M0-08 | `uv run pytest tests/unit/test_fixtures_sanitizer.py -q && uv run python tools/scan_secrets.py fixtures` | medium |
| M0-10 | App, two listeners, proxy peer verification, auth, errors, pagination, status | `runtime/app.py`, `runtime/peer.py`, `api/auth.py`, `api/errors.py`, `api/pagination.py`, `api/v1/status.py` | M0-03, M0-07 | `uv run pytest tests/integration/test_auth.py tests/security/test_csrf.py tests/security/test_proxy_peer.py -q` | high |
| M0-11 | Event bus, events API, SSE with resume | `domain/events.py`, `db/repos/events.py`, `api/v1/events.py`, `api/v1/stream.py` | M0-05, M0-10 | `uv run pytest tests/unit/test_events.py tests/integration/test_sse.py -q` (exactly once, resume, reset) | medium |
| M0-12 | Audit hash chain and API | `domain/audit.py`, `db/repos/audit.py`, `api/v1/audit.py` | M0-06, M0-10 | `uv run pytest tests/unit/test_audit_chain.py tests/integration/api/test_audit.py -q` | medium |
| M0-13 | `hs` skeleton and service install | `cli/main.py`, `cli/client.py`, `cli/output.py`, `cli/commands/{status,config,secrets,token,doctor,db,service,audit}.py`, `deploy/launchd/com.homesentinel.v2.plist.template` | M0-10, M0-12 | `uv run pytest tests/integration/cli/test_cli_basic.py tests/unit/test_plist_render.py -q` (includes: `hs service install` asks for the required settings, and without a TTY exits 78) | low |
| M0-14 | Security test suite | `tests/security/test_sockets.py`, `tests/security/test_outbound.py`, `tests/security/test_canaries.py`, `tests/security/test_scopes.py`, `tests/security/test_proxy_peer.py`, `tests/unit/test_import_graph.py` | M0-09, M0-11, M0-13 | `uv run pytest tests/security -q` | medium |
| M0-15 | Web scaffold, static serving, package build | `web/` scaffold (`package.json`, configs, `src/main.tsx`), `tools/build_web.py`, `api/static.py` | M0-10 | `npm --prefix web ci && npm --prefix web run test -- --run && npm --prefix web run build && uv run python tools/build_web.py && uv run pytest tests/integration/test_static.py -q` | medium |
| M0-16 | Generated references and docs-truth check | `tools/gen_openapi.py`, `tools/gen_reference.py`, `tools/check_docs_truth.py`, `docs/reference/*`, `README.md` generated blocks | M0-10, M0-13 | `uv run python tools/gen_openapi.py --check && uv run python tools/gen_reference.py --check && uv run python tools/check_docs_truth.py` | low |
| M0-17 | Security PIN: scrypt hash, constant-time check, shared lockout, `hs secrets set-pin` and the PIN prompt | `domain/pin.py`, `cli/commands/secrets.py` (`set-pin`), `cli/commands/token.py` (PIN prompt for `rotate`) | M0-03, M0-12, M0-13 | `uv run pytest tests/unit/test_pin.py tests/integration/cli/test_pin_cli.py -q` (hash format, 6-digit minimum, `pin_not_set`, lockout after `auth.pin_max_attempts` shared by the API and the CLI, prompt only on a TTY) | high |

### M1 Presence core

| Unit | Title | Files in scope | Depends on | Acceptance | Risk |
|---|---|---|---|---|---|
| M1-01 | OUI adapter, bundled registry and local import | `adapters/oui/adapter.py`, `adapters/oui/importer.py`, `adapters/oui/data/oui.csv`, `tools/update_oui.py` | M0-08 | `uv run pytest tests/contract/test_oui.py -q` (MA-S longest prefix, malformed import keeps the old copy, no outbound request) | low |
| M1-02 | Router SSH transport and command allowlist | `adapters/router/ssh.py`, `adapters/router/commands.py` | M0-08 | `uv run pytest tests/unit/router/test_commands.py tests/contract/test_router_ssh.py -q` (host key mismatch locks; injection attempts rejected) | high |
| M1-03 | Router parsers and presence fixtures | `adapters/router/parse.py`, `fixtures/router/presence-*/` | M1-02 | `uv run pytest tests/unit/router/test_parse.py -q` | low |
| M1-04 | Router presence adapter and fake | `adapters/router/adapter.py`, `adapters/router/fake.py` | M1-03 | `uv run pytest tests/contract/test_router.py -q` | medium |
| M1-05 | ARP fallback and home check | `adapters/arp/adapter.py`, `adapters/arp/parse.py`, `adapters/arp/fake.py`, `domain/home.py` | M0-08 | `uv run pytest tests/contract/test_arp.py tests/unit/test_home.py -q` | low |
| M1-06 | Registry: MAC aliases, IP history, suggestions, merges | `domain/registry.py`, `domain/correlation.py`, `db/repos/devices.py` | M0-06, M1-01 | `uv run pytest tests/unit/test_registry.py tests/unit/test_merge.py -q` | medium |
| M1-07 | Presence engine and `presence.cycle` job | `domain/presence.py`, `db/repos/presence.py`, `runtime/jobs.py` | M1-04, M1-05, M1-06, M0-07, M0-11 | `uv run pytest tests/unit/test_presence.py tests/integration/test_presence_cycle.py -q` (away mode, fallback labelling, hysteresis) | high |
| M1-08 | Alerts engine, lifecycle, notifications | `domain/alerts.py`, `db/repos/alerts.py`, `runtime/notify.py` | M1-07 | `uv run pytest tests/unit/test_alerts.py -q` (flapping suppression, events FR-10.7, is tested with an injected `flapping_device` finding until M5-01 provides the detector; notification text never contains a MAC address or part of one, including in the display name of an unnamed device, events FR-13.5) | medium |
| M1-09 | Devices, groups, presence and export API | `api/v1/devices.py`, `api/v1/groups.py`, `api/v1/presence.py`, `api/v1/export.py`, `db/repos/groups.py` | M1-06, M0-10 | `uv run pytest tests/integration/api/test_devices.py tests/integration/api/test_groups.py tests/integration/api/test_export.py -q` | medium |
| M1-10 | Alerts, digest and health score API | `api/v1/alerts.py`, `api/v1/digest.py`, `domain/digest.py`, `domain/health_score.py` | M1-08 | `uv run pytest tests/integration/api/test_alerts.py tests/unit/test_health_score.py -q` | low |
| M1-11 | CLI for devices, groups, presence, events, alerts, digest, export, `hs oui import` and `hs import devices` | `cli/commands/{devices,groups,presence,events,alerts,digest,export,oui,import_devices}.py` | M0-13, M1-01, M1-09, M1-10 | `uv run pytest tests/integration/cli/test_presence_cli.py tests/integration/cli/test_oui_cli.py tests/integration/cli/test_import_devices_cli.py -q` | low |
| M1-12 | Retention, rollups, backup and restore | `db/retention.py`, `db/backup.py`, `api/v1/backups.py`, `cli/commands/{backup,retention}.py` | M0-07, M0-17 | `uv run pytest tests/integration/test_retention.py tests/integration/test_backup_restore.py tests/integration/cli/test_retention_cli.py -q` | medium |
| M1-13 | Web shell: router, API client, SSE client, UI kit | `web/src/app/*`, `web/src/api/*`, `web/src/ui/*` | M0-15, M0-11 | `npm --prefix web run test -- --run src/app src/api src/ui` | medium |
| M1-14 | Overview and Alerts and Events pages | `web/src/pages/Overview/*`, `web/src/pages/Alerts/*`, `web/e2e/overview.spec.ts` | M1-13, M1-10 | `npm --prefix web run test -- --run src/pages/Overview src/pages/Alerts && npm --prefix web exec playwright test e2e/overview.spec.ts` | medium |
| M1-15 | Devices, Device detail and Groups pages | `web/src/pages/Devices/*`, `web/src/pages/DeviceDetail/*`, `web/e2e/devices.spec.ts` | M1-13, M1-09 | `npm --prefix web run test -- --run src/pages/Devices src/pages/DeviceDetail && npm --prefix web exec playwright test e2e/devices.spec.ts` | medium |
| M1-16 | Performance checks | `tests/perf/*`, `web/e2e/perf.spec.ts` | M1-07, M1-09, M1-14 | `uv run pytest tests/perf -q && npm --prefix web exec playwright test e2e/perf.spec.ts` | low |

### M2 Migration and read integrations

| Unit | Title | Files in scope | Depends on | Acceptance | Risk |
|---|---|---|---|---|---|
| M2-01 | v1 data importer (per the migration spec, sections 0 to 4) | `migration/{state,system,locate,v1schema,plan,snapshot,agents,macs,timeparse,tables,archive,merge,importer,reports}.py`, `db/migrations/0002_v1_migration.sql`, `cli/commands/migrate.py`, `tests/migration/v1_builder.py`, `fixtures/v1/` | M1-06, M1-12 | `uv run pytest tests/migration -q -k importer` (includes: a v1 schema at 019 or older is accepted and a newer one is refused; `hiboost_history` is archived unless the adapter registry offers a row mapper for it, which M2-07 adds) | high |
| M2-02 | Credential migration and verification (per the migration spec, sections 5 and 6) | `migration/v1secrets.py`, `migration/credentials.py`, `migration/verify.py`, `cli/commands/migrate.py` (`credentials`, `verify`) | M0-03, M0-17, M2-01, M2-03, M2-05, M2-10 | `uv run pytest tests/migration -q -k credentials` | high |
| M2-03 | Router JSON-RPC, cellular status, radio poll | `adapters/router/jsonrpc.py`, `domain/cellular.py`, `db/repos/cellular.py`, `api/v1/cellular.py`, `cli/commands/cellular.py`, `fixtures/router/jsonrpc-*/` | M0-13, M1-04 | `uv run pytest tests/contract/test_router_jsonrpc.py tests/integration/api/test_cellular.py tests/integration/cli/test_cellular_cli.py -q` | medium |
| M2-04 | Speed test adapter, job and API | `adapters/speedtest/*`, `domain/speed.py`, `db/repos/speed.py`, `api/v1/speed.py` | M2-03 | `uv run pytest tests/contract/test_speedtest.py tests/integration/api/test_speed.py -q` | low |
| M2-05 | Deco session and read adapter | `adapters/deco/*`, `fixtures/deco/*` | M0-08, M0-09 | `uv run pytest tests/contract/test_deco.py -q` | high |
| M2-06 | Mesh domain, poll job, correlation and API | `domain/mesh.py`, `db/repos/mesh.py`, `api/v1/mesh.py`, `cli/commands/mesh.py` | M0-13, M2-05, M1-06 | `uv run pytest tests/integration/api/test_mesh.py tests/integration/cli/test_mesh_cli.py tests/unit/test_correlation.py -q` | medium |
| M2-07 | HiBoost read adapter: optional, read-only, off by default (section 4.11) | `adapters/hiboost/{adapter,v1_import,fake}.py`, `db/migrations/0003_hiboost.sql`, `domain/hiboost.py`, `db/repos/hiboost.py`, `api/v1/hiboost.py`, `cli/commands/hiboost.py`, `web/src/pages/Cellular/hiboost/*`, `fixtures/hiboost/*`; one entry each in `adapters/registry.py`, `runtime/jobs.py` (`hiboost.poll`), `runtime/app.py`, `cli/main.py`, `config/schema.py`, `db/retention.py` and the Cellular page | M0-08, M0-09, M2-01, M2-10, M2-11 | `uv run pytest tests/contract/test_hiboost.py tests/integration/api/test_hiboost.py tests/integration/cli/test_hiboost_cli.py tests/unit/test_hiboost_isolation.py tests/migration/test_importer_hiboost.py -q && npm --prefix web run test -- --run src/pages/Cellular` (off by default: no adapter, job or request, API 409, section hidden; on: samples stored and shown in primary mode, polls skipped in shadow mode, where `POST /integrations/hiboost/test` and `POST /secrets/verify` for `hiboost` return 409 `shadow_mode` and the fake records zero calls; a missing field reads "not reported"; a renamed field gives `response_changed` and keeps the last reading; no write operation exists; v1 history archived when off, loaded into the table when on; login budget and breaker respected) | medium |
| M2-08 | Removed in scope change 2; id reserved | none | none | none | none |
| M2-09 | Removed in scope change 1; id reserved | none | none | none | none |
| M2-10 | Integrations, settings and secrets API and CLI | `api/v1/integrations.py`, `api/v1/settings.py`, `api/v1/secrets.py`, `cli/commands/integrations.py` | M0-08, M0-13, M0-17 | `uv run pytest tests/integration/api/test_integrations.py tests/integration/api/test_settings.py tests/integration/api/test_secrets.py -q` | medium |
| M2-11 | Topology and Cellular and Speed pages | `web/src/pages/{Topology,Cellular}/*`, `web/e2e/network.spec.ts` | M2-04, M2-06, M1-13 | `npm --prefix web run test -- --run src/pages && npm --prefix web exec playwright test e2e/network.spec.ts` | medium |
| M2-12 | Integrations and Settings page | `web/src/pages/Integrations/*`, `web/e2e/integrations.spec.ts` | M2-10, M1-13 | `npm --prefix web run test -- --run src/pages/Integrations && npm --prefix web exec playwright test e2e/integrations.spec.ts` | medium |
| M2-13 | Spike: a persistent Deco client rename path | `docs/spike/deco-client-rename.md` (findings: candidate paths such as the Deco app API or a node-local write, evidence, firmware), `fixtures/deco/client-rename-*/` when a path is found, `tests/contract/test_deco_client_name.py` | M2-05 | `uv run pytest tests/contract/test_deco_client_name.py -q` (with no proven path, `mesh.client_name.write` stays unsupported with reason `not_verified`); no Deco write from HomeSentinel before cutover; the result is recorded in Appendix A item 13 | high |
| M2-14 | Name sync engine, drift check job, API and CLI (read-only) | `domain/sync.py`, `db/repos/sync.py`, `api/v1/sync.py`, `cli/commands/sync.py`, `runtime/jobs.py` (`sync.drift_check`) | M1-06, M1-08, M2-06 | `uv run pytest tests/unit/test_sync.py tests/integration/api/test_sync.py tests/integration/cli/test_sync_cli.py -q` (matching, kinds, ignore, alert, no adapter call, item counts equal to the synthetic v1 names) | medium |
| M2-15 | Sync page and Overview sync summary | `web/src/pages/Sync/*`, `web/src/pages/Overview/SyncSummary*`, `web/e2e/sync.spec.ts` | M2-14, M1-14 | `npm --prefix web run test -- --run src/pages/Sync && npm --prefix web exec playwright test e2e/sync.spec.ts` | low |
| M2-16 | DHCP reservations read: `router.dhcp_sync` job, reservations API and CLI | `adapters/router/adapter.py` (reservation read), `adapters/router/parse.py` (`uci show dhcp`), `db/repos/cellular.py` (`dhcp_reservations`), `api/v1/cellular.py` (`GET /router/reservations`), `api/v1/devices.py` (the `reservation` field), `cli/commands/router.py` (`hs router reservations`), `runtime/jobs.py` (`router.dhcp_sync`), `fixtures/router/dhcp-reservations/`, `fixtures/router/dhcp-orphans/` | M1-04, M1-09, M2-03 | `uv run pytest tests/contract/test_router_reservations.py tests/integration/api/test_reservations.py -q` (named and anonymous sections, a section with two MACs, orphaned and stale reservations per `router.reservation_stale_days`, one shared SSH connection, no write) | low |
| M2-17 | Parallel-run comparison `hs migrate compare` (per the migration spec, section 7.2) | `migration/compare.py`, `cli/commands/migrate.py` (`compare`) | M2-01, M2-14, M2-16 | `uv run pytest tests/migration -q -k compare` | medium |

### M3 Controls

| Unit | Title | Files in scope | Depends on | Acceptance | Risk |
|---|---|---|---|---|---|
| M3-01 | Action catalog, prepare and confirm (with the M0-17 PIN check and step-up), requests | `domain/actions.py`, `db/repos/actions.py`, `api/v1/actions.py` | M0-12, M0-17, M2-10 | `uv run pytest tests/unit/test_actions.py tests/integration/api/test_actions.py -q` (TTLs, single use, principal binding, PIN lockout, shadow refusal, audit rows) | high |
| M3-02 | Router actions: reservations, key install, host key trust | `adapters/router/adapter.py` (writes), `domain/actions.py` handlers | M3-01, M2-03, M2-16 | `uv run pytest tests/contract/test_router_writes.py -q` (verified, unverified and failed read-backs) | medium |
| M3-03 | Removed in scope change 1; id reserved | none | none | none | none |
| M3-04 | Mesh steering and node reboot | `adapters/deco/adapter.py` (writes), handlers | M3-01, M2-06 | `uv run pytest tests/contract/test_deco_writes.py -q` | high |
| M3-05 | Removed in scope change 1; id reserved | none | none | none | none |
| M3-06 | CLI control, secrets, router and speed run commands | `cli/commands/{control,secrets,router,speed}.py` | M3-01, M2-04 | `uv run pytest tests/integration/cli/test_control_cli.py -q` (PIN prompt only on a TTY; `--yes` refused for disruptive) | medium |
| M3-07 | Confirm dialogs, Approvals panel and tab, Audit log page | `web/src/ui/ConfirmActionDialog.tsx`, `web/src/pages/Overview/Approvals*`, `web/src/pages/Alerts/Approvals*`, `web/src/pages/Audit/*`, `web/e2e/controls.spec.ts` | M3-01, M1-14 | `npm --prefix web run test -- --run src/ui src/pages/Audit src/pages/Alerts && npm --prefix web exec playwright test e2e/controls.spec.ts` | medium |
| M3-08 | Name apply: HomeSentinel target, ignore, auto-apply | `domain/sync.py` (apply and auto-apply), `domain/actions.py` (`sync.homesentinel_name.set` handler), `web/src/pages/Sync/*` (apply controls) | M3-01, M2-15 | `uv run pytest tests/integration/test_sync_apply.py -q -k homesentinel` (read-back, field history source, auto-apply fills only empty names) | medium |
| M3-09 | Name apply: Deco target with report-only fallback | `adapters/deco/adapter.py` (client name write behind `mesh.client_name.write`), `domain/actions.py` (`sync.deco_name.set` handler) | M3-08, M3-04, M2-13 | `uv run pytest tests/contract/test_deco_client_name.py tests/integration/test_sync_apply.py -q` (two-poll persistence read-back, report-only refusal, shadow refusal, Deco budget respected) | high |

### M4 Cutover

| Unit | Title | Files in scope | Depends on | Acceptance | Risk |
|---|---|---|---|---|---|
| M4-01 | Removed in scope change 2; id reserved | none | none | none | none |
| M4-02 | Removed in scope change 2; id reserved | none | none | none | none |
| M4-03 | Removed in scope change 2; id reserved | none | none | none | none |
| M4-04 | Removed in scope change 2; id reserved | none | none | none | none |
| M4-05 | Cutover, rollback, retirement and parity checklist (per the migration spec, sections 7.4 and 8 to 10) | `migration/{parity,cutover,rollback,retire}.py`, `cli/commands/migrate.py` (`parity`, `cutover`, `rollback`, `retire`) | M2-01, M2-02, M2-17, M3-01 | `uv run pytest tests/migration -q -k "cutover or parity"` | high |

### M5 Insights and agents

| Unit | Title | Files in scope | Depends on | Acceptance | Risk |
|---|---|---|---|---|---|
| M5-01 | Detector framework and the six detectors (D1, D2, D4 to D7) | `domain/detectors/*`, `db/repos/findings.py` | M2-03, M2-04, M1-07 | `uv run pytest tests/unit/detectors -q` (each rule against synthetic series at, below and above threshold) | medium |
| M5-02 | Ollama adapter, explanations, weekly summary, insights API | `adapters/ollama/*`, `domain/summaries.py`, `db/repos/summaries.py`, `api/v1/insights.py`, `cli/commands/insights.py` | M5-01 | `uv run pytest tests/contract/test_ollama.py tests/integration/api/test_insights.py tests/integration/cli/test_insights_cli.py -q` (loopback-only validation, redacted inputs stored) | medium |
| M5-03 | MCP server | `mcp/server.py`, `mcp/tools.py`, `cli/commands/mcp.py` | M3-01, M2-07, M2-14, M2-16, M5-02 | `uv run pytest tests/integration/test_mcp.py -q` (initialize, tools/list without security actions, scope enforcement) | medium |
| M5-04 | Findings tab and weekly summary on Overview | `web/src/pages/Alerts/Findings*`, `web/src/pages/Overview/WeeklySummary*` | M5-02, M1-14 | `npm --prefix web run test -- --run src/pages` | low |

Totals: M0 17, M1 16, M2 15 (of 17 ids), M3 7 (of 9 ids), M4 1 (of 5 ids), M5 4; 60 active units. Reserved ids: M2-09, M3-03 and M3-05 (scope change 1); M2-08 and M4-01 to M4-04 (scope change 2).

## Appendix A. Open technical items

These facts are unverified. Each is resolved inside the work unit named, before that unit's code is merged, and recorded in a new version of this spec if it changes a name or rule.

| # | Item | Resolved in | Default if unresolved |
|---|---|---|---|
| 1 | Removed in scope change 2; number reserved | none | none |
| 2 | Whether `security -i` accepts `add-generic-password ... -X <hex>` on stdin on the installed macOS (section 8.4) | M0-03 | `ctypes` calls to `SecItemAdd` and `SecItemCopyMatching` |
| 3 | Whether the installed Tailscale build can target a Unix socket from `tailscale serve` on macOS (section 6.4) | M0-10 (`hs service install` probe, `hs doctor` check) | TCP proxy listener on `127.0.0.1:8766`, with the same peer verification |
| 4 | Router JSON-RPC module and method names (section 4.7) | M2-03, from v1's `services/chester_client.py`; confirmed by fixtures recorded on the Mac | the names in v1's client |
| 5 | Deco local API forms and handshake details (section 4.10) | M2-05, from v1 `backend/CLAUDE.md` and `services/deco_client.py` | none |
| 6 | Removed in scope change 2; number reserved | none | none |
| 7 | Removed in scope change 2; number reserved | none | none |
| 8 | Router `authorized_keys` path used by v1's setup script (section 4.7) | M3-02 | `/etc/dropbear/authorized_keys` |
| 9 | Whether v1 has a `SECURITY_PIN` value anywhere the credential migration can read (section 8.4) | M2-02 | owner sets a PIN once with `hs secrets set-pin` |
| 10 | Removed in scope change 2; number reserved | none | none |
| 11 | Which SSH commands on the router give the status and radio fields that v1 reads over JSON-RPC (templates `status_read`, `radio_read`, section 4.7) | M2-03 | JSON-RPC for each read with no SSH equivalent, within its 6 per hour login budget |
| 12 | How to identify the Tailscale daemon as the proxy peer on the installed macOS build: its executable path, its code-signing team identifier, and whether the peer of a `tailscale serve` connection is the daemon or a helper process (section 6.4, ADR 0007) | M0-10 | none; UI access stays closed (fails safe) until peer verification passes |
| 13 | A persistent Deco client rename path (section 4.10) | M2-13 (research, no live write), then the first supervised apply after cutover (proof across two polls) | report-only: the sync view shows instructions for renaming in the Deco app |
| 14 | HiBoost login, request signing, response fields and the temperature unit (section 4.11) | M2-07, from v1's `services/hiboost_client.py`; confirmed by fixtures recorded on the Mac | the format in v1's client; the integration stays off |
