# HomeSentinel v2 Component PRD: Platform: security, secrets, runtime and agent access (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Presence and device registry](PRD-presence-registry-v1.md), [Events, alerts and digest](PRD-events-alerts-v1.md), [Mesh Wi-Fi](PRD-mesh-wifi-v1.md), [Cellular](PRD-cellular-v1.md), [Name sync](PRD-alexa-smart-home-v1.md), [Insights](PRD-insights-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Migration from v1](PRD-migration-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-27, FR-28, FR-29, FR-30, FR-31, FR-32, FR-33, FR-34, FR-35; NFR-1, NFR-2, NFR-5, NFR-6, NFR-7, NFR-9, NFR-10 |

## 1. Purpose

The platform is everything the feature components stand on: how the service runs, who can reach it, how actions are gated, where secrets live, what gets audited, how integrations behave, how I and my agents operate it without the web UI, and how it is built, backed up and kept honest. Its job is to make G3 (private by construction), G4 (safe controls), G5 (honest integrations), G7 (agent-operable) and G8 (maintainable) true for every component at once, so that no feature PRD has to reinvent them.

## 2. v1 today

### 2.1 What works

- launchd user agents keep the service running, with KeepAlive and a rollback script.
- A health route, a local service monitor that samples its own services, and a Settings page that stores and tests credentials.
- Status responses do not return secrets.
- A retention job prunes events and dismissed alerts daily.
- The speed test path uses a dedicated SSH key with a pinned host key.

### 2.2 What v2 adds

| Area | v2 requirement |
|---|---|
| Every request is authenticated, and the service listens only on loopback | FR-27.2, FR-28.1 to FR-28.7, NFR-1.60 |
| One process serves the API and the built UI | FR-27.1, FR-27.8 |
| Secrets live only in the Keychain and never reach a log | FR-29, NFR-2.60 to NFR-2.63 |
| Every control action is audited | FR-30 |
| Shared login budgets, backoff and circuit breakers | FR-31, NFR-5.60, NFR-5.61 |
| One typed settings file; no site address in code | FR-35 |
| Retention for every time series | FR-34 |
| Backup and a tested restore | FR-33 |
| One pinned Python minor version and one Node LTS line | NFR-9.60 to NFR-9.62 |
| CI on the default branch, a frontend test runner, docs checked against the code | NFR-7.60 to NFR-10.61 |
| A CLI and a machine interface | FR-32 |

### 2.3 Parity list (must carry)

| ID | v1 capability | v2 requirement |
|---|---|---|
| P-PLAT-1 | Service starts at login and restarts on failure | FR-27.1, FR-27.4 |
| P-PLAT-2 | Health check | FR-27.8, NFR-6.60 |
| P-PLAT-3 | Self-observability of the service (replaces the Local Services page data) | NFR-6.61 |
| P-PLAT-4 | Store, replace and test integration credentials from Settings without ever displaying them | FR-29.5 |
| P-PLAT-5 | Daily retention of events and dismissed alerts (v1 keeps 90 days; v2 keeps 2 years, per the events PRD) | FR-34.1, FR-34.2 |
| P-PLAT-6 | Rollback of the runtime install | FR-27.9 |

### 2.4 v1 behaviors deliberately dropped

- The separate frontend service; the backend serves the built UI.
- UI buttons that restart or stop the service; service control moves to the CLI.
- A second overlay network product (v2 supports one overlay: Tailscale).
- Docker Compose files and the multiple venvs.

## 3. Requirements

### 3.1 Runtime and process (FR-27)

- **FR-27.1** One launchd user agent runs one process that serves the API and the built UI and runs all scheduled jobs ([ADR 0006](../../adr/0006-single-process-single-writer.md)). It runs as the logged-in user so that the login Keychain is available ([ADR 0003](../../adr/0003-secrets-in-keychain.md)). *AC: after install, exactly one HomeSentinel v2 process exists and serves both the UI and the API.*
- **FR-27.2** The process listens only on `127.0.0.1`, on a port distinct from v1's 8443 and 2026 so both can run side by side (the default is set in the spec; configurable). *AC: the socket test (NFR-1.60) passes.*
- **FR-27.3** A lock file prevents a second instance; a second start exits with a clear message and a non-zero code. *AC: starting the service twice leaves one running process and the second exits with the "already running" code.*
- **FR-27.4** launchd restarts the process after a crash with a throttle; three crashes within 10 minutes raise an alert (through the macOS notification path, since the service may be down) and stop restarts until I act. *AC: a fault-injection build that crashes on start is restarted, then held after the third crash with a notification.*
- **FR-27.5** On start the process runs a quick integrity check and a WAL checkpoint and refuses to start on corruption, printing the restore command. *AC: starting on a deliberately corrupted copy exits with the corruption code and the restore hint.*
- **FR-27.6** All writes go through one writer task; long jobs compute first and submit small batches. *AC: a concurrency test with 20 parallel write requests produces no "database is locked" errors.*
- **FR-27.7** On SIGTERM the process stops accepting requests, drains the writer queue, checkpoints and exits within 10 seconds. After sleep or a missed schedule, each job runs once on wake rather than once per missed slot. *AC: SIGTERM during a write batch loses no committed data; a simulated 3 hour sleep triggers one catch-up run per job.*
- **FR-27.8** Production needs no Node runtime: the UI is built at install time and served as static files, with path normalization that rejects traversal. *AC: a request for `../` outside the build folder returns 404, and the service runs with Node absent from `PATH`.*
- **FR-27.9** Install, upgrade and uninstall are CLI commands; an upgrade keeps the previous release for one-command rollback. *AC: install, upgrade, rollback and uninstall each complete in the test harness and leave a valid plist or none.*

### 3.2 Access and authentication (FR-28)

- **FR-28.1** Overlay access is only through `tailscale serve`, which terminates TLS on the tailnet name and forwards to `127.0.0.1` ([ADR 0002](../../adr/0002-no-inbound-internet.md)). No tunnel and no Funnel. *AC: `hs doctor` reports a failure if a Funnel is configured for the service, and the service raises a critical alert.*
- **FR-28.2** Overlay identity headers are trusted only on connections whose peer process is the Tailscale daemon ([ADR 0007](../../adr/0007-local-identity-and-step-up.md)). The proxy listener is a Unix socket in the service's private run folder when the installed Tailscale supports it, and a loopback TCP port otherwise; in both cases the service identifies the connecting process and checks its executable path and code signature. Headers from any other peer are ignored, so the request is unauthenticated. A proxied request without a user login (for example a tagged node, or a Funnel request, which carries no identity) is rejected. *AC: a loopback request with no identity header and no token gets 401; one with a login not on the allowlist gets 403; a request from a process other than the Tailscale daemon that carries an allowlisted login header gets 401.*
- **FR-28.3** UI access requires the overlay login to be on an allowlist in the settings file (I set it to only my login; the default, an empty list, denies all UI access). The allowlist is an access setting: it can be changed only in the settings file, never through the API or the environment, and a change takes effect when the service restarts (spec section 9.2, mutability `file`). *AC: after the allowlist in the settings file changes and the service restarts, a removed login gets 403 and an added login succeeds.*
- **FR-28.4** Every state-changing UI request must carry an anti-CSRF token and an `Origin` equal to the service's tailnet origin. *AC: a cross-origin POST carrying valid identity headers is rejected.*
- **FR-28.5** The CLI and the MCP server authenticate with separate local tokens, generated at install, stored in the Keychain and sent only to `127.0.0.1`. The audit log records which one was used. `hs token rotate` replaces a token without displaying it. *AC: after rotation the old token gets 401 and the new one works, and no output contains either value.*
- **FR-28.6** Authentication failures are rate-limited (default 10 per minute per source) and audited. *AC: the eleventh failed request within a minute is refused without evaluation.*
- **FR-28.7** Threat model, stated so tests target it: there are two protected boundaries. (1) The network: only the Tailscale daemon reaches the proxy listener with identity, and nothing listens beyond loopback. (2) Other processes on this Mac, including agents running as my user: they may read the CLI token from my Keychain, so they are trusted to read and to make safe writes, but never to approve anything. Every `disruptive` and `security` confirmation therefore needs the PIN, and `security` also needs step-up (FR-28.10); identity headers from any process other than the Tailscale daemon are ignored (FR-28.2). *AC: the socket, header, CSRF and proxy-peer tests pass, and a test confirms that the CLI token alone, or forged identity headers from a non-Tailscale process, cannot confirm a disruptive action.*
- **FR-28.8** The security PIN lives in the Keychain only as a salted slow hash, has at least 6 digits, and is checked in constant time. Five failures within 15 minutes lock all PIN confirmations (disruptive and security) for 15 minutes and raise the PIN lockout alert. *AC: the sixth attempt inside the lockout is refused even with the correct PIN.*
- **FR-28.9** If no PIN exists, disruptive and security actions are disabled until I set one; changing the PIN is itself a security-class action. Two first-time steps happen without a PIN, interactively in a terminal on the Mac: (1) the first PIN set (`hs secrets set-pin`); (2) the first credential entry, an `hs migrate credentials` run while no PIN exists yet, which writes the migrated credentials without step-up, confirmed by typing `migrate`, and may itself create the PIN from v1's (FR-39.7). PIN setup is then the required next step: if that run did not create a PIN, I set one with `hs secrets set-pin` before any other disruptive or security step, and every such step refuses until I do. Once a PIN exists, every credential set, including a re-run of `hs migrate credentials`, needs the PIN plus step-up (FR-29.5). *AC: on a fresh install, a host key re-pin and a node reboot are both refused with "set a security PIN first"; with no PIN, `hs migrate credentials` writes the migrated items after `migrate` is typed, and `hs migrate verify --deco` then refuses until a PIN is set; once a PIN exists, `hs migrate credentials` without the PIN is refused.*
- **FR-28.10** Step-up for `security` actions ([ADR 0007](../../adr/0007-local-identity-and-step-up.md)): the PIN re-entered for that action within the last 60 seconds plus the target name typed by me, in the UI and the CLI alike. In v2.0 the step-up is submitted with the confirmation itself, so it is never older than the request and is valid for one action only; it is never cached. Passkeys and Touch ID are optional later improvements that may replace typing the PIN. *AC: a security action with a correct PIN but without the typed target name is refused; a security confirmation cannot reuse the PIN entry of an earlier action.*

### 3.3 Action classes and confirmation (FR-28)

- **FR-28.11** Every action that changes anything is declared with one class, `read`, `safe write`, `disruptive` or `security`, by the component that owns it. An undeclared action cannot be invoked. *AC: a test enumerates all registered actions and fails if any lacks a class.*
- **FR-28.12** The confirmation rules in section 4 are enforced by the platform, not by each component. *AC: a component test that calls a disruptive action without a confirmation record is refused by the platform layer.*
- **FR-28.13** Pending requests from MCP are listed in the dashboard's Approvals area and by `hs control list`; I approve (`hs control approve`) or reject (`hs control reject`) each. A pending request expires 10 minutes after it was created, and an expired request never runs. Separately, a confirmation id (issued when a UI or CLI action is prepared) expires 2 minutes after it was issued. *AC: an MCP request approved after 10 minutes is refused and recorded as `expired`; a confirmation id used after 2 minutes is refused.*

### 3.4 Secrets (FR-29, NFR-2)

- **FR-29.1** Every secret is a generic password item in the login Keychain under one service name, one item per integration field (ADR 0003). *AC: after migration, `hs secrets list` shows one reference per expected field and the database contains only references.*
- **FR-29.2** The database stores only references and non-secret metadata (username, last verified time, a keyed fingerprint that cannot recover or brute-force the value). There is no key file. *AC: a scan of the database file finds no planted canary value and no key file exists under the data folder.*
- **FR-29.3** The router SSH private key stays a file with mode 0600 referenced by path, with its pinned known-hosts file; the service refuses a key file with looser permissions. *AC: a key file with mode 0644 makes the router adapter report health `auth_failed` with reason `key_permissions`.*
- **FR-29.4** Normal operation causes no Keychain prompts after install. *AC: a 24 hour soak on the Mac shows zero Keychain authorization prompts.*
- **FR-29.5** Settings and the CLI can set, replace and test a credential; neither ever shows a value. Setting or replacing a credential is `security` class (PIN plus step-up, ADR 0007); the only exception is the first credential entry of FR-28.9. `hs secrets list` shows reference, fingerprint, last verified and source (migrated or entered). *AC: setting a credential through the UI and the CLI returns only metadata, and a set without the PIN and typed name is refused.*
- **NFR-2.60** A redaction layer sits in front of logs, events, alerts, API responses, CLI output, MCP output, error messages and fixture recording. It removes every value loaded from the Keychain and known secret shapes (cookies, bearer tokens, session tokens such as `stok` and `sysauth`, SSH keys). *AC: unit tests feed each shape through each sink and find no match.*
- **NFR-2.61** Canary tests plant unique canary secrets in test Keychain items and fake adapters, run the full offline suite, then scan logs, the database file, backups, API responses, CLI and MCP transcripts, recorded fixtures and the git tree for each canary in plain, base64, URL-encoded and hex forms. *AC: the canary scan finds zero occurrences and fails CI otherwise.*
- **NFR-2.62** Upstream error bodies are never returned or logged in full; only a status, a redacted summary and a correlation ID. *AC: a fake returning an error body containing a canary produces no canary in any sink.*
- **NFR-2.63** A secret scan runs in CI and in a pre-commit hook. *AC: committing a file with a planted token pattern fails the hook and CI.*

### 3.5 Audit log (FR-30)

- **FR-30.1** The audit log records every control action, every approval and denial, every credential change (set, replaced, migrated, verified, rotated), every authentication failure, every settings change and every backup and restore. *AC: each listed operation in the test harness produces exactly one entry.*
- **FR-30.2** Each entry has time, actor (UI login, CLI, MCP, scheduler), action, class, target, redacted parameters, confirmation evidence (type only, never the PIN or assertion), outcome (the spec's outcome names: `requested`, `prepared`, `confirmed`, `verified`, `unverified`, `failed`, `denied`, `rejected`, `expired`, `ok`) and read-back summary. *AC: a schema test validates every entry written by the suite.*
- **FR-30.3** The log is append-only and hash-chained: each entry includes the hash of the previous one. No UI, CLI, MCP or API path edits or deletes entries. `hs audit verify` checks the chain. *AC: altering or deleting one entry in a copy of the database makes `hs audit verify` fail and name the first broken entry.*
- **FR-30.4** Audit entries are excluded from downsampling and kept for at least 2 years (configurable upward only). *AC: a retention run never removes an audit entry younger than the configured age.*

### 3.6 Adapter contract (FR-31, NFR-5)

- **FR-31.1** Every integration implements the contract of [ADR 0005](../../adr/0005-adapter-contract.md): capabilities, health, login and request budgets, backoff with jitter, circuit breaker, read-back verification, a fake and recorded fixtures. *AC: a contract test suite runs against every registered adapter and its fake.*
- **FR-31.2** Health uses the spec's states (`unknown`, `ok`, `degraded`, `failing`, `auth_failed`, `disabled`) and breaker states (`closed`, `open`, `half_open`, `locked`), plus a reason code (for example `key_permissions`, `host_key_mismatch`, `key_rejected`, `response_changed`, `lockout_guard`, `secret_missing`), with last success, last error (redacted), consecutive failures and budget remaining; the UI, CLI and MCP show the same values. Component PRDs name a state as "state X with reason Y". *AC: forcing each state and reason in a fake shows the same values in `hs status --json` and the Integrations page.*
- **NFR-5.60** The runtime, not the adapter, enforces login budgets (default Deco 3 per hour; each adapter states its own). The next login beyond the budget is refused without a network call, and budget counters survive a restart. Component PRDs may set stricter values (the [mesh PRD](PRD-mesh-wifi-v1.md) does for Deco). *AC: with a fake that always fails login, at most 3 attempts are made in any hour, including across a restart.*
- **NFR-5.61** No adapter retries faster than its minimum backoff (each adapter's `backoff_base_s` in spec section 9.2, doubling to its `backoff_max_s` cap); an authentication failure opens the circuit and keeps it open with one alert until I act. "Retry now" counts against the budget. *AC: over one hour with a failing fake, the call log shows no two attempts closer than the minimum backoff and one alert.*
- **FR-31.3** A write that cannot be confirmed by read-back reports `unverified`, never success. *AC: the contract suite includes a "write accepted, state unchanged" case for every writable adapter.*
- **FR-31.4** One adapter's failure never stops discovery, the UI or other adapters. *AC: with every non-router fake failing, the presence cycle completes and the UI loads.*
- **FR-31.5** The platform owns the one reset (resume) action for an integration whose breaker is open or locked, including after a lockout guard or a login block. It is a `safe write`, owner only (UI or CLI, never MCP), with one explicit confirmation stating that the integration will try to log in once within its budget; it is audited. Component PRDs reference this action instead of defining their own. *AC: resetting a locked fake makes exactly one login attempt within budget and writes one audit entry; an MCP call to reset is refused.*

### 3.7 CLI and MCP (FR-32)

- **FR-32.1** `hs` covers every read the UI offers and every action allowed outside the UI; every command accepts `--json` and emits one JSON document with a `schema_version`. *AC: a test runs every command with `--json` against the harness and validates each output against its schema.*
- **FR-32.2** Exit codes are stable and documented. The spec's exit-code table (spec section 10.2) is the single definition; this PRD does not repeat it. *AC: each code in the spec table is produced by at least one test.*
- **FR-32.3** Reads work with the service down by opening the database read-only; writes always go through the running service (ADR 0006). *AC: with the service stopped, `hs devices list` succeeds and `hs devices set --name` exits 5 (service not running).*
- **FR-32.4** A disruptive action from the CLI needs an interactive confirmation that shows the target and impact and asks for the PIN; a security action also needs the target name typed (FR-28.10). There is no flag that skips either. *AC: a disruptive command without a TTY exits 9 (confirmation problem); no `--yes` style flag exists for disruptive or security actions.*
- **FR-32.5** The MCP server runs over stdio, launched by the agent client, and talks to the service with the MCP token. It offers read tools for status, devices, events, alerts, mesh, cellular (with booster status and history when HiBoost is on), speed, name sync, insights and audit. *AC: an MCP client test lists the tools and every one returns redacted data.*
- **FR-32.6** MCP may request `safe write` and `disruptive` actions only as pending requests that I approve in the UI or CLI; it can never confirm anything. The MCP server has no tool for `security` actions, and a request naming one is refused. *AC: an MCP request for a router host key re-pin (a security action) is refused immediately and never appears as pending.*
- **FR-32.7** MCP calls are rate-limited (default 60 per minute) and audited as actor MCP. *AC: the sixty-first call in a minute returns a rate-limit error.*

### 3.8 Backups (FR-33)

- **FR-33.1** A nightly online backup (SQLite backup API, consistent while running) writes to a configurable folder, then runs an integrity check on the copy. *AC: a backup taken during a write load passes the integrity check.*
- **FR-33.2** Retention: 7 daily, 4 weekly and 6 monthly backups (configurable). A backup is also taken before every migration, upgrade, restore and cutover. *AC: a simulated 200 days of nightly runs leaves exactly the configured set.*
- **FR-33.3** `hs restore <backup>` stops the service, keeps the current database as a pre-restore copy, swaps in the backup, starts the service and reports counts. *AC: back up, change data, restore; the restored counts and checksums equal the backup.*
- **FR-33.4** The restore path is tested in CI, and a monthly drill on the Mac restores the latest backup into a temporary folder, checks integrity and compares counts without touching the live database. *AC: the drill writes a result entry to the audit log and alerts on failure.*
- **FR-33.5** Backups contain no secrets (ADR 0003); moving to a new Mac uses a Keychain export runbook. Backup files are mode 0600. A failed backup raises an alert. *AC: the canary scan of a backup finds nothing; a forced failure raises one alert.*

### 3.9 Retention and downsampling (FR-34)

- **FR-34.1** Retention is a platform service: each component registers a policy per time series (raw age, aggregate levels and their ages); the platform runs all policies daily at a configurable hour (default 02:00). `hs retention status` shows the effective policies and `hs retention run --dry-run` reports what a run would delete. *AC: a series registered without a policy fails the startup check.*
- **FR-34.2** Component PRDs set their values. Platform fallbacks for any series that only states "default": raw 90 days, hourly aggregates 2 years, daily aggregates kept. Events and closed alerts are kept 2 years (events PRD). Platform-owned data: job runs 90 days, integration health log 90 days, audit log never pruned. *AC: the effective policy table in `hs retention status` matches the component PRDs.*
- **FR-34.3** Downsampling writes and verifies the aggregate before deleting the raw rows it covers. *AC: an interrupted run leaves either both or the raw rows, never neither.*
- **FR-34.4** The first run after a v1 import, and any policy change that would delete more than 10 percent of a series, runs as a dry run and waits for my confirmation. *AC: after import, the first scheduled run deletes nothing and reports what it would delete.*

### 3.10 Configuration (FR-35)

- **FR-35.1** One typed settings file holds all configuration; every field has a type, a default and a description, and the service refuses to start on an invalid file, naming the field. *AC: an invalid subnet value stops startup with a message naming the field.*
- **FR-35.2** Site specifics are configuration: subnets (example 192.0.2.0/24), router address, mesh endpoint, home detection, ports and intervals. `site.subnet` and `router.host` have no default; setup asks for them. *AC: a CI check fails on private IP literals in code outside tests; with either setting missing, setup asks for it and no value is assumed.*
- **FR-35.3** The settings file contains no secrets; validation rejects fields that look like secrets. Environment variables may override settings in the spec's documented form, except the access settings (`auth.*`) and the run mode, which can never come from the environment; environment variables never carry secrets. *AC: a settings file with a password field fails validation, and an environment override of an `auth.*` key or the run mode stops startup naming the key.*
- **FR-35.4** `hs config show` prints effective values and their source; `hs config validate` checks a file without starting the service. *AC: both commands produce JSON matching their schemas.*

### 3.11 Privacy and network posture (NFR-1)

- **NFR-1.60** The socket test starts the service with a test configuration and asserts that its only listening sockets are `127.0.0.1:<server.port>` and `127.0.0.1:<server.proxy_port>` (or the proxy Unix socket instead of the second), as spec section 8.7 defines: nothing on `0.0.0.0`, `::` or any other port. *AC: the test runs in CI and as `hs doctor` on the Mac.*
- **NFR-1.61** Outbound calls go through one client that allows only hosts named in configuration (integration endpoints, a local model on localhost). *AC: a call to an unlisted host is refused and logged.*
- **NFR-1.62** No telemetry, analytics or crash reporting leaves the Mac. *AC: the outbound allowlist contains no such host and the dependency audit finds no telemetry SDK.*
- **NFR-1.63** A manual acceptance check runs a port scan from another overlay node (only the proxy answers) and from the internet (nothing answers). *AC: results are recorded in the cutover checklist.*

### 3.12 Observability (NFR-6)

- **NFR-6.60** Logs are structured JSON lines with time, level, component, correlation ID and message, rotated by size (default 10 MB, 10 files). *AC: every log line in the test run parses as JSON with the required fields.*
- **NFR-6.61** One status model is shared by the UI and `hs status`: version, uptime, database health (last integrity check, size, WAL size), writer queue depth, scheduled jobs (last run, next run, result), adapter health, backup status and home/away, plus sections that components contribute (for example alerts and the event stream, per the [events PRD](PRD-events-alerts-v1.md)). *AC: the UI status view and `hs status --json` are rendered from the same response in a contract test.*
- **NFR-6.62** `hs service logs` tails and filters logs by component and level. *AC: filtering by component returns only that component's lines.*

### 3.13 Testability, CI and docs truth (NFR-7, NFR-10)

- **NFR-7.60** Every adapter has a fake and recorded, sanitized fixtures; the fixture recorder runs through the redaction layer. The full suite runs offline (network disabled) in under 10 minutes. *AC: CI runs with network egress blocked and reports the duration.*
- **NFR-7.61** One CI command runs the same pipeline locally and on GitHub, on every pull request and every push to `main`: lint, type checks, backend tests, frontend tests, UI build, contract suite, socket test, canary scan, secret scan and docs-truth checks. *AC: the CI configuration's trigger branch equals the repository default branch, checked by a test.*
- **NFR-10.60** The API reference, the CLI reference and the settings reference are generated from code; CI fails if the committed copies differ. *AC: changing a route without regenerating fails CI.*
- **NFR-10.61** README counts (routes, migrations, pages, adapters, CLI commands) are checked against the code. *AC: editing a README count to a wrong value fails CI.*

### 3.14 Supported runtime (NFR-9)

- **NFR-9.60** One Python minor version (3.12, per the parent PRD) and one Node LTS line are pinned in the repository, with locked dependency files for both. Node is a build-time tool only. *AC: CI and the installer read the same pin files.*
- **NFR-9.61** The service and the CLI refuse to run on a different Python minor version. *AC: running under another minor version exits with a message naming the pinned version.*
- **NFR-9.62** A runtime upgrade is a deliberate change with its own work unit; because the interpreter path can change Keychain access, the upgrade runbook re-grants Keychain access without re-entering any secret. *AC: the runbook step is in the spec and the 24 hour no-prompt soak (FR-29.4) is repeated after an upgrade.*

## 4. Controls and safety

### 4.1 Action classes

| Class | Examples (owned by component PRDs) | Confirmation | UI | CLI | MCP |
|---|---|---|---|---|---|
| `read` | list devices, show status | none | yes | yes | yes |
| `safe write` | rename a device, apply a synced name | explicit action (a button or a command) | yes | yes | pending request, I approve |
| `disruptive` | reboot a mesh node, restore a backup | confirmation naming the target and its impact, plus the PIN | yes | yes, interactive only | pending request, I approve with the same confirmation |
| `security` | re-pin the router host key, change PIN, set a credential | the disruptive confirmation plus step-up: PIN re-entered and the target name typed (FR-28.8 to FR-28.10) | yes | yes, interactive only | never |

Parent FR-28's PIN and step-up rules follow [ADR 0007](../../adr/0007-local-identity-and-step-up.md): every `disruptive` and `security` confirmation needs the PIN in every channel, and `security` also needs step-up. MCP never confirms anything.

Settings follow their mutability (spec section 9): settings with mutability `file` need no class, because editing the settings file on the Mac is already stronger than a PIN; `api` settings and adapter enable toggles are owner-only and audited; settings that a component PRD classes `disruptive` or `security` get mutability `command` and are changed only through a confirmed action of that class.

### 4.2 Platform-owned actions

| Action | Class |
|---|---|
| Show status, logs, config, secret metadata, audit entries; verify the audit chain | read |
| Change ordinary settings; take a backup; reset an integration (FR-31.5) | safe write |
| Restore a backup; confirm a retention run beyond the 10 percent guard or the first run after import; rotate the CLI or MCP token; install, upgrade, rollback, uninstall | disruptive |
| Set or replace an integration credential (not a catalog action; PIN plus step-up, except the first credential entry of FR-28.9); change the PIN | security |
| Change the overlay allowlist or the outbound allowlist | settings file only (mutability `file`; no class needed) |

## 5. Data kept and retention

| Data | Where | Retention |
|---|---|---|
| Audit log | database | never pruned; never downsampled |
| Secret metadata (references, fingerprints, verify times) | database | while the secret exists |
| Secrets | Keychain | until replaced or removed |
| Pending requests | database | until decided or expired (10 minutes); outcome in the audit log |
| Logs | log folder | 10 files of 10 MB (configurable) |
| Job runs | database | 90 days |
| Integration health log | database | 90 days |
| Backups | backup folder | 7 daily, 4 weekly, 6 monthly |
| Time series of other components | database | per component policy (FR-34) |

## 6. Interfaces

- **UI** ([dashboard PRD](PRD-dashboard-ui-v1.md)): Integrations and Settings (health, credentials metadata, set and test), Audit log (filter, verify), the Approvals area for pending requests (Overview panel and Alerts and Events tab), status view, PIN status.
- **CLI**: `hs status`, `hs doctor`, `hs config`, `hs secrets`, `hs token`, `hs control` (list, approve, reject pending requests), `hs integrations` (including reset), `hs audit`, `hs backup`, `hs restore`, `hs retention`, `hs service` (install, upgrade, rollback, start, stop, restart, uninstall, logs), plus the component command groups. `hs migrate` belongs to the [migration PRD](PRD-migration-v1.md).
- **MCP**: read tools listed in FR-32.5; one tool to request an action and one to read its status.
- **Events and alerts** ([events PRD](PRD-events-alerts-v1.md)): crash loop, corruption on start, backup failed, restore drill failed, adapter circuit open, login budget exhausted, Funnel detected, PIN lockout, audit chain broken, Keychain access failure.

## 7. Migration notes

- The v1 key file and v1 credential sources are read once, in memory, by the credential migration on the Mac; values go only to the Keychain and the key is never copied (ADR 0001, ADR 0003; [migration PRD](PRD-migration-v1.md)).
- v1 configuration from environment variables and `polling_config` (subnet, gateway address, home latency threshold, intervals, retention days) becomes typed settings; nothing secret goes into the settings file.
- The router SSH key and pinned known-hosts file are referenced by path with permissions checked; no new key is generated.
- `SECURITY_PIN` moves to the Keychain if it is set in v1.
- The home security credential, and the HiBoost credential while `integrations.hiboost.enabled` is `false`, are dormant Keychain items: listed in Settings with their metadata, read by nothing, and never used for a login.
- The CLI token and the MCP token are new local values generated at install; neither is requested from a vendor.
- v1's LaunchAgents and runtime folder are untouched; v2 uses its own labels, folders and port, so rollback is "stop v2, start v1".
- The first retention run after import is a dry run (FR-34.4).

## 8. Out of scope

- Multi-user accounts and roles.
- Any internet-facing endpoint on the Mac, including Funnel and tunnels.
- Linux or container deployment as a supported target.
- Off-Mac backup destinations as a default (a second folder can be configured).
- Central log shipping or metrics systems.
- Automated credential rotation at providers.

## 9. Open questions

1. Which Node LTS line to pin at M0? Default: the active LTS line at that date.
2. Should MCP output mask MAC and IP addresses by default, since agent clients send tool output to a cloud model? Default: unmasked, with a setting to mask.
3. Should an off-Mac backup copy (external disk or a synced folder) be on by default?
4. Is the service port fixed by the spec or chosen at install? Default: fixed in the spec, configurable.
5. Step-up for the CLI over SSH from another machine: allowed, or never? Default: never in v2.0; the CLI token is sent only to `127.0.0.1` on this Mac, so remote work uses the UI.

## 10. Acceptance tests

The MCP server arrives in milestone M5 (spec work unit M5-03). Requirements and tests here that name MCP (for example AT-PLAT-12, AT-PLAT-13 and AT-PLAT-37) are proven through the API with the MCP token at their own milestone, and over the MCP server itself at the M5 gate ([test plan](../../test-plan/TEST-PLAN-v1.md) section 1.2).

| ID | Given / when / then |
|---|---|
| AT-PLAT-01 | Given the service running with test config, when the socket test lists its listeners, then they are exactly `127.0.0.1:<server.port>` and the proxy listener (`127.0.0.1:<server.proxy_port>` or the Unix socket). |
| AT-PLAT-02 | Given a running instance, when a second start is attempted, then it exits with the "already running" code. |
| AT-PLAT-03 | Given a corrupted database copy, when the service starts, then it refuses and prints the restore command. |
| AT-PLAT-04 | Given a loopback request with no identity and no token, when it reaches the API, then it gets 401. |
| AT-PLAT-05 | Given identity headers for a login not on the allowlist, when the request arrives, then it gets 403. |
| AT-PLAT-06 | Given valid identity headers, when a cross-origin POST arrives without the anti-CSRF token, then it is rejected. |
| AT-PLAT-07 | Given a rotated CLI token, when the old token is used, then it gets 401 and no output contains either token. |
| AT-PLAT-08 | Given a security action with a correct PIN but without the typed target name, when it is submitted, then it is refused. |
| AT-PLAT-09 | Given five wrong PINs within 15 minutes, when the correct PIN is sent, then it is refused and one alert exists. |
| AT-PLAT-10 | Given the registry of actions, when the class check runs, then every action has exactly one class. |
| AT-PLAT-11 | Given a disruptive CLI command with no TTY, when it runs, then it exits 9 and nothing changes. |
| AT-PLAT-12 | Given an MCP request for a safe write, when I approve it in the UI, then it executes once and the audit shows actor MCP and approver UI. |
| AT-PLAT-13 | Given an MCP request for a router host key re-pin (a security action), when it is submitted, then it is refused and never appears as pending. |
| AT-PLAT-14 | Given an approved MCP request past its expiry, when execution is attempted, then it is refused as `expired`. |
| AT-PLAT-15 | Given planted canaries, when the full suite and canary scan run, then no canary appears in any sink, backup, fixture or the git tree. |
| AT-PLAT-16 | Given a fake error body containing a canary, when the adapter logs the failure, then the canary appears nowhere. |
| AT-PLAT-17 | Given a copy of the database with one audit entry altered, when `hs audit verify` runs, then it fails and names that entry. |
| AT-PLAT-18 | Given a fake that always fails login, when an hour passes, then at most the configured budget of attempts is made and one alert is raised. |
| AT-PLAT-19 | Given a fake whose write is accepted but state is unchanged, when the write runs, then the result is `unverified` and exit code 8. |
| AT-PLAT-20 | Given every non-router adapter failing, when a presence cycle runs, then it completes and the UI loads. |
| AT-PLAT-21 | Given every CLI command, when run with `--json`, then each output validates against its schema. |
| AT-PLAT-22 | Given the service stopped, when `hs devices list` and a write command run, then the read succeeds and the write exits 5. |
| AT-PLAT-23 | Given a write load, when the nightly backup runs, then the backup passes its integrity check. |
| AT-PLAT-24 | Given a backup, when data changes and `hs restore` runs, then counts and checksums equal the backup and a pre-restore copy exists. |
| AT-PLAT-25 | Given a fresh v1 import, when the first retention run happens, then nothing is deleted and a dry-run report exists. |
| AT-PLAT-26 | Given an interrupted downsampling run, when it is inspected, then no raw rows were deleted without a verified aggregate. |
| AT-PLAT-27 | Given a settings file with an invalid field or a secret-like field, when the service starts, then it refuses and names the field. |
| AT-PLAT-28 | Given a code change adding a private IP literal outside the defaults module, when CI runs, then it fails. |
| AT-PLAT-29 | Given an outbound call to a host not in configuration, when it is attempted, then it is refused and logged. |
| AT-PLAT-30 | Given CI with network egress blocked, when the full pipeline runs, then it passes in under 10 minutes. |
| AT-PLAT-31 | Given a route change without regenerated docs, or a wrong README count, when CI runs, then it fails. |
| AT-PLAT-32 | Given a different Python minor version, when the service or CLI starts, then it exits naming the pinned version. |
| AT-PLAT-33 | Given a Funnel configured for the service, when `hs doctor` runs, then it fails and a critical alert is raised. |
| AT-PLAT-34 | Given the service on the Mac for 24 hours after install, when Keychain prompts are counted, then there are none. |
| AT-PLAT-35 | Given a local process that is not the Tailscale daemon, when it connects to the proxy listener with an allowlisted identity header, then the request is unauthenticated (401). |
| AT-PLAT-36 | Given a prepared disruptive action in the UI, when it is confirmed without the PIN, then it is refused and nothing changes. |
| AT-PLAT-37 | Given a locked integration, when I reset it, then one login is attempted within budget and one audit entry exists; the same reset from MCP is refused. |
