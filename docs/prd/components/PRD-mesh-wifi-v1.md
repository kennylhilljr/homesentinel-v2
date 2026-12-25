# HomeSentinel v2 Component PRD: Mesh Wi-Fi (Deco) (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Presence and device registry](PRD-presence-registry-v1.md), [Events, alerts and digest](PRD-events-alerts-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Name sync](PRD-alexa-smart-home-v1.md), [Platform](PRD-platform-v1.md), [Migration from v1](PRD-migration-v1.md), [Cellular](PRD-cellular-v1.md), [Insights](PRD-insights-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-14, FR-15, FR-16; NFR-5; the Deco side of FR-22 (owned by the [name sync PRD](PRD-alexa-smart-home-v1.md)) |

## 1. Purpose

The home Wi-Fi is a TP-Link Deco mesh. I want HomeSentinel to show me the mesh nodes, their health and backhaul, which client is on which node, and a topology graph, and to give me the two mesh controls that actually work (per-client mesh steering and node reboot), each verified by reading the result back.

The Deco adapter must never lock my TP-Link account. It has one shared session, a hard login budget and a lockout guard that stops trying and asks me to act.

The mesh is an enrichment source, not a presence source (ADR 0004): Deco data adds node, band and name suggestions to device records but never creates or removes presence on its own.

The Deco is also one side of name sync (parent FR-22): its client names are compared with my HomeSentinel names, and a Deco client rename is sent only when a write path is proven to persist (FR-16.14). Until then the Deco side is report-only.

## 2. v1 today

### 2.1 What exists

| Capability | v1 status |
|---|---|
| Node list and status | working |
| Topology (nodes and edges for a force graph) | working |
| Server-rendered topology SVG (NetworkX and matplotlib) | working, but the only reason for two heavy dependencies |
| Client list and client-to-node map | partial; the firmware's client list endpoint is often unavailable and v1 falls back to per-node queries |
| Deco client merge into the device list (names) | working |
| Per-client mesh steering toggle | unverified |
| Node reboot | none: v1's code has no reboot call, so there is no working example to follow |
| Wi-Fi settings read | partial |
| Wi-Fi settings write | SSID and password only, through the local form `admin/wireless?form=wlan`; not proven on the real device and not checked by reading it back. No band steering write |
| QoS view | built from the client list; there is no QoS endpoint |
| "Optimize network" | no endpoint exists; it only refreshes data |
| "IoT network" toggle | no effect |
| Client rename on the Deco | attempted, does not persist on the router |
| Session handling | local LuCI API (RSA and AES, single session) with TP-Link cloud fallback |
| Latency | a Deco API call can take around 10 seconds, so reads are served from a snapshot (FR-14.9) |
| Local endpoint | the discovered master endpoint is stored in the credentials record |

### 2.2 Parity list (must carry)

1. Node list with status, firmware, uptime and client counts.
2. Topology data and an interactive graph (v1's force graph).
3. Client-to-node map, including the per-node fallback when the firmware's client list endpoint is missing.
4. Deco names as name suggestions for device records (v1 "import client names"), now also the Deco side of name sync (FR-22).
5. Local naming of nodes (v1 "auto-name nodes", stored locally).
6. The pinned ("preferred") node per device, which v1 stores locally; in v2 the registry owns the field (FR-4) and this component reports pinned versus actual node.
7. Per-client mesh steering, if it verifies on the current firmware.
8. Node reboot, as a confirmed control in the UI and CLI (new work, see section 2.1).

### 2.3 Deliberately dropped

| v1 behavior | Why dropped |
|---|---|
| "Optimize network" button | no endpoint exists; it was a refresh labelled as an action |
| QoS view and editing | no real QoS endpoint; parent non-goal |
| "IoT network" toggle | did nothing |
| Wi-Fi settings write | unproven; returns only if a write path is proven on the real device (FR-16.8). v1's form (section 2.1) is the first candidate to test |
| Wi-Fi on/off and guest Wi-Fi toggles | same rule as Wi-Fi settings writes; read-only until proven |
| Rename pushed to the Deco as a side effect of renaming a device | did not persist; names live in HomeSentinel (FR-16.9); a Deco rename returns only through name sync once a persistent path is proven (FR-16.14) |
| Server-side SVG topology (NetworkX, matplotlib) | the UI renders the graph from topology data |
| Automatic fallback to the cloud | replaced by the session, budget and lockout rules below; the fallback is off by default |
| TMP protocol experiment | blocked and unreferenced |

## 3. Requirements

### 3.1 Nodes, health, backhaul and topology (FR-14)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-14.1 | Keep a mesh node record per node: MAC, my name for it, model, firmware version, role (main or satellite), IP, online state, uptime, connected client count and last update time. | Given a recorded node-list fixture, the node records match the fixture field for field. |
| FR-14.2 | Report node health as `online`, `degraded` (online but reporting an internet or backhaul problem, or a stale reading) or `offline`, with the reason. | Fixtures for each state produce the expected health and reason. |
| FR-14.3 | Report backhaul per satellite node: type (wired or wireless), parent node, and, when the firmware exposes them, link rate, band and signal level. Missing fields are shown as "not reported", never as zero. | A fixture without signal fields yields "not reported" for those fields. |
| FR-14.4 | Keep a client-to-node map: for each connected client MAC, the node, band, and signal and connection time when reported. Use the firmware's client list when available and fall back to per-node queries otherwise, recording which method was used. | With the client-list fixture marked unavailable, the map is still produced and labelled `per_node`. |
| FR-14.5 | Feed the client-to-node map to the registry as enrichment (node, band, Deco name suggestion). It never creates a device or changes presence (ADR 0004). | A client MAC unknown to the registry produces no new device record and no presence event. |
| FR-14.6 | Record a roam event when a known client moves from one node to another, with both nodes and the time. | Two consecutive map fixtures with a client on different nodes produce exactly one roam event. |
| FR-14.7 | For each device with a pin (FR-4, stored by the registry), report two separate values next to the pin, plus the actual node. **Pin mode** says whether the pin can be applied: `intent_only` (no verified way to apply pins on this firmware) or `applied_verified` (only after a pin write is proven under the rule of FR-16.8; this needs a future pin write action, which v2.0 does not have). **Pin match** says where the device is: `match` (on the pinned node), `mismatch` (on another node) or `unknown` (no current node data, for example the device is absent or the Deco adapter is off during the parallel run). | A device pinned to node A and seen on node B reports pin match `mismatch` and pin mode `intent_only`; with the Deco adapter disabled, pin match is `unknown`. |
| FR-14.8 | Provide topology as data (nodes, clients, edges, edge type, backhaul attributes) for the UI to render client-side. No server-side image rendering. | The topology response is structured data; the build has no plotting dependency. |
| FR-14.9 | Serve node, map and topology reads from the latest snapshot with its age; a read never triggers a Deco login or blocks on a Deco call. | With the adapter stalled, the topology read returns the last snapshot and its age within 200 ms. |
| FR-14.10 | Poll on a schedule: node status and client map every 120 seconds by default (configurable, minimum 60). Polls reuse the session and never overlap. | A scheduler test shows no second poll starts while one is running. |

### 3.2 Session, budgets and lockout guard (FR-15)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-15.1 | One shared Deco session per process. Every Deco read and write goes through it; nothing else logs in. | In a test with concurrent reads and a control action, the fake Deco records one login. |
| FR-15.2 | Re-login only when the session is missing or the device reports it expired, never as a retry for a non-auth error. | A non-auth error fixture causes backoff and no login. |
| FR-15.3 | Local API first. The local endpoint is configuration (default: the discovered main node address), and re-discovery is an explicit action, not an automatic side effect of failure. | Local failure with cloud fallback disabled produces no cloud call. |
| FR-15.4 | The TP-Link cloud API is used only when I have enabled it as a fallback (off by default), and only for reads. Its logins use a cloud sub-budget inside the combined Deco budget (NFR-5.21). | With the fallback off, no request reaches the cloud fake under any failure sequence. |
| FR-15.5 | Exponential backoff with jitter on errors (default base 30 seconds, cap 30 minutes), per ADR 0005. | A failure sequence fixture produces delays within the configured envelope. |
| FR-15.6 | Lockout guard: after a configurable number of consecutive authentication failures (default 2), or on any response that says the account is locked, the adapter stops all logins, its breaker becomes `locked` with health `auth_failed` and reason `lockout_guard`, and it raises the `integration_auth_locked` alert. It stays stopped until I act: the platform's reset action ([platform PRD](PRD-platform-v1.md) FR-31.5), or a credential update through the platform's credential flow. | After 2 auth failures, a third login is never attempted until a reset is recorded. |
| FR-15.7 | Detect firmware capabilities at session start and whenever the reported firmware version changes: client list available, per-node client queries, mesh steering read and write, node reboot (per node and all nodes), Wi-Fi settings read. Each capability is supported, unsupported, or unverified; in the spec's terms an unverified capability is not supported, with reason `not_verified`. | A firmware-version change in fixtures triggers re-detection and a capability change event. |
| FR-15.8 | The UI, CLI and MCP offer only capabilities that are supported. | With mesh steering unverified, no surface offers the steering control. |
| FR-15.9 | Session tokens, cookies and passwords never appear in logs, events, API responses or fixtures (NFR-2). | Planted canary values in the Deco fake never appear in any captured output. |
| FR-15.10 | Report adapter health: state, last success, last error (redacted), consecutive failures, logins used in the current hour against each budget, and breaker state. | The health read shows budget usage that matches the fake's login count. |

### 3.3 Controls (FR-16)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-16.1 | Per-client mesh steering on or off, offered only when the capability is supported. | See FR-15.8. |
| FR-16.2 | After a steering write, read the client's setting back and report `verified`, `unverified` (could not read back) or `failed` (read-back differs). Never report success without read-back (ADR 0005). | A fake that accepts the write but returns the old value yields `failed`. |
| FR-16.3 | Node reboot for one named node, when the firmware supports a per-node reboot. Rebooting all nodes is a separate action that I must choose explicitly. | The single-node action sends one reboot for the chosen node only; the all-nodes action is a different action. |
| FR-16.4 | Reboot verification: the node is expected to go offline and return. Report `verified` when it is seen offline and then online within the timeout (default 5 minutes), `unverified` if it never appeared offline, and `failed` if it is not back within the timeout. | Fixture sequences for each outcome yield the matching result. |
| FR-16.5 | A reboot of the main node, or of all nodes, warns that this Mac and my remote access may drop if they depend on the mesh, and the service tolerates the gap: verification resumes after connectivity returns and is not counted as an integration failure. | A simulated loss of the Deco endpoint during a main-node reboot does not increment the failure counter. |
| FR-16.6 | Every control action writes an audit entry (FR-30) with the requested change, the read-back result and the confirmation used. | Each control test asserts one audit entry with the result. |
| FR-16.7 | At most one Deco control action runs at a time; a second request is rejected with a clear message while one is in flight. | Two concurrent control requests yield one accepted and one rejected. |
| FR-16.8 | Wi-Fi settings (SSIDs, bands, guest network state) are read-only. A write capability is enabled only after a supervised test against the real device proves a write path with read-back, recorded as a capability with the firmware version it was proven on. Wi-Fi passwords returned by the device are never stored or displayed. | With no proven write path, no surface offers a Wi-Fi write; a fixture containing a Wi-Fi password never stores it. |
| FR-16.9 | Device and node names live in HomeSentinel. Renaming a device or node in HomeSentinel never calls the Deco; a Deco client rename is sent only by an explicit name sync apply (FR-22.16) under FR-16.14. | With rename unproven, renaming a device makes no Deco call. |
| FR-16.10 | Deco client names are imported as suggestions; they never overwrite a name I set (FR-4). Every poll also records each client's current Deco name for the Deco side of name sync (FR-22.12). | A Deco name differing from my name creates a suggestion and leaves my name unchanged, and the sync view shows the Deco name from the latest poll. |
| FR-16.14 | Deco client rename for name sync. The write capability is unsupported (reason `not_verified`) until a write path is proven persistent: after a rename, the new name is read back on the next poll and is still there on the poll after it, recorded with the path and the firmware version it was proven on. Work unit M2-13 looks for a path (for example the Deco app API or a node-local write) without writing to the Deco; because no Deco write happens before cutover, the proof is my first supervised apply after cutover. Until proven, the Deco side of sync is report-only with instructions for the Deco app. A rename uses the shared session and budgets (FR-15) and is one control at a time (FR-16.7). | With the capability unproven, a sync apply to the Deco is refused and makes no Deco call; with a fake that keeps the name for one poll and reverts it on the next, the result is `failed` and the capability stays unproven. |

### 3.4 Parallel run (FR-40, parent risk table)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-16.11 | While the app is in parallel-run mode, the Deco adapter is disabled: no polling, no logins, no controls. Mesh pages show "Deco is served by v1 until cutover". | In parallel-run mode, the Deco fake records zero requests over a 24-hour simulated run. |
| FR-16.12 | One supervised verification login is allowed during the parallel run, started by me with an explicit command. It logs in once, reads nodes and the client map once, runs capability detection with reads only, logs out, and disables the adapter again. It warns me first that the local API is single-session, so v1's session will be displaced and v1 will log in again once. | The command performs exactly one login and no writes, and the adapter is disabled afterward. |
| FR-16.13 | At cutover, enabling the Deco adapter is part of the cutover command, after v1 is stopped. | The cutover test shows Deco polling starts only after the v1-stopped check passes. |

### 3.5 Account safety (NFR-5)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| NFR-5.20 | Combined Deco login budget (local plus cloud): default 3 per rolling hour. The shared runtime refuses any login beyond it; the refusal is logged and visible in health. | A test forcing session loss 10 times in an hour records at most 3 logins. |
| NFR-5.21 | Cloud sub-budget, inside the combined budget: default 1 login per rolling hour and 4 per rolling day. | With the fallback enabled, repeated local failures produce at most 1 cloud login per hour. |
| NFR-5.22 | No tight retry loop: the minimum gap between two Deco logins is 5 minutes, and the minimum gap between two failed requests of the same kind is the backoff delay. | No two logins in the test log are less than 5 minutes apart (simulated clock). |
| NFR-5.23 | Budgets, the failure threshold and backoff limits are configuration, validated at startup (Deco budget at least 1, and no more than 10 per hour; this range applies to Deco only, since other adapters have their own budgets). | A settings file with a budget of 50 fails validation with a clear message. |
| NFR-5.24 | Budget counters survive a service restart, so restarting cannot reset the budget. | Restart in the middle of an hour keeps the used count. |

## 4. Controls and safety

| Action | Class | Confirmation rule |
|---|---|---|
| Read nodes, map, topology, Wi-Fi settings (without passwords) | `read` | none |
| Refresh now (one poll outside the schedule, still within budgets) | `read` | none; refused if it would exceed the request or login budget |
| Rename a node or device (HomeSentinel only) | `safe write` | none beyond the edit itself; audited |
| Apply a name to a Deco client (name sync, only when proven, FR-16.14) | `safe write` | explicit apply in the sync view or `hs sync apply`; verified by read-back over two polls; agents can only request it |
| Per-client mesh steering on or off | `safe write` | one explicit confirmation in the UI, `--yes` on the CLI; agents can only request it and I approve |
| Reboot one satellite node | `disruptive` | confirmation naming the node and impact, plus the PIN ([platform PRD](PRD-platform-v1.md) section 4, ADR 0007) |
| Reboot the main node or all nodes | `disruptive` | the PIN confirmation plus a typed confirmation naming the scope, with the connectivity warning (FR-16.5) |
| Wi-Fi settings write, guest Wi-Fi toggle (only if proven, FR-16.8) | `disruptive` | the PIN confirmation; turning off all host Wi-Fi also needs the typed confirmation |
| Resume after lockout | `safe write` | the platform's reset action ([platform PRD](PRD-platform-v1.md) FR-31.5) |
| Re-discover local endpoint | `safe write` | one explicit confirmation; audited |
| Enable or disable the cloud fallback (changes where credentials are sent) | settings file only | an edit of the settings file on the Mac (mutability `file`), which is stronger than a PIN (platform PRD section 4.1); takes effect at restart |
| Supervised verification login (parallel run) | `safe write` | explicit command by me; audited |

## 5. Data kept and retention

| Data | Kept as | Retention (default, configurable) |
|---|---|---|
| Node records | current record per node | while the node exists; removed nodes kept 90 days |
| Node health samples (state, uptime, client count, backhaul attributes) | raw per poll | 30 days raw, then hourly summaries for 1 year (per FR-34) |
| Client-to-node map | current map, plus the latest node per device in the registry | current only |
| Deco client names (for name sync) | latest name per client MAC | 1 year after last seen |
| Roam events | event records | same as presence events (events PRD, 2 years) |
| Capability records | per capability, with firmware version and proof time | kept until superseded; changes kept in the integration health log (90 days) |
| Adapter health and budget counters | current values, plus login attempt log without secrets | login log 30 days |
| Control results | audit log entries | audit log retention (platform PRD) |

No Deco secret is stored in the database (ADR 0003). Wi-Fi passwords are discarded on read.

## 6. Interfaces

- **UI** (see the [Dashboard UI PRD](PRD-dashboard-ui-v1.md)): Topology page with the client-side graph, node list, node detail (health, backhaul, clients) and controls; Device detail shows current node, band, pin, pin mode and pin match; the Sync page shows the Deco side of name sync; Integrations and Settings shows Deco health, budgets, breaker state, capabilities, the cloud fallback switch and the resume action.
- **CLI** (`hs`, JSON with `--json`): read nodes, client map, topology and adapter health; request steering, reboot, resume and the supervised verification login; Deco name sync through `hs sync`. Exact command names are in the spec.
- **MCP**: read tools for nodes, map, topology and health; gated action requests for steering and reboot that I approve.
- **Events** (to the [events PRD](PRD-events-alerts-v1.md); spec names): `mesh.node_changed` (node offline, online or degraded), `mesh.client_roamed`, `mesh.updated`, `integration.capabilities_changed` (including a firmware change), `integration.health_changed` with the `integration_auth_locked` alert (lockout), `integration.budget_exhausted`, `control.completed`.

## 7. Migration notes

- **Credentials:** v1's Deco credentials record (`deco_credentials`: username, password, mode and the discovered local endpoint) moves into the Keychain through the credential migration (FR-39). Mode and endpoint are non-secret and go into settings. Nothing is re-entered.
- **Verification:** the credential migration does **not** log in to the Deco during the parallel run except through the supervised verification login (FR-16.12). If v1's adapter is in a lockout state at that moment, I postpone the check rather than spend the budget.
- **Data:** from the device registry import, Deco names become suggestions (FR-16.10) and the Deco side of name sync until the first poll after cutover, and the preferred node becomes the registry pin (FR-4). v1 keeps no Deco time series, so there is no mesh history to import. If v1's local node names are found in the snapshot, they are imported as node names.
- **Cutover:** the adapter starts with fresh budget counters after v1 is stopped (FR-16.13).

## 8. Out of scope

- Mesh setup, firmware updates, parental controls, QoS and anything the Deco app does better.
- "Optimize network" and the "IoT network" toggle.
- The TMP protocol.
- Pushing node pins to the Deco, and client names unless a persistent path is proven (FR-16.8, FR-16.14).
- Packet capture or per-client traffic accounting.

## 9. Open questions

1. Does the current firmware support a per-node reboot, or only "reboot all"? Default: detect; if only "reboot all" exists, the single-node action is not offered.
2. Do local API logins count toward the TP-Link cloud account lock? Default: assume yes, hence the combined budget in NFR-5.20.
3. Is there any persistent way to bind a client to a node on this firmware? Default: no; the pin stays a HomeSentinel intent with mismatch reporting.
4. Should a lockout auto-resume after a long quiet period (for example 24 hours)? Default: no; I resume by hand.
5. Is the main node address stable enough to stay as configuration, or should v2 reserve it on the gateway? Default: configuration, with a suggestion to add a DHCP reservation through the cellular component.
6. Is there any client rename path that persists on this firmware (FR-16.14)? Default: report-only until M2-13 finds a candidate and my first supervised apply after cutover proves it.

## 10. Acceptance tests

The MCP server arrives in milestone M5 (spec work unit M5-03). Requirements and tests here that name MCP (for example FR-15.8, AT-MESH-14 and AT-MESH-19) are proven through the UI, the CLI and the API with the MCP token at their own milestone, and over the MCP server itself at the M5 gate ([test plan](../../test-plan/TEST-PLAN-v1.md) section 1.2).

| ID | Test |
|---|---|
| AT-MESH-01 | Given a node-list fixture, when a poll runs, then node records, roles, firmware and health match the fixture. |
| AT-MESH-02 | Given a satellite with wireless backhaul and no signal field, when topology is read, then the edge is wireless and signal is "not reported". |
| AT-MESH-03 | Given the client list endpoint is unavailable, when the map is built, then it comes from per-node queries and is labelled `per_node`. |
| AT-MESH-04 | Given a client MAC not in the registry, when the map is applied, then no device record and no presence event are created. |
| AT-MESH-05 | Given a client seen on node A then node B, when two polls run, then one roam event is recorded. |
| AT-MESH-06 | Given a device pinned to node A and connected to node B, when the device is read, then pin match is `mismatch` and pin mode is `intent_only`. |
| AT-MESH-07 | Given the adapter is stalled, when topology is read, then the last snapshot and its age return within 200 ms and no login occurs. |
| AT-MESH-08 | Given repeated session loss, when 10 re-logins are needed in one simulated hour, then at most 3 logins happen and the rest are refused and logged. |
| AT-MESH-09 | Given two consecutive auth failures, when the next poll is due, then no login is attempted, the breaker is `locked` with health `auth_failed` and reason `lockout_guard`, and one alert exists. |
| AT-MESH-10 | Given an "account locked" response, when it is received, then the adapter stops immediately regardless of the failure count. |
| AT-MESH-11 | Given the cloud fallback is off, when the local API fails repeatedly, then the cloud fake receives zero requests. |
| AT-MESH-12 | Given the cloud fallback is on, when local logins keep failing, then cloud logins stay within 1 per hour and 4 per day. |
| AT-MESH-13 | Given the service restarts mid-hour, when logins are attempted, then the budget count from before the restart still applies. |
| AT-MESH-14 | Given mesh steering is unverified (not supported, reason `not_verified`), when the UI, CLI and MCP list actions, then none offers steering. |
| AT-MESH-15 | Given a steering write the fake accepts but does not apply, when read-back runs, then the result is `failed` and audited. |
| AT-MESH-16 | Given a single-node reboot, when the node goes offline and returns in 2 minutes, then the result is `verified` and audited. |
| AT-MESH-17 | Given a reboot whose node never returns, when 5 minutes pass, then the result is `failed` and an alert is raised. |
| AT-MESH-18 | Given a request to reboot all nodes, when confirmed without the PIN or without the typed scope, then it is refused. |
| AT-MESH-19 | Given no proven Wi-Fi write path, when any surface lists Wi-Fi actions, then only reads are offered. |
| AT-MESH-20 | Given a Wi-Fi settings fixture with a password, when it is read, then the password is absent from storage, logs and responses. |
| AT-MESH-21 | Given rename is unproven, when I rename a device, then the name changes in HomeSentinel and no Deco call is made. |
| AT-MESH-22 | Given planted canary tokens in the Deco fake, when a full poll, control and failure cycle runs, then no canary appears in any output. |
| AT-MESH-23 | Given parallel-run mode, when 24 simulated hours pass, then the Deco fake records zero requests. |
| AT-MESH-24 | Given parallel-run mode, when I run the supervised verification login, then exactly one login and no writes occur and the adapter is disabled again. |
| AT-MESH-25 | Given cutover, when the cutover command runs, then Deco polling starts only after v1 is confirmed stopped. |
| AT-MESH-26 | Given the firmware version changes between polls, when the next session starts, then capabilities are re-detected and an `integration.capabilities_changed` event is recorded. |
| AT-MESH-27 | Given I name a mesh node in HomeSentinel, when later polls run, then the node keeps my name, the Deco fake receives no rename, and the name survives a restart (FR-14.1, FR-16.9; parity P-MIG-18). |
| AT-MESH-28 | Given the client rename capability is unproven, when a sync apply to the Deco is requested, then it is refused naming the unverified write path and the Deco fake receives no call (FR-16.14). |
| AT-MESH-29 | Given a proven rename on a fake that keeps the name for one poll and reverts it on the next, when the apply is verified, then the result is `failed`; given a fake that keeps it for both polls, then `verified` (FR-16.14). |
