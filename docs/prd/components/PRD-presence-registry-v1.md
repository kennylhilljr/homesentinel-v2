# HomeSentinel v2 Component PRD: Presence and device registry (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Events, alerts and digest](PRD-events-alerts-v1.md), [Mesh Wi-Fi](PRD-mesh-wifi-v1.md), [Cellular](PRD-cellular-v1.md), [Name sync](PRD-alexa-smart-home-v1.md), [Insights](PRD-insights-v1.md), [Platform](PRD-platform-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Migration](PRD-migration-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-1, FR-2, FR-3, FR-4, FR-5, FR-6, FR-7, FR-8; NFR-3, NFR-4, NFR-8 |

## 1. Purpose

This component answers two questions for every other part of HomeSentinel: "what devices exist on my network" and "which of them are here right now". It owns the device registry (one record per physical device, keyed by MAC address), the presence state of each device, the names and metadata I give devices, and the correlation of a device across the router and the mesh. It reads the gateway router (OpenWrt) as the source of truth for presence ([ADR 0004](../../adr/0004-router-is-presence-source.md)) and falls back to ARP scanning from the Mac only when the router cannot be read.

It emits presence changes; the [events PRD](PRD-events-alerts-v1.md) turns them into events and alerts. Mesh steering, DHCP reservations and name sync are owned by their own PRDs; this component stores the device-side facts they need and shows them on the device record.

## 2. v1 today

### 2.1 What works

- The router's neighbor table and DHCP leases, read over SSH, are the presence source. The scan runs `ip neigh`, probes neighbor entries and reads the lease file and `uci show dhcp`.
- ARP scanning from the Mac still exists as an older path.
- Home/away gating pings the gateway and scans only if the round trip is short.
- OUI vendor lookup from a bundled IEEE CSV.
- One record per MAC (`mac_address UNIQUE`), with friendly name, type, notes, vendor, hostname, IP history as JSON, first and last seen, and a status of online, offline or unknown.
- Inline rename, type, notes and pinned Deco node on the dashboard table.
- Name import from the Deco into a separate `deco_name` field.
- MAC and IP correlation, IP history and presence history for 7 days in the detail card.

### 2.2 What is missing

- Device search exists in the API but has no UI; historical IPs are not searchable from the app.
- Groups have create, edit and membership in the API only.
- Deco renames do not persist on the router.
- Randomized MAC addresses have no explicit handling, although they are common on phones and laptops.
- Deco client lists also act as an "online supplement" to presence, which does not fit ADR 0004.
- The subnet and the gateway address are not one configured value.

### 2.3 Parity list (v2 must carry)

| v1 capability | v2 requirement |
|---|---|
| Router neighbor table and leases as presence source | FR-1.1 to FR-1.5 |
| ARP fallback | FR-1.6, FR-1.7 |
| Home/away gating, auto-scan pause, scan now | FR-8.1 to FR-8.5 |
| MAC-keyed registry with first/last seen and status | FR-2.1 to FR-2.6 |
| OUI vendor lookup from a bundled database | FR-2.7 to FR-2.9 |
| Friendly name, type, notes, pinned Deco node | FR-4.1, FR-4.2 |
| Deco names as name sources | FR-4.3 to FR-4.5 |
| IP history and MAC/IP correlation | FR-2.5, FR-5.1 to FR-5.5 |
| Device search including field filters | FR-6.1 to FR-6.4 |
| Groups (API) | FR-7.1 to FR-7.4, now with a UI |
| Presence history in the device detail | FR-9 in the events PRD, fed by FR-2.6 here |

### 2.4 Deliberately dropped

- Deco client lists changing presence ("online supplement"); they only enrich (ADR 0004; FR-5.3).
- Parsing the Mac's own DHCP lease file (`/var/db/dhcpd.leases`); the router is the DHCP server.
- Privileged scanning with `sudo -n arp-scan`; the fallback uses unprivileged methods only (FR-1.6).
- Renaming clients on the Deco router from this component (it does not persist). Name sync may push a name to the Deco only through a proven persistent path ([mesh PRD](PRD-mesh-wifi-v1.md) FR-16.14).

## 3. Requirements

### 3.1 Discovery from the router (FR-1)

- **FR-1.1** Each presence cycle reads the router's neighbor table (IPv4 entries with their state; IPv6 is not used in v2.0, ADR 0004) and its DHCP leases (MAC, IP, hostname, client identifier, expiry) over SSH. *Acceptance:* with the router fake, one cycle produces one observation per MAC present in either source.
- **FR-1.2** Router SSH uses key authentication with the migrated key file and the migrated pinned host key, under the router SSH policy owned by the [cellular PRD](PRD-cellular-v1.md) (FR-17.5 to FR-17.7, FR-17.10). A host key mismatch stops router reads, sets router health `auth_failed` with reason `host_key_mismatch`, and raises the security alert defined in cellular FR-17.6; it never re-pins silently. *Acceptance:* a fake router presenting a different host key causes zero reads, router health `auth_failed` with reason `host_key_mismatch`, and one host key mismatch alert.
- **FR-1.3** A device's static DHCP reservation is shown from the latest reservation read, which the [cellular PRD](PRD-cellular-v1.md) owns (FR-18.1; spec job `router.dhcp_sync`); presence cycles do not read reservations. *Acceptance:* after a reservation read, a reservation in the fake's configuration appears on the matching device record.
- **FR-1.4** Before reading, a cycle may ask the router to re-probe neighbor entries in `STALE` state so their state is fresh at read time. The probe is optional (default on), bounded to the configured home subnet, and changes no router configuration. *Acceptance:* with probing off, the fake receives no probe commands; with probing on, it receives only probes for addresses inside the subnet.
- **FR-1.5** Evidence is graded per observation:

  | Grade (spec value) | Router evidence | Fallback evidence |
  |---|---|---|
  | strong (`present`) | neighbor `REACHABLE`, `DELAY`, `PROBE`, `PERMANENT` or `NOARP` | ARP entry for an address that answered the sweep in this cycle |
  | weak (`stale`) | neighbor `STALE` (re-probed per FR-1.4, then re-read) | entry in the Mac's ARP cache with no reply this cycle |
  | negative (`absent`) | neighbor `FAILED` or `INCOMPLETE` | none (fallback never produces negative evidence; an `(incomplete)` ARP entry is no evidence) |
  | none (`info`) | a DHCP lease alone, with no neighbor entry: it supplies hostname and IP but is never presence evidence (ADR 0004) | none |

  A device with no neighbor entry and no lease in a healthy router read has no evidence in that cycle; the "absent after" timer (section 3.9) handles it. *Acceptance:* a table-driven test maps each neighbor state and lease combination to the grade above, and an unexpired lease with no neighbor entry yields `info`.
- **FR-1.6** When the router cannot be read in a cycle, the cycle uses the ARP fallback: a ping sweep of the configured home subnet followed by a read of the Mac's ARP cache, with no `sudo` and no password prompt. *Acceptance:* with the router fake down, the cycle completes using fallback and the process never invokes `sudo`.
- **FR-1.7** Every observation records its source using the spec's names (`router_neigh`, `router_lease` or `arp`), and fallback (`arp`) observations are labelled as fallback evidence wherever they are shown. *Acceptance:* a device seen only through fallback shows source `arp`, labelled as fallback, in the UI, CLI and MCP output.

### 3.2 The device registry (FR-2)

- **FR-2.1** One device record exists per physical device. Its key is its primary MAC address in normalized form (lower case, colon separated); a record may also hold alias MACs from merges (FR-3.3). *Acceptance:* the same MAC in three formats from three sources yields one record.
- **FR-2.2** A device record is created only from router evidence (strong or weak) or fallback strong evidence. MACs seen only in mesh data are kept as unmatched observations, listed separately, and never become device records on their own. *Acceptance:* a MAC present only in the Deco fake produces an unmatched observation and no device record.
- **FR-2.3** Each record holds: primary MAC, alias MACs, randomized flag, vendor, hostname, current IP, IP history, first seen, last seen, presence state, last strong evidence time, source of the last observation, and the metadata in FR-4. *Acceptance:* the device detail output contains every listed field.
- **FR-2.4** First seen never moves later; last seen updates only on strong or weak evidence. *Acceptance:* a negative observation leaves last seen unchanged.
- **FR-2.5** IP history is a list of intervals (IP, first seen at that IP, last seen at that IP, source). A change of current IP closes the open interval and opens a new one, and emits an IP change to the events component. *Acceptance:* a device moving from address A to B to A has three intervals and two IP change events.
- **FR-2.6** Every presence state change is emitted with its previous state, new state, time, cycle number and evidence. *Acceptance:* each transition in a scripted fake sequence produces exactly one emitted change with the evidence attached.
- **FR-2.7** Vendor comes from a bundled OUI database covering the IEEE MA-L, MA-M and MA-S registries, using longest-prefix match. The bundle records its source date. *Acceptance:* a MAC inside an MA-S block resolves to the MA-S owner, not the enclosing MA-L owner.
- **FR-2.8** I can update the OUI database on demand by importing local IEEE registry files (`hs oui import <dir>`). Downloading the files happens outside the service (the repository's `tools/update_oui.py`), so the running service makes no outbound fetch for it (NFR-1). The import validates the files, replaces the database atomically, records the new source date, and re-resolves vendors on existing records. It never runs on a schedule. *Acceptance:* an import from fixture files changes a vendor on an existing record; a malformed file leaves the old database in place and reports the error; the service makes no outbound request during an import.
- **FR-2.9** Randomized MACs get no vendor lookup; their vendor shows as "randomized address". *Acceptance:* a locally administered MAC whose first three bytes collide with a real OUI shows "randomized address".

### 3.3 Randomized MAC addresses (FR-3)

Randomized MACs are common, so they are handled as a main case. Every list, filter, merge flow, name suggestion and the name sync view treat them as ordinary devices with a clear marker.

- **FR-3.1** A MAC with the locally administered bit set (second-least-significant bit of the first byte) is flagged randomized. *Acceptance:* table test over representative first bytes (`x2`, `x6`, `xA`, `xE` flagged; others not).
- **FR-3.2** The registry suggests merges and never merges on its own. A merge suggestion is raised when a randomized MAC appears and another record matches on DHCP client identifier or exact hostname, or on the same Deco name together with a disjoint presence timeline. Each suggestion lists its evidence and confidence (FR-5.4). *Acceptance:* the fake scenario "phone rotates MAC, same hostname" yields one suggestion and no merge.
- **FR-3.3** When I merge record B into record A, A keeps its names and metadata, gains B's MAC as an alias, and takes the union of IP history, presence history and event links; future sightings of B's MAC update A. *Acceptance:* after a merge, an observation of B's MAC updates A and creates no new record.
- **FR-3.4** A merge can be undone. Undo restores B as its own record with the history it had at merge time plus any sightings of its MAC since. *Acceptance:* merge then undo returns both records with their original names and history counts.
- **FR-3.5** I can dismiss a merge suggestion, and the same pair is not suggested again unless new evidence of a different kind appears. *Acceptance:* a dismissed pair is not re-suggested on the next 10 cycles of the same fake data.
- **FR-3.6** Randomized devices carry over and behave like any other device. *Acceptance:* with the full synthetic scenario (its sizes, including the share of randomized MACs, are chosen in the test plan), the import keeps every randomized record with its name and pin, the randomized filter returns exactly those records, and each randomized device with a Deco name appears in the name sync view matched by its MAC.

### 3.4 Names and metadata (FR-4)

- **FR-4.1** I can set, change and clear a friendly name, a type (from a controlled list I can extend in settings), notes, owner tags and room tags. *Acceptance:* each field round-trips through UI, CLI and a restart.
- **FR-4.2** I can set a pinned mesh node or "auto" per device. The registry stores the preference; the [mesh PRD](PRD-mesh-wifi-v1.md) owns applying and verifying it. *Acceptance:* setting a pin stores it and shows the mesh PRD's pin mode and pin match (FR-14.7) next to it.
- **FR-4.3** The friendly name is the canonical name of the device, which name sync keeps the Deco names aligned with ([name sync PRD](PRD-alexa-smart-home-v1.md) FR-22.11). Names from Deco client lists, DHCP hostnames and agents (through MCP) are stored as suggestions with their source and time. They never overwrite a friendly name I set. *Acceptance:* a device with a friendly name keeps it after the Deco fake reports a different name; the suggestion appears beside it.
- **FR-4.4** Accepting a suggestion copies it into the friendly name and records which source it came from. *Acceptance:* accepting the Deco suggestion sets the friendly name and shows "from Deco" in the field history.
- **FR-4.5** When no friendly name is set, the display name falls back, in order, to the newest Deco suggestion, hostname, then vendor plus the last three MAC bytes. The fallback is a display rule and stores nothing. *Acceptance:* table test over each combination of available names.
- **FR-4.6** Every metadata change keeps a field history (old value, new value, time, actor). *Acceptance:* three renames produce three history entries in order.
- **FR-4.7** I can flag a device `always_on`, `roams` and `watched`. `always_on` and `roams` feed the [insights PRD](PRD-insights-v1.md) detectors (D5, D7); `watched` turns on device offline alerts in the [events PRD](PRD-events-alerts-v1.md) (FR-10.2). An inferred always-on device is offered as a suggestion and never sets the flag on its own. *Acceptance:* each flag round-trips through UI, CLI and a restart, and an inferred always-on suggestion leaves the flag unset until I accept it.

### 3.5 Correlation (FR-5)

- **FR-5.1** Correlation matches a device record with router evidence and mesh clients. *Acceptance:* with all fakes up, a device whose MAC appears in both shows both correlated sources.
- **FR-5.2** Each correlation has a confidence from 0 to 1 and a list of evidence items. Evidence items and their weights:

  | Evidence | Weight |
  |---|---|
  | confirmed by me | 1.00 |
  | exact match on primary or alias MAC | 0.95 |
  | DHCP client identifier match | 0.80 |
  | exact hostname match | 0.50 |
  | normalized name match (case, spaces and punctuation ignored) | 0.30 |
  | vendor matches the source's manufacturer | 0.20 |

  Confidence combines evidence as `1 - product(1 - weight)`, capped at 1. *Acceptance:* a test computes the confidence for exact MAC plus vendor (0.96) and hostname plus name (0.65).
- **FR-5.3** Mesh correlations at confidence 0.95 or higher are applied automatically as enrichment (mesh node, Deco name suggestion). Mesh data never changes presence state. *Acceptance:* a device absent at the router stays absent even when the Deco fake lists it as online.
- **FR-5.4** Confidence bands: confirmed (1.0), high (0.9 or more), medium (0.6 to under 0.9), low (under 0.6). *Acceptance:* a table test maps the values on each side of every boundary to the right band.
- **FR-5.5** Every correlation shows its evidence in the device detail, CLI and MCP output. *Acceptance:* the JSON output of a correlated device lists each evidence item with its weight.

### 3.6 Search (FR-6)

- **FR-6.1** Free-text search matches friendly name, suggestions, hostname, vendor, notes, tags, current IP, any historical IP, primary MAC and alias MACs. *Acceptance:* searching an address the device held last month returns that device.
- **FR-6.2** MAC search accepts partial MACs in any separator style or none. *Acceptance:* `a1b2c3`, `A1:B2:C3` and `a1-b2-c3` return the same results.
- **FR-6.3** Filters combine with search: presence state, type, vendor, group, owner tag, room tag, mesh node, randomized flag, has friendly name, source, and first-seen range. *Acceptance:* "unnamed, randomized, present" returns exactly the matching fixture devices.
- **FR-6.4** Search is server-side and is the same search for the UI, CLI and MCP. *Acceptance:* the same query through all three returns the same device set.

### 3.7 Groups (FR-7)

- **FR-7.1** I can create, rename, recolor and delete a group in the UI and the CLI. *Acceptance:* each operation through the UI is reflected in the CLI output and survives a restart.
- **FR-7.2** I can add and remove members from the device detail, from a multi-select on the device list, and from the group view. *Acceptance:* a multi-select of five devices adds all five in one action.
- **FR-7.3** Deleting a group removes memberships only, never devices. *Acceptance:* the device count is unchanged after deleting a group with members.
- **FR-7.4** Groups are usable as a filter and as an alert scope in the [events PRD](PRD-events-alerts-v1.md). *Acceptance:* the group filter returns exactly its members.

### 3.8 Home/away gating and the presence cycle (FR-8)

- **FR-8.1** A **presence cycle** is one run of: (1) home check, (2) router read or, if it fails, fallback, (3) observation grading, (4) registry update and state transitions, (5) emitting changes and a cycle summary. A cycle that stops at step 1 (away) is still recorded. *Acceptance:* each completed cycle has a summary with its number, start, duration, source (the spec's `router`, `arp_fallback`, `skipped_away` or `failed`) and counts.
- **FR-8.2** Cycles run every 60 seconds by default (configurable, minimum 30 seconds). During the parallel run with v1, the interval may not be shorter than v1's polling interval as imported from v1's `polling_config`. One cycle runs at a time; a cycle that would start while another is running is skipped and counted. *Acceptance:* with a 30 second interval and a fake that takes 40 seconds, no two cycles overlap and the skip counter increases; in parallel-run mode, an interval shorter than the imported `polling_config` value fails validation.
- **FR-8.3** The Mac is "home" only when both hold: a local interface has an address in the configured home subnet (example `192.0.2.0/24`), and the default gateway's MAC address equals the configured router MAC (learned when the router is set up). Gateway round-trip time is recorded as a supplementary signal but does not decide alone. *Acceptance:* the fake network "right subnet, wrong gateway MAC" (a different network reusing the subnet) is classified away.
- **FR-8.4** When away, no router reads or scans run, the presence location is `away`, every device is shown as away, and each device keeps and shows its last known state; device states do not change. *Acceptance:* after switching the fake to away, no SSH or ping is attempted, the location is `away`, and every device keeps its prior state.
- **FR-8.5** I can pause and resume automatic cycles and request one cycle now. A requested cycle runs as soon as no cycle is running. *Acceptance:* "scan now" while paused runs exactly one cycle.

### 3.9 Presence state machine

States: `present`, `absent`, `unknown`. Away is not a device state: when the home check fails, the presence location becomes `away` (FR-8.4) and device states freeze. Thresholds, all configurable:

| Threshold | Default | Meaning |
|---|---|---|
| cycle interval | 60 s | time between cycle starts |
| absent after | 300 s | no strong or weak evidence for this long, with the router healthy, makes a device absent (one value for all devices, at least twice the cycle interval; per-device and per-group thresholds exist only for offline alerts, [events PRD](PRD-events-alerts-v1.md) FR-10.2) |
| weak confirmations | 2 | consecutive cycles of weak evidence needed to move absent to present |
| unknown after | 300 s | no usable router data for this long makes devices without fallback evidence unknown |

Transitions:

| From | To | Condition |
|---|---|---|
| (new record) | present | first strong evidence, or weak evidence in 2 consecutive cycles |
| present | absent | router healthy, and no strong or weak evidence for "absent after" |
| absent | present | one strong evidence, or weak evidence in "weak confirmations" consecutive cycles |
| present or absent | unknown | router unreadable for "unknown after" and no fallback strong evidence for the device |
| unknown | present | strong evidence from router or fallback, or weak router evidence |
| unknown | absent | router readable again and the absent condition holds, measured from the device's last evidence |
| any | unchanged (shown as away) | the home check fails; the location becomes `away` |
| any, on return home | re-evaluated | the first home cycle evaluates each device from its state before away; transitions in that cycle are marked `resync` |

- **FR-8.6** The registry implements exactly the transitions above. *Acceptance:* a table-driven test drives each row with the fakes and checks the resulting state.
- **FR-8.7** Fallback never makes a device absent. *Acceptance:* in fallback mode, a present device with no fallback evidence moves to unknown after "unknown after", never to absent.
- **FR-8.8** Transitions marked `resync` are emitted with that mark so the events component can suppress alerts for them. *Acceptance:* returning from away emits changes marked `resync` and no other changes for that cycle.

### 3.10 Component non-functional requirements

- **NFR-3.1** A failure or timeout of Deco or any other non-router integration never delays or fails a presence cycle. *Acceptance:* with the Deco fake hanging, cycle duration stays under 15 seconds.
- **NFR-3.2** A router read has a timeout (default 8 seconds); on timeout the cycle switches to fallback in the same cycle. *Acceptance:* a router fake that hangs produces a fallback cycle that completes under 15 seconds.
- **NFR-3.3** Router reads respect the router adapter's request budget and backoff ([ADR 0005](../../adr/0005-adapter-contract.md)); while the circuit is open, cycles run in fallback without trying the router. *Acceptance:* with the circuit open, the fake records no SSH attempts.
- **NFR-3.4** A crash or kill during a cycle leaves the registry consistent: a cycle's state changes are written in one batch through the single writer ([ADR 0006](../../adr/0006-single-process-single-writer.md)). *Acceptance:* killing the process mid-cycle in a test and restarting shows either all or none of that cycle's changes.
- **NFR-4.1** A full presence cycle completes in under 15 seconds for 500 devices with the router fake at recorded latency. *Acceptance:* timed test.
- **NFR-4.2** The device list for 500 devices returns in under 200 ms, and a search over 500 devices with full IP history returns in under 200 ms. *Acceptance:* timed test on a 500-device fixture.
- **NFR-8.1** I can export all devices, names, metadata, aliases, groups, IP history and presence history to JSON and to CSV at any time, from the UI and the CLI. The export contains no secrets. *Acceptance:* the export of the fixture has the expected row counts and passes the canary redaction check.
- **NFR-8.2** The JSON export can be re-imported into an empty v2 database without loss of names, metadata, aliases or groups. *Acceptance:* export, import into an empty database, export again; the two exports are identical apart from export time.

## 4. Controls and safety

Classes and confirmation rules follow the [platform PRD](PRD-platform-v1.md). Every write here is audited.

| Action | Class | Confirmation |
|---|---|---|
| list, search, show, export devices | read | none |
| run a presence cycle now | read | none |
| router neighbor re-probe (FR-1.4) | read | none; changes no router configuration; can be turned off |
| pause or resume automatic cycles | safe write | none; the paused state is shown on every page |
| edit name, type, notes, tags, pinned node preference | safe write | none; field history allows reverting |
| accept or dismiss a name or merge suggestion | safe write | none |
| merge records, undo a merge | safe write | confirmation dialog listing both records (it reshapes history) |
| create, edit, delete a group; change members | safe write | dialog only for delete |
| forget a device record | safe write | confirmation dialog; the record and its history are removed; it returns as new if seen again |
| import the OUI database from local files | safe write | none; no outbound fetch |

No action in this component is `disruptive` or `security`. Applying a pinned node is a mesh control and follows the [mesh PRD](PRD-mesh-wifi-v1.md).

## 5. Data kept and retention

| Data | Kept | Notes |
|---|---|---|
| Device records, aliases, metadata, field history | until I forget the device | small |
| IP history intervals | indefinitely, capped at 500 intervals per device; older intervals are collapsed into one summary interval | |
| Per-cycle observations (raw graded evidence) | 30 days | for debugging and insights |
| Daily presence summaries per device (time present, transitions) | 2 years | presence history and detectors |
| Cycle summaries | 30 days | observations reference their cycle, so cycles are kept as long |
| Merge and suggestion records | indefinitely | needed for undo and to avoid re-suggesting |
| Unmatched observations (mesh only) | 30 days after last sighting | |
| OUI database | current and previous version | previous kept for rollback |

Retention runs under the platform's retention job (FR-34). Presence events and alerts are kept by the [events PRD](PRD-events-alerts-v1.md).

## 6. Interfaces

- **UI.** Devices page (list, search, filters, groups, unnamed devices with suggestions, scan now, pause, export), Device detail (identity, metadata, suggestions, correlation evidence, IP history, presence timeline, merges), Overview presence summary and away banner. Layout is defined in the [Dashboard UI PRD](PRD-dashboard-ui-v1.md).
- **CLI.** `hs` commands with `--json` for: list, search, show, export devices; set metadata; accept and dismiss suggestions; merge and undo; groups; pause, resume and run a cycle; presence status (home or away, source, last cycle); confirm the router MAC for the home check; OUI import from local files. Exact syntax is in the spec.
- **MCP.** Read tools: list and search devices, get a device with evidence, presence status, unmatched observations. One write: submit a name suggestion (source `agent`), which never changes a friendly name.
- **Events emitted** (spec names): `device.discovered` (with the randomized flag), `device.present` and `device.absent` (with the `resync` and `suppressed` marks), `device.ip_changed`, `device.merge_suggested`, `device.merged` and `device.unmerged`, `presence.location_changed` (home or away), `presence.source_changed` (router or fallback), `presence.cycle_completed`.

## 7. Migration notes

All carried by the [migration PRD](PRD-migration-v1.md) importer from a snapshot; nothing is re-entered.

| v1 source | v2 destination |
|---|---|
| `network_devices.mac_address` | primary MAC (normalized) |
| `friendly_name`, `device_type`, `notes` | friendly name, type, notes; a v1 type that is not in the type list becomes `other` with a tag `v1-type:<value>`, and the importer never changes the type list |
| `vendor_name` | re-resolved from the OUI database; the v1 value kept as a note only if it differs |
| `hostname`, `current_ip`, `first_seen`, `last_seen` | same fields |
| `ip_history` (JSON) | IP history intervals; the JSON is a list of `{ip, seen_at}` objects, and the importer reports entries it cannot parse |
| `status` online, offline, unknown | initial state present, absent, unknown; re-evaluated by the first v2 cycle |
| `deco_name` | name suggestion with its source, and the name sync baseline |
| `preferred_deco_node` | pinned node preference (NULL means auto) |
| `static_ip_enabled`, `reserved_ip` | shown from the router read (FR-1.3); the v1 values are kept for the parity check |
| `device_groups`, `device_group_members` | groups |

- Credentials: the router SSH private key (`~/.ssh/homesentinel_chester`) and pinned host key file (`~/.ssh/homesentinel_known_hosts`) are referenced in place by path ([ADR 0003](../../adr/0003-secrets-in-keychain.md)); the key is already installed on the router, so nothing is re-installed. v1 uses `CHESTER_SSH_PASSWORD` for SSH when it is set and otherwise the router password; when it is set, it moves to the Keychain with the others (FR-39) for the cellular key reinstall action only.
- The router MAC for the home check (FR-8.3) is learned on the first cycle that sees the configured gateway address, then confirmed by me once in settings; this is a confirmation, not a credential.
- Parity check at M1: for every MAC v1 reports online, v2 reports present within one "absent after" window, and vice versa (parent M1 exit).

## 8. Out of scope

- Writing anything to the router other than the optional neighbor re-probe (DHCP reservations are in the [cellular PRD](PRD-cellular-v1.md)).
- Renaming clients on the Deco router.
- Fingerprinting device types from traffic, DHCP options or open ports.
- Automatic merging of randomized MACs.
- IPv6-only devices with no MAC visible to the router.

## 9. Open questions

1. Should the neighbor re-probe (FR-1.4) default to on, as v1 does, or off until I see whether it adds router load during the parallel run? Default: on, at v1's cadence or slower.
2. Closed: some router firmware wipes `authorized_keys` on reboot. v2 never falls back to password auth on its own; it alerts, and the [cellular PRD](PRD-cellular-v1.md) owns the manual key reinstall action (FR-17.5, FR-17.7), which uses the migrated password once.
3. Is 300 seconds the right default for "absent after", given phones that sleep their Wi-Fi? Default: 300 s, with per-type overrides possible later.
4. Closed: the type list starts from the spec's default list; I extend it in settings when I need to.

## 10. Acceptance tests

The MCP server arrives in milestone M5 (spec work unit M5-03). Requirements and tests here that name MCP (for example FR-1.7, FR-5.5, FR-6.4 and AT-PRES-20) are proven through the UI, the CLI and the API with the MCP token at their own milestone, and over the MCP server itself at the M5 gate ([test plan](../../test-plan/TEST-PLAN-v1.md) section 1.2).

- **AT-PRES-01** Given the router fake with 20 neighbor entries and 25 leases, when a cycle runs, then one observation per distinct MAC is recorded with source `router_neigh` or `router_lease`.
- **AT-PRES-02** Given a router fake with a changed host key, when a cycle runs, then no command is sent, router health is `auth_failed` with reason `host_key_mismatch`, and one host key mismatch alert exists.
- **AT-PRES-03** Given each neighbor state and lease combination, when graded, then the grade matches the FR-1.5 table.
- **AT-PRES-04** Given the router fake is down, when a cycle runs, then it completes in fallback mode, under 15 seconds, without invoking `sudo`.
- **AT-PRES-05** Given fallback mode for longer than "unknown after", when a present device has no fallback evidence, then it becomes unknown, not absent.
- **AT-PRES-06** Given a MAC reported only by the Deco fake, when a cycle runs, then an unmatched observation exists and no device record is created.
- **AT-PRES-07** Given one MAC in three formats from three sources, when processed, then one device record exists.
- **AT-PRES-08** Given a device that moves A to B to A, when cycles run, then it has three IP intervals and two IP change events.
- **AT-PRES-09** Given a MAC in an MA-S block, when the vendor is resolved, then the MA-S owner is returned.
- **AT-PRES-10** Given malformed OUI files, when I run the import, then the previous database stays active and an error is reported.
- **AT-PRES-11** Given a locally administered MAC, when it is recorded, then it is flagged randomized and its vendor shows "randomized address".
- **AT-PRES-12** Given a phone that rotates to a new randomized MAC with the same hostname, when a cycle runs, then one merge suggestion with evidence exists and no merge happens.
- **AT-PRES-13** Given I merge B into A, when B's MAC is next seen, then A's last seen updates and no new record appears.
- **AT-PRES-14** Given a merge, when I undo it, then both records return with their original names and history counts.
- **AT-PRES-15** Given a friendly name set by me, when the Deco reports a different name, then the friendly name is unchanged and the Deco name appears as a suggestion.
- **AT-PRES-16** Given no friendly name, when names from different sources exist, then the display name follows the FR-4.5 order.
- **AT-PRES-17** Given exact MAC plus vendor evidence, when confidence is computed, then it is 0.96 and the band is high.
- **AT-PRES-18** Removed in scope change 2; id reserved.
- **AT-PRES-19** Given a device absent at the router but online in the Deco fake, when a cycle runs, then the device stays absent.
- **AT-PRES-20** Given a device that held an address last month, when I search that address, then the device is returned, identically through UI, CLI and MCP.
- **AT-PRES-21** Given a partial MAC in three separator styles, when searched, then the results are identical.
- **AT-PRES-22** Given five selected devices, when I add them to a new group in the UI, then the CLI shows the group with five members after a restart.
- **AT-PRES-23** Given a group with members, when I delete it, then no device is deleted.
- **AT-PRES-24** Given a network with the right subnet but a different gateway MAC, when the home check runs, then the Mac is away and no SSH or ping is attempted.
- **AT-PRES-25** Given the Mac returns home, when the first cycle runs, then its transitions are marked `resync`.
- **AT-PRES-26** Given each row of the transition table, when the fakes drive it, then the resulting state matches.
- **AT-PRES-27** Given a 30 second interval and a 40 second fake cycle, when cycles are scheduled, then none overlap and skips are counted.
- **AT-PRES-28** Given the Deco fake hangs, when a cycle runs, then it completes under 15 seconds.
- **AT-PRES-29** Given a process kill mid-cycle, when the service restarts, then either all or none of that cycle's changes are present.
- **AT-PRES-30** Given 500 devices, when the device list and a search are requested, then each returns in under 200 ms.
- **AT-PRES-31** Given the fixture registry, when exported to JSON and re-imported into an empty database and exported again, then the exports match apart from export time and contain no canary.
- **AT-PRES-32** Given the v1 snapshot, when imported, then the device and friendly name counts equal the snapshot's and the parity check against v1 online devices passes within one "absent after" window.
- **AT-PRES-33** Given the full synthetic scenario with its chosen share of randomized MACs, when it is imported and the randomized filter is applied, then exactly those records return with their v1 names and pins, none is merged automatically, and each randomized device with a Deco name is matched by MAC in the name sync view (FR-3.6).
