# HomeSentinel v2: home network monitor (PRD v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Owner** | the owner |
| **Date** | 2026-10-18 (scope change 2: 2026-12-24) |
| **Replaces** | [HomeSentinel v1](https://github.com/kennylhilljr/homesentinel) |
| **Component PRDs** | [Presence and device registry](components/PRD-presence-registry-v1.md), [Events, alerts and digest](components/PRD-events-alerts-v1.md), [Mesh Wi-Fi (Deco)](components/PRD-mesh-wifi-v1.md), [Cellular: gateway, speed and optional booster](components/PRD-cellular-v1.md), [Name sync](components/PRD-alexa-smart-home-v1.md), [Insights](components/PRD-insights-v1.md), [Platform: security, secrets, runtime and agent access](components/PRD-platform-v1.md), [Dashboard UI](components/PRD-dashboard-ui-v1.md), [Migration from v1](components/PRD-migration-v1.md) |
| **Companion docs** | [Technical spec v1](../spec/SPEC-v1.md), [Migration spec v1](../migration/MIGRATION-SPEC-v1.md), [Acceptance test plan v1](../test-plan/TEST-PLAN-v1.md), [ADRs](../adr/) |

"I" and "me" in the PRDs mean the owner.

> **Scope change 1 (2026-10-18).** Home security (FR-24) and smart home control (the old FR-22 text) are not in v2.0. Their requirement IDs stay reserved and are not renumbered. The home security credential still migrates as a dormant Keychain item. Name sync became FR-22. Scope change 1 also removed HiBoost; scope change 2 brings it back in a smaller form.

> **Scope change 2 (2026-12-24).** Alexa is removed completely: FR-21 and FR-23 are reserved, FR-22 is name sync between HomeSentinel and the Deco mesh only, and the Smart Home page is gone. HiBoost returns as an optional, read-only integration (FR-20): booster status and RF history, off by default (`integrations.hiboost.enabled`), with no controls. Milestone M4 is now "Cutover"; work units M2-08 and M4-01 to M4-04 are reserved, and M2-07 is the HiBoost read adapter. The repository is public, and Foreman builds v2 from the spec's work breakdown, one pull request per work unit.

## 1. Summary

HomeSentinel watches my home network: which devices are present, what they are, and how the mesh Wi-Fi and the 5G cellular uplink are performing. It lets me name and annotate devices, keeps those names in line with the Deco app (or shows me where they drift), tells me when something new or unusual happens, and gives me a small set of safe controls (DHCP reservations, mesh steering, node reboot, name sync).

v1 proved the idea and is in daily use, but it grew without a plan. Some features are incomplete, and nothing checks the whole system on every change.

v2 is a rebuild in a new repository. It keeps everything in v1 that works and matters, drops what does not, defines a clear access model, and migrates v1's data and the credentials v2 uses, so that **nothing has to be requested or re-entered**. v1 stays untouched and runnable until v2 has passed its parity checklist.

## 2. Problem

- **Access has to be safe by design.** HomeSentinel can reboot mesh nodes and change network settings, so every request must be authenticated and nothing may be reachable from the internet.
- **Integrations need shared limits.** Vendor accounts can lock after repeated logins, and a failure in one integration should be visible as that integration's health, not as a broken page.
- **Incomplete features.** In v1, "optimize network" and the "IoT network" toggle have no working path behind them, the Wi-Fi name and password write is not proven on the real device or checked by reading it back, Deco renames do not persist, and some pages are not reachable from navigation.
- **"AI insights" are not AI.** They are useful rule-based statistics labelled as AI.
- **No safety net.** v2 needs CI on every change, a frontend test runner, docs checked against the code, and a tested backup and restore path.
- **Hard for agents to work on or use.** Without a stable CLI or machine interface, agents (and I) cannot query or operate it without the web UI.

## 3. Goals and non-goals

### Goals

1. **G1. Parity on what works.** Every v1 capability that works today and that I use is present in v2 at cutover (see the parity checklist in the [Migration PRD](components/PRD-migration-v1.md)).
2. **G2. Zero re-entry migration.** The v1 data that v2 uses, the saved credentials of the integrations v2 keeps, and the router SSH key and pinned host key carry over. I do not request new API access or re-enter a password because of the migration.
3. **G3. Private by construction.** Nothing listens on the public internet. The UI and API are reachable only from this Mac and my private overlay network, and every request is authenticated.
4. **G4. Safe controls.** Every action that changes a device or network setting is explicit, confirmed, audited, and gated more strongly the more disruptive it is.
5. **G5. Honest, resilient integrations.** Each integration reports its own health, backs off instead of hammering, never locks an account, and degrades without breaking the rest of the app.
6. **G6. Real insights.** Deterministic detectors find anomalies; an optional local model explains them in plain language without sending home data to a cloud service.
7. **G7. Agent-operable.** A CLI with JSON output and a read-mostly MCP server let agents and scripts query state and request gated actions.
8. **G8. Maintainable.** One supported runtime, tests that run in CI on the default branch, recorded fixtures for every integration, and docs generated from or checked against the code.
9. **G9. One name per device.** HomeSentinel holds the canonical name of each device; the Deco client name follows it where a verified write path exists, and otherwise the drift is shown with instructions. Nothing is renamed without my approval unless I turn on auto-apply for that target.

### Non-goals (v2.0)

- Public or internet-reachable hosting of any kind, including tunnels and Tailscale Funnel.
- Multi-user accounts or roles. There is one operator (me) plus agents acting for me.
- Replacing the router or mesh vendor apps for setup tasks they do better.
- Packet capture, deep packet inspection or traffic shaping.
- Running on Linux servers or containers as a supported deployment (the code should stay portable, but macOS is the supported host).
- Features v1 only pretended to have: Deco "optimize network", Deco QoS editing, the "IoT network" toggle.
- Alexa in any form (scope change 2), home security (FR-24) and smart home control (scope change 1).
- HiBoost booster controls. The optional HiBoost integration (FR-20) only reads.

## 4. Users and surfaces

| Who | Surface | Typical use |
|---|---|---|
| Me, at home or away | Web dashboard over the private overlay network | glance at status, name new devices, check speed and signal, fix name drift |
| Me, in a terminal | `hs` CLI | scripted checks, exports, maintenance, migration |
| Agents (Claude, Codex) | MCP server and `hs --json` | answer questions about the network, draft reports, request gated actions that I approve |
| Foreman | this repo's PRDs, specs and acceptance tests, through GitHub issues | build v2 one work unit and one pull request at a time |

## 5. Scope by capability

Each line is elaborated in its component PRD; FR numbers are global.

Numbering rule: component PRDs elaborate a global ID with sub-IDs (`FR-14.1`, `NFR-5.20`). FR sub-IDs belong to the one component that owns the FR. NFR sub-IDs are allocated per component in blocks, because several components elaborate the same NFR: presence .1 to .9, events .10 to .19, mesh .20 to .29, cellular .30 to .39, name sync .40 to .49, insights .50 to .59, platform .60 to .69, dashboard .70 to .79, migration .80 to .89. The [test plan](../test-plan/TEST-PLAN-v1.md) holds the registry of allocated IDs.

### 5.1 Presence and device registry ([component PRD](components/PRD-presence-registry-v1.md))

- **FR-1** Discover devices from the gateway router's neighbor table and DHCP leases (OpenWrt) as the primary source, with ARP scanning as a fallback when the router is unreachable.
- **FR-2** Keep one record per device keyed by MAC address, with vendor (OUI), hostname, current IP, IP history, first and last seen, and presence state.
- **FR-3** Handle randomized (locally administered) MAC addresses explicitly: flag them, and let me merge records that are the same physical device.
- **FR-4** Let me set and keep a friendly name, type, notes, owner/room tags and a pinned mesh node per device; names imported from Deco are suggestions, never silent overwrites.
- **FR-5** Correlate devices across sources (router, mesh) by MAC, with a confidence score and the evidence used.
- **FR-6** Search and filter devices by any field, including historical IPs.
- **FR-7** Device groups (create, edit, membership) with a UI, not only an API.
- **FR-8** Only scan when the Mac is on the home network; report "away" honestly instead of marking everything offline.

### 5.2 Events, alerts and digest ([component PRD](components/PRD-events-alerts-v1.md))

- **FR-9** Record presence events (new device, joined, left, IP changed) with the evidence that triggered them.
- **FR-10** Raise alerts for new devices, devices offline beyond a per-device threshold, integration failures and detector findings; alerts can be seen, acknowledged, snoozed and dismissed.
- **FR-11** Push live updates to the UI exactly once per event (server-sent events), with resume after reconnect.
- **FR-12** A daily digest and a network health score with a documented formula.
- **FR-13** Optional notifications outside the UI (macOS notification on this Mac first), configurable per alert type; defaults per open decision 6.

### 5.3 Mesh Wi-Fi ([component PRD](components/PRD-mesh-wifi-v1.md))

- **FR-14** Show mesh nodes, their health, backhaul and the client-to-node map; show the topology as a graph.
- **FR-15** One shared, rate-limited Deco session with exponential backoff and a lockout guard: after a configurable number of failed logins the adapter stops trying and raises an alert until I act.
- **FR-16** Controls that actually work on the current firmware, each verified by reading back the result: per-client mesh steering and node reboot (confirmed). Wi-Fi settings writes ship only if a supported write path is proven; otherwise read-only.

### 5.4 Cellular: gateway, speed and optional booster ([component PRD](components/PRD-cellular-v1.md))

- **FR-17** Gateway status and cellular radio metrics (band, carrier aggregation, RSRP, RSRQ, SINR, cell identity) from the gateway router.
- **FR-18** DHCP static reservations on the gateway router, written and then verified by reading back.
- **FR-19** Scheduled and on-demand speed tests run on the gateway, with history, hourly profiles and correlation with radio metrics.
- **FR-20** Optional, read-only HiBoost integration: booster status and RF history. The setting is `integrations.hiboost.enabled`, default `false`. When it is off, nothing polls the booster and its page section is hidden. There are no controls. It is self-contained (own adapter folder, own table, own page section), so it can be deleted later without touching other components. The cellular PRD also keeps the retention sub-IDs FR-20.12 to FR-20.16 for radio and speed data under their existing numbers.

### 5.5 Name sync ([component PRD](components/PRD-alexa-smart-home-v1.md))

- **FR-21** Removed in scope change 2; id reserved.
- **FR-22** Name sync between HomeSentinel and the Deco mesh. HomeSentinel holds one canonical name per device; Deco client names are a source and a target. A sync view (UI, `hs sync` CLI, MCP read tool) matches devices by MAC, shows drift and proposes actions; each apply is a safe write verified by read-back, and the Deco side is report-only until a write path is verified. A daily drift check raises a low-severity alert and never renames on its own unless I enable auto-apply for that target.
- **FR-23** Removed in scope change 2; id reserved.
- **FR-24** Removed in scope change 1: home security. The ID is reserved; the credential migrates as a dormant Keychain item.

### 5.6 Insights ([component PRD](components/PRD-insights-v1.md))

- **FR-25** Deterministic detectors with stated rules and thresholds: speed regressions, signal degradation, new-device bursts, flapping devices, integration error spikes, and unusual absence of an always-on device.
- **FR-26** Optional plain-language explanations and a weekly summary written by a local model (Ollama on this Mac), with the inputs and the detector findings shown alongside. Off unless a local model is configured; never a cloud model by default.

### 5.7 Platform ([component PRD](components/PRD-platform-v1.md))

- **FR-27** One process serves the API and the built UI, managed by launchd, bound to `127.0.0.1` and exposed to the overlay network only through an authenticating local proxy.
- **FR-28** Authentication: overlay identity for the UI (allowlisted login, accepted only from the Tailscale daemon), a local token for the CLI and MCP, the security PIN for every disruptive and security confirmation, and step-up for security actions ([ADR 0007](../adr/0007-local-identity-and-step-up.md)).
- **FR-29** Secrets live in the macOS Keychain; the database never stores a secret in plain text and there is no key file on disk.
- **FR-30** An append-only audit log of every control action and every credential change (who, what, when, result; never the secret).
- **FR-31** Integration adapters share one contract: health, capabilities, rate limits, backoff, circuit breaker, recorded fixtures for tests.
- **FR-32** `hs` CLI with `--json` for every read and for gated actions; MCP server with read tools and gated action requests.
- **FR-33** Backups: nightly online SQLite backup with retention, and a tested restore command.
- **FR-34** Retention and downsampling for all time-series tables (events, speed, radio and mesh samples).
- **FR-35** Configuration in one typed settings file plus Keychain; site specifics (subnets, hosts) are configuration, not code.

### 5.8 Dashboard UI ([component PRD](components/PRD-dashboard-ui-v1.md))

- **FR-36** Pages: Overview, Devices, Device detail, Topology, Cellular and Speed (with the HiBoost section when that integration is on), Sync, Alerts and Events, Integrations and Settings, Audit log. Every page reachable from navigation; no orphaned code.
- **FR-37** Works on a phone browser over the overlay network.

### 5.9 Migration ([component PRD](components/PRD-migration-v1.md))

- **FR-38** An importer reads a consistent snapshot of the v1 database (never the live file) and loads devices, names, history, settings and time series, with a verification report of counts and checksums. v1's booster history is imported only when the HiBoost integration is enabled; otherwise it is written to a checksummed archive file.
- **FR-39** A credential migration moves the v1 credentials of the router, Deco, HiBoost and home security into the Keychain without displaying or logging any value, then verifies each active integration can authenticate. The home security credential, and the HiBoost credential while that integration is off, are stored as dormant items, with no login.
- **FR-40** Parallel run: v2 runs read-only alongside v1 until the parity checklist passes; cutover and rollback are single commands.

## 6. Non-functional requirements

- **NFR-1 Privacy.** No inbound internet exposure; outbound calls only to configured integration endpoints. A test asserts the listening sockets.
- **NFR-2 Secret hygiene.** No secret in the database, logs, events, API responses, CLI output, MCP output, test fixtures or git. Redaction is tested with planted canaries.
- **NFR-3 Resilience.** An integration outage never stops discovery, the UI or other integrations. The app restarts cleanly after a crash or power loss without database corruption.
- **NFR-4 Performance.** Dashboard first load (Overview showing its presence summary and health score, as defined in the dashboard PRD, NFR-4.70) under 2 seconds on the overlay network; device list API under 200 ms for 500 devices; a full presence cycle under 15 seconds.
- **NFR-5 Account safety.** No integration can make more login attempts than its configured budget (default: Deco 3 per hour) and none retries in a tight loop.
- **NFR-6 Observability.** Structured logs, per-integration health and last-success times, and a status endpoint the CLI and UI share.
- **NFR-7 Testability.** Every adapter has recorded, sanitized fixtures and a fake; the full suite runs offline in CI in under 10 minutes.
- **NFR-8 Portability of data.** Export of devices, names and history to JSON and CSV at any time.
- **NFR-9 Single supported runtime.** One Python minor version and one Node LTS, pinned.
- **NFR-10 Documentation truth.** The API reference is generated from the code; a CI check fails when the README's counts or routes drift.

## 7. Success metrics

- Zero credentials re-entered during migration (G2).
- Parity checklist 100 percent green before cutover (G1).
- Zero TP-Link account lockouts in the first 30 days after cutover (G5).
- Port scan from another overlay node shows only the authenticating proxy; from the internet, nothing (G3).
- At least one actionable insight per week that I did not have to dig for (G6); judged by me, not measured automatically.

## 8. Architecture at a glance

Detailed in the [technical spec](../spec/SPEC-v1.md).

- **Host:** one Mac, with a restore path to another one later; a launchd user agent runs one Python service.
- **Backend:** Python 3.12, FastAPI, SQLite in WAL mode with a single writer task, typed settings, an adapter layer per integration, an in-process scheduler.
- **Frontend:** React and TypeScript built with Vite and served by the backend; no dev server in production.
- **Access:** `tailscale serve` on the overlay network in front of `127.0.0.1`; identity headers trusted only on connections whose peer process is the Tailscale daemon ([ADR 0007](../adr/0007-local-identity-and-step-up.md)). The CLI and MCP server use a local token.
- **Secrets:** macOS Keychain items per integration.
- **Insights:** deterministic detectors in-process; optional Ollama calls on localhost.

## 9. Decisions recorded as ADRs

| ADR | Decision |
|---|---|
| [0001](../adr/0001-new-repo-v1-read-only.md) | v2 is a new repository; v1 is read-only and stays runnable until cutover |
| [0002](../adr/0002-no-inbound-internet.md) | No inbound internet exposure |
| [0003](../adr/0003-secrets-in-keychain.md) | Secrets in the macOS Keychain; no key file, no plain text in the database |
| [0004](../adr/0004-router-is-presence-source.md) | The gateway router is the source of truth for presence |
| [0005](../adr/0005-adapter-contract.md) | One adapter contract with budgets, backoff and circuit breakers |
| [0006](../adr/0006-single-process-single-writer.md) | One service process and one database writer |
| [0007](../adr/0007-local-identity-and-step-up.md) | Identity headers only from the Tailscale daemon; a PIN for every disruptive and security confirmation; step-up for security actions |

## 10. Milestones

Each milestone ends with its acceptance tests green ([test plan](../test-plan/TEST-PLAN-v1.md)). The MCP server arrives in M5; requirements of earlier milestones that name MCP are proven through the API with the MCP token at their milestone and over the MCP server at the M5 gate.

| Milestone | Content | Exit |
|---|---|---|
| **M0 Foundations** | repo, CI, settings, Keychain access, database and migrations, adapter contract, fakes and fixture recorder, auth, security PIN, audit log, `hs` skeleton | CI green on `main`; socket and redaction tests pass |
| **M1 Presence core** | router presence, ARP fallback, OUI, registry, naming, groups, events, alerts, SSE, retention and backups, and the pages Overview, Devices, and Alerts and Events | v2 runs read-only beside v1; device lists match v1 within the presence window |
| **M2 Migration and read integrations** | v1 importer, credential migration, Deco read, cellular, DHCP reservation read, speed tests, the optional HiBoost read adapter, the read-only sync view and daily drift check, the daily comparison with v1, a spike for a persistent Deco rename path, and the pages for them | import report clean; every active integration authenticates with migrated credentials, with no re-entry (HiBoost, if on, does so after cutover); the sync view shows the v1 name baseline |
| **M3 Controls** | DHCP reservations, mesh steering, node reboot, applying names (HomeSentinel always; Deco where a write path is verified, otherwise report-only), confirmations with the PIN and step-up, audit, Audit log page | every control verified by read-back in a test (no external write can run in shadow mode, so the live proofs move to the M4 exit) |
| **M4 Cutover** | parity checklist, cutover and rollback commands | v1 stopped; rollback rehearsed; after cutover, every control proven once live (Deco name writes only where a write path exists) |
| **M5 Insights and agents** | detectors, local-model explanations and weekly summary, MCP server | weekly summary produced locally; MCP read tools used by Claude and Codex |

## 11. Open decisions for me

These have defaults in the specs; I can change them before the milestone that needs them.

1. **Repository name and visibility.** Decided 2026-12-24: `homesentinel-v2` is a public GitHub repository. No owner data, real network detail or secret goes into it.
2. **Overlay network.** Default: Tailscale. v2 supports one overlay network.
3. **Home security.** Closed by scope change 1: not in v2.0; the credential migrates as a dormant item and no home security login happens.
4. **Credential rotation.** Default: migrate credentials as they are, with no re-entry. Rotation is optional, at my own pace, and never a migration prerequisite.
5. **Deco Wi-Fi settings writes.** Default: read-only unless the firmware's write path is proven against the real device.
6. **Notifications.** Default: macOS notifications for new devices, integration failures (including a locked integration) and a router host key mismatch only.
7. **Local model.** Default: off until the host has enough memory; then a 27B-class model through Ollama.
8. **Name sync auto-apply.** Default: off for every target; the drift check only reports, and I apply each change. Turning it on for a target lets the daily check apply that target's verified writes (for HomeSentinel, only to fill empty names).
9. **HiBoost.** Closed: off during the import unless I turn on `integrations.hiboost.enabled` first; otherwise v1's booster history is archived. v2 polls the booster only after cutover.

## 12. Risks

| Risk | Mitigation |
|---|---|
| Vendor APIs are unofficial (Deco local API, HiBoost cloud API) and can change | adapter contract, recorded fixtures, health alerts, read-back verification; features degrade, never crash |
| Two systems polling the same router and mesh during the parallel run could trip rate limits or lock the TP-Link account | during the parallel run v2 polls the router no faster than v1, and its Deco adapter stays off except for one supervised verification login; v2 takes over Deco polling only at cutover |
| Database corruption | single writer, WAL, online backups, integrity check on start, restore command |
| Scope creep from new ideas | new ideas go to a later milestone unless they replace a v1 capability |
