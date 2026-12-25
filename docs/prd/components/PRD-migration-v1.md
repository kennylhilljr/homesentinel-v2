# HomeSentinel v2 Component PRD: Migration from v1 (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Presence and device registry](PRD-presence-registry-v1.md), [Events, alerts and digest](PRD-events-alerts-v1.md), [Mesh Wi-Fi (Deco)](PRD-mesh-wifi-v1.md), [Cellular](PRD-cellular-v1.md), [Name sync](PRD-alexa-smart-home-v1.md), [Insights](PRD-insights-v1.md), [Platform](PRD-platform-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md); [Migration spec v1](../../migration/MIGRATION-SPEC-v1.md) |
| **Parent requirements elaborated** | FR-38, FR-39, FR-40; goals G1 and G2; NFR-2, NFR-3, NFR-5 as they apply to migration |

**Scope change 1 (2026-10-18).** Home security and smart home control are not in v2.0. The home security credential still migrates as a dormant Keychain item with no login. The v1 name baseline becomes the starting point of name sync (parent FR-22).

**Scope change 2 (2026-12-24).** Alexa is removed, so none of its v1 data or credentials migrate; the plan lists the v1 tables and setting keys that v2 has no use for by name only. HiBoost is optional: its credential migrates and stays dormant while the integration is off, and v1's booster history is imported only when it is on, otherwise archived to a checksummed file.

## 1. Purpose

This component moves me from v1 to v2 without losing anything I use and without asking me for anything I already gave v1. It covers the preflight plan, the database snapshot and import, the credential migration, the authentication checks, the parallel run, cutover, rollback and the eventual retirement of v1.

My requirement is **zero re-entry**: I do not request new API access, re-enter a password or re-install the router key because of the migration. The only inputs I give are confirmations: the router MAC for the home check (shown to me once), when the Deco check may displace v1's session, how long the parallel run lasts, and the go-ahead for cutover, rollback and retirement, each confirmed with my PIN ([ADR 0007](../../adr/0007-local-identity-and-step-up.md)). If v1 has no PIN, I set one once in a terminal; that is a new local setting, not re-entry.

v1 is never modified ([ADR 0001](../../adr/0001-new-repo-v1-read-only.md)). Rollback is always "stop v2, start v1".

## 2. v1 today

### 2.1 What there is to carry

On the Mac, v1 is installed under `~/Library/Application Support/HomeSentinel`, with the database, the credential key and the certificates in its data folder. The migration reads from there; the path is configurable.

| What | Where in v1 |
|---|---|
| Device registry with my names, types, notes, pinned nodes and static reservations | `network_devices` |
| Presence events and alerts | `device_events`, `device_alerts` |
| Speed tests with cellular and carrier aggregation columns | `speed_tests` |
| Booster RF history (imported only when HiBoost is on, otherwise archived) | `hiboost_history` |
| Name sync baseline | `network_devices.deco_name` |
| Groups | `device_groups`, `device_group_members` |
| Home security cache (not imported; archived if it has rows) | `alarm_com_devices` |
| Polling interval | `polling_config` |
| Credentials (JSON, stored encrypted or as plain JSON) | `app_settings`: `deco_credentials`, `chester_credentials`, `hiboost_credentials`, `alarm_com_credentials` |
| Environment values (for example `SECURITY_PIN`, `CHESTER_SSH_*`) | process environment, `.env` |
| Router SSH key and pinned host key | two files in `~/.ssh/` (`router.ssh_key_path`, `router.known_hosts_path`) |

### 2.2 What makes this hard

- v1 keeps writing its database in WAL mode while the migration runs, so a plain file copy can be inconsistent.
- More than one v1 database file can exist on the Mac; the plan has to decide which one the running v1 uses.
- The field names inside each credential record are not documented, and a value can be stored encrypted or as plain JSON.
- Timestamps come in mixed formats; the meaning of values without a time zone must be verified per table.
- Undismissed v1 offline alerts, carried as open, would bury real alerts.
- The Deco local API is single-session, so a v2 login displaces v1's session.

### 2.3 Parity checklist

Cutover requires every row to be green (G1). A row is green when every listed acceptance test passes in the latest full test run on the Mac and, for rows marked "live", when the latest verification or comparison report for that row passes. Rows marked "removed" left v2.0 in scope change 1 or 2; their IDs stay reserved.

| ID | v1 capability that works and matters | v2 component | Proven by |
|---|---|---|---|
| P-MIG-01 | Presence from the router's neighbor table and leases | [Presence](PRD-presence-registry-v1.md) | AT-PRES-01, AT-PRES-03; live: latest comparison report |
| P-MIG-02 | ARP fallback when the router is unreachable | Presence | AT-PRES-04, AT-PRES-05, AT-PRES-56 |
| P-MIG-03 | Home or away gating, scan now, auto-scan pause | Presence | AT-PRES-24, AT-PRES-25, AT-PRES-27, AT-PRES-55 |
| P-MIG-04 | MAC-keyed registry with first seen, last seen and status | Presence | AT-PRES-07, AT-PRES-32, AT-MIG-04, AT-PRES-37 |
| P-MIG-05 | OUI vendor lookup | Presence | AT-PRES-09, AT-PRES-11 |
| P-MIG-06 | My friendly name, type, notes and preferred mesh node, edited inline | Presence, [Mesh](PRD-mesh-wifi-v1.md), [UI](PRD-dashboard-ui-v1.md) | AT-PRES-15, AT-MESH-06, AT-UI-22, AT-MIG-04, AT-MIG-07, AT-PRES-42 |
| P-MIG-07 | Deco names as name sources | Presence | AT-PRES-15, AT-PRES-16 |
| P-MIG-08 | IP history and MAC/IP correlation | Presence | AT-PRES-08, AT-PRES-20, AT-MIG-05 |
| P-MIG-09 | Device search with field filters | Presence | AT-PRES-20, AT-PRES-21, AT-PRES-49 |
| P-MIG-10 | Device groups | Presence | AT-PRES-22, AT-PRES-23, AT-PRES-50 |
| P-MIG-11 | Presence events and the 7-day presence history per device | [Events](PRD-events-alerts-v1.md) | AT-EVT-01, AT-EVT-30, AT-MIG-08, AT-EVT-31 |
| P-MIG-12 | New-device and offline alerts, mark seen, dismiss, unseen count | Events | AT-EVT-04, AT-EVT-06, AT-EVT-29 |
| P-MIG-13 | Live updates over server-sent events (now exactly once) | Events | AT-EVT-15, AT-EVT-16 |
| P-MIG-14 | Daily digest and network health score | Events | AT-EVT-21, AT-EVT-22 |
| P-MIG-15 | At least 90 days of event history | [Platform](PRD-platform-v1.md) | AT-PLAT-25, AT-PLAT-26, AT-EVT-41 |
| P-MIG-16 | Mesh nodes, status and topology graph | Mesh | AT-MESH-01, AT-MESH-02, AT-UI-02, AT-UI-23 |
| P-MIG-17 | Client-to-node map with the per-node fallback | Mesh | AT-MESH-03 |
| P-MIG-18 | Local naming of mesh nodes | Mesh | AT-MESH-27 |
| P-MIG-19 | Per-client mesh steering, if it verifies on the firmware | Mesh | AT-MESH-14, AT-MESH-15 |
| P-MIG-20 | Mesh node reboot, per node (new in v2: v1's code has no reboot call, so the write path is unproven) | Mesh | AT-MESH-16, AT-MESH-39 |
| P-MIG-21 | Gateway status and cellular radio metrics | [Cellular](PRD-cellular-v1.md) | AT-CELL-01, AT-CELL-02, AT-CELL-31 |
| P-MIG-22 | DHCP static reservations | Cellular | AT-CELL-08, AT-CELL-10, AT-CELL-36; live: latest comparison report |
| P-MIG-23 | Scheduled and on-demand speed tests with a radio snapshot | Cellular | AT-CELL-13, AT-CELL-14 |
| P-MIG-24 | Speed history, latest with change, hourly averages, scheduler status | Cellular | AT-CELL-17, AT-UI-02 |
| P-MIG-25 | Speed trend and anomaly statistics | [Insights](PRD-insights-v1.md) | AT-INS-02, AT-INS-04 |
| P-MIG-26 | Booster status and RF history, as the optional HiBoost integration (not a condition for cutover) | [Cellular](PRD-cellular-v1.md) | AT-CELL-46 to AT-CELL-51, AT-MIG-34 |
| P-MIG-27 | Removed in scope change 1; id reserved. | none | none |
| P-MIG-28 | Removed in scope change 2; id reserved. | none | none |
| P-MIG-29 | Removed in scope change 2; id reserved. | none | none |
| P-MIG-30 | Removed in scope change 2; id reserved. | none | none |
| P-MIG-31 | Removed in scope change 1; id reserved. | none | none |
| P-MIG-32 | Removed in scope change 2; id reserved. | none | none |
| P-MIG-33 | Store, replace and test integration credentials without displaying them | Platform | AT-PLAT-15, AT-PLAT-54 |
| P-MIG-34 | Service starts at login, restarts on failure, has a health check | Platform | AT-PLAT-02, AT-PLAT-03, AT-EVT-29, AT-PLAT-38, AT-PLAT-39 |
| P-MIG-35 | Every reachable v1 page has a v2 page | UI | AT-UI-31 |
| P-MIG-36 | All v1 data that v2 uses carried, with a verification report | Migration | AT-MIG-04 to AT-MIG-09, AT-MIG-11, AT-MIG-12, AT-MIG-45, AT-MIG-47 |
| P-MIG-37 | Every credential that v2 uses carried, each active integration authenticates | Migration | AT-MIG-14 to AT-MIG-22, AT-MIG-48; live: verification report (an enabled HiBoost passes as `postponed` when its Keychain item is present, FR-39.8) |
| P-MIG-38 | Router SSH key and pinned host key keep working, nothing reinstalled | Migration, Cellular | AT-MIG-20; live: verification report |
| P-MIG-39 | Removed in scope change 2; id reserved. | none | none |
| P-MIG-40 | Home security credential, and the HiBoost credential while that integration is off, carried as dormant items with no login | Migration | AT-MIG-14, AT-MIG-35 |
| P-MIG-41 | Deco names next to mine, now as name sync (parent FR-22) starting from the v1 baseline | [Name sync](PRD-alexa-smart-home-v1.md), Mesh | AT-ALX-30, AT-ALX-31, AT-ALX-34; live: the first check after the import reproduces the baseline |

### 2.4 v1 behaviors deliberately dropped

| v1 behavior | Why | Owning PRD |
|---|---|---|
| The separate frontend service | the backend serves the built UI | Platform |
| Optimize network, QoS, "IoT network" toggle, Deco rename (until a persistent path is proven), Wi-Fi writes until proven | no working path; v1's Wi-Fi write exists but is unproven | Mesh |
| Booster controls, home security, smart home control and the features removed in scope change 2 | not in v2.0 | Cellular, this PRD |
| Server-rendered topology SVG | the UI draws the graph | Mesh, UI |
| v1 `speed_insights` rows | different semantics; detectors backfill findings from imported history | Insights |
| Local service tables and the restart and stop buttons | v2 has its own status model; service control is a CLI concern | Platform |
| Nightly deletion of dismissed alerts | closed alerts are history | Events |
| `HOMESENTINEL_API_KEY`, `CORS_ORIGINS`, `BACKEND_PORT`, `HOMESENTINEL_SERVICE_CONTROLS_ENABLED` | no meaning in v2 | this PRD |
| `HOMESENTINEL_HOST`, `HOMESENTINEL_UI_PORT`, `HOMESENTINEL_FRONTEND_HOST`, `HOMESENTINEL_PROXY_TARGET`, `HOMESENTINEL_ALLOW_INSECURE_BIND` | they say where v1's own servers listen and where its frontend finds the backend; v2 has its own server settings | this PRD |
| `LOG_LEVEL` | it controls v1's log; v2 has its own log level setting | this PRD |
| Older v1 database copies | only the database the running v1 uses is read | this PRD |
| v1's theme choice | I pick a theme once | UI |

## 3. Requirements

Numbering: FR-38.x is the data import, FR-39.x the credentials and verification, FR-40.x the parallel run, cutover, rollback and retirement. Component-local NFRs use the migration block .80 to .89 of the parent's numbering rule (NFR-2.80, NFR-2.81, NFR-3.80, NFR-5.80).

### 3.1 Principles and preflight (FR-38)

- **FR-38.1** No migration step writes, renames, changes permissions on or deletes any file of v1 (its tree, its data directory, its LaunchAgent plists, the router key files) before retirement. Stopping and starting v1's services at cutover, at rollback and for a paused snapshot (FR-38.2) uses launchd only. *AC: in the harness, a hash and modification-time manifest of the synthetic v1 tree (excluding SQLite's shared-memory file) is identical before and after every migration command except retirement.*
- **FR-38.2** The v1 database is read only through a consistent snapshot taken while v1 keeps running, never by queries against the live file. If that fails, I can ask for a paused snapshot: it stops v1, reads, and starts v1 again. When v1 is already stopped, as at cutover and retirement, the snapshot is taken from the stopped database. *AC: with a fake v1 writer committing every 100 ms, the snapshot passes an integrity check and contains every transaction committed before it started.*
- **FR-38.3** Every step is idempotent and resumable: re-running a finished step changes nothing, and re-running an interrupted step finishes the work without duplicates. *AC: an import killed after any batch and re-run equals a clean run in counts and checksums.*
- **FR-38.4** Every step ends with its own verification and a report that contains names, counts, checksums and statuses, never a secret value.
- **FR-38.5** A preflight plan finds v1 (default `~/Library/Application Support/HomeSentinel`, configurable), decides which database the running v1 uses, checks the schema version (v1 migrations 001 to 019; the importer accepts up to 019 and refuses anything newer), classifies the timestamp formats of every table and verifies the naive-time interpretation per table, finds the key source, lists credential keys and the field names inside each credential record, lists environment variable names, and checks the router key files and the disk space. Any blocking finding stops the later steps. *AC: with two v1 databases open by two processes, the plan exits with a blocking finding naming both paths.*

### 3.2 Data import (FR-38)

- **FR-38.6** Every v1 device becomes a v2 device keyed by its normalized MAC. v1 rows whose MACs differ only in case or separators become one device. Every v1 device ID stays resolvable to its v2 record. *AC: every v1 ID in the snapshot resolves to a v2 device, and every named v1 device carries its v1 name.*
- **FR-38.7** My curated fields (friendly name, type, notes, preferred node) are carried exactly. When I have changed a field in v2 during the parallel run and v1's value also changed, v2 keeps mine and v1's value becomes a pending suggestion. Nothing is overwritten silently (FR-4). *AC: the name, type and notes checksums of the import report match the snapshot, except for listed v2 edits.*
- **FR-38.8** Deco names from v1 become suggestions with their source.
- **FR-38.9** IP history is a list of `{ip, seen_at}` objects and becomes intervals. Parsing is tolerant: an entry or a field that cannot be parsed goes to the issue log with its reason and is never dropped silently.
- **FR-38.10** Events and alerts follow the [events PRD](PRD-events-alerts-v1.md) mapping. Imported alerts are history: a dismissed v1 alert arrives dismissed and every other one arrives resolved, so none is open in v2. Imported items never notify me, never reach a live stream and never count as fresh data for detectors or alert rules. *AC: AT-EVT-30 holds, zero imported alerts are open, and a connected stream client receives nothing during the import.*
- **FR-38.11** All speed tests (with carrier aggregation columns and a linked radio record) are imported and follow the cellular retention policy (FR-20.15); the first retention run after an import is a dry run (FR-34.4). v1's booster history is imported into the HiBoost table only when `integrations.hiboost.enabled` is `true` (FR-20.23). Otherwise every import writes it to a compressed archive file in the v2 data folder, and the report records the row count and the file's checksum. *AC: AT-MIG-34 (off), AT-CELL-51 (on).*
- **FR-38.12** Groups and their members are carried, even when the tables are empty. The home security cache has no v2 table; the report lists its count, and any rows found are archived like the booster history. Tables of features removed in scope change 2 are not read beyond their names and row counts, which the report lists as not imported.
- **FR-38.13** v1 settings that mean something in v2 are carried: polling interval, subnet, router address and ports, home latency threshold, speed test interval, and the HiBoost poll interval when HiBoost is on. Settings that belong in the settings file are written as a proposed file that I review; a settings file I already have is never overwritten.
- **FR-38.14** `speed_insights` and the local service tables are not migrated; the report lists them with their row counts and the reason.
- **FR-38.15** The verification report balances for every table (source rows equal imported plus merged plus skipped plus rejected) and gives the named device count, checksums of names and notes, and the time range of each series.
- **FR-38.16** Where v2 already collects its own data during the parallel run (presence), v1 rows from that period are not imported twice. *AC: no v1 presence event dated at or after v2's first native presence cycle is imported.*
- **FR-38.17** An incremental re-import brings in what v1 recorded since the last import, so v2 catches up before cutover.
- **FR-38.18** The v1 name baseline lands in name sync: each v1 Deco name becomes the Deco side of the sync view until the first Deco poll after cutover, and becomes a name suggestion (FR-22.12, FR-22.21). *AC: AT-ALX-30.*
- **FR-38.19** Device types: a v1 type that is not in v2's type list becomes `other` with a tag `v1-type:<value>`; the importer never changes the type list. *AC: AT-MIG-39.*
- **FR-38.20** Timestamps come in mixed formats. The plan decides the naive-time interpretation per table by comparing naive values with zoned values written in the same minute, and stops with a finding when a table fits neither UTC nor local time and I have not chosen one. *AC: AT-MIG-38.*

### 3.3 Credentials and verification (FR-39)

- **FR-39.1** Every v1 credential source moves into the Keychain item the spec names: the four credential records of section 2.1, whether stored encrypted or as plain JSON, and the environment values. Records of integrations v2 does not have are skipped and listed by key name only. *AC: with canaries in every source, every mapped item exists and its fingerprint equals the canary's.*
- **FR-39.2** Precedence matches v1: a value in v1's process environment wins over the database; a value found only in `.env` (which v1 does not load) is carried and marked as such. Like v1, it takes the username and password of the Deco, HiBoost and home security accounts from the environment only when both are set there. A database record that holds a password but no username is carried as it is, and the missing username is reported. *AC: with different canaries in the environment and the database, the environment value is carried; with only one of a username and password in the environment, the database's pair is carried and the lone variable is reported.*
- **FR-39.3** Values are decrypted in memory with v1's credential key, written only through the Keychain mechanism, and never displayed, logged, written to a file or placed in a process argument list. The v1 key is never copied. Only fingerprints and non-secret metadata are recorded.
- **FR-39.4** The result is a table of item names with a status (`migrated`, `migrated (dormant)`, `unchanged`, `absent in v1`, `kept (set in v2)`, `conflict`, `skipped (disabled adapter)` for checks only, `failed`), never values.
- **FR-39.5** The router SSH key and pinned host-key file are used where they are; nothing is installed on the router, and v1 keeps using them. *AC: one key login with the pinned host key succeeds and both files are unchanged.*
- **FR-39.6** Re-running the credential step updates only items whose v1 value changed and never overwrites a value I set in v2. Cutover runs it once more so that a credential changed in v1 during the parallel run is current.
- **FR-39.7** v1's security PIN, if set and if it meets the platform rule (at least 6 digits, FR-28.8), becomes the v2 PIN hash. Otherwise security actions stay disabled until I set a PIN, which is a new local setting, not re-entry.
- **FR-39.8** After migration, each active integration proves it can authenticate within its budget: router SSH (and JSON-RPC when a read uses it), and Deco with the single supervised verification login at a time I choose (FR-16.12). Dormant items (home security, and HiBoost while it is off) get no login at all. If HiBoost is on, its first login happens once cutover has stopped v1 and switched v2 to primary mode, so v1 and v2 never poll the account together (FR-20.19). *AC: in the harness each fake sees exactly the stated calls.*
- **FR-39.9** The whole path from plan to cutover asks me for no password, cookie, token or key. *AC: a harness run from plan to cutover completes with an answer file holding only the confirmations listed in section 1.*
- **FR-39.10** The home security credential, and the HiBoost credential while `integrations.hiboost.enabled` is `false`, move into the Keychain as dormant items (status `migrated (dormant)`), listed with their metadata and read by nothing. Turning HiBoost on later uses the migrated credential without re-entry. *AC: AT-MIG-35.*
- **FR-39.11** If v1 has a separate router SSH password (`CHESTER_SSH_PASSWORD` set; v1 then uses it instead of the router password for SSH), it moves to its own Keychain item, used only by the cellular key reinstall action; otherwise that action uses the router password. *AC: AT-MIG-37.*

### 3.4 Parallel run (FR-40)

- **FR-40.1** While v1 runs, v2 does not poll the Deco (except the supervised check) or HiBoost (even when it is on), does not poll the router faster than v1, and sends no writes that change a device or network setting. Local edits (names, notes, tags, groups, alert states) are allowed.
- **FR-40.2** Removed in scope change 1 (parallel booster reads). The ID is reserved.
- **FR-40.3** A comparison report shows device lists, presence agreement within the presence window, names and notes, speed numbers and reservations, with every mismatch listed and explained.
- **FR-40.4** The parallel run lasts at least 7 days by default; I decide the length. Cutover needs the parity checklist green and a comparison on each of the last 3 days with presence parity green.
- **FR-40.5** Rollback is rehearsed at least once before cutover, end to end, in a window I choose.

### 3.5 Cutover, rollback and retirement (FR-40)

- **FR-40.6** Cutover is one command with ordered steps: final credential re-sync, stop v1 without uninstalling it, final incremental import, switch v2 to primary with Deco on (and HiBoost, if enabled), verify that every enabled integration is healthy, mark cutover in the audit log. It completes within 30 minutes.
- **FR-40.7** If any cutover step fails, the steps already done are reversed automatically and v1 runs again.
- **FR-40.8** Removed in scope change 2; id reserved.
- **FR-40.9** Rollback is one command that stops v2 and starts v1's services. It lists every v2-only change made after cutover. It completes within 10 minutes.
- **FR-40.10** After a rollback, the next cutover keeps v2's own changes and imports what v1 recorded in the meantime.
- **FR-40.11** Retirement, after a stable period (default 30 days, my decision), archives v1's LaunchAgents and a copy of v1's database without credential rows, and removes the v1 key file. Each removal needs my confirmation.
- **FR-40.12** Retirement lists the migrated credentials and offers optional rotation at my own pace; rotation is never required for migration (PRD 11 item 4).

### 3.6 Non-functional

- **NFR-2.80** No v1 secret, in any encoding the redactor knows, appears in command output, logs, reports, the plan file, snapshot files, the v2 database or its WAL, events or the audit log. *AC: AT-MIG-18.*
- **NFR-2.81** Snapshots written to disk hold no credential rows; reads of credential rows happen in memory only.
- **NFR-3.80** A full import of the synthetic full scenario takes under 5 minutes on the host Mac; an incremental import under 1 minute.
- **NFR-5.80** No migration step exceeds an integration's login budget; the Deco check uses exactly one login and refuses to run if a Deco login happened in the last hour; dormant integrations get no login.

## 4. Controls and safety

| Action | Class | Confirmation |
|---|---|---|
| Plan, snapshot, compare, parity, status | read | none |
| Paused snapshot (stops v1 briefly and starts it again) | safe write (open question 11) | none beyond asking for the pause; refuses when v1 is not running; v2's service is paused for the duration |
| Import (writes only v2's database) | safe write | none beyond running it; v2's service is paused for the duration |
| Credential migration (writes the Keychain) | security | interactive session on the Mac; when a PIN exists, the PIN plus step-up (PIN re-entered and `migrate` typed; [ADR 0007](../../adr/0007-local-identity-and-step-up.md)); before any PIN exists, typing `migrate` (the first credential entry exception of platform FR-28.9; this step may itself set the PIN from v1's, and if it does not, setting a PIN is the required next step) |
| Verification of the router | read (uses login budgets) | none |
| Supervised Deco verification | disruptive (displaces v1's Deco session) | interactive, warns first, the PIN, and I type `deco` |
| Rollback rehearsal | disruptive | interactive, the PIN, and I type `rehearse` |
| Cutover | disruptive | interactive, the PIN, and I type `cutover` |
| Rollback | disruptive | interactive, the PIN, and I type `rollback`; no exception to ADR 0007, so a PIN lockout delays a rollback until the 15-minute lockout ends |
| Retirement | security | PIN plus step-up; one confirmation per removal |

Every disruptive and security step needs a PIN; if none exists after the credential step, I set one with the platform's set-PIN command before the Deco check. Every action is audited with category `migration` (credential items with category `credential`). No disruptive or security step accepts a `--yes` style flag.

## 5. Data kept and retention

| Data | Kept | Retention |
|---|---|---|
| Snapshot of the v1 database (no credential rows) | v2 data directory, owner-only permissions | deleted after a successful import unless I keep it |
| Plan, import, credential, verification, comparison, cutover and rollback reports | v2 data directory | kept until I delete them; no secrets |
| Map from v1 identifiers to v2 records, and the issue log | v2 database | kept |
| Archive of v1's booster history, written while HiBoost is off (compressed, with its checksum in the import report) | v2 data folder, owner-only permissions | kept until I delete it |
| Archived v1 database (no credential rows) and archived LaunchAgent plists | v2 data directory, read-only | kept |
| v1 key file, `.env`, v1 database copies | v1 installation | untouched until retirement; then removed only with my confirmation |

## 6. Interfaces

- **CLI.** `hs migrate` with `plan`, `snapshot`, `import`, `credentials`, `verify`, `compare`, `parity`, `cutover`, `rollback`, `retire` and `status`, all with `--json` (the migration spec defines flags and output).
- **UI.** The Integrations and Settings page shows a read-only migration card (phase, last report times, parity summary, days of parallel run) and the parallel-run banner from the [dashboard PRD](PRD-dashboard-ui-v1.md). The UI starts no migration step.
- **MCP.** No migration tools. Agents read `hs migrate status --json`.
- **Events and audit.** Each step writes audit entries; credential items also emit `secret.changed` with name and fingerprint only.

## 7. Migration notes

This component is the migration. Each sibling's section 7 states what it needs carried; the [migration spec](../../migration/MIGRATION-SPEC-v1.md) maps every v1 table, column, credential field and environment variable to its v2 destination. The secrets that v2 generates (CLI and MCP tokens, the fingerprint key) are new local values, not credentials requested from a vendor.

## 8. Out of scope

- Merging two live v1 databases if the plan finds both in use (the plan stops and I choose one).
- Importing from older v1 database copies.
- Moving to another Mac (a restore, covered by the platform PRD).
- Rotating vendor credentials as part of migration.
- Any change to v1's code or files to make migration easier.

## 9. Open questions

1. Closed by scope change 2.
2. How is v1 started on the Mac? If it is not managed by launchd, cutover and a paused snapshot ask me to stop it by hand, and I am told how to start it again. The plan records the answer.
3. Closed by scope change 2.
4. Closed: P-MIG-18 has AT-MESH-27.
5. Closed by scope change 2.
6. Parallel-run length (default 7 days) and stable period before retirement (default 30 days).
7. Whether to delete v1's database copies at retirement or keep them. Default: keep the scrubbed archive and offer deletion of the rest.
8. Closed: HiBoost is off during the import unless I turn it on first. While it is off, v1's booster history is archived (FR-38.11).
9. Closed: v1 and v2 never poll HiBoost together; v2 starts after cutover (FR-39.8).
10. Closed: v1 `alexa_name` values are not carried over.
11. Should a paused snapshot need the PIN? It stops v1's monitoring for a short time, and [ADR 0007](../../adr/0007-local-identity-and-step-up.md) asks for the PIN for every disruptive action but does not name this one. Default: safe write without a PIN, because it can be needed before a PIN exists and a PIN lockout must not keep v1 stopped.

## 10. Acceptance tests

| ID | Test |
|---|---|
| AT-MIG-01 | Given a synthetic v1 tree, when every migration command except retirement runs, then the tree's hash and mtime manifest (excluding the `-shm` file) is unchanged. |
| AT-MIG-02 | Given two v1 databases each held open by a v1 process, when the plan runs, then it exits with a blocking finding naming both and no later step will start. |
| AT-MIG-03 | Given a fake writer committing every 100 ms, when a snapshot is taken, then the copy passes the integrity check, holds every row committed before it started and has zero `app_settings` rows. |
| AT-MIG-04 | Given the full-magnitude synthetic database, when the import runs, then every v1 device ID resolves to one v2 device, the named count equals the snapshot's, and the name, type and notes checksums match. |
| AT-MIG-05 | Given IP history as lists of `{ip, seen_at}` objects plus malformed entries and foreign shapes, when imported, then valid entries become intervals and each malformed entry or field is in the issue log with its reason. |
| AT-MIG-06 | Given two v1 rows whose MACs differ only in case or separators, when imported, then one v2 device exists, both v1 IDs resolve to it, and the merge is reported. |
| AT-MIG-07 | Given a name I edited in v2 and a later v1 name change, when the incremental import runs, then my name stays and the v1 name is a pending suggestion. |
| AT-MIG-08 | Given v1 events and alerts including undismissed offline alerts, when imported with a stream client connected, then AT-EVT-30 holds, no imported alert is open, the client receives nothing and detectors raise no alert. |
| AT-MIG-09 | Given the full scenario's speed tests, when imported, then counts reconcile, every test with cellular columns links a radio record, and the first retention run deletes nothing. |
| AT-MIG-10 | Removed in scope change 1 (booster overlap). |
| AT-MIG-11 | Given an import killed after an arbitrary batch, when re-run, then the result equals a clean run with no duplicate rows. |
| AT-MIG-12 | Given an import run twice on one snapshot, when compared, then the second adds zero rows and its report matches apart from run IDs and times. |
| AT-MIG-13 | Given a v1 database with a recorded migration newer than 019, when the plan runs, then it stops with a schema finding; given one at 019, then the schema check passes. |
| AT-MIG-14 | Given canaries in every credential source, when the credential step runs, then every mapped Keychain item exists with the canary's fingerprint and status `migrated`, or `migrated (dormant)` for home security and for HiBoost while it is off. |
| AT-MIG-15 | Given different canaries for one credential (username and password) in the v1 environment and the database, when migrated, then the environment's is carried; given only the password or only the username in the environment, then the database's pair is carried and the lone variable is a finding; given a database record with only a password, then the password is carried and the missing username is a finding, also when `.env` holds a full pair; a credential found only in `.env` is carried and marked `dotenv`. |
| AT-MIG-16 | Given credential rows stored encrypted and one stored as plain JSON, when migrated with the right key, then all are carried; with a wrong key, the step stops before writing any item. |
| AT-MIG-17 | Given a completed credential step, when re-run unchanged, then every item is `unchanged`; after one v1 value changes, only that item updates; an item I set in v2 is `kept (set in v2)`. |
| AT-MIG-18 | Given planted canaries and a full plan, snapshot, import, credential and verify run, when every output, report, log, snapshot, database and WAL is scanned as bytes, then no canary or derived form appears. |
| AT-MIG-19 | Given a 6-digit v1 PIN, when migrated, then only a PIN hash that verifies it is stored; given a 4-digit PIN, then nothing is stored and the report says why. |
| AT-MIG-20 | Given the router fake with the pinned host key, when verification runs, then one key login succeeds (plus one JSON-RPC login only when a read is on JSON-RPC) and both key files are unchanged. |
| AT-MIG-21 | Given verification with fakes and HiBoost off, when it runs, then the router sees its stated logins, and Deco, HiBoost and home security see nothing; with HiBoost on in shadow mode it still sees nothing and its result is `postponed`. |
| AT-MIG-22 | Given the supervised Deco check, when I run it, then the fake sees one login and no write and the adapter is off afterwards; it refuses if a Deco login happened in the last hour or v1's log shows a lockout. |
| AT-MIG-23 | Given parallel-run mode for 24 simulated hours, when fakes count calls, then Deco and HiBoost (enabled) get none, presence cycles are no more frequent than v1's interval, and no write reaches any fake. |
| AT-MIG-24 | Given one device only in v2, one v1-online MAC absent in v2 beyond the window, and one v1 reservation missing on the router, when the comparison runs, then all three are listed and presence parity is red. |
| AT-MIG-25 | Given a parity row with a failing test, when cutover runs, then it refuses before any step and names the row. |
| AT-MIG-26 | Given green preconditions in the harness, when cutover runs, then the steps run in order, Deco and enabled HiBoost polling start only after v1 is confirmed stopped, and one audit entry marks cutover. |
| AT-MIG-27 | Given any cutover step failing, when it fails, then the completed steps are reversed and v1 runs. |
| AT-MIG-28 | Removed in scope change 2; id reserved. |
| AT-MIG-29 | Given a completed cutover and v2-only changes, when rollback runs, then v1 runs, v2 is stopped in parallel-run mode, every change is listed, all within 10 minutes. |
| AT-MIG-30 | Given a rollback and new v1 rows during it, when cutover runs again, then v2 keeps its own edits and imports v1's new rows. |
| AT-MIG-31 | Given no successful rollback rehearsal on record, when cutover runs, then it refuses. |
| AT-MIG-32 | Given retirement before the stable period, when it runs, then it refuses; after it, the plists are archived, the archive opens read-only with zero credential rows, and each removal asked me first. |
| AT-MIG-33 | Given the harness from plan to cutover, when the only inputs are the confirmations of section 1, then it completes with no prompt for a password, cookie, token or key. |
| AT-MIG-34 | Given HiBoost off and the full scenario's booster history, when the import runs twice, then one archive file holds every row, its row count and checksum are in the report, the gzip read-back matches both, and no v2 table holds booster data. |
| AT-MIG-35 | Given HiBoost off and canaries in the HiBoost and home security credentials, when the credential and verify steps run, then both items exist with status `migrated (dormant)` and the HiBoost and home security fakes record zero calls. |
| AT-MIG-36 | Given a completed cutover, when rollback, cutover, the rehearsal or the Deco check is run without the PIN, or during a PIN lockout, then it refuses before any step and names the PIN rule. |
| AT-MIG-37 | Given `CHESTER_SSH_PASSWORD` set in the v1 environment, when credentials migrate, then `router/ssh_password` exists with its canary's fingerprint and the key reinstall handler uses it; given it unset, then the item is absent and the handler uses `router/password`. |
| AT-MIG-38 | Given tables whose naive timestamps match zoned values written in the same minute under UTC, and one table that fits neither UTC nor local time, when the plan runs, then it reports UTC per table and stops with a finding for the misfit table unless I pass a naive-time choice. |
| AT-MIG-39 | Given every v1 device with type `unknown` plus one device with an unlisted type, when imported, then the `unknown` devices keep `unknown`, the other becomes `other` with tag `v1-type:<value>`, and the type list is unchanged. |
