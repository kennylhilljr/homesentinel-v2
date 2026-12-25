# HomeSentinel v2 Migration Spec (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18, revised 2026-12-24 (scope change 2) |
| **Implements** | [Migration from v1 PRD v1](../prd/components/PRD-migration-v1.md) (FR-38, FR-39, FR-40; goals G1, G2) |
| **Decisions** | [ADRs 0001 to 0007](../adr/) |
| **Related** | [Technical spec v1](../spec/SPEC-v1.md), [Acceptance test plan v1](../test-plan/TEST-PLAN-v1.md), [v1 repository](https://github.com/kennylhilljr/homesentinel) |

This spec defines the `hs migrate` command group, the `homesentinel.migration` package, the migration-owned tables and files, and the mapping of every v1 table, credential field and environment variable to its v2 destination. All other names (tables, Keychain items, settings keys, events, paths, exit codes) are the [technical spec's](../spec/SPEC-v1.md) and are used verbatim. Names this spec had to add are listed in Appendix B; the ones that other components depend on are already defined in the technical spec, as Appendix B notes. Where this spec and the technical spec disagreed on a name, the technical spec's name is used.

Scope change 1 (2026-10-18, parent PRD): home security and smart home control are not in v2.0. The home security credentials migrate as dormant Keychain items with no verification login (sections 5 and 6).

Scope change 2 (2026-12-24, parent PRD): Alexa is removed completely. The importer ignores Alexa data and credentials in the v1 database and lists them in its report as "not migrated" (section 4.7). Cutover and rollback involve only the host Mac. HiBoost is an optional, read-only integration, off by default (`integrations.hiboost.enabled = false`): the migration imports v1's `hiboost_history` only when the integration is enabled and otherwise writes it to an archive file (section 4.4). The v1 Deco names feed name sync (FR-22; section 4.2). Identifiers of removed checks, credential rows and preconditions stay reserved in this document.

Conventions: "spec N" cites the technical spec; "PRD FR-x" cites the migration PRD unless another PRD is named. `$V1` is the v1 installation folder, by default `~/Library/Application Support/HomeSentinel`; `--v1-root` changes it. It holds `app/` (the v1 code), `data/` (the database, the credential key and the certificates) and `venv/`. `$MIG` is `$HS_HOME/migration`. v1 table and column definitions are the SQL files in `backend/migrations/` of the v1 repository.

## 0. Vocabulary

### 0.1 Commands

```
hs migrate plan [--v1-root PATH] [--v1-db PATH] [--v1-naive-time utc|local]
hs migrate snapshot [--pause-v1] [--keep]
hs migrate import [--snapshot FILE] [--since last|<RFC 3339>] [--keep-snapshot] [--dry-run] [--no-restart]
hs migrate credentials [--copy-ssh-key] [--skip-disabled] [--no-restart]
hs migrate verify [--integration NAME ...] [--deco]
hs migrate compare
hs migrate parity --results FILE [--results FILE ...]
hs migrate cutover [--rehearsal] [--min-parallel-days N] [--no-auto-rollback]
hs migrate rollback [--keep-v2-shadow]
hs migrate retire [--min-stable-days N]
hs migrate status
```

Every subcommand accepts the global options of spec 10.1, including `--json`. Exit codes are spec 10.2: 0 success; 2 usage; 4 token; 5 service not running (for `verify`); 6 precondition or blocking finding (code in `error.code`); 7 adapter or step failure; 9 confirmation problem (PIN required, invalid or locked, ADR 0007); 11 integrity failure (snapshot, import balance, checksum, archive read-back).

Confirmations (ADR 0007, no exception for migration): `cutover`, `cutover --rehearsal`, `rollback` and `verify --deco` are disruptive and need the PIN at an interactive prompt plus the typed word; `retire` is security (PIN plus step-up); `credentials` is security (PIN plus step-up) when a PIN exists and otherwise uses the first credential entry exception of platform FR-28.9 (section 5.1). A PIN lockout (spec 6.6) refuses these commands until it ends.

### 0.2 Package layout (`src/homesentinel/migration/`)

| Module | Content |
|---|---|
| `state.py` | `$MIG/state.json` read and write, phase machine |
| `system.py` | `SystemRunner` protocol: `launchctl`, `lsof`, `ps`, `ssh-keygen`, `plistlib` reads; argument lists only, never a shell; a fake for tests |
| `locate.py` | v1 root, runtime, live database and log file detection |
| `v1schema.py` | the v1 migration names 001 to 019 and the table shapes after each one, copied from `backend/migrations/` of the v1 repository |
| `plan.py` | preflight checks PL-01 to PL-21 |
| `snapshot.py` | consistent snapshot (section 3) |
| `agents.py` | the record of v1's agents, stopping and restoring v1 (section 8.4) |
| `macs.py`, `timeparse.py` | MAC normalization; tolerant timestamp parsing |
| `tables.py` | per-table mappers and `V1_DEVICE_TYPE_MAP` |
| `archive.py` | v1 history archive files (section 4.4) |
| `merge.py` | three-way merge of curated device fields |
| `importer.py` | batch driver, progress, idempotency, verification report |
| `v1secrets.py` | key discovery, Fernet decryption, environment and `.env` readers, `FIELD_CANDIDATES` |
| `credentials.py` | credential mapping and Keychain writes |
| `verify.py`, `compare.py`, `parity.py` | sections 6 and 7; `PARITY_ROWS` mirrors PRD section 2.3 |
| `cutover.py`, `rollback.py`, `retire.py` | sections 8 to 10 |
| `reports.py` | report rendering (JSON and human), redaction pass before every write |

Only `cli/commands/migrate.py` imports this package (spec 2.1). The running service never imports it; where a service component must treat imported data specially, it does so from database contents (section 4.1, rule 7).

### 0.3 Files under `$MIG` (directories 0700, files 0600, created under `umask 077`)

| Path | Content |
|---|---|
| `$MIG/state.json` | phase, recorded owner inputs, pointers to the latest report of each step, rehearsal and cutover records, the record of v1's agents (section 8.4) |
| `$MIG/plan.json` | latest plan report (no secret values) |
| `$MIG/snapshots/v1-<UTC yyyymmddThhmmssZ>.db` and `.manifest.json` | scrubbed snapshot (no `app_settings` rows) and its manifest |
| `$MIG/reports/<step>-<run or date>.json` and `.txt` | reports of every step |
| `$MIG/settings-proposed.toml` | proposed `settings.toml` values from v1 (non-secret) |
| `$MIG/ssh/` | only with `credentials --copy-ssh-key` |
| `$MIG/archive/` | retirement archive (section 10) |

### 0.4 Tables (`db/migrations/0002_v1_migration.sql`)

```sql
CREATE TABLE v1_migration_runs (                 -- steps that write the v2 database
  run_id            TEXT    PRIMARY KEY,         -- mig_<ulid>
  step              TEXT    NOT NULL CHECK (step IN ('import','credentials','rehearsal','cutover','rollback','retire')),
  started_at        INTEGER NOT NULL,
  finished_at       INTEGER,
  status            TEXT    NOT NULL CHECK (status IN ('running','ok','failed','interrupted','refused')),
  snapshot_sha256   TEXT,
  snapshot_taken_at INTEGER,
  since_at          INTEGER,
  options_json      TEXT    NOT NULL DEFAULT '{}',
  summary_json      TEXT    NOT NULL DEFAULT '{}', -- counts, statuses, durations; never values
  report_path       TEXT
);
CREATE INDEX ix_v1_runs_step ON v1_migration_runs(step, started_at);

CREATE TABLE v1_id_map (                         -- v1 identifier to v2 record; the legacy reference
  v1_table      TEXT    NOT NULL,
  v1_id         TEXT    NOT NULL,                -- v1 primary key as text
  v2_table      TEXT    NOT NULL,
  v2_id         TEXT    NOT NULL,
  baseline_json TEXT,                            -- network_devices only: v1 curated values at last import
  first_run_id  TEXT    NOT NULL,
  last_run_id   TEXT    NOT NULL,
  updated_at    INTEGER NOT NULL,
  PRIMARY KEY (v1_table, v1_id)
);
CREATE INDEX ix_v1_id_map_v2 ON v1_id_map(v2_table, v2_id);

CREATE TABLE v1_import_issues (                  -- reject log, coercions, merges, overlaps, pending links
  id          INTEGER PRIMARY KEY,
  run_id      TEXT    NOT NULL,
  v1_table    TEXT    NOT NULL,
  v1_id       TEXT,
  kind        TEXT    NOT NULL CHECK (kind IN ('rejected','coerced','merged','skipped_overlap','pending','resolved','conflict')),
  reason      TEXT    NOT NULL,                  -- stable snake_case code, e.g. 'invalid_mac'
  detail_json TEXT    NOT NULL DEFAULT '{}',     -- field names, shape classes, non-secret values cut to 200 chars
  created_at  INTEGER NOT NULL,
  resolved_at INTEGER
);
CREATE INDEX ix_v1_issues_run ON v1_import_issues(run_id, v1_table, kind);
CREATE INDEX ix_v1_issues_pending ON v1_import_issues(kind) WHERE kind = 'pending';

CREATE TABLE v1_import_progress (                -- resume points, committed with each batch
  run_id     TEXT    NOT NULL,
  v1_table   TEXT    NOT NULL,
  last_key   TEXT,                               -- last v1 rowid processed, as text
  rows_done  INTEGER NOT NULL DEFAULT 0,
  done       INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0,1)),
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (run_id, v1_table)
);
```

Audit (spec 8.6): `actor_kind = 'migration'`, `actor_id = 'migration'`. Actions: `migration.pause` (section 8.4), `migration.import`, `migration.credentials`, `secret.migrate` (category `credential`, one per item), `migration.verify`, `migration.rehearsal`, `migration.cutover`, `migration.cutover_step`, `migration.rollback`, `migration.retire`, `migration.retire_step`. All others use category `migration`.

## 1. Principles

1. **v1 is never modified** (ADR 0001). No migration code opens a v1 file for writing, renames, deletes or changes the mode of one, before `hs migrate retire`. The only effects on v1 are launchd state changes at cutover, at rollback and during `snapshot --pause-v1` (`launchctl disable`, `bootout`, `enable`, `bootstrap`), which write launchd's own override database, not v1's files, and the SQLite read-lock protocol on v1's `-shm` file (section 3.3). `SystemRunner` has no write primitives for paths under `$V1`, v1's LaunchAgent plists or the router key files; a unit test asserts this by inspecting the runner's allowed calls.
2. **Snapshot only.** The v1 database is read only through a consistent snapshot (section 3). No query runs against the live file.
3. **Secrets stay in memory and the Keychain.** Credential rows are read only from in-memory snapshots, decrypted in memory with v1's key, written only through `SecretStore` (spec 8.4), and never displayed, logged, written to a file or passed in an argument list or environment variable. Every decrypted value is registered with the redactor (spec 8.5) before any other code sees it. Reports and the database get names, fingerprints (spec 8.4) and non-secret metadata only. Python cannot reliably wipe strings, so commands that hold secrets exit as soon as their work is done.
4. **Idempotent and resumable.** Every write is keyed (section 4.1). Every batch commits its data, its id-map rows and its progress row in one transaction. Re-running a finished step is a no-op; re-running an interrupted one finishes it.
5. **Every step verifies.** Each step ends with a check whose failure is an exit code, not a warning: snapshot integrity, import balance and checksums, Keychain read-back fingerprints, authentication results, comparison thresholds, cutover step checks.
6. **One writer** (ADR 0006). Steps that write the v2 database (`import`, `credentials`, `cutover`, `rollback`, `retire`, and `snapshot --pause-v1` for its audit entries) stop the v2 service if it is running (`hs service stop`), acquire `$HS_HOME/run/homesentinel.lock` exactly as the service does (spec 3.2 step 3), run an in-process `db/writer.py` writer, release the lock and start the service again (unless `--no-restart`). If the lock cannot be taken, they exit 6 with `service_running`. `verify` uses the running service's API for its checks and takes the same steps only to write its own audit entries, after the checks or after a wrong PIN. `plan`, `compare`, `parity` and `status` only read v2 through a read-only connection (spec 3.3) and write report files.

## 2. Preflight: `hs migrate plan`

The plan takes an in-memory snapshot (section 3.2, destination `:memory:`) and runs the checks below. It writes `$MIG/plan.json` and a human summary, records the owner inputs in `state.json`, and exits 6 if any blocking check fails. Later commands refuse to run when `plan.json` is older than 24 hours or has a blocking finding (`plan_stale`, `plan_blocked`).

| Check | What | How (read-only) | Blocking when |
|---|---|---|---|
| PL-01 | v1 root | `$V1` (or `--v1-root`) contains `app/backend/main.py`, the SQL files of `app/backend/migrations/` and `data/` | missing |
| PL-02 | v1 runtime | read `~/Library/LaunchAgents/com.homesentinel.backend.plist` and, if present, `com.homesentinel.watchdog.plist` and `com.homesentinel.frontend.plist` with `plistlib` (Label, ProgramArguments, WorkingDirectory, names of EnvironmentVariables, and the `DB_PATH` value, which is a path); `launchctl print gui/<uid>/<label>` for state and PID; `ps -axo pid=,ppid=,command=` for processes running `backend/main.py` or the Vite server on port 2026. Result: `launchd` (the backend PID belongs to the launchd job), `unmanaged` (a backend process outside launchd; its PID, working directory and command name are recorded) or `stopped`. v1 installs the backend and the watchdog today; only an older install has the frontend agent. The agents found are recorded in `plan.json` as `labels`, and sections 8 to 10 act only on those | two backend processes |
| PL-03 | live database | candidates: `$V1/data/homesentinel.db`, each plist `DB_PATH`, and `--v1-db`. For each: existence, size and mtime of the database and its `-wal`; `lsof -nP -Fpn -- <db> <db>-wal` for holders. `live` = held by a v1 backend PID. If no candidate is held (v1 stopped), the newest by WAL or database mtime is chosen with a warning. A plist `DB_PATH` that differs from the live file is a warning | two live candidates (`two_live_databases`); none exists |
| PL-04 | schema | `SELECT name FROM migrations ORDER BY id` equals the first n names of the list in `v1schema.py` (001 to 019), so any v1 schema up to 019 is accepted. Every table and column of that version exists (`PRAGMA table_info`); those that a later migration adds count as empty. Extra columns, and tables that section 4 does not name, are warnings listed by name | a migration newer than 019; a name that differs or is skipped; a missing table or column of the recorded version |
| PL-05 | row counts | row counts per table, listed in the plan so that the import report can be compared with them | never |
| PL-06 | timestamps | format classes of every timestamp column (`iso_offset`, `iso_naive`, `sqlite_naive`, `epoch_s`, `epoch_ms`, `unparseable`) with counts; v1 writes naive `YYYY-MM-DD HH:MM:SS[.ffffff]`, ISO without a zone and ISO with `+00:00`; the naive-time interpretation per table (section 4.1, rule 4) | a table with naive values fits neither interpretation and `--v1-naive-time` is absent |
| PL-07 | `ip_history` shapes | counts of fields in the expected shape (a list of `{ip, seen_at}` objects), of foreign shapes and of unparseable entries (section 4.3) | never |
| PL-08 | device types | distinct `device_type` values with counts (categorical labels, not secrets) and which ones neither `presence.device_types` nor `V1_DEVICE_TYPE_MAP` covers | never |
| PL-09 | `app_settings` keys | key names, classified as `credential` (`deco_credentials`, `chester_credentials`, `hiboost_credentials`, `alarm_com_credentials`), `not_migrated` (every key starting with `alexa_`), `setting` (`polling_config`) or `unknown` | never (unknown keys are listed for review) |
| PL-10 | key source | candidates in order: `CREDENTIAL_KEY` in the v1 environment (section 5.2), `$V1/data/.credential_key`, `$V1/app/backend/.credential_key`. A candidate must be 44 URL-safe base64 characters decoding to 32 bytes; the first that decrypts every encrypted `credential` row wins. A row may also hold plain JSON, which v1 accepts; it is parsed as it is. Reported: the winning source name and row classes; never the key | no candidate decrypts all encrypted rows (`key_mismatch`, listing which rows each candidate decrypts) |
| PL-11 | credential field names | for each `credential` record: JSON type and field names; which fields `FIELD_CANDIDATES` (section 5.4) maps; never values. `not_migrated` records are not decrypted or parsed | a record whose secret field is not identified (`field_not_found`) |
| PL-12 | environment names | names (the allowlist of section 5.2) set in each source: plist EnvironmentVariables, the unmanaged process environment (`ps -E -ww -o command= -p <pid>`, parsed for allowlisted names only), `$V1/app/.env` (names only); the effective source per credential item (section 5.2) | never |
| PL-13 | router key files | `~/.ssh/homesentinel_chester` (or `CHESTER_SSH_KEY`) and `~/.ssh/homesentinel_known_hosts` (or `CHESTER_SSH_KNOWN_HOSTS`): existence, owner, mode; key encrypted or not (`ssh-keygen -y -P "" -f <key>` exit status; output discarded); a known-hosts entry for `router.host` (or `[host]:port`) via `ssh-keygen -F`; key type and SHA-256 fingerprint of the pinned host key (public data) | key missing; no pinned entry; key group or world readable (section 5.6 gives the remedies) |
| PL-14 | router password pair | whether `CHESTER_SSH_PASSWORD` is set (v1 then uses it for SSH instead of the router password; C-08 migrates it) and, compared in memory, whether it equals the router password; result `separate_equal`, `separate_different` or `single` (informational) | never |
| PL-15 | reserved | Removed in scope change 2; id reserved | n/a |
| PL-16 | reserved | Removed in scope change 2; id reserved | n/a |
| PL-17 | disk | free space on the `$HS_HOME` volume at least 3 times (v1 database plus WAL) plus 500 MB | below |
| PL-18 | v2 state | `HS_HOME` exists with modes of spec 8.8; service installed (`com.homesentinel.v2`); `runtime.mode = "shadow"`; schema includes `0002_v1_migration`; `platform/fingerprint_key` present | any |
| PL-19 | v1 logs | paths of the files in `~/Library/Logs/HomeSentinel/`, for the Deco lockout check (section 6.3) | never |
| PL-20 | polling interval | v1 interval (the larger of `polling_config.polling_interval_seconds` and `POLLING_INTERVAL_SECONDS`, where an unset variable counts as 60) versus effective `presence.interval_s` | never (a shorter v2 interval is reported; import sets it, section 4.6) |
| PL-21 | HiBoost switch | `HIBOOST_ENABLED` in the environment v1 runs with (sources 1 and 2 of section 5.2; `.env` does not count, because v1 does not load it) versus `integrations.hiboost.enabled` in v2. v1 has HiBoost on unless the value, trimmed and in lower case, is `0`, `false`, `no` or `off`, so an unset variable counts as on. On in v1 and off in v2 is a warning, `hiboost_off_in_v2`: v1's booster history would go to an archive file instead of the HiBoost table (section 4) | never |

`plan.json` shape (abridged):

```json
{"schema": 1, "created_at": "...", "v1": {"root": "...", "runtime": "launchd", "labels": ["com.homesentinel.backend", "com.homesentinel.watchdog"],
  "live_db": {"path": "...", "size_bytes": 1048576, "wal_bytes": 65536, "holders": [{"pid": 412, "command": "python"}]},
  "schema_ok": true, "counts": {"network_devices": 150}, "naive_time": {"device_events": "utc", "speed_tests": "utc (inferred)"}},
 "credentials": {"key_source": "data_key_file", "rows": {"deco_credentials": "encrypted"},
  "fields": {"deco_credentials": {"mapped": ["password", "username", "mode", "local_endpoint"], "unmapped": []}},
  "env": {"DECO_PASSWORD": ["dotenv"]}, "not_migrated": ["alexa_credentials"]},
 "router_keys": {"key_mode": "0600", "encrypted": false, "host_key": {"type": "ssh-ed25519", "sha256": "SHA256:..."}},
 "owner_inputs": {"v1_naive_time": null},
 "findings": [{"id": "PL-03", "level": "warning", "code": "plist_db_path_differs", "detail": {}}]}
```

## 3. Snapshot: `hs migrate snapshot`

### 3.1 Options evaluated

| | A. Online backup API from a read-only connection (default) | B. Pause v1, copy `db`, `wal` and `shm` |
|---|---|---|
| Consistency | point-in-time: the backup runs inside one read transaction and sees exactly the commits that existed when it began, including those still only in the WAL | consistent only if v1 is fully stopped and the database and WAL are copied together |
| Effect on v1 | none on content; v1 keeps writing. The reader takes a read lock and may set a read-mark slot in `-shm`, exactly as any SQLite reader does | v1 is down for 10 to 30 seconds and misses up to one scan; its own clean shutdown checkpoints and may delete its WAL (v1's normal behavior, but a change of v1's files caused by our action); restart can fail |
| Secrets on disk | none if the destination is memory (section 3.2) | the copied files contain `app_settings` until scrubbed; deleted pages can survive in free pages and on the SSD |
| `shm` | not copied, not needed | copying it is pointless: it is a rebuildable index of the WAL; a stale copy can only force recovery |
| Failure modes | `SQLITE_BUSY` only during another connection's WAL recovery; a long-running read holds back v1's checkpoint for its duration | partial copy if v1 was not really stopped; copying the database without its WAL loses commits and can be inconsistent after a partial checkpoint |

**Decision.** Default is A. The fallback (`--pause-v1`, offered when A fails twice while v1 runs) is "pause and read": stop v1's agents as in section 8.2 step 4, confirm with `lsof` that no process holds the database, run A against the quiescent file, then start v1 again as in section 9 step 3. The pause writes the record of section 8.4 before it stops anything and restores v1 from it, also when the read fails or is cancelled. It is audited as `migration.pause` (section 8.4). If the pause is killed, running `hs migrate snapshot --pause-v1` again finishes the work and restores v1; `hs migrate rollback` restores v1 without a snapshot. When v1 is already stopped and no pause was interrupted, `--pause-v1` refuses with `v1_not_running` (exit 6): there is nothing to pause, and A reads the stopped database (section 3.2 step 1). Cutover step 5 and retirement read the same way, because v1 is already stopped there. Copying v1's files is never done.

### 3.2 Procedure

1. Open the live database with `sqlite3.connect("file:<path>?mode=ro", uri=True, timeout=5)`, then `PRAGMA query_only=ON`. If no process holds the file and no `-wal` exists (v1 stopped and checkpointed), open with `?mode=ro&immutable=1` instead, so that SQLite does not create `-wal` or `-shm` files in v1's directory.
2. Destination: `sqlite3.connect(":memory:")`. Run `src.backup(dst, pages=-1, sleep=0.25)` (one step, one read transaction) with a progress callback that aborts after 30 seconds. On `SQLITE_BUSY` the call retries; after the deadline the attempt fails (`snapshot_timeout`). Close the source immediately.
3. On the in-memory copy: `PRAGMA integrity_check` must return `ok` (`snapshot_integrity_failed`, exit 11); `PRAGMA foreign_key_check` rows are counted and reported, not fatal (the import handles orphan rows); PL-04 is repeated.
4. For `plan` and `credentials`: the in-memory copy is used directly and discarded at exit. Nothing is written to disk.
5. For `snapshot` and `import`: `DELETE FROM app_settings`, then `VACUUM INTO '$MIG/snapshots/.v1-<ts>.partial'`, which writes a fresh, compact file that never contained the credential pages; `PRAGMA quick_check` on the file; `SELECT count(*) FROM app_settings` must be 0; rename to `v1-<ts>.db`; write `v1-<ts>.manifest.json` with `taken_at`, `method` (`online` or `paused`), source path, source size and mtime, SHA-256 of the file, page size and row counts per table.
6. The file is deleted after a successful import unless `--keep` or `--keep-snapshot` is given. A failed or interrupted import keeps it for resume (section 4.6).

### 3.3 WAL and `shm`

- The snapshot contains every transaction committed before step 2 began, whether its pages are in the database file or only in the WAL. Transactions v1 commits during the copy are not included; the next import picks them up.
- While the read transaction is open, v1's automatic checkpoint cannot move past it, so v1's WAL can grow by the writes of that interval (normally well under a second).
- A read-only connection still participates in the WAL-index protocol: it maps `-shm`, takes a shared lock and may write a read-mark slot in it. This changes coordination bytes that v1's own SQLite rewrites constantly; it does not change the database or the WAL. The `-shm` file is therefore excluded from the "v1 unchanged" manifest of AT-MIG-01, and from nothing else.
- If `-shm` cannot be opened (permissions), A fails with `shm_unavailable` and the plan offers `--pause-v1`, or, if v1 is stopped, asks the owner to start v1 and run the command again.

## 4. Data import: `hs migrate import`

### 4.1 Rules

1. **Order.** `network_devices` (with MACs, presence state, IP history, suggestions, Deco names for name sync), `device_groups` and members, `device_events`, `device_alerts`, `speed_tests` (with radio samples), `hiboost_history` (imported or archived) and the archive of `alarm_com_devices` (section 4.4), settings, rollups for touched ranges, pending-issue resolution, retention guard.
2. **Batches.** At most 500 v1 rows per writer op (spec 3.3), read with `SELECT rowid, * FROM <t> WHERE rowid > ? ORDER BY rowid LIMIT 500` from the snapshot. Each op writes the v2 rows, their `v1_id_map` and `v1_import_issues` rows and the `v1_import_progress` row in one `BEGIN IMMEDIATE` transaction.
3. **No live publication.** The import runs while the service is stopped (section 1, rule 6); rows are written directly and nothing is handed to the event bus, so no SSE delivery and no notification can happen.
4. **Timestamps** (`timeparse.py`). Accepted: RFC 3339 with offset or `Z`; ISO 8601 or SQLite `YYYY-MM-DD HH:MM:SS[.ffffff]` without offset; epoch seconds (9 to 11 digits); epoch milliseconds (12 to 14 digits). Naive values are read as UTC or as `runtime.timezone` local time, chosen by the plan per table (PL-06): naive values are paired with zoned values written in the same minute (the same row's zoned column where one exists, such as `network_devices.last_seen`, which carries `+00:00`, or rows of other tables written in the same minute), and an interpretation fits when at least 95 percent of the pairs agree within 60 seconds. UTC is expected, and the importer verifies it per table. A table without zoned partners (for example `speed_tests`, ISO without a zone) takes the interpretation that fits every paired table and is reported `inferred`. If a table fits both or neither, the owner passes `--v1-naive-time`. Output is integer milliseconds UTC (spec conventions).
5. **MACs** (`macs.py`). Strip, lowercase, accept `:`, `-`, `.` or no separators, require 12 hex digits, emit `aa:bb:cc:dd:ee:ff`. Rejected: wrong length or characters (`invalid_mac`), all zeros, broadcast, multicast bit set (`non_unicast_mac`). `mac_is_random` is bit 0x02 of the first octet (spec 4.9).
6. **Idempotency keys** (table below). A key that already exists updates in place or is skipped; nothing is inserted twice.
7. **Imported events are marked.** Imported rows in `events` have `imported = 1` (spec 5.2) and negative ids (section 4.5). The SSE stream and replay (spec 6.7) never publish or replay rows with `imported = 1`. Detectors and alert rules ignore them (spec 7.2); the insights backfill (Insights FR-25.18) reads them explicitly.
8. **Overlap horizon.** Where v2 collects natively during the parallel run, v1 rows from that period are not imported: presence horizon `H_p = min(presence_cycles.started_at)` over cycles with `source IN ('router','arp_fallback')`. Rows at or after the horizon are counted `skipped_overlap`. Without native data there is no horizon.
9. **Three-way merge of curated fields** (`merge.py`). For `friendly_name`, `device_type`, `notes` and `pinned_mesh_node_mac`: `base` = the value in `baseline_json` from the last import (absent on first import), `v1` = the snapshot value after mapping, `v2` = the current v2 value. First import: if `v2` is empty (NULL, `''`, `'unknown'` for type), write `v1`; else if `v2 != v1`, keep `v2` and insert a `device_suggestions` row (`source = 'v1_import'`, the field, the v1 value) plus an issue `conflict`. Later imports: if `v2 == base`, write `v1`; if `v1 == base`, change nothing; if both differ, keep `v2` and add the suggestion. Then `baseline_json` := `v1`.
10. **Pre-import backup.** Before its first write, the import takes an online backup of the v2 database named `pre-migration-import-<timestamp>.db` with `db/backup.py`, so a bad import can be undone with `hs restore`.
11. **Retention guard.** The spec's single mechanism (spec 5.4, platform FR-34.4): after every successful import the importer sets `retention.dry_run_pending = true` (mutability `command`, spec 9.2). `retention.daily` then only records would-delete counts and emits `retention.dry_run` until the owner runs `hs retention run --confirm` (disruptive, PIN), which clears the marker.
12. **Dry run.** `--dry-run` imports into a copy of the v2 database made with `VACUUM INTO` in `$MIG/`, produces the report and deletes the copy.

| v1 table | Idempotency key |
|---|---|
| `network_devices` | `v1_id_map('network_devices', device_id)`; natural key normalized MAC through `device_macs.mac` |
| `ip_history` (column) | per device and MAC: delete rows with `source = 'v1_import'`, insert the parsed set, in one op |
| `device_groups`, members | `v1_id_map('device_groups', group_id)`; `group_members` primary key |
| `device_events` | `v1_id_map('device_events', event_id)` |
| `device_alerts` | `v1_id_map('device_alerts', alert_id)` |
| `speed_tests` | `speed_tests.v1_test_id` (UNIQUE); its radio sample is written in the same op |
| `hiboost_history` (HiBoost enabled) | the v1 `id`, stored in the HiBoost table's import column (technical spec 4.11) |
| `hiboost_history` (HiBoost off), `alarm_com_devices` | archive file per table and snapshot (section 4.4); each run writes the full table and replaces the previous migration-written archive only after the new one verifies |
| Deco names for name sync | `deco_client_names.client_mac`; a row with `source = 'poll'` is never replaced |
| suggestions | their UNIQUE keys (`INSERT OR IGNORE`) |
| settings | `settings.key`; never overwrites a row whose `updated_by` is not `migration` |

### 4.2 `network_devices` to `devices` and related tables

| v1 column | v2 destination | Rule |
|---|---|---|
| `device_id` | `v1_id_map` (`network_devices` to `devices`) | v2 id = the device that owns the MAC in `device_macs` (following `merged_into`), else a new `dev_<ulid>` with `origin = 'v1_import'` |
| `mac_address` | `devices.primary_mac` (new devices), `device_macs.mac` | rule 5. Two v1 rows normalizing to one MAC: the row with the newest `last_seen` is primary, empty curated fields are filled from the other, both v1 ids map to one device, issue `merged` (`duplicate_mac`) |
| (derived) | `devices.mac_is_random`, `device_macs.is_random` | rule 5 |
| `current_ip` | `devices.current_ip` only if v2 has none; `device_macs.last_ip` | valid IPv4, else NULL and issue `coerced` (`invalid_ip`) |
| `first_seen`, `last_seen` | `devices.first_seen_at` = min(v1, v2), `last_seen_at` = max(v1, v2); same on `device_macs` | unparseable `first_seen` falls back to `created_at`, then to the snapshot time, with issue `coerced` |
| `status` | `presence_state` for devices the import creates | `online` to `present` (`since_at` = `last_seen`), `offline` to `absent`, `unknown` to `unknown`; `last_present_at` = `last_seen`; existing rows untouched (the first v2 cycle re-evaluates) |
| `created_at`, `updated_at` | `devices.created_at` for new devices; `updated_at` = import time | |
| `friendly_name` | `devices.friendly_name` | trimmed, NFC; rule 9 |
| `device_type` | `devices.device_type` | `unknown` stays `unknown`. Lowercase, spaces and hyphens to `_`; values in the effective `presence.device_types` (default `DEFAULT_DEVICE_TYPES`, spec 5.2) kept; the importer never adds a type to that list; `V1_DEVICE_TYPE_MAP` synonyms (`smartphone`, `mobile` to `phone`; `laptop`, `desktop`, `pc` to `computer`; `smart_tv`, `television` to `tv`; `smart_speaker` to `speaker`; `smart_plug`, `outlet` to `plug`; `bulb`, `lamp` to `light`; `router`, `access_point`, `mesh`, `gateway` to `network`; `game_console` to `console`; `watch` to `wearable`; `sensor`, `smart_home` to `iot`); anything else becomes `other` plus `device_tags(kind 'tag', value 'v1-type:<value cut to 40>')` and issue `coerced` (`unmapped_device_type`); rule 9 on the mapped value |
| `vendor_name` | `devices.vendor` | OUI lookup first (spec 4.9); the v1 value only when the lookup returns none; a differing v1 value is kept in `baseline_json.v1_vendor` and listed in the report |
| `notes` | `devices.notes` | NULL to `''`; rule 9 |
| `hostname` | `devices.hostname` | only if v2 has none |
| `ip_history`, `ip_history_updated_at` | `device_ip_history` | section 4.3 |
| `deco_name` | `device_suggestions` (`source 'deco'`, field `friendly_name`); `deco_client_names` | the suggestion when non-empty and different from the resulting name (Mesh FR-16.10); for every non-empty value also a `deco_client_names` row (`client_mac` = the normalized v1 MAC, `name`, `source 'v1_import'`, `observed_at` = v1 `updated_at`), the Deco side of name sync until the first Deco poll (spec 5.5, FR-22.21) |
| `alexa_name`, `alexa_device_type`, `alexa_entity_id` | none | not migrated (scope change 2); the report lists the column names; the values are not read |
| `preferred_deco_node` | `devices.pinned_mesh_node_mac` | rule 5 on the value; NULL means automatic; a non-MAC value becomes NULL with issue `coerced`; rule 9 |
| `static_ip_enabled`, `reserved_ip` | `baseline_json` only | the router is the truth (`dhcp_reservations`, spec 3.5); used by the comparison report |
| (none in v1) | `devices.watched`, `always_on`, `roams`; `groups.watched` | 0 (v1 has no equivalent); the owner sets them in v2 |

`device_macs` rows for new MACs: `device_id = original_device_id` = the target device. `baseline_json` holds the v1 values of the four curated fields after mapping, plus `v1_vendor`, `static_ip_enabled` and `reserved_ip`.

### 4.3 `ip_history` JSON

The shape is a list of objects `{"ip": "<string>", "seen_at": "<string>"}`. After `json.loads` (NULL, empty or `[]` means no history):

- Each entry needs `ip` (a valid IPv4) and `seen_at` (parsed with rule 4 of section 4.1 under the `network_devices` interpretation). An entry missing either, or with an invalid value, is skipped with issue `rejected` (`ip_history_entry_invalid`, detail: index and reason). Extra keys are ignored and their names counted in the report.
- Any other JSON shape, or text that does not parse, rejects the whole field with issue `rejected` (`ip_history_unparseable`, detail: JSON type and length); the device itself is still imported. A field that is a JSON string holding the expected shape (double encoding) is decoded once and accepted with issue `coerced` (`ip_history_double_encoded`).

Building stints: sort the valid entries by `seen_at` (ties keep list order); merge consecutive entries with the same IP; a stint starts at its first `seen_at`; it ends 1 ms before the next stint's start, and the last stint ends at the later of its last `seen_at`, `ip_history_updated_at` and the device's `last_seen`. If `current_ip` differs from the last stint's IP, a final stint for `current_ip` runs from the later of that stint's end and `ip_history_updated_at` to `last_seen`. Rows: `device_ip_history(device_id, mac, ip, first_seen_at, last_seen_at, source = 'v1_import')`.

### 4.4 Other tables

**`device_groups`, `device_group_members` to `groups`, `group_members`**. New `grp_<ulid>`; `name` (an existing v2 group with the same name, case-insensitive, is reused and memberships are unioned, issue `merged`), `color`, `description = ''`, timestamps parsed; members through the device map (`added_at` = v1 `created_at`).

**`device_events` to `events`**. Rows at or after `H_p` are `skipped_overlap`. The import balances against the snapshot's own counts.

| v1 `event_type` | v2 `type` | Severity (spec 7.2) |
|---|---|---|
| `new_device` | `device.discovered` | notice |
| `connected`, `online` | `device.present` | info |
| `disconnected`, `offline` | `device.absent` | info |

`imported = 1`; `occurred_at` = parsed `timestamp` (unparseable: rejected); `subject_kind = 'device'`, `subject_id` = `device_id` = the mapped v2 device (an orphan v1 device id gives NULL with issue `coerced`, `orphan_device`, so the count still balances); `payload_json` = the catalog fields filled from v1 `metadata` when it parses as an object (keys `ip`, `mac`, `vendor`, `hostname`), others NULL, plus `"v1": {"event_id", "type", "description"}` (description redacted and cut to 500 characters); `evidence_json = [{"source": "v1_import", "v1_type": "<type>", "metadata": <parsed object or null, redacted, at most 2 KB>}]`. The `v1` payload field is an optional member of each device event payload model (Appendix B).

**`device_alerts` to `alerts`**. Rows created at or after `H_p` are `skipped_overlap`. Imported alerts are history: none is imported as an active alert, so v2 does not start with old offline alerts open (events PRD section 7).

| v1 | v2 |
|---|---|
| `alert_type = 'new_device'` | `type 'new_device'` |
| `alert_type = 'device_offline'` | `type 'device_offline'` |
| `alert_type = 'device_reconnected'` | no alert (events PRD section 7): represented by its referenced v1 event, already imported; counted as `merged` (`reconnected_alert_as_event`); if the event is missing, issue `coerced` (`reconnected_alert_without_event`) and nothing is written |
| `dismissed = 1` | `status 'dismissed'`, `dismissed_at` = v1 `updated_at` |
| not dismissed | `status 'resolved'`, `resolved_at` = v1 `updated_at` when it is later than `created_at`, else `created_at` (never the import time, so the reopen rule of spec 5.3 cannot reopen it at once) |
| `seen = 1` | `seen_at` = v1 `updated_at`; otherwise `seen_at` NULL |

`alert_id` = new `alr_<ulid>`; `dedupe_key` = `<type>:<device_id>`; `title`, `severity` and `detail` come from the same builder `domain/alerts.py` uses for live alerts, with `detail` noting "imported from v1"; `raised_event_id` = the mapped event id (negative) or NULL; `first_raised_at = last_raised_at` = `created_at`; `occurrences = 1`. Because every imported alert is closed, the unique index on active dedupe keys (spec 5.2) never conflicts with a native v2 alert, and the alert count equals v1's count less `device_reconnected` rows (AT-EVT-30). v2's own rules raise any alert that applies now (for example `device_offline` for a device the owner marks watched). One `alert_transitions` row per state reached (`actor 'migration'`, `note 'v1 import'`). On re-import, a v1 dismissal or seen flag is applied only if the v2 alert has no transition by an actor other than `migration`.

**`speed_tests` to `speed_tests` and `router_radio_samples`** (all rows imported, since v2 runs no scheduled test in shadow mode).

| v1 column | v2 column | Rule |
|---|---|---|
| `test_id` | `v1_test_id`; `test_id` = new `spd_<ulid>` | |
| `timestamp` | `started_at`; `finished_at` = `started_at` + `test_duration_seconds` when present | unparseable: rejected |
| (none) | `trigger` | `'v1_import'` |
| `error`, `download_mbps` | `status`, `error` | non-empty `error`: `failed` with the redacted error; NULL `download_mbps` and no error: `failed`, error `v1_no_result`; else `ok` |
| `download_mbps`, `upload_mbps`, `ping_ms`, `jitter_ms` | same | v1 values are already Mbps and ms |
| (none) | `packet_loss_pct` | NULL |
| `server_name`, `server_id`, `server_host`, `isp`, `external_ip` | same | `server_id` as text |
| `bytes_sent`, `bytes_received`, `test_duration_seconds` | `bytes_sent`, `bytes_received`, `duration_s` | |
| `cellular_*` | `router_radio_samples` row with `source 'v1_import'`, `sampled_at = started_at`, linked by `radio_sample_id` | written only if any of band, RSRP, RSRQ, SINR, CA, cell id is non-NULL |

Radio column mapping: `cellular_connection_type` to `connection_type`; `cellular_is_5g` to `is_5g` (truthy values `1`, `true`, `yes`); `cellular_band` to `band`; `cellular_ca_bands` to `ca_bands_json` (a JSON array of strings; a comma-separated string is split; anything else NULL with issue); `cellular_ca_count` to `ca_count`; `cellular_arfcn` to `arfcn`; `cellular_pcid` to `pci`; `cellular_cell_id` to `cell_id`; `cellular_mcc`, `cellular_mnc` to `mcc`, `mnc` as text; `cellular_rsrp`, `cellular_rsrq`, `cellular_sinr` to `rsrp_dbm`, `rsrq_db`, `sinr_db`; `rssi_dbm` NULL. Linked radio rows are kept as long as their test (spec 5.4).

**`hiboost_history`**. The destination depends on `integrations.hiboost.enabled` when the import runs.

- **Enabled.** Every row is imported into the HiBoost integration's own table (technical spec 4.11). The mapper lives in the HiBoost adapter folder and the importer calls it through the adapter registry, so that deleting the integration later leaves the importer unchanged. v1 columns: `id` (the idempotency key), `device_id`, `band`, `output_power_dl`, `output_power_ul`, `gain_dl`, `gain_ul`, `mgc_dl`, `mgc_ul`, `rf_switch`, `rf_status`, `iso_dl`, `iso_ul`, `overload_dl`, `overload_ul`, `temperature` and `timestamp`. An unparseable `timestamp` rejects the row. Values are copied without conversion. The integration keeps raw samples for 365 days and writes no summaries, so older imported rows are deleted once the retention dry run is confirmed. Work unit M2-07 builds this mapper.
- **Off (the default).** Every row goes to an archive file as described below. If the owner enables HiBoost while v1's database still exists, the next `hs migrate import` imports the full table.

**Archive files** (`hiboost_history` while HiBoost is off, and `alarm_com_devices` always). `archive.py` writes every row of the table from the snapshot, in `rowid` order, as one JSON object per line (all v1 columns with their v1 values, plus `rowid`; for `alarm_com_devices` the `raw_data` column is dropped because it may hold account details), gzip-compressed, to `$HS_HOME/data/archive/<table>-<snapshot taken_at, UTC yyyymmddThhmmssZ>.jsonl.gz` (directory 0700, file 0600, written to a `.partial` name and renamed after verification). Verification reads the file back, decompresses it and requires the line count to equal the snapshot's row count; a mismatch exits 11. The report records path, row count, uncompressed bytes and the SHA-256 of the file. Each import writes a fresh archive and deletes the previous one that the migration wrote only after the new one verifies, so the archive written by cutover step 5 is the final one; a table with 0 rows writes no file and is reported with count 0. The archive never holds a credential (credential rows live only in `app_settings`, which the snapshot drops), and no v2 component reads it.

### 4.5 Event ids for imported rows

`id = -10_000_000_000_000_000 + occurred_at_ms * 1000 + k`, where `k` (0 to 999) is the smallest value not yet used for that millisecond, in v1 `event_id` order. Ids are negative until the year 2286, increase with time (so ordering by id is chronological among imported rows), stay within the JavaScript safe-integer range, and never collide with the positive ids `AUTOINCREMENT` assigns (spec 5.2), which explicit negative ids do not advance.

### 4.6 Settings

Values with mutability `api` or `command` (spec 9.2) become database overrides with `updated_by = 'migration'`, never replacing an override someone else wrote. Values with mutability `file` go to `$MIG/settings-proposed.toml`; if `settings.toml` does not exist, the import writes it from the proposal (mode 0600), otherwise the report lists the differences and the owner merges them by hand. Non-secret environment values are read the same way as in section 5.2.

| v1 source | v2 key | Rule |
|---|---|---|
| `polling_config.polling_interval_seconds`, `POLLING_INTERVAL_SECONDS` | `presence.interval_s` | the v1 interval of PL-20, clamped to 30 to 600; never shorter than v1's during the parallel run (Presence FR-8.2). The larger value is taken because which of the two v1 runs at depends on its version and its last restart |
| `NETWORK_SUBNET` | `site.subnet` (file) | must be a valid CIDR /16 to /30 |
| `HOME_GATEWAY_IP`, `CHESTER_HOST`, chester record host | `router.host` (file) | must agree; disagreement is a finding |
| `HOME_LATENCY_MS` | `presence.home_check_max_rtt_ms` | clamped to 1 to 100 |
| `SPEEDTEST_INTERVAL_SECONDS` | `speedtest.interval_s` | clamped to the spec range; clamping reported |
| `RETENTION_DAYS` | `retention.events_days` | the larger of v1's value and v2's default (v2 keeps more, never less) |
| `CHESTER_PORT`, `CHESTER_USE_HTTPS`, chester record port and flags | `router.http_port`, `router.http_scheme` (file) | `CHESTER_VERIFY_SSL = false` with HTTPS is a finding: v2 needs `router.https_cert_sha256` |
| `CHESTER_SSH_PORT`, `CHESTER_SSH_USERNAME`, `CHESTER_SSH_KEY`, `CHESTER_SSH_KNOWN_HOSTS` | `router.ssh_port`, `router.ssh_username`, `router.ssh_key_path`, `router.known_hosts_path` (file) | only when they differ from the defaults; `CHESTER_SSH_HOST` must equal `router.host` |
| `DECO_LOCAL_ENDPOINT`, deco record endpoint | `deco.local_endpoint` (command) | written by the credential step (section 5.3, C-03) |
| `DECO_MODE`, deco record mode | none | `cloud` is a finding; v2 stays local (`deco.cloud_fallback_enabled = false`) |
| `RETENTION_CLEANUP_HOUR`, `LOCAL_SERVICE_POLL_INTERVAL_SECONDS`, `BACKEND_PORT`, `CORS_ORIGINS`, `HOMESENTINEL_SERVICE_CONTROLS_ENABLED`, `HOMESENTINEL_API_KEY`, `HOMESENTINEL_HOST`, `HOMESENTINEL_UI_PORT`, `HOMESENTINEL_FRONTEND_HOST`, `HOMESENTINEL_PROXY_TARGET`, `HOMESENTINEL_ALLOW_INSECURE_BIND`, `LOG_LEVEL` | none | listed as not carried, with the reason (PRD 2.4) |
| `DB_PATH` | none | used only to find v1's database (PL-03) |
| `HIBOOST_ENABLED` | none | not carried: v2 keeps its own `integrations.hiboost.enabled`. PL-21 warns when v1 has HiBoost on and v2 has it off, so that the owner can decide before the import |
| `HIBOOST_POLL_INTERVAL` | `integrations.hiboost.poll_interval_s` | only while HiBoost is on; clamped to the spec range. The import never changes `integrations.hiboost.enabled` |
| `HIBOOST_API_URL` | none | not carried: the integration uses its own default (technical spec 4.11) |
| `ALARM_COM_*` non-secret values | none | not carried: no home security setting exists in v2.0 (scope change 1) |
| `ALEXA_*`, `OAUTH_*` | none | not migrated (scope change 2) |

### 4.7 Not migrated

The report lists each of these with its row count and the reason.

| v1 data | Reason |
|---|---|
| `alexa_devices`, `alexa_device_links`; the `alexa_*` columns of `network_devices`; the `alexa_*` rows of `app_settings` | `not migrated`: Alexa is not in v2 (scope change 2). The report gives table names, key names and counts, never values |
| `speed_insights` | regenerated as findings by the insights backfill (Insights FR-25.18); the report lists their counts by `insight_type` |
| `local_service_events`, `local_service_samples` | disposable; v2 has its own status model (platform NFR-6.61) |
| `alarm_com_devices`; `hiboost_history` while HiBoost is off | archived to files, not imported (section 4.4) |
| `migrations` | schema check only (PL-04) |
| `app_settings` | credentials only, through section 5; not read by the import (scrubbed from its snapshot) |

The `alexa_*` rows of `app_settings` are counted by the credential step, because the import's snapshot has no `app_settings` rows.

### 4.8 Verification report

`$MIG/reports/import-<run_id>.json` and `.txt`; summary also in `v1_migration_runs.summary_json`.

- **Balance per table:** `source = imported + archived + merged + skipped_overlap + rejected + not_migrated`, where `imported` includes updated and coerced rows and `archived` counts rows written to an archive file and `not_migrated` counts the rows of section 4.7 that are left out. Any imbalance exits 11.
- **Devices:** v1 count, v2 devices mapped, named count (v1 rows with a non-empty trimmed `friendly_name`), duplicate-MAC merges, conflicts kept as suggestions.
- **Checksums** (SHA-256 hex): for names, notes and mapped types, the sorted lines `<normalized mac>\t<value or empty>\n` computed from the snapshot after the import's mapping and duplicate rules, and from v2 for the same MACs. MACs with a recorded `conflict` are excluded from both and listed. For speed tests, sorted lines `<v1_test_id>\t<download>\t<upload>\t<ping>` with three decimals. Unequal checksums exit 11.
- **Time ranges:** per series, v1 minimum and maximum timestamp and the v2 range of rows this run wrote, plus the horizon `H_p` used and the naive-time interpretation per table.
- **Archives:** per archived table, the path, row count (equal to the source count), uncompressed bytes and SHA-256 (section 4.4).
- **Name sync baseline:** devices with a friendly name, `deco_client_names` rows written, and how many of those equal the friendly name.
- **Row counts:** counts next to those of the plan (PL-05).
- **Issues:** counts by table, kind and reason; the first 50 per reason with v1 ids.

After a successful import: the issues of kind `pending` are retried, `rollup_range(kind, start_at, end_at)` (spec 5.4) recomputes `rollup_radio_hourly`, `rollup_radio_daily` and `rollup_speed_daily` for the hours and days the run touched, `retention.dry_run_pending` is set (section 4.1, rule 11), and the snapshot is deleted (section 3.2 step 6).

### 4.9 Incremental import and resume

- Every import takes a fresh snapshot. Small tables (devices, groups, events, alerts, settings) are re-evaluated in full on every run; the keys make this cheap and idempotent. `speed_tests` reads rows with `timestamp >= since`; an imported `hiboost_history` reads rows with `id` above the highest imported one; archived tables are rewritten in full (section 4.4). `--since last` (the default) means the previous successful import's `snapshot_taken_at` minus 600 seconds.
- **Resume.** If the newest import run is `running` or `interrupted` and its snapshot still exists with the same SHA-256, the next import resumes from `v1_import_progress.last_key` per table; otherwise it starts a new run, and the keys prevent duplicates. A run found `running` at start with no live process holding the lock is marked `interrupted`.
- **Budget.** A full import of the `full` synthetic scenario (section 11.1) completes in under 5 minutes on the host Mac, an incremental one in under 1 minute (NFR-3.80); `tests/migration/test_importer_perf.py` checks this.

## 5. Credential migration: `hs migrate credentials`

### 5.1 Procedure

1. Preconditions: plan current and without blocking findings; interactive TTY; local session on the Mac; confirmation. Writing credentials is security class (ADR 0007): when `platform/security_pin` exists, the PIN plus step-up (the PIN entered for this run and the word `migrate` typed); before any PIN exists, typing `migrate`, the first credential entry exception of platform FR-28.9 (this run may itself create the PIN from v1's, C-23). If the run ends with no PIN, its report and exit message name `hs secrets set-pin` as the required next step, and every later disruptive or security step refuses with `pin_not_set` until a PIN exists.
2. Take an in-memory snapshot (section 3.2 step 4).
3. Load the key (PL-10 order) into memory; decrypt every encrypted record of section 5.3; parse a record that holds plain JSON as it is. The `alexa_*` rows are counted by key name and not decrypted. A key that does not decrypt every encrypted row stops the step before any write (`key_mismatch`).
4. Read environment sources (section 5.2) for the allowlisted names.
5. Register every value with the redactor.
6. Resolve each item of section 5.3 by precedence, with the accounts of section 5.2 resolved together; build the item list.
7. Write the items in the fixed order: `platform/fingerprint_key` (generated if absent, `source 'generated'`), `router/*`, `deco/*`, `hiboost/*` (dormant while HiBoost is off), `alarmcom/*` (dormant) and `platform/security_pin`. For each item: compute the fingerprint (spec 8.4); compare with `secret_refs`; write only if needed (section 5.7); write through `SecretStore.set`; read back and compare fingerprints (`keychain_readback_mismatch` fails the item); then one writer op upserts `secret_refs` (`status 'present'`, or `'dormant'` for the `alarmcom` items and, while HiBoost is off, the `hiboost` item; `source 'migration'`, `username`, `fingerprint`, `last_set_at`), resets a `locked` breaker of that integration as `PUT /secrets` does (spec 6.5; dormant items have none), appends audit `secret.migrate` (detail: name, fingerprint, `source_kind`, v1 record name) and inserts event `secret.changed`.
8. Write settings: `deco.local_endpoint` (command key); non-secret record fields go to `settings-proposed.toml` (section 4.6).
9. Write the report (section 5.7), drop all values, exit.

### 5.2 Sources and precedence

v1 reads `os.getenv` first and falls back to the database; its backend does not load `.env`. The effective value of each item is therefore taken in this order:

1. `launchd_env`: the `EnvironmentVariables` of v1's backend plist, when v1 runs under launchd;
2. `process_env`: the environment of an unmanaged v1 backend process, read with `ps -E -ww -o command= -p <pid>` and parsed only for allowlisted names (a value runs until the next ` NAME=` of an allowlisted name); if the output carries no environment, the source is reported `unreadable`;
3. `app_settings_encrypted` or `app_settings_plain_json`: the database record, stored either encrypted or as plain JSON;
4. `dotenv`: `$V1/app/.env` (comments, `export` prefix and single or double quotes handled), used only when the value is absent from all of the above, and marked in the report because v1 did not use it at runtime.

**Pairs.** v1 uses the username and password of the Deco, HiBoost and home security accounts from the environment only when both are set, and the database record otherwise. C-01 with C-02, C-11 with C-12 and C-13 with C-14 are therefore each resolved together, and a username and a password from two sources are never combined:

- The environment and `.env` count only if they hold both values. A lone value there is not carried and is reported as a finding by variable name.
- Without a complete pair in the environment, the database record is used as it is if it holds a password, as v1 does. If it has no username, the password is still carried and the missing username is the finding `username_missing`.
- `.env` is used only if neither the environment nor the record gives a password by these rules.

The values that belong to an account follow it. C-03, C-04 and C-15 take their variable only from the source whose pair is used, the environment or `.env`, and otherwise the record's value. If such a pair is used and `DECO_LOCAL_ENDPOINT` is not set, the record's endpoint is carried; if `ALARM_COM_2FA_COOKIE` is not set, the record's cookie is carried only when the record has the same username.

**Router.** v1 takes the router account from the environment as soon as `CHESTER_PASSWORD` is set there, and from the database record otherwise. C-06 and C-07 therefore come from the source that gave C-05. A username that is missing there is `admin`, v1's default.

The allowlist is the variables named in sections 4.6 and 5.3, except those marked "not migrated".

### 5.3 Mapping

| # | v1 source | Field | v2 destination | Transformation |
|---|---|---|---|---|
| C-01 | `deco_credentials`, `DECO_PASSWORD` | password | `deco/password` | none |
| C-02 | `deco_credentials`, `DECO_USERNAME` | username | `secret_refs.username` of `deco/password` | trimmed |
| C-03 | `deco_credentials`, `DECO_LOCAL_ENDPOINT` | local endpoint | setting `deco.local_endpoint` | normalized to `http://<ipv4>`; must be inside `site.subnet`; otherwise left empty (discovery) with a finding |
| C-04 | `deco_credentials`, `DECO_MODE` | mode | report only | `cloud` is a finding |
| C-05 | `chester_credentials`, `CHESTER_PASSWORD` | password | `router/password` | none |
| C-06 | `chester_credentials`, `CHESTER_USERNAME` | username | `secret_refs.username` of `router/password` | |
| C-07 | `chester_credentials`, `CHESTER_HOST`, `CHESTER_PORT`, `CHESTER_USE_HTTPS`, `CHESTER_VERIFY_SSL` | host, port, flags | settings proposal (section 4.6) | |
| C-08 | `CHESTER_SSH_PASSWORD` | value | `router/ssh_password` (spec 8.4), only when the variable is set | v1 uses it for SSH instead of the router password when set; in v2 it is used only by the `router.ssh_key.install` handler, which otherwise uses `router/password`; there is no general password fallback |
| C-09 | `CHESTER_SSH_KEY_PASSPHRASE` | value | `router/ssh_key_passphrase` | only if the key is encrypted (PL-13) |
| C-10 | `CHESTER_SSH_HOST`, `_PORT`, `_USERNAME`, `_KEY`, `_KNOWN_HOSTS` | non-secret | settings proposal | section 4.6 |
| C-11 | `hiboost_credentials`, `HIBOOST_PASSWORD` | password | `hiboost/password` | while `integrations.hiboost.enabled` is false: dormant, status `migrated (dormant)`, read by nothing; when true: status `migrated` |
| C-12 | `hiboost_credentials`, `HIBOOST_ACCOUNT` | account | `secret_refs.username` of `hiboost/password` | |
| C-13 | `alarm_com_credentials`, `ALARM_COM_PASSWORD` | password | `alarmcom/password` | dormant (scope change 1), status `migrated (dormant)` |
| C-14 | `alarm_com_credentials`, `ALARM_COM_USERNAME` | username | `secret_refs.username` of `alarmcom/password` | |
| C-15 | `alarm_com_credentials`, `ALARM_COM_2FA_COOKIE` | 2FA cookie | `alarmcom/twofa_cookie` | dormant, status `migrated (dormant)` |
| C-16 to C-22 | every `alexa_*` record, `ALEXA_*`, `OAUTH_CLIENT_SECRET` | all | none | Removed in scope change 2; ids reserved. Reported as `not migrated` by key or variable name; the values are not read |
| C-23 | `SECURITY_PIN` | value | `platform/security_pin` | only if it matches `^[0-9]{6,}$` (platform FR-28.8); stored as the scrypt hash of spec 6.6; otherwise not stored, status `conflict`, reason `pin_rule` |
| C-24 | `CREDENTIAL_KEY`, key file | key | none | used in memory only (ADR 0003) |
| C-25 | `HOMESENTINEL_API_KEY` | value | none | no meaning in v2 |

### 5.4 Field candidates

PL-11 reports the field names inside v1's records. `FIELD_CANDIDATES` matches case-insensitively:

| Role | Candidates |
|---|---|
| password | `password`, `pass`, `passwd`, `pwd` |
| username | `username`, `user`, `email`, `account`, `login` |
| Deco endpoint | `local_endpoint`, `endpoint`, `local_url`, `master_endpoint`, `host` |
| mode | `mode` |
| host, port, HTTPS flag, verify flag | `host`, `ip`, `address`; `port`; `use_https`, `https`; `verify_ssl`, `verify` |
| 2FA cookie | `two_factor_cookie`, `twofa_cookie`, `2fa_cookie`, `mfa_cookie`, `device_cookie` |

More than one candidate present for one role, or none for a secret role, makes the plan finding `field_not_found` or `field_ambiguous`, and the item status `failed` until a work unit extends the table with the names the plan reported. Unrecognized fields are listed by name as `ignored`.

### 5.5 Router SSH key and pinned host key

**Decision: referenced in place** (spec 1 default; `router.ssh_key_path` and `router.known_hosts_path` keep their defaults, which are v1's files). Reasons: v1 must keep working for rollback and keeps using the same files; no second copy of a private key exists; nothing is installed on the router (the key is already authorized); one file to rotate later. v2 opens the key read-only and refuses it if group or world readable (spec 8.8); it opens the known-hosts file read-only.

If PL-13 finds the key group or world readable, two remedies are offered and neither is applied by the plan: the owner runs `chmod 600` on the key (v1 is unaffected; this is the owner's action on a file outside the v1 tree), or `hs migrate credentials --copy-ssh-key` copies the key and the known-hosts file into `$MIG/ssh/` with mode 0600 and writes the new paths to the settings proposal. If the known-hosts file has no entry for `router.host`, the remedy after credential migration is `hs router trust-host-key` (security class, spec 6.9), which is a confirmation of a public fingerprint, not re-entry.

### 5.6 Statuses

| Status | Meaning |
|---|---|
| `migrated` | written now; Keychain read-back fingerprint matched |
| `migrated (dormant)` | written now for an integration that is off or not in v2.0 (`hiboost` while it is off, `alarmcom`); read-back matched; `secret_refs.status = 'dormant'`; never used for a login |
| `unchanged` | an item with `source 'migration'` and the same fingerprint already exists |
| `absent in v1` | no source holds a value |
| `not migrated` | v1 data for a feature that v2 does not have (C-16 to C-22); listed by name only |
| `kept (set in v2)` | the item exists with `source 'owner'` (the owner set it in v2); never overwritten |
| `conflict` | a value exists but cannot be carried as is (for example C-23 `pin_rule`, C-03 outside the subnet); reason given |
| `skipped (disabled adapter)` | only with `--skip-disabled` for an integration whose `enabled` is false; by default nothing is skipped, because dormant items are carried too (PRD FR-39.10); also used by `verify` (section 6) |
| `failed` | field not found, Keychain error or read-back mismatch; other items continue; exit 7 |

Report `$MIG/reports/credentials-<run_id>.json`: one row per item with name, status, `source_kind`, fingerprint, whether a username is set, and a reason; never a value.

### 5.7 Re-sync

Re-running the step updates only items with `source 'migration'` whose v1 value changed (different fingerprint), keeps `source 'owner'` items, and reports the rest `unchanged`. It is run weekly during the parallel run and by cutover step 3. If HiBoost was switched on or off since the last run, the re-sync also updates the item's `secret_refs.status` between `present` and `dormant`.

## 6. Verification: `hs migrate verify`

### 6.1 General

Needs the v2 service running (exit 5 otherwise) and calls its API with the CLI token: `POST /api/v1/integrations/{name}/test` for each integration, which performs `probe()` plus at most one login within budget and is allowed while the integration is disabled (spec 6.5). A successful test sets the integration's `secret_refs` rows to `verified` with `last_verified_at`, and a failed one to `failed` (spec 6.5). Results go to `$MIG/reports/verify-<date>.json` with, per integration: result (`ok`, `failed`, `skipped (disabled adapter)`, `dormant`, `postponed`), health state, breaker, `last_error_code`, logins used, time. No secret is involved in the report.

| Integration | Check | Budget used | Notes |
|---|---|---|---|
| `router` | one SSH connection with the key and the pinned host key running `whoami` and the status read; one JSON-RPC session login and one system-info read only when capability detection puts a read on JSON-RPC (spec 4.7) | 1 SSH login of 30; 1 JSON-RPC login of 6 when used | reads are SSH-first (cellular FR-17.4) |
| `hiboost` | none before cutover | 0 | when enabled the result is `postponed` in shadow mode, because its first login happens after cutover (PRD FR-39.8); when off it is `dormant`. In both cases the item's presence and fingerprint are checked locally |
| `deco` | only with `--deco` (6.3) | 1 of 3 | |
| `alarmcom` | none | 0 | `dormant` (scope change 1): no login |
| `platform/security_pin` | item present and in the spec 6.6 format | 0 | optionally the owner types the PIN to confirm it verifies |

### 6.2 Reserved

Removed in scope change 2. The section number is kept so that references stay stable.

### 6.3 Supervised Deco verification (`--deco`)

Mesh FR-16.12. Preconditions, each a refusal with its code: `deco.enabled` is false; no Deco login in the v2 ledger within the last hour (`budget_window_open`); v1's log tail shows no lockout: the last 256 KB of each PL-19 file modified within the last 60 minutes are scanned in memory for `Account locked` and `Local Deco authentication failed` in the last 200 lines (`v1_deco_lockout_suspected`; the owner postpones, Mesh section 7). The command then states that it logs in to the Deco once, that the local API is single-session, and that v1's session will be displaced and v1 will log in again on its next call; the owner enters the PIN (disruptive, ADR 0007) and types `deco`. It calls `POST /api/v1/integrations/deco/test` (one login, node list, client map, read-only capability detection, logout; spec 4.10), then confirms with `GET /api/v1/integrations/deco` that the adapter is still disabled and that exactly one login was recorded. The result is valid for 30 days for cutover precondition P7.

### 6.4 HiBoost

v2 makes no HiBoost login before cutover, even when `integrations.hiboost.enabled` is true, because it is not known whether v1 and v2 can hold vendor sessions at the same time (PRD FR-39.8, cellular FR-20.19). `verify` reports it as `postponed`, which is not a failure (exit 0), or as `failed` if the Keychain item is missing. Polling starts at cutover, when `runtime.mode` becomes `primary` (technical spec 4.11), and cutover step 7 checks the login once.

## 7. Parallel run

### 7.1 What v2 does while v1 runs (`runtime.mode = "shadow"`)

| Area | v2 behavior | Source |
|---|---|---|
| Router presence | runs; `presence.interval_s` not shorter than v1's interval (set by the import, checked by `compare`); neighbor re-probes at the same cadence as v1 | Presence FR-8.2, spec 3.5 |
| Router radio poll and DHCP read | runs (one radio read every 300 s, over SSH unless a read is only available over JSON-RPC; one `uci show dhcp` every 900 s) | spec 3.5, 4.7 |
| Router writes (reservations, key install) | refused (`409 shadow_mode`); `router.host_key.trust` is local and allowed | spec 6.6 |
| Speed tests | no scheduled test (`speedtest.run_in_shadow = false`); v1's tests are imported | Cellular FR-19.10 |
| Deco | off (`deco.enabled = false`); one supervised verification | Mesh FR-16.11, FR-16.12 |
| HiBoost | no polls and no login, even if enabled (`skipped_mode`); polling starts at cutover | spec 4.11 |
| Home security | no adapter; credentials dormant | scope change 1 |
| Home check | the gateway MAC is learned on the first home cycle; the owner confirms it once with `hs presence confirm-router-mac` (a confirmation, not re-entry) | spec 4.8 |
| Name sync | the sync view and the daily drift check run on the imported Deco names; HomeSentinel name applies are allowed (local); Deco applies are refused | FR-22.21, spec 5.5 |
| Local edits (names, notes, tags, groups, merges, suggestions, alert states) | allowed; carried forward by the three-way merge | PRD FR-40.1 |
| Notifications | per the events PRD defaults | Events section 7 |

### 7.2 Comparison: `hs migrate compare`

Takes an in-memory snapshot at time `T` and reads v2 read-only. Writes `$MIG/reports/compare-<date>.json`. A day's comparison is **green** when every row marked "gating" passes.

| Check | Rule | Gating |
|---|---|---|
| Location | v2 location at `T` is `home`; otherwise the presence checks are skipped with reason `away` | |
| Device lists | MACs known to v1 but not to v2, and to v2 but not to v1, each older than 1 hour at `T` | yes |
| Presence | for each MAC: v1 `online` matches if v2 has `present` evidence within `[T - presence.absent_after_s, T + presence.absent_after_s]`; v1 `offline` matches if v2 has none within `[T - presence.absent_after_s, T]`, or v1's `last_seen` is within `presence.absent_after_s` of `T`; `unknown` excluded | yes (zero mismatches) |
| Names and notes | v1 versus v2 per mapped device; every difference must be a recorded conflict or pending suggestion | yes |
| Reservations | v1 `static_ip_enabled` and `reserved_ip` versus `dhcp_reservations` (router truth): a router reservation missing from v2 is red; a v1 flag the router does not confirm is listed (the router wins, Cellular section 7) | yes |
| Polling interval | effective `presence.interval_s` not shorter than the v1 interval of PL-20 | yes |
| Speed | v1 tests since the last import (count to import); after an import, the latest test identical | |
| Radio | v2 poll samples versus v1 test cellular columns within 300 s: band agreement at least 90 percent and median RSRP difference at most 3 dB | |
| Integrations | v2 health `ok` for `router` and `oui` | yes |
| Name sync | a `sync.checked` event after the latest import; the Deco item count equals the imported `deco_client_names` count | |
| Digest | a `daily_digests` row for each full day of the parallel run (Events section 7) | |

### 7.3 Duration and catch-up

- The parallel run lasts at least `--min-parallel-days` (default 7) from the first successful import; the owner decides the actual length.
- Cutover requires a green comparison on each of the last 3 calendar days (PRD FR-40.4).
- During the run the owner runs `hs migrate import` (incremental, section 4.9) and `hs migrate compare` daily, and `hs migrate credentials` weekly (section 5.7). Cutover step 5 does the final import.

### 7.4 Parity: `hs migrate parity`

`PARITY_ROWS` mirrors PRD section 2.3: id, acceptance test ids, live checks. `--results` takes one or more JUnit XML files from a full test run on the Mac (`uv run pytest --junitxml=...`, including the `macos` marker, and the Playwright JUnit reporter for `AT-UI-*`), no older than 7 days. An acceptance test id is found in a test case whose name or JUnit property contains it (as `at_pres_01` or `AT-PRES-01`; the test plan owns the convention). A row is green when each of its ids has at least one case and all its cases pass, and its live checks pass (latest verify for P-MIG-37 and P-MIG-38, latest compare for P-MIG-01 and P-MIG-22). For P-MIG-37 the verification passes by the rule of cutover precondition P7: `router` is `ok`, the supervised Deco verification is `ok` within 30 days, an enabled HiBoost is `postponed` with its Keychain item present, and dormant items are present. A `postponed` HiBoost without its item is red. A row with an id that has no case is red with `no_test`. Output `$MIG/reports/parity-<date>.json`; exit 6 unless all rows are green.

## 8. Cutover: `hs migrate cutover`

### 8.1 Preconditions (all checked before step 1; exit 6 listing every failure)

| | Precondition |
|---|---|
| P1 | a plan run now has no blocking finding; the v1 runtime is `launchd`, or `unmanaged` and the owner confirms stopping it by hand. A `stopped` v1 is refused (`v1_not_running`), also for a rehearsal: the owner starts it first |
| P2 | `hs migrate parity` green within the last 24 hours |
| P3 | parallel run of at least `--min-parallel-days`; green comparison on each of the last 3 days |
| P4 | a successful rehearsal within the last 14 days (not required by `--rehearsal` itself) |
| P5 | reserved (removed in scope change 2) |
| P6 | reserved (removed in scope change 2) |
| P7 | latest verification: `router` `ok`; the `hiboost` item present if it is enabled (its login is postponed to step 7); dormant items present; Deco supervised verification `ok` within 30 days; no Deco login in the last hour |
| P8 | reserved (removed in scope change 2) |
| P9 | interactive TTY; a PIN exists and is not locked out; the owner enters the PIN and types `cutover` (ADR 0007); this confirmation is also the step-up for the credential re-sync of step 3 |
| P10 | no record of v1's agents exists (section 8.4). An open one means that v1 has to be restored first; a complete one means that the cutover is done |

### 8.2 Steps

Durations are targets; each step has a timeout of twice its target, and a timeout is a failure.

| # | Step | Verification | Undo | Target |
|---|---|---|---|---|
| 1 | Audit `migration.cutover` outcome `requested`; insert a `v1_migration_runs` row | | | 0 |
| 2 | Online backup of v2 (`pre-cutover-<ts>.db`) | backup verified | none | 1 min |
| 3 | Credential re-sync (section 5.7) | read-back fingerprints | none (v1 unchanged) | 1 min |
| 4 | Stop v1: first check again that v1 runs, then write the record of v1's agents (section 8.4). Then, for each label in it, in the order `com.homesentinel.watchdog`, `com.homesentinel.frontend`, `com.homesentinel.backend`: `launchctl disable gui/<uid>/<label>` (persists across logins, stored by launchd, not in v1's files) then, if it is loaded, `launchctl bootout gui/<uid>/<label>`. Unmanaged: the owner stops it and confirms. **Monitoring gap starts.** | no v1 process holds the database (`lsof`) within 30 s; the backend PID is gone | restore v1 from the record; once v1 is healthy, remove the record (section 8.4). Without a record, nothing was stopped and there is nothing to undo | 1 min |
| 5 | Final incremental import from a snapshot of the now quiescent database (section 3.2 step 1) | import report balanced (exit 11 is a failure) | none (v2-only data) | 2 min |
| 6 | Switch v2: stop the service, write overrides `runtime.mode = "primary"` and `deco.enabled = true`, start the service | `/api/v1/status` mode `primary`; within 6 minutes one `mesh.poll` ok (one Deco login, Mesh FR-16.13) and one `presence.cycle` ok | write the shadow values back and restart | 6 min |
| 7 | Check v2: `hs status --json`, `hs integrations test router` and, if HiBoost is enabled, one `hs integrations test hiboost` | database healthy, the health of the router, the Deco and, if enabled, HiBoost `ok`, no job overdue | none | 1 min |
| 8 | Audit `migration.cutover` outcome `ok` with step timings; `state.json` phase `cut_over`, and the record of v1's agents becomes `complete` and stays for rollback | | | 0 |

Budget: about 12 minutes, at most 30 minutes. The monitoring gap runs from step 4 to the first successful `presence.cycle` in step 6 and is at most 10 minutes (PRD FR-40.6). Every step writes `migration.cutover_step` audit entries (`requested`, then `ok` or `failed`). No step contacts a cloud service, except HiBoost's from step 6 on when that integration is enabled.

**Failure.** Unless `--no-auto-rollback`, a failed step triggers its own undo, because it may be half done, and then the undo of every completed step in reverse order. That ends with v1 running, its record removed and v2 back in shadow mode, then exit 7 with the failed step's code. The audit records `failed`. If v1 does not become healthy, the record stays open and the message names `hs migrate rollback`. The next cutover starts with a new record. If v1 had stopped by itself before step 4, that step fails with `v1_not_running`, no record is written, and the message asks the owner to start v1.

### 8.3 Rehearsal (`--rehearsal`)

Needs the PIN like cutover (P9), with the typed word `rehearse` instead of `cutover`. Runs steps 1 to 7, then runs the full rollback (section 9) and verifies v1. A rehearsal needs a window the owner chooses (about 20 minutes, with one Deco login and, if HiBoost is enabled, its login too) and at least one hour after the last Deco login, because step 6 logs in to the Deco. The result (`ok` with durations, or the failure) is stored as a `rehearsal` run and in `state.json` for P4. A rehearsal that fails or is killed is treated like a cutover (sections 8.2 and 8.4).

### 8.4 The record of v1's agents

Three commands stop v1 and start it again later: `snapshot --pause-v1` (section 3.1), `cutover` and `cutover --rehearsal`. Each uses one record in `state.json`, so that v1 can be brought back to exactly its earlier state, also after a crash. Every change of the record, together with the phase that goes with it, is one atomic replacement of the file (temporary file, `fsync`, rename).

**Content.** The command that wrote it (`pause`, `cutover` or `rehearsal`); its state, `open` or `complete`; the time v1 was stopped, which is the cutover time of section 9; the v1 runtime (unmanaged: the working directory and command name); for a pause, whether the v2 service was running; and for each v1 LaunchAgent found by PL-02, read again at that moment: label, plist path, whether it is loaded (`launchctl print gui/<uid>/<label>`) and whether it is disabled (`launchctl print-disabled gui/<uid>`; a label that is not listed there is enabled).

**Only for a running v1.** Right before a command writes the record, it reads the runtime again (PL-02) and sends the health request of section 9 step 3 once. If v1 is `stopped` or does not answer, the command writes no record, stops nothing and fails with `v1_not_running`. Every record therefore describes a v1 that ran, so the restore can always be checked with v1's health. This holds for the pause, cutover and rehearsal; the undo and the rollback only read a record that one of them wrote, and work whether v1 runs at that moment or not.

**Life of the record.**

| Moment | Record |
|---|---|
| Before the first `launchctl` call that stops v1 | written as `open`. If it cannot be written, nothing is stopped |
| Cutover step 8 | becomes `complete`, in the same write as phase `cut_over` |
| Rollback step 1 | becomes `open` again, so that a rollback that was killed has to be finished before `retire` or a new cutover runs |
| v1 is restored and healthy: at the end of a pause, in the automatic undo (section 8.2) or in a rollback, which also ends a rehearsal | removed; a rollback of a cutover or rehearsal sets phase `rolled_back` in the same write |
| v1 is not healthy after a restore | stays as it is; exit 7, and the message names the command that tries again |
| The command is killed, or a step fails with `--no-auto-rollback` | stays `open` |
| Retirement step 5 | removed, in the same write as phase `retired` |

**Who accepts an existing record.** A record is never overwritten.

| Command | `open`, from a pause | `open`, from a cutover or rehearsal | `complete` |
|---|---|---|---|
| `snapshot --pause-v1` | keeps the record, stops every v1 agent that is loaded, takes the snapshot and restores v1 from the record | refuses (`v1_record_exists`, exit 6) and names `hs migrate rollback` | refuses: v1 is stopped, so the default method reads its database |
| `cutover`, `cutover --rehearsal` | refuses (P10) | refuses (P10) and names `hs migrate rollback`; an interrupted cutover is rolled back, never resumed | refuses (P10): the cutover is done |
| `rollback` | restores v1 only (section 9) | runs | runs |
| `retire` | refuses | refuses | runs |

Without a record, `rollback` refuses, `retire` runs only in phase `retired` (section 10), and the other commands write a new one if v1 runs.

`hs migrate status` and `hs migrate plan` show an open record and the command that restores v1. Both ways back, `snapshot --pause-v1` run again and `rollback`, work from the record and do not check the age of `plan.json`. The first needs no PIN, so a PIN lockout does not keep a paused v1 down.

**Audit of a pause.** After the record is written, the pause stops the v2 service and takes the lock as section 1 rule 6 says, and writes `migration.pause` with outcome `requested` before it stops v1. If the lock cannot be taken or the entry cannot be written, a pause that wrote the record itself removes it, starts the v2 service again if it was running, and leaves v1 alone. A pause that found an `open` record may have a stopped v1, so it never removes that record at this point: it takes no snapshot, restores v1 from the record and fails with the error code. The record goes only when v1 is healthy, as after any restore, and the restore needs neither the lock nor the v2 database. Once the restore has ended it writes the outcome: `ok` when the snapshot was taken and v1 is healthy, otherwise `failed` with the error code; the detail holds the times v1 was stopped and healthy again. v1 is restored before that entry is written, so a failed write cannot keep v1 down. Then the lock is released and the v2 service is started again if the record says that it was running. v2 collects nothing during the pause either. A pause that was killed leaves only `requested`; running it again writes a new `requested` and an outcome, and a rollback writes its own `migration.rollback` entries.

**Restoring v1.** The pause, the automatic undo and the rollback use the same procedure. It can be repeated after a crash at any point. In the order backend, frontend, then, once the health check of section 9 step 3 passes, watchdog:

1. A label the record shows as loaded and that is not loaded now: `launchctl enable gui/<uid>/<label>`, then `launchctl bootstrap gui/<uid> <plist path>`.
2. Set the label's override back to the recorded one: `launchctl enable` if it was enabled, `launchctl disable` if it was disabled. This also covers an agent that was loaded and disabled at the same time, because launchd does not bootstrap a disabled label and `disable` does not stop a loaded one.

An agent that was not loaded is not started, and one that the owner had disabled stays disabled at the next login. Unmanaged: after the overrides are set back, the command shows the recorded working directory and command name and waits for the owner to start v1.

## 9. Rollback: `hs migrate rollback`

Preconditions: a record of v1's agents exists (section 8.4), which is so after a cutover and after an interrupted cutover, rehearsal or pause; without one, v1 was not stopped and the command exits 6 with `nothing_to_roll_back`. Every plist that the record shows as loaded still exists (`v1_plist_missing`, exit 6, before v2 is stopped). Interactive TTY; the owner enters the PIN and types `rollback`. Rollback is disruptive and ADR 0007 has no exception for it: during a PIN lockout it refuses until the lockout ends (at most 15 minutes). An automatic rollback started by a failed cutover step (section 8.2) runs under the cutover's own confirmation.

If the record comes from a pause, v2 was not changed: steps 1 and 3 run, the record is removed, the audit gets outcome `ok`, the v2 service is started again if the record says that it was running, and the overrides, the delta report and the phase are left alone.

| # | Step | Verification | Target |
|---|---|---|---|
| 1 | Audit `migration.rollback` outcome `requested`; a `complete` record becomes `open` | | 0 |
| 2 | Stop v2 (`hs service stop`); write overrides `runtime.mode = "shadow"`, `deco.enabled = false` | service stopped | 1 min |
| 3 | Restore v1 from the record, as section 8.4 describes: only the agents that were loaded start, and every agent gets back its earlier enabled or disabled state | `GET https://127.0.0.1:8443/api/health`, or the same address over plain HTTP, returns 200 within 60 s. v1 serves HTTP when it has no certificate; its self-signed certificate is accepted for this check only; and, measured after the start, the mtime or size of the v1 database or of its `-wal` changes within two polling intervals. v1 writes in WAL mode, so its commits can stay in the `-wal` for a long time; a `-wal` that appears counts as a change | 3 min |
| 4 | Delta report and audit outcome `ok`; `state.json` phase `rolled_back`; the record of v1's agents is removed. With `--keep-v2-shadow`, start v2 again in shadow mode | | 0 |

Budget: under 10 minutes (AT-MIG-29).

**What v1 does not have after a rollback** (listed in `$MIG/reports/rollback-delta-<ts>.json`, built from `audit_log` entries after the cutover time and from rows with v2 timestamps after it):

| v2-only change after cutover | Fate |
|---|---|
| Device names, types, notes, tags, pins, merges and unmerges, groups, accepted or rejected suggestions | kept in v2's database; not visible in v1 |
| Alert acknowledgements, snoozes, dismissals; findings and summaries | kept in v2 |
| Presence, radio and speed history recorded by v2 | kept in v2; v1 has a gap for that period |
| DHCP reservations, mesh steering, reboots and names applied to the Deco by name sync, done through v2 | they persist on the devices; v1 sees reservations on its next router read, but its own flags on device records do not reflect them |
| Credentials the owner changed in v2 (for example a new Deco password) | v1 keeps its own older copy; the report names each item whose v2 fingerprint differs from v1's |
| Audit entries | kept in v2 |

**Re-applying later.** Nothing has to be re-applied: v2's database is untouched by rollback. At the next cutover, the incremental import adds what v1 recorded during the rollback period, the three-way merge keeps the owner's v2 edits and turns conflicting v1 edits into suggestions (AT-MIG-30), and the credential re-sync keeps every item the owner set in v2. Changes the owner wants visible in v1 while it runs again are v1 maintenance done in v1's own UI.

**Rehearse before cutover.** P4 requires a successful rehearsal (section 8.3), which exercises every rollback step.

## 10. Retirement: `hs migrate retire`

Preconditions: phase `cut_over` with a `complete` record of v1's agents (section 8.4) for at least `--min-stable-days` (default 30; the owner decides); no rollback since; a verified v2 backup within 36 hours; PIN plus step-up (security class). Each step asks for its own confirmation and can be declined; declined steps can be run later, also in phase `retired`, when the record is gone.

1. **Archive the database.** Snapshot of the stopped v1 database (section 3.2, scrubbed of `app_settings`) written with `VACUUM INTO` to `$MIG/archive/v1-final-<date>.db`, integrity checked, SHA-256 recorded, mode 0400.
2. **Archive the LaunchAgents.** Move v1's plists (`com.homesentinel.backend.plist` and, if present, `com.homesentinel.watchdog.plist` and `com.homesentinel.frontend.plist`) from `~/Library/LaunchAgents/` to `$MIG/archive/launchagents/` (mode 0600). The disabled overrides in launchd stay and have no effect.
3. **Remove the key file.** Delete `$V1/data/.credential_key`, `$V1/app/backend/.credential_key` and any `.credential_key` under `$V1/plist-backups/`, where v1's installer keeps replaced versions, if present. Encrypted rows in any remaining v1 database copy can then no longer be read on this Mac.
4. **Offer removal of the remaining v1 files** (default keep, PRD open question 7): v1's database files and backups, `$V1/app/.env`, and the `$V1` folder.
5. Audit `migration.retire` and one `migration.retire_step` per step; report `$MIG/reports/retire-<date>.json`; phase `retired`, and the record of v1's agents is removed in the same write. From then on `rollback` refuses.

**Optional credential rotation** (PRD FR-40.12). Rotation is never required for migration. The retire report lists every migrated credential with this guidance, and the owner decides.

| Credential | Where to change it | Then |
|---|---|---|
| TP-Link account password (Deco) | the TP-Link app | `hs secrets set deco/password` |
| Router password | the router | `hs secrets set router/password` |
| Router SSH key | `hs router install-key` installs a new key | |
| HiBoost account password | the vendor app | `hs secrets set hiboost/password` |
| Home security password and 2FA cookie | the provider's site or app | `hs secrets set alarmcom/password` |

## 11. Testing

All tests live in `tests/migration/` and run offline in CI (spec 14.1). File names carry the selectors of spec 15: `importer` (M2-01), `credentials` (M2-02), `compare` (M2-17), `cutover` or `parity` (M4-05).

### 11.1 Synthetic v1 builder

`tests/migration/v1_builder.py` builds a complete v1 tree in a temp directory: `data/homesentinel.db` created by applying the files of `fixtures/v1/schema/` (001 to 019) in order, all of them or up to a chosen one, copied from `backend/migrations/` of the v1 repository, the `migrations` table with the same names, `app/backend/migrations/` placeholders, LaunchAgent plists in a fake home (backend and watchdog, as v1 installs them today; `malformed` has the old frontend agent instead of the watchdog), a `.env`, a key file, and fake log files. It never uses real data. All sizes below are chosen test sizes.

Scenarios (`fixtures/v1/scenarios/<name>.json`, generator parameters only):

| Scenario | Content |
|---|---|
| `full` | 150 devices (100 named, 60 with randomized MACs, every type `unknown`, no notes, 40 Deco names of which 25 equal the friendly name, 30 node pins, 20 static reservations), `ip_history` as lists of `{ip, seen_at}`, the three timestamp formats of PL-06 with naive values in UTC, 600 events (580 `disconnected`, 20 `new_device`), 600 alerts (580 `device_offline`, 20 `new_device`) with none dismissed and some seen, 4,000 speed tests (80 percent with CA columns, some failures), 50,000 booster rows on 4 bands every 300 s, 40 rows in `alexa_devices` and the `alexa_*` keys (to prove they are not migrated), 500 insights, 500 local service events and 5,000 samples, 0 groups and home security rows |
| `malformed` | MAC variants and case or separator duplicates, `ip_history` entries missing `ip` or `seen_at`, foreign and double-encoded shapes, an unlisted device type, every timestamp class plus unparseable values and one table whose naive values fit neither UTC nor local time, the unused event and alert types (`connected`, `online`, `offline`, `device_reconnected`) and dismissed alerts, orphan events, 3 home security rows, NULLs in every nullable column |
| `plain_json` | one credential record stored as plain JSON |
| `wrong_key` | the key file does not match the rows |
| `two_live_dbs`, `unmanaged_v1`, `stopped_v1` | runtime variants with a fake process table and fake `lsof` |
| `hiboost_on` | `full` with `integrations.hiboost.enabled = true` in v2, for the import into the HiBoost table |
| `empty` | schema only |

**Canaries.** Every credential field and every allowlisted secret variable gets a distinct `HSCANARY-<uuid4>` value (PIN: a 12-digit value unique to the run). Encrypted records are written with a key from `Fernet.generate_key()` created per test run and written only to the temp tree. `MemorySecretStore` replaces the Keychain; fake adapters replace vendors; `SystemRunner`'s fake replaces `launchctl`, `lsof`, `ps` and `ssh-keygen`; its `launchctl` keeps the loaded state and the disabled override of each label apart, refuses to bootstrap a disabled label, and can simulate a login, which loads every enabled agent.

### 11.2 Tests

| File | Covers |
|---|---|
| `test_importer_plan.py` | PL-01 to PL-21 on every scenario; PL-21 with `HIBOOST_ENABLED` unset, `0`, `false`, `no` and `off`, each with HiBoost on and off in v2: a warning only when it is unset and v2 has HiBoost off; per-table naive-time decision and the misfit-table finding (AT-MIG-38); `two_live_dbs` blocks (AT-MIG-02); a migration newer than 019 or a skipped one blocks (AT-MIG-13); schemas 001, 001 to 012 and 001 to 019 are accepted (AT-MIG-54); `plan.json` contains no canary |
| `test_importer_snapshot.py` | a writer thread committing every 100 ms during the snapshot; every row committed before the start is present; integrity ok; zero `app_settings` rows in the file and no canary in its bytes; v1 database and WAL byte-identical before and after with the writer paused (AT-MIG-03); `immutable` path for a stopped v1 creates no `-wal` or `-shm`; `--pause-v1` killed after the agents stop, then run again, and a pause whose read fails: v1 runs, every agent has its earlier loaded state and override, no record is left; the pause succeeds with a fake v1 that commits only to its `-wal`; on `stopped_v1`, and with a v1 that does not answer, `--pause-v1` refuses, changes no agent and writes no record, while the default snapshot of `stopped_v1` works; the audit log holds `migration.pause` `requested` then `ok` for a good pause, `failed` for a failed read, and `requested` twice then `ok` for a killed and repeated one, and the v2 service runs again; with the lock held by another process, and with a failing audit write, a first pause stops nothing and leaves no record; a pause killed after the agents stop and run again under each of these two faults takes no snapshot and restores v1 and every agent, and if v1 does not become healthy the record survives and a later pause or `rollback` restores them (AT-MIG-55) |
| `test_importer_devices.py`, `test_importer_history.py` | device mapping, duplicate MACs (AT-MIG-06), types and tags (AT-MIG-39), three-way merge (AT-MIG-07), IP history and rejects (AT-MIG-05), counts and checksums (AT-MIG-04), randomized share (presence FR-3.6), Deco names into `deco_client_names` and the sync baseline (AT-ALX-30), v1 Alexa data left out and reported (AT-MIG-41, AT-MIG-42) |
| `test_importer_events_alerts.py` | type mapping, `imported = 1` and negative ids, no bus publication with a stream client attached, every imported alert closed, `device_reconnected`, detectors ignore imported rows (AT-MIG-08) |
| `test_importer_series.py` | speed tests with radio rows, presence horizon, the `retention.dry_run_pending` marker (AT-MIG-09) |
| `test_importer_archive.py` | with HiBoost off: `hiboost_history` and `alarm_com_devices` archives: content, read-back count, checksum in the report, replacement on re-import, no v2 table touched (AT-MIG-34) |
| `test_importer_hiboost.py` (M2-07) | with HiBoost on: every booster row in the HiBoost table once, no archive file, a second run adds nothing (AT-CELL-51) |
| `test_importer_idempotency.py` | two runs on one snapshot add nothing the second time (AT-MIG-12) |
| `test_importer_resume.py` | the importer run as a subprocess and killed with `SIGKILL` after batch n for several n (test hook `HS_MIGRATION_FAULT=after_batch:<n>`, honored only when `HS_HOME` is a temp directory), then re-run: equal to a clean run (AT-MIG-11) |
| `test_importer_malformed.py` | balance equation holds with every reject reason present |
| `test_importer_perf.py` | full scenario under 5 minutes (marker `perf`) |
| `test_credentials_mapping.py` | every row of section 5.3 with fingerprints equal to the canaries' (AT-MIG-14), dormant statuses (AT-MIG-35), `router/ssh_password` set and unset (AT-MIG-37) |
| `test_credentials_precedence.py` | environment over database, a lone environment value of a pair left out with a finding, `.env` fallback marked; a record with only a password is carried with the finding `username_missing`, also when `.env` holds a full pair; the Deco endpoint and the 2FA cookie follow their account; the router's username follows its password, and is `admin` when unset (AT-MIG-15); plain JSON record and wrong key (AT-MIG-16); PIN rule (AT-MIG-19) |
| `test_credentials_resync.py` | `unchanged`, single-item update, `kept (set in v2)` (AT-MIG-17) |
| `test_credentials_verify.py` | per-integration call counts on the fakes, zero for dormant integrations (AT-MIG-20, AT-MIG-21, AT-MIG-35); Deco preconditions, PIN and single login (AT-MIG-22); one `migration.verify` audit entry per run, and the service runs again |
| `test_credentials_canaries.py` | full plan, snapshot, import, credentials and verify run, then a byte scan of stdout, stderr, the log file, every file under `$MIG`, the v2 database, WAL and backups, events and audit rows for every canary and its derived forms (spec 8.5) (AT-MIG-18) |
| `test_compare.py` | shadow behavior over 24 simulated hours (AT-MIG-23); mismatch detection (AT-MIG-24) |
| `test_parity_rows.py` | JUnit parsing, `no_test`, live checks; P-MIG-37 is green with HiBoost on, `postponed` and its item present, and red without the item; cutover refuses on a red row (AT-MIG-25) |
| `test_cutover_steps.py` | order, Deco only after the v1-stopped check (AT-MESH-25, AT-MIG-26), rehearsal required (AT-MIG-31) |
| `test_cutover_failure.py` | failure injected at each step, also halfway through steps 4 and 6, reverses it and the completed steps and leaves no record (AT-MIG-27); fail step 6, change which agents are loaded, cut over again, roll back: the cutover time and the agents are those of the second cutover; v1 not healthy after the undo keeps the record, and a rollback then works; v1 stops by itself between the preconditions and step 4: no record, no agent changed (AT-MIG-56) |
| `test_cutover_rollback.py` | rollback steps, delta report, timing; a cutover killed after step 4, and one failed with `--no-auto-rollback`, can be rolled back (AT-MIG-29); the four combinations of loaded and disabled for the frontend agent are the same as before after a rollback, a rehearsal and a pause, also after a simulated login; a rollback killed at each step and run again; every cell of the "who accepts" table of section 8.4; a rollback of a pause record leaves v2's mode and phase alone; a missing plist refuses before v2 stops; the restored v1 commits only to its `-wal` and counts as healthy, and one that answers but writes nothing does not; cutover and rehearsal refuse on `stopped_v1` (AT-MIG-56); re-cutover after rollback (AT-MIG-30) |
| `test_cutover_pin.py` | cutover, rehearsal, rollback and the Deco check refuse without the PIN and during a lockout (AT-MIG-36) |
| `test_cutover_retire.py` | preconditions and per-step confirmation, archive has zero `app_settings` rows, refused with an open record, also one left by a killed rollback, the record gone afterwards, a declined step run later in phase `retired` (AT-MIG-32) |
| `test_cutover_end_to_end.py` | plan to cutover with an answer file holding only the PRD section 1 confirmations; any prompt for a secret fails the test (AT-MIG-33) |
| `test_v1_untouched.py` | after every command except `retire`, the manifest of the synthetic tree (SHA-256 and mtime, excluding `-shm`) is unchanged (AT-MIG-01); `SystemRunner` exposes no write primitive for v1 paths |

Live check (marker `live`, never in CI): `HS_LIVE=1 uv run pytest -m live tests/migration/test_live_plan.py` runs only `hs migrate plan` against the real v1 on the Mac.

## 12. Runbook

Before the parallel run (M2):

1. Set `site.subnet` and `router.host` in `settings.toml` (they have no default, and `hs serve` refuses to start without them). Then `hs service install` and `hs doctor` (v2 runs in shadow mode).
2. `hs migrate plan` (with `--v1-root` if v1 is not in the default folder). Fix every blocking finding.
3. `hs migrate import`. The report must be balanced with matching checksums.
4. Review `$HS_HOME/migration/settings-proposed.toml`, merge it into `settings.toml`, run `hs config validate`.
5. `hs migrate credentials` (type `migrate`, or the PIN plus `migrate` if a PIN exists). Every item `migrated`, `migrated (dormant)`, `absent in v1`, `not migrated` or explained.
6. If no PIN exists now (v1 may have had none): `hs secrets set-pin` (a new local value, not re-entry). Then `hs presence confirm-router-mac` once the first home cycle has seen the gateway.
7. `hs migrate verify` (the credential step restarted the service). Then `hs retention run --confirm` (PIN) after reviewing the dry-run counts, and `hs sync status` to see the name baseline.
8. At a quiet time: `hs migrate verify --deco` (PIN, then type `deco`).

During the parallel run (at least 7 days):

9. Daily: `hs migrate import`, then `hs migrate compare`. Weekly: `hs migrate credentials`.
10. Reserved (removed in scope change 2).
11. Full test run with JUnit output on the Mac, then `hs migrate parity --results <files>`.
12. In a 20-minute window at least an hour after the Deco check: `hs migrate cutover --rehearsal` (PIN, then type `rehearse`).

Cutover (M4):

13. Check that the PIN works and is not locked out. `hs migrate parity --results <files>` (within 24 hours), then `hs migrate cutover` (PIN, then type `cutover`).
14. For the first day: `hs status`, `hs migrate status`, `hs sync status` (the Deco side now comes from polls).
15. If anything is wrong: `hs migrate rollback` (PIN, then type `rollback`). If a cutover, a rehearsal or a paused snapshot was interrupted, `hs migrate status` names the command that starts v1 again.

After 30 stable days:

16. `hs migrate retire`. Credential rotation is optional (section 10).

## Appendix A. Open items

| # | Item | Resolved by | Default if unresolved |
|---|---|---|---|
| 1 | Reserved (removed in scope change 2) | none | none |
| 2 | How v1 runs (launchd or unmanaged) and which database it writes | PL-02, PL-03 on the Mac | the plan blocks on ambiguity |
| 3 | Reserved (removed in scope change 2) | none | none |
| 4 | Field names inside v1's credential records | PL-11 on the Mac; `FIELD_CANDIDATES` extended in M2-02 if needed | the item fails; no guessing |
| 5 | The naive-time interpretation per table | PL-06 | the plan stops for a table that fits neither; tolerant parsing with the issue log |
| 6 | Whether the router's JSON-RPC allows a second concurrent session (only relevant when a read uses JSON-RPC) | v1's log tail during the parallel run | a JSON-RPC conflict is reported by `compare` |
| 7 | Reserved (removed in scope change 2) | none | none |
| 8 | Where v1 stores a speed test interval changed through its API | M2-01 from v1's `speedtest_scheduler.py` | environment value or v2 default |
| 9 | Whether `SECURITY_PIN` is set anywhere (spec Appendix A item 9) | PL-12 | the owner sets a PIN with `hs secrets set-pin` |
| 10 | Reserved | none | none |
| 11 | Where v1 stores local Deco node names (Mesh section 7) | M2-01 | not imported |
| 12 | The unit of the booster temperature | M2-07 from the vendor response | values are copied without conversion; the unit is shown as unknown |

## Appendix B. Names added to the technical spec's vocabulary

| Kind | Names |
|---|---|
| CLI | `hs migrate plan`, `snapshot`, `import`, `credentials`, `verify`, `compare`, `parity`, `cutover`, `rollback`, `retire`, `status`, with the flags of section 0.1 |
| Package | `homesentinel.migration` modules of section 0.2; `V1_DEVICE_TYPE_MAP`, `FIELD_CANDIDATES`, `PARITY_ROWS`, `SystemRunner` |
| Schema | `db/migrations/0002_v1_migration.sql` with `v1_migration_runs`, `v1_id_map`, `v1_import_issues`, `v1_import_progress` |
| Id prefix | `mig_` (migration run), now in the spec's conventions |
| Paths | `$HS_HOME/migration/` with `state.json`, `plan.json`, `snapshots/`, `reports/`, `settings-proposed.toml`, `ssh/`, `archive/` (the folder is in spec 1); `$HS_HOME/data/archive/<table>-<ts>.jsonl.gz` (in spec 1); backup names `pre-migration-import-<ts>.db`, `pre-cutover-<ts>.db` |
| Keychain item | `router/ssh_password` (C-08), now in spec 8.4 |
| Audit actions | `migration.pause`, `migration.import`, `migration.credentials`, `secret.migrate`, `migration.verify`, `migration.rehearsal`, `migration.cutover`, `migration.cutover_step`, `migration.rollback`, `migration.retire`, `migration.retire_step` |
| Event payloads | optional `v1` object on `device.discovered`, `device.present`, `device.absent`, and `events.imported = 1` (both in spec 7.2 and 5.2); negative event ids for imported rows (section 4.5) |
| Rules on other components (all now in the spec) | detectors and alert rules ignore events with `imported = 1` (spec 7.2); the retention dry run uses the spec's `retention.dry_run_pending` marker (spec 5.4); the router adapter's test and the `secret_refs` update of `POST /integrations/{name}/test` (spec 6.5); event listings by time order imported rows by `occurred_at` (spec 7.2) |
| Shared functions | `db/retention.py` `rollup_range(kind, start_at, end_at)` (spec 5.4) |
| Conventions | error codes `v1_record_exists`, `v1_not_running`, `nothing_to_roll_back` and `v1_plist_missing` (sections 8.4 and 9); device tag `v1-type:<value>`; credential finding `username_missing` (section 5.2); issue reason codes in sections 4 and 5; credential statuses `migrated (dormant)` and `not migrated`; verify result `dormant`; test hook `HS_MIGRATION_FAULT` |
| Module | `homesentinel.migration.archive` (section 4.4); the booster row mapper lives in the HiBoost adapter folder |
