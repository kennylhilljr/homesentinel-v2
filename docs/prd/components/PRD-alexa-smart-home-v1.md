# HomeSentinel v2 Component PRD: Name sync between HomeSentinel and Deco (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 (scope change 2: 2026-12-24) |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Platform](PRD-platform-v1.md), [Presence and device registry](PRD-presence-registry-v1.md), [Events, alerts and digest](PRD-events-alerts-v1.md), [Mesh Wi-Fi](PRD-mesh-wifi-v1.md), [Cellular](PRD-cellular-v1.md), [Insights](PRD-insights-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Migration from v1](PRD-migration-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-22; FR-21, FR-23 and FR-24 are reserved |

**Scope change 2 (2026-12-24).** Alexa is removed from v2, so this PRD now covers only name sync between HomeSentinel and the Deco mesh. The file name is kept so that links stay valid. The test prefix AT-ALX is kept for the same reason. Removed IDs are listed as reserved and are never reused.

## 1. Purpose

A device can have one name in HomeSentinel and another in the Deco app. This component keeps one canonical name per device in HomeSentinel, compares it with the Deco client name, shows where they differ, and applies a name where a verified write path exists.

The [mesh PRD](PRD-mesh-wifi-v1.md) owns the Deco write path (FR-16.9, FR-16.14) and the [dashboard PRD](PRD-dashboard-ui-v1.md) owns the Sync page layout.

## 2. v1 today

### 2.1 What exists

- `network_devices` has a `friendly_name` (my name) and a `deco_name` (the name imported from the Deco client list).
- v1 can send a rename to the Deco, but the new name does not persist there, so the two names drift apart.
- There is no view that lists the differences.

### 2.2 Parity list

| ID | v1 capability | v2 requirement |
|---|---|---|
| P-ALX-1 to P-ALX-4 | Removed in scope change 2; id reserved. | none |
| P-ALX-5 | Removed in scope change 1; id reserved. | none |
| P-ALX-6 | Removed in scope change 2; id reserved. | none |
| P-ALX-7 | Removed in scope change 1; id reserved. | none |
| P-ALX-8 to P-ALX-10 | Removed in scope change 2; id reserved. | none |
| P-ALX-11 | Removed in scope change 1; id reserved. | none |
| P-ALX-12 | Deco names next to my names (v1 `deco_name`) | FR-22.11 to FR-22.22 |

## 3. Requirements

### 3.1 Reserved requirements

| ID | Status |
|---|---|
| FR-21, FR-21.1 to FR-21.7 | Removed in scope change 2; id reserved. |
| FR-21.8 | Removed in scope change 1; id reserved. |
| FR-21.9 to FR-21.16 | Removed in scope change 2; id reserved. |
| FR-22.1 to FR-22.10 | Removed in scope change 1; ids reserved. |
| FR-22.17 | Removed in scope change 2; id reserved. |
| FR-23, FR-23.1 to FR-23.22 | Removed in scope change 2; id reserved. |
| FR-24 | Removed in scope change 1; id reserved. |

### 3.2 Name sync (FR-22)

- **FR-22.11** HomeSentinel holds one canonical name per device: the friendly name in the registry ([presence FR-4.3](PRD-presence-registry-v1.md)). Deco client names are both a source (they feed suggestions) and a target (they can receive the canonical name). *AC: with a friendly name set, no Deco name changes it without an explicit apply (FR-22.15) by me or by an auto-apply I enabled (FR-22.19).*
- **FR-22.12** Matching. A Deco client matches a device by MAC (any MAC of the device, including merged aliases). Name similarity never produces a match. *AC: a Deco client whose MAC is an alias of a merged device matches that device; a Deco client with an unknown MAC and a familiar name stays unmatched.*
- **FR-22.13** Drift. For each target the sync view lists, per item: in sync, name differs, no HomeSentinel name (the Deco has one), or unmatched on the target. Names are compared after trimming and collapsing spaces, case-sensitively. Each drift item carries a proposed action: adopt the Deco name in HomeSentinel, push the canonical name to the Deco, or none. *AC: a fixture with one item of each kind shows each kind with its proposed action.*
- **FR-22.14** The sync view exists in the UI (Sync page), in the CLI (`hs sync` with `--json`) and as an MCP read tool, with the same counts in all three. The UI and CLI ship in M2; the MCP read tool arrives with the MCP server in M5, and until then its counts are checked through the API with the MCP token. It reads stored data only; opening it or running a check never logs in to the Deco. *AC: the three surfaces report the same per-target counts, and the Deco fake records zero calls while the view loads and a check runs.*
- **FR-22.15** Applying the HomeSentinel name (adopting a Deco name) is always available. It is a `safe write` with read-back: the device record is re-read and its field history shows the source. *AC: applying a Deco name sets the friendly name, the result is `verified`, and the field history says "from Deco".*
- **FR-22.16** Applying the canonical name to the Deco client is offered only when a verified persistent write path exists ([mesh FR-16.14](PRD-mesh-wifi-v1.md)); v1's rename did not persist, so M2 includes a spike to find one (for example the Deco app API or a node-local write). Until a path is proven, the Deco side is report-only: the item shows how to rename the client in the Deco app, and an apply request is refused naming the reason. *AC: with the Deco write capability unproven, the item is report-only with instructions and an apply is refused with "write path not verified"; with the capability proven on the fake, the apply runs.*
- **FR-22.17** Removed in scope change 2; id reserved.
- **FR-22.18** Every apply is a `safe write` verified by reading the target back, and reports `verified`, `unverified` or `failed`, never success without read-back. A Deco rename counts as verified only when the new name is still there on a later poll (persistence, mesh FR-16.14). *AC: a Deco fake that shows the name on one poll and the old name on the next yields `failed`; one that shows it on one poll only, with no second poll in the window, yields `unverified`.*
- **FR-22.19** A drift check runs on a schedule (default daily, before the digest) and on demand. When new drift appears for a target, it raises one low-severity alert for that target, which resolves when the target has no open drift. It never renames anything unless I turn on auto-apply for that target; auto-apply covers only targets with a verified write path, a capped number of items per run, and, for the HomeSentinel target, only devices without a friendly name. *AC: with auto-apply off, a check that finds 5 new drift items raises one alert and changes no name; with auto-apply on for HomeSentinel, only the items without a friendly name are applied, each with read-back and an audit entry naming the system as the confirmer.*
- **FR-22.20** I can ignore a drift item; it stays out of counts and alerts until either name changes, and then it reopens. *AC: an ignored item does not reappear after a check with the same names and reopens after the Deco name changes.*
- **FR-22.21** Budgets and the parallel run. Deco applies go through the shared Deco session and its login budget, one at a time; an apply the budget refuses stays open for the next check. No Deco write happens before cutover; during the parallel run the Deco side shows the Deco names from the v1 import, labelled with their age, and only HomeSentinel applies are allowed. *AC: 20 queued Deco applies make no more logins than the Deco budget allows and run one at a time; in parallel-run mode a Deco apply is refused and a HomeSentinel apply succeeds.*
- **FR-22.22** Baseline. After the v1 import, the first check reproduces the name baseline in the snapshot: every imported Deco name is matched by MAC, names equal to the friendly name are in sync, and the rest are drift. *AC: on the synthetic full scenario, whose sizes are chosen in the test plan, the in-sync and drift counts equal the counts computed directly from the scenario's data.*

## 4. Controls and safety

Action classes and confirmation rules are defined in the [platform PRD](PRD-platform-v1.md), section 4. Every action below is audited with actor (UI, CLI, MCP, system), target and result.

| Action | Class | Confirmation | Allowed from |
|---|---|---|---|
| Sync view, drift check | read | none | UI, CLI, MCP (check: UI and CLI) |
| Ignore or unignore a drift item | safe write | explicit action | UI, CLI |
| Apply a name (HomeSentinel or Deco target, FR-22.15, FR-22.16) | safe write | explicit action; for auto-apply, my standing choice per target (FR-22.19) | UI, CLI; MCP as an approved request; the system only for targets with auto-apply on |
| Turn auto-apply on or off for a target | safe write (setting) | explicit action; audited | UI, CLI |

## 5. Data kept and retention

| Data | Kept | Retention |
|---|---|---|
| Sync items (per Deco client: match, drift kind, proposal, status) | database | open and ignored items kept; items back in sync kept 30 days |
| Deco client names (from polls, and from the v1 import until the first poll) | database | 1 year after last seen |

## 6. Interfaces

- **UI.** The Sync page holds the sync view (FR-22.13, FR-22.14): per-target summary, drift items, proposed actions, apply, ignore and the report-only instructions. The device detail page shows the device's sync state.
- **CLI.** `hs sync` (status, list, show, check, apply, ignore), all with `--json` (platform FR-32).
- **MCP.** A read tool for the sync view; name applies are queued as action requests for my approval.
- **Events and alerts** ([events PRD](PRD-events-alerts-v1.md); spec names): `sync.checked`, `sync.drift_detected`, `sync.item_changed` and the alert `sync_drift`.

## 7. Migration notes

| v1 source | v2 destination | Notes |
|---|---|---|
| `network_devices.friendly_name` | canonical name | carried exactly ([migration PRD](PRD-migration-v1.md) FR-38.7) |
| `network_devices.deco_name` | Deco name suggestions and the Deco side of the sync view until the first Deco poll after cutover | FR-22.21 |

This component needs no credentials of its own; Deco access belongs to the [mesh PRD](PRD-mesh-wifi-v1.md).

## 8. Out of scope

- Name targets other than the Deco mesh.
- Smart home control and home security (scope change 1).
- Matching devices by name similarity.

## 9. Open questions

1. Is there a Deco client rename path that persists (FR-22.16)? Default: report-only until work unit M2-13 finds a candidate and a supervised apply after cutover proves it.
2. Should the drift alert also notify me outside the UI? Default: no; it is low severity and appears in the UI and the daily digest.

## 10. Acceptance tests

The MCP server arrives in milestone M5 (spec work unit M5-03). Requirements and tests here that name MCP (for example FR-22.14 and AT-ALX-31) are proven through the API with the MCP token at their own milestone, and over the MCP server itself at the M5 gate ([test plan](../../test-plan/TEST-PLAN-v1.md) section 1.2).

| ID | Given / when / then |
|---|---|
| AT-ALX-01 to AT-ALX-29 | Removed in scope changes 1 and 2; ids reserved. |
| AT-ALX-30 | Given the synthetic full scenario imported, when the first drift check runs, then every Deco name is matched by MAC, and the in-sync and drift counts equal the counts computed from the scenario's data (FR-22.12, FR-22.22). |
| AT-ALX-31 | Given a fixture with one item of each drift kind, when the sync view is read in the UI, the CLI with `--json` and MCP, then each kind shows its proposed action and the three surfaces report the same counts (FR-22.13, FR-22.14). |
| AT-ALX-32 | Given a counting Deco fake, when the sync view loads and a drift check runs, then no Deco call is made (FR-22.14). |
| AT-ALX-33 | Given a device without a friendly name and a Deco name, when I apply the HomeSentinel name, then the friendly name is set, the result is `verified` and the field history says "from Deco" (FR-22.15). |
| AT-ALX-34 | Given the Deco write capability unproven, when I open a name-differs item and try to apply it to the Deco, then the item shows Deco app instructions and the apply is refused naming the unverified write path (FR-22.16). |
| AT-ALX-35 | Given a proven Deco write on the fake, when an apply runs and the next poll shows the name but the poll after it shows the old name, then the result is `failed`; when both polls show it, `verified` (FR-22.18). |
| AT-ALX-36 | Given auto-apply off, when a check finds 5 new drift items for Deco, then one `sync_drift` alert exists and no name changed; given auto-apply on for HomeSentinel, then only items without a friendly name are applied, each audited with the system as confirmer (FR-22.19). |
| AT-ALX-37 | Given an ignored item, when a check runs with unchanged names, then it stays ignored; when the Deco name changes, then it reopens (FR-22.20). |
| AT-ALX-38 | Given 20 queued Deco applies with a proven write, when they run, then they run one at a time and logins stay within the Deco budget; given parallel-run mode, a Deco apply is refused and a HomeSentinel apply succeeds (FR-22.21). |
| AT-ALX-39 to AT-ALX-49 | Removed in scope change 2; id reserved. |
| AT-ALX-50 | Given a proven Deco write and a verify window that holds only one poll after the apply, when the window ends with the name present, then the result is `unverified` (FR-22.18). |
| AT-ALX-51 to AT-ALX-61 | Removed in scope change 2; id reserved. |
