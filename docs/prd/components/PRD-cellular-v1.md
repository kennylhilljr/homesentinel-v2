# HomeSentinel v2 Component PRD: Cellular: gateway, speed and optional booster (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 (scope change 2: 2026-12-24) |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Presence and device registry](PRD-presence-registry-v1.md), [Events, alerts and digest](PRD-events-alerts-v1.md), [Insights](PRD-insights-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Platform](PRD-platform-v1.md), [Migration from v1](PRD-migration-v1.md), [Mesh Wi-Fi (Deco)](PRD-mesh-wifi-v1.md), [Name sync](PRD-alexa-smart-home-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-17, FR-18, FR-19, FR-20 (FR-20.12 to FR-20.16 elaborate FR-34 for this component's time series) |

**Scope change 1 (2026-10-18)** removed the HiBoost booster features. FR-20.1 to FR-20.11 stay reserved. **Scope change 2 (2026-12-24)** brings HiBoost back as an optional, read-only integration that is off by default. Its requirements are new sub-IDs, FR-20.17 to FR-20.23 (section 3.4). There are still no booster controls, booster detectors or booster overlays on the speed charts.

## 1. Purpose

The home's internet uplink is a 5G cellular gateway, an OpenWrt router that is also the DHCP server. Signal quality decides how well everything else works, so it is worth watching.

This component shows me the gateway's status and radio metrics, lets me manage DHCP reservations safely, runs speed tests on the gateway on a schedule and on demand, and lets me relate speed to radio data. If I enable it, it also shows the status and RF history of a HiBoost signal booster.

Presence from the gateway's neighbor table and leases belongs to the [presence PRD](PRD-presence-registry-v1.md); this component owns the gateway's status, radio, reservations and speed tests, and shares the gateway connection with presence.

## 2. v1 today

### 2.1 What exists

| Capability | v1 status |
|---|---|
| Gateway status and cellular info (band, RSRP, RSRQ, SINR, carrier aggregation, cell IDs) | working, through the gateway's custom JSON-RPC API |
| Static IP reservation | working; tries several JSON-RPC module names, then falls back to SSH `uci` plus a dnsmasq reload |
| Speed tests (Ookla CLI on the gateway over SSH, JSON output) | working; every 1,800 seconds by default, adjustable through the API; run now |
| Radio snapshot stored with each speed test (band, RSRP, RSRQ, SINR, CA bands and count, ARFCN, PCI, cell ID, 5G flag, MCC, MNC) | working |
| Speed history, hourly averages, latest with change versus previous | working |
| Speed "AI insights" | working, rule-based statistics (see the [Insights PRD](PRD-insights-v1.md)) |
| HiBoost booster status, RF history and controls | working through an unofficial cloud API; v2 keeps status and history as an optional read-only integration |
| Retention | none for speed tests or booster history |
| Firmware limits | Ookla needs gateway firmware 2.4.0 or later; some firmware wipes `authorized_keys` on reboot; the host key changes after a reflash |

### 2.2 Parity list (must carry)

1. Gateway system info and cellular radio metrics.
2. DHCP static reservations (add, change, remove), plus the reservation state shown per device.
3. Scheduled and on-demand speed tests with the radio snapshot per test.
4. Speed history, latest result with change versus previous, hourly averages, and scheduler status and interval.
5. All existing speed test history (imported).

Booster status and history are optional (FR-20) and are not a condition for cutover. MGC attenuation and RF switch controls and the speed and booster overlay are not carried.

### 2.3 Deliberately dropped

| v1 behavior | Why dropped |
|---|---|
| Probing several JSON-RPC module names on each reservation write | write path chosen once by capability detection |
| 60-second minimum speed test interval | each test uses cellular data; minimum becomes 15 minutes |
| Rule-based "insights" text on the speed page | moved to the deterministic detectors in the [Insights PRD](PRD-insights-v1.md) |
| Unbounded time series | replaced by retention and downsampling (section 5) |
| HiBoost booster controls and the speed chart overlay | not used by me |

## 3. Requirements

### 3.1 Gateway status and radio metrics (FR-17)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-17.1 | Read gateway status: model, firmware version, uptime, WAN state, connection type (4G or 5G, SA or NSA when reported), external IP and data counters when reported. | A status fixture yields every reported field; absent fields read "not reported". |
| FR-17.2 | Read radio metrics: serving band, carrier aggregation (bands and count), RSRP, RSRQ, SINR, ARFCN, PCI, cell ID, MCC and MNC, with the reading time. | A cellular fixture yields all listed fields with units (dBm, dB). |
| FR-17.3 | Sample radio metrics on a schedule (default every 5 minutes, configurable, minimum 1 minute), independent of speed tests, so signal history exists between tests. | Over a simulated hour at the default, 12 radio samples are stored. |
| FR-17.4 | Read gateway status and radio metrics over SSH with key authentication by default. The gateway's JSON-RPC API is used only for a read that is unavailable over SSH (found by capability detection, FR-17.8), with one shared session, re-login only on session expiry, and its own login budget (default 6 per hour, separate from SSH). JSON-RPC stays on the LAN (FR-17.9). | With every read available over SSH, the JSON-RPC fake receives no login; with one read forced onto JSON-RPC, ten forced session expiries in one hour produce at most 6 logins. |
| FR-17.5 | This component owns the router SSH policy for every router use, presence included (FR-17.5 to FR-17.7, FR-17.10). Use SSH only with key authentication and a pinned host key. Unknown or changed host keys are refused; host keys are never auto-accepted. No password SSH, except inside the key reinstall action (section 4), which uses the migrated router SSH password from the Keychain once (the separate SSH password when one exists, otherwise the router password), to the pinned host key only. | Against a fake with a changed host key, the connection is refused and a security alert is raised. |
| FR-17.6 | On a host key mismatch, set router health `auth_failed` with reason `host_key_mismatch`, raise the security alert `host_key_mismatch` (critical, notified by default) showing the pinned and presented fingerprints, and stop all SSH use until I re-pin through an explicit action (section 4). | After a mismatch, no SSH command runs until a re-pin action is audited. |
| FR-17.7 | Detect "key not accepted" after a gateway reboot (the firmware may wipe `authorized_keys`) and report it as health `auth_failed` with reason `key_rejected`, with the likely cause, and alert. There is never an automatic fallback to password SSH. If a migrated password that works for SSH exists, offer the manual key reinstall action (section 4). | A fake that rejects the key after an uptime reset reports health `auth_failed` with reason `key_rejected`, not a generic failure, and makes no password login. |
| FR-17.8 | Detect gateway capabilities at first connect and after a firmware change: JSON-RPC modules available, reservation write path, Ookla CLI present and its version. | A firmware-change fixture triggers re-detection and an event. |
| FR-17.9 | Treat the gateway API as a LAN-only endpoint at a configurable address (example 192.0.2.1). The adapter refuses any non-private address. | A public address in settings fails validation. |
| FR-17.10 | Share the SSH connection policy and connection with the presence adapter so one component never causes a second login burst. | A presence cycle plus a reservation read in the same minute use one SSH connection. |

### 3.2 DHCP static reservations (FR-18)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-18.1 | Read all static reservations from the gateway (MAC, IP, hostname) and show them per device. The gateway is the source of truth; a device's reservation state is derived from the read, not from a stored flag. | A reservation present on the fake but not in the database is shown on the device. |
| FR-18.2 | Add, change or remove a reservation for one device per action. | Each action produces exactly one reservation change on the fake. |
| FR-18.3 | Validate before writing: the IP is inside the configured LAN subnet (example 192.0.2.0/24), is not the gateway's own address, is not reserved for another MAC, and is not the network or broadcast address. | Each invalid case is rejected with a reason and no write. |
| FR-18.4 | Show the change as a diff (before and after) in the confirmation. | The confirmation payload contains both states. |
| FR-18.5 | After the write and the DHCP service reload, read the reservation back and report `verified`, `unverified` or `failed`. | A fake that keeps the old value yields `failed`. |
| FR-18.6 | Report reservations that exist on the gateway for MACs unknown to the registry, and reservations whose MAC has not been seen for 90 days (configurable), without changing them. | Fixtures with both cases list them under "orphaned or stale". |
| FR-18.7 | No reservation writes in parallel-run mode. | A write request in parallel-run mode is refused. |

### 3.3 Speed tests (FR-19)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-19.1 | Run speed tests on the gateway with the Ookla CLI over SSH and record download, upload, ping, jitter, server, ISP, bytes used, duration and any error. | A recorded CLI output fixture is parsed into a complete result. |
| FR-19.2 | Capture a radio snapshot (FR-17.2) at the start of each test and store it with the result. | Each stored test has a radio snapshot taken within 60 seconds before its start. |
| FR-19.3 | Schedule tests at a configurable interval (default 30 minutes, minimum 15 minutes), with optional quiet hours. | Setting 10 minutes is rejected; tests skip quiet hours. |
| FR-19.4 | Run a test on demand. Only one test runs at a time; an on-demand request during a running test returns the running test instead of starting another. | Two overlapping requests produce one test. |
| FR-19.5 | Before starting, check that no other speed test process is running on the gateway; if one is, skip and record `skipped_busy`. | A fake showing a running test process yields `skipped_busy`. |
| FR-19.6 | Record failed tests as results with an error, so failure rate is visible; do not retry a failed test immediately. | A CLI error fixture is stored with its error and no retry within the interval. |
| FR-19.7 | Show estimated monthly data used by scheduled tests at the current interval, based on recent bytes per test. | The estimate equals average bytes per test times tests per month, within 1 percent. |
| FR-19.8 | Provide history over a chosen window, the latest result with change versus the previous one, and hourly profiles (average and median download and upload by hour of day over a chosen number of days). | Hourly profiles over a fixture month match a reference calculation. |
| FR-19.9 | Correlate speed with radio data: for a chosen window, show download and upload against RSRP, SINR, band and CA count, and report a rank correlation per metric with its sample count. A correlation is not reported when fewer than 30 tests are in the window. | A fixture with 29 tests reports "not enough data"; a synthetic dataset with a known relation reports the expected sign. |
| FR-19.10 | In parallel-run mode, scheduled tests are off in v2 (v1 keeps running its own); on-demand tests are allowed and still obey FR-19.5. Speed history recorded by v1 during the parallel run is imported at cutover. | In parallel-run mode, no scheduled test runs over a simulated day; the cutover import adds v1's new tests. |

### 3.4 HiBoost booster (FR-20, optional and read-only)

FR-20.1 to FR-20.10 were removed in scope change 1; ids reserved. The requirements below are new.

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-20.17 | The integration is optional. The setting is `integrations.hiboost.enabled`, default `false`. When it is off, its adapter does not start, nothing polls or logs in, its page section is hidden, and its credential stays a dormant Keychain item. | With the default settings, the HiBoost fake records zero calls over a simulated day and the Cellular and Speed page has no booster section. |
| FR-20.18 | When it is on, read booster status and, per band, output power, gain, MGC attenuation, RF switch state, RF status, isolation and overload (downlink and uplink where the booster reports both), plus temperature, each with the reading time. Fields the booster does not report read "not reported". | A recorded fixture yields every listed field; a fixture without temperature shows "not reported". |
| FR-20.19 | Poll on a schedule (default every 5 minutes, configurable) and store the readings as RF history in the integration's own table. v2 polls only in primary mode, that is, after cutover, so v1 and v2 never poll the account together. Raw readings are kept for 365 days and then deleted; there are no summaries. | Over a simulated hour in primary mode at the default, 12 readings per band are stored; in parallel-run mode the HiBoost fake records zero calls; after the retention job, readings older than 365 days are gone, newer ones are unchanged and no summary exists. |
| FR-20.20 | Read-only. The adapter has no write method, and no surface (UI, CLI, MCP) offers a booster control. MGC and RF switch values are shown as readings only. | A test over the action catalog and the adapter's capabilities finds no booster write. |
| FR-20.21 | The adapter follows the shared contract ([ADR 0005](../../adr/0005-adapter-contract.md)): login and request budgets, backoff, circuit breaker and health. An unexpected response shape sets health `degraded` with reason `response_changed` and keeps the last reading. A booster failure never affects the gateway, speed tests or any other component. | With the HiBoost fake failing or returning a renamed field, gateway and speed reads succeed, and only the HiBoost health changes. |
| FR-20.22 | Self-contained: its own adapter folder, its own table and its own page section. No other component reads its data: detectors, the digest, the health score and the speed charts do not use it. | An import test finds no module outside the integration that depends on it, other than the adapter registry and the page that hosts its section. |
| FR-20.23 | v1's booster history (`hiboost_history`) is imported only when the integration is enabled at import time. Otherwise it goes to the archive file described in the [migration PRD](PRD-migration-v1.md) (FR-38.11). | With the integration on, the imported row count equals the snapshot's; with it off, the table stays empty and the archive file holds every row. |

### 3.5 Retention and downsampling (FR-34 for this component)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-20.11 | Removed in scope change 1; id reserved. | none |
| FR-20.12 | Radio samples: keep raw samples for 30 days, hourly summaries (min, average, max per numeric field; dominant band; CA count; cell changes) for 2 years, and daily summaries indefinitely. | After the job runs on a 60-day fixture, raw samples older than 30 days are gone (except those linked to a kept speed test) and their hourly summaries match a reference. |
| FR-20.13 | Speed tests: keep every result for 2 years (they are small: about 48 a day), then daily summaries indefinitely. | A 3-year fixture keeps 2 years of results and daily summaries for the rest. |
| FR-20.14 | Downsampling writes the summary before deleting any raw row, in small batches through the single writer (ADR 0006), and is idempotent. | Killing the job midway and rerunning yields the same summaries and no lost hour. |
| FR-20.15 | Imported v1 speed tests and their radio records follow the same policy after the import verification report has been produced. | The import report counts every speed test in the snapshot before retention runs. |
| FR-20.16 | Radio state-change events are kept for 2 years regardless of raw retention. | Events older than 30 days survive the raw purge. |

Retention periods are configuration; FR-34 in the [platform PRD](PRD-platform-v1.md) owns the shared job. These sub-IDs sit under FR-20 so they cannot collide with the platform PRD's FR-34 sub-IDs.

## 4. Controls and safety

The cellular uplink carries my overlay network, so a bad gateway change can cut my own remote access. The rules below assume that.

| Action | Class | Confirmation rule |
|---|---|---|
| Read status, radio, reservations, speed history, booster status and history | `read` | none |
| Run a speed test now | `safe write` (uses data, briefly loads the uplink) | none in the UI beyond the button; agents can request it within a rate limit of 4 per hour |
| Change the speed test interval or quiet hours | `safe write` | one explicit confirmation showing the data estimate |
| Add, change or remove a DHCP reservation | `safe write` | one explicit confirmation showing the diff; agents can only request it and I approve |
| Re-pin the gateway's SSH host key | `security` | PIN plus step-up (typed target name); shows old and new fingerprints; audited |
| Reinstall the SSH public key on the gateway (after a wipe; offered only if a migrated SSH-capable password exists) | `security` | PIN plus step-up (typed target name); uses the migrated router SSH password once (the separate SSH password when one exists, otherwise the router password), over SSH to the pinned host key only; audited |

Notes:

- Every control writes one audit entry with the request, the read-back result and the confirmation used (FR-30).
- At most one gateway write runs at a time.

## 5. Data kept and retention

| Data | Kept as | Retention (default) |
|---|---|---|
| Gateway status | latest value plus change events (firmware, connection type) | latest; events 2 years |
| Radio samples | raw samples | 30 days raw, hourly 2 years, daily indefinitely (FR-20.12) |
| Speed test results with radio snapshot | one record per test | 2 years raw, daily indefinitely (FR-20.13) |
| Radio state-change events | events | 2 years (FR-20.16) |
| Booster RF readings (only when HiBoost is on) | the integration's own table | 365 days raw, no summaries (FR-20.19) |
| Reservations | read from the gateway; last-read copy for display | current only; changes in the audit log |
| Capabilities and health | current values | current; changes kept in the integration health log (90 days) |
| Pinned SSH host key fingerprint | non-secret configuration | until re-pinned |

No secrets in the database (ADR 0003). The SSH private key stays a file with mode 0600, referenced by path.

## 6. Interfaces

- **UI** (see the [Dashboard UI PRD](PRD-dashboard-ui-v1.md)): Cellular and Speed page (status, radio, speed history, hourly profiles, correlation view, scheduler and data estimate, run now, and a booster section shown only when HiBoost is on); Device detail (reservation state and the reservation action); Integrations and Settings (gateway and SSH health, host key fingerprint, re-pin and key reinstall actions).
- **CLI** (`hs`, JSON with `--json`): read gateway status, radio, reservations, speed history and profiles, and booster status and history when HiBoost is on; run a speed test; request reservation changes. Exact command names are in the spec.
- **MCP**: read tools for all of the above; gated action requests for a speed test and reservations.
- **Events** (to the [events PRD](PRD-events-alerts-v1.md); spec names): `speedtest.completed` (ok or failed), `cellular.radio_changed` (band, cell or CA count change), `control.completed`, the `host_key_mismatch` security alert, and `integration.health_changed` with reasons `key_rejected` and `response_changed`.
- **Insights**: speed and radio series and events are inputs to the detectors in the [Insights PRD](PRD-insights-v1.md).

## 7. Migration notes

- **Gateway credentials:** v1's gateway credentials record (`chester_credentials`) moves into the Keychain; non-secret fields go into settings (FR-39). The record carries the router password and a `use_https` flag; the v1 environment names (`CHESTER_HOST`, `CHESTER_PORT`, `CHESTER_USERNAME`, `CHESTER_PASSWORD`, `CHESTER_USE_HTTPS`, `CHESTER_VERIFY_SSL`) cover the same values. v1 uses `CHESTER_SSH_PASSWORD` for SSH when it is set and otherwise the router password; when it is set, it migrates to its own Keychain item, used only by the key reinstall action.
- **SSH key and host key:** v2 uses v1's key file by path (`router.ssh_key_path`), so no new key is installed on the gateway, and reuses v1's known-hosts file by path (`router.known_hosts_path`) for the pinned host key (spec section 1). The migration checks one SSH login with the pinned key and reports the result. If the key file has a passphrase, the passphrase goes to the Keychain.
- **Booster credentials:** v1's booster credentials record (`hiboost_credentials`: account and password) moves into the Keychain. It is a dormant item while HiBoost is off, and the migration then makes no booster login. While HiBoost is on, the first login happens only after cutover, or its rehearsal, has stopped v1 and switched v2 to primary mode (FR-39.8).
- **Data:** all speed tests including the CA columns are imported, then kept per section 5 (FR-20.15). v1's booster history follows FR-20.23. v1's reservation flags on device records are compared with the gateway's reservations and reported, but the gateway wins. v1's `speed_insights` rows are not imported (see the Insights PRD).
- **No re-entry:** nothing in this component asks me for a password, key or cookie. The key reinstall action, if a wipe ever happens, reuses the migrated gateway password.

## 8. Out of scope

- Gateway firmware updates, APN or band locking, and other settings the gateway's own UI does better.
- Rebooting the gateway (not in v1; a later decision).
- Speed tests from the Mac or from other devices.
- HiBoost booster controls, detectors and chart overlays.
- Carrier account data usage from the carrier's systems.

## 9. Open questions

1. Can the firmware keep `authorized_keys` across reboots (for example through the sysupgrade keep list)? Unknown. Default: detect, alert, and offer the manual reinstall action only if a migrated password works for SSH. This matches the presence PRD's "alert only" default for automatic behavior.
2. Closed: v1 and v2 never poll the HiBoost account together. v2 starts polling only after cutover, even if I enable HiBoost earlier (FR-20.19).
3. Closed (booster RF switch safety): no booster controls in v2.0.
4. Is there a carrier data cap that should lower the default speed test interval? Default: 30 minutes, with the data estimate shown.
5. Should band locking or a gateway reboot be added as controls later? Default: no in v2.0.
6. Closed (MGC ranges): no booster controls in v2.0.
7. Closed: status and radio reads go over SSH with key auth by default; JSON-RPC is used only for a read unavailable over SSH, LAN-only (FR-17.9), with a login budget of 6 per hour (FR-17.4).

## 10. Acceptance tests

| ID | Test |
|---|---|
| AT-CELL-01 | Given a gateway cellular fixture, when status is read, then band, CA bands and count, RSRP, RSRQ, SINR, PCI, cell ID, MCC and MNC are returned with units. |
| AT-CELL-02 | Given the default schedule, when one simulated hour passes, then 12 radio samples are stored. |
| AT-CELL-03 | Given a read that is only available over JSON-RPC and repeated session expiry, when 10 re-logins are needed in an hour, then at most 6 JSON-RPC logins happen; given every read available over SSH, then no JSON-RPC login happens. |
| AT-CELL-04 | Given a changed host key on the fake, when SSH connects, then the connection is refused, a security alert shows both fingerprints, and no command runs. |
| AT-CELL-05 | Given the code under test, when SSH connections are created, then none auto-accepts a host key and none uses password auth except the key reinstall handler (static check plus fake). |
| AT-CELL-06 | Given the fake rejects the key after an uptime reset, when presence or radio reads run, then health is `auth_failed` with reason `key_rejected` and the reinstall action is offered. |
| AT-CELL-07 | Given a reinstall action with the PIN and step-up, when it runs, then the key is reinstalled using the Keychain password over the pinned host key and the next key login succeeds. |
| AT-CELL-08 | Given a reservation on the gateway that is not in the database, when the device is read, then the reservation is shown. |
| AT-CELL-09 | Given a reservation request for an IP outside the subnet, already reserved, or equal to the gateway, when validated, then it is rejected with a reason and no write. |
| AT-CELL-10 | Given a valid reservation write, when read-back matches, then the result is `verified` and one audit entry exists. |
| AT-CELL-11 | Given a fake that ignores the reservation write, when read-back runs, then the result is `failed`. |
| AT-CELL-12 | Given parallel-run mode, when a reservation write is requested, then it is refused. |
| AT-CELL-13 | Given an Ookla JSON fixture, when a test completes, then the stored result has all fields and a radio snapshot from within 60 seconds before the start. |
| AT-CELL-14 | Given a running test, when an on-demand test is requested, then the running test is returned and no second test starts. |
| AT-CELL-15 | Given another speed test process on the gateway, when a scheduled test is due, then it is recorded as `skipped_busy`. |
| AT-CELL-16 | Given an interval of 10 minutes, when settings are validated, then they fail with the 15-minute minimum. |
| AT-CELL-17 | Given a month of fixture tests, when hourly profiles are computed, then they match the reference calculation. |
| AT-CELL-18 | Given 29 tests in the window, when correlation is requested, then "not enough data" is returned. |
| AT-CELL-19 | Removed in scope change 1 (booster poll). |
| AT-CELL-20 | Removed in scope change 1 (booster response shape). |
| AT-CELL-21 | Removed in scope change 1 (MGC write). |
| AT-CELL-22 | Removed in scope change 1 (RF switch automatic revert). |
| AT-CELL-23 | Removed in scope change 1 (RF switch PIN). |
| AT-CELL-24 | Given 60 days of radio samples, when downsampling runs, then raw rows older than 30 days (other than those linked to a kept speed test) are replaced by hourly summaries that match the reference. |
| AT-CELL-25 | Given downsampling is interrupted, when it reruns, then summaries are identical and no hour is lost. |
| AT-CELL-26 | Given the v1 snapshot, when the import runs, then the report counts every speed test before retention runs. |
| AT-CELL-27 | Given parallel-run mode, when a simulated day passes, then v2 runs no scheduled speed test. |
| AT-CELL-28 | Given planted canary credentials for the gateway, when a full cycle runs, then no canary appears in any output. |
| AT-CELL-29 | Removed in scope change 1 (booster "keep"). |
| AT-CELL-30 | Removed in scope change 1 (booster control classes). |
| AT-CELL-31 to AT-CELL-45 | Defined in the [test plan](../../test-plan/TEST-PLAN-v1.md). |
| AT-CELL-46 | Given the default settings, when a simulated day passes, then the HiBoost fake records zero calls and the Cellular and Speed page has no booster section (FR-20.17). |
| AT-CELL-47 | Given HiBoost enabled and a recorded fixture, when a simulated hour passes in parallel-run mode and I ask for a HiBoost connection test, then the test is refused and the HiBoost fake records zero calls; when a simulated hour passes in primary mode, then status and every field of FR-20.18 are stored per band with 12 readings each, and a missing field shows "not reported" (FR-20.18, FR-20.19). |
| AT-CELL-48 | Given HiBoost enabled, when the action catalog, the adapter's capabilities and the UI, CLI and MCP surfaces are listed, then none offers a booster write (FR-20.20). |
| AT-CELL-49 | Given HiBoost enabled and a fake that fails, repeats login errors or returns a renamed field, when polls run, then logins stay within budget, health shows the reason, the last reading is kept, and gateway and speed reads succeed (FR-20.21). |
| AT-CELL-50 | Given the import graph, when it is checked, then only the adapter registry and the hosting page depend on the HiBoost modules (FR-20.22). |
| AT-CELL-51 | Given a snapshot with booster history, when the import runs with HiBoost on, then the imported count equals the snapshot's; when it runs with HiBoost off, then no booster row is imported and the archive file holds every row (FR-20.23). |
