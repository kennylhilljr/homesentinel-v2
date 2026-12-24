# HomeSentinel v2 Component PRD: Events, alerts and digest (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Presence and device registry](PRD-presence-registry-v1.md), [Insights](PRD-insights-v1.md), [Platform](PRD-platform-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Mesh Wi-Fi](PRD-mesh-wifi-v1.md), [Cellular](PRD-cellular-v1.md), [Name sync](PRD-alexa-smart-home-v1.md), [Migration](PRD-migration-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-9, FR-10, FR-11, FR-12, FR-13; NFR-6 |

## 1. Purpose

This component is how HomeSentinel tells me that something happened. It records events (what changed, when, and the evidence), turns the ones that need my attention into alerts with a clear lifecycle, pushes every event to the UI live and exactly once, writes a daily digest and a network health score with a formula I can check, and, when I ask for it, posts notifications on the Mac. It also carries the health of the event pipeline itself into the shared status (NFR-6).

Other components produce the raw signals: presence changes from the [presence PRD](PRD-presence-registry-v1.md), integration health from the adapter contract ([ADR 0005](../../adr/0005-adapter-contract.md)), control results from the [platform PRD](PRD-platform-v1.md), and detector findings from the [insights PRD](PRD-insights-v1.md).

## 2. v1 today

### 2.1 What works

- Presence events of type connected, disconnected, online, offline and new device are recorded with a description and metadata.
- Alerts of type new device and device offline exist (device reconnected is allowed by the schema), with dismiss and mark-seen.
- Presence history for a device over a number of days.
- A server-sent event stream with a 30 second keepalive; the only publisher is the scan summary `device_update`.
- A daily digest and a 0 to 100 network health score shown in the dashboard's insights panel.
- Retention deletes events older than 90 days and dismissed alerts, daily.

### 2.2 What is missing

- **Route order.** Two handlers can match the same path, so a literal path such as `alerts` can be taken for a device ID. In v2 a literal path and a parameterized path must not compete silently, duplicate handlers must fail a check, and contract tests assert that the intended resource comes back (FR-10.10).
- **Exactly-once delivery.** A live event can be delivered more than once.
- No resume: there are no event IDs, so a reconnecting client misses whatever happened while it was disconnected.
- Alerts and speed tests are not pushed; the frontend polls for them.
- There are no integration failure alerts.
- No snooze, no acknowledge, no dedup or flapping suppression.
- The health score's weights are known (devices online 30, speed versus a 100 Mbps baseline 25, RSRP 15, uptime streak 15, stability 15), but the exact v1 formula per component is not documented. It also shows gamified "fun facts".
- No notifications outside the UI.

### 2.3 Parity list (v2 must carry)

| v1 capability | v2 requirement |
|---|---|
| Presence events with description and metadata | FR-9.1 to FR-9.4 |
| New device and device offline alerts | FR-10.1, FR-10.2 |
| Mark seen, dismiss, unseen count | FR-10.4, FR-10.5 |
| Presence history per device | FR-9.5 |
| Live updates over server-sent events | FR-11.1 to FR-11.7 |
| Daily digest | FR-12.1 to FR-12.3 |
| Health score with v1's weights | FR-12.4 to FR-12.8 |
| 90-day event retention | section 5 |

### 2.4 Deliberately dropped

- Duplicate events handlers and the ambiguous route ordering (replaced by FR-10.10).
- Client polling loops for data that has events (the UI keeps only a slow consistency refresh; see the [Dashboard UI PRD](PRD-dashboard-ui-v1.md)).
- The health score's "fun facts" (open question 2).
- Deleting dismissed alerts the next night; closed alerts are kept for the retention period so history and recurrence work.

## 3. Requirements

### 3.1 Event model (FR-9)

- **FR-9.1** An event has: a sequence number (strictly increasing across all events), a unique ID, a time, a category, a type, a subject (kind and ID: device, integration, mesh node, control action, detector, system), a severity (info, notice, warning, critical), a one-line summary, structured evidence, the producing source, and correlation keys (presence cycle number, control action ID) where they apply. *Acceptance:* a schema test validates every event type the fakes produce.
- **FR-9.2** Categories and representative types:

  | Category | Types |
  |---|---|
  | presence | device discovered, device joined, device left, device state unknown, IP changed, randomized MAC observed, monitor away, monitor home, presence mode changed |
  | integration | integration degraded, integration failed, integration recovered, login blocked by budget or lockout guard, circuit opened, circuit closed |
  | control | control requested, control verified, control unverified, control failed |
  | detector | finding raised, finding cleared |
  | alert | alert opened, alert state changed |
  | data | registry changed, speed test completed, name sync checked, digest produced, health score updated, cycle completed |
  | system | service started, service stopping, backup completed, backup failed, database check failed |

  The spec owns the exact type names. *Acceptance:* each type in the table has at least one fake-driven test that produces it.
- **FR-9.3** Events are written through the single writer and published only after they are committed, so the live stream and the stored history never disagree. *Acceptance:* a test that fails the commit sees no published event.
- **FR-9.4** Event summaries and evidence pass the redaction layer; no secret, token, cookie or session fragment can appear in an event. *Acceptance:* the canary test (NFR-2) runs over every event produced by the full fake suite and finds no canary.
- **FR-9.5** I can list events by time range, category, type, subject, severity and group, and see a device's presence history as a timeline for 1, 7 or 30 days. *Acceptance:* a filtered query over the fixture returns exactly the expected events; the 7-day timeline matches the scripted presence sequence.
- **FR-9.6** Presence events carry the evidence from the [presence PRD](PRD-presence-registry-v1.md) (source, evidence grade, cycle number) and keep its `resync` mark. *Acceptance:* a "device left" event from the router fake shows the neighbor state and cycle number that caused it.

### 3.2 Alerts (FR-10)

- **FR-10.1** Alert types (the spec's names), each with a dedup key, default severity, auto-resolve condition and default notification setting. This table lists every alert type the spec defines:

  | Alert type | Dedup key | Severity | Auto-resolves when | Notify by default |
  |---|---|---|---|---|
  | `new_device` | device | info | I name it, mark it known, merge it or forget it | on |
  | `device_offline` | device | warning | the device is present again | off |
  | `integration_failure` | integration | warning (critical for the router) | the integration is healthy for the recovery hold time | on |
  | `integration_auth_locked` (login blocked: lockout guard or repeated authentication failures) | integration | critical | never automatically; I reset the integration ([platform PRD](PRD-platform-v1.md) FR-31.5) or replace its credential | on |
  | `host_key_mismatch` (security alert, [cellular PRD](PRD-cellular-v1.md) FR-17.6) | router | critical | never automatically; I re-pin the host key | on |
  | `finding` (detector finding) | detector and subject | from the finding | the detector clears the finding | off |
  | `control_unverified` | control action | warning | a later read-back confirms the change | off |
  | `control_failed` | control action | warning | never automatically; I dismiss it | off |
  | `sync_drift` (new name drift between HomeSentinel and Deco, [name sync PRD](PRD-alexa-smart-home-v1.md) FR-22.19) | sync target | info | the target has no open drift item | off |
  | `action_request_pending` (an MCP request awaits my approval) | control action | notice | I approve or reject it, or it expires | off |
  | `pin_lockout` | PIN | warning | the lockout window ends | off |
  | `header_spoof` (identity headers on the local listener) | listener | warning | 1 hour with no spoofed header | off |
  | `funnel_detected` | service | critical | the Funnel is no longer configured | off |
  | system problems: `backup_failed`, `restore_drill_failed`, `audit_chain_broken`, `job_failed`, `keychain_access_failed` | problem kind | critical (warning for `job_failed`) | the next success of the failed job or check; `audit_chain_broken` never automatically | off |

  *Acceptance:* each row has a fake-driven test that opens and, where applicable, auto-resolves the alert.
- **FR-10.2** Device offline alerts apply only to devices or groups I mark as watched, with a threshold per device or group (default 15 minutes when enabled; a device setting overrides its groups). The alert opens when a watched device has been absent longer than its threshold; unknown and away never count as absent. *Acceptance:* a watched device absent for 14 minutes has no alert; at 15 minutes it has one; an unknown device never gets one.
- **FR-10.3** The lifecycle states are the spec's: `open`, `acknowledged`, `snoozed`, `dismissed` and `resolved`. Active states are open, acknowledged and snoozed; closed states are dismissed and resolved. "Seen" is a flag (the alert has a seen time), not a state.

  | From | To | Trigger |
  |---|---|---|
  | (none) | open | condition starts |
  | open, not seen | open, seen | the alert is shown to me in the alert list or detail, or I mark all seen |
  | open | acknowledged | I acknowledge it (I know; the condition may continue); this also marks it seen |
  | open, acknowledged | snoozed | I snooze it for 1 hour, 8 hours, 24 hours, 7 days or until a time |
  | snoozed | open | the snooze ends and the condition is still active |
  | any active | resolved | the auto-resolve condition holds (a snoozed alert can resolve during its snooze) |
  | any active | dismissed | I dismiss it |
  | dismissed, resolved | open | the same dedup key recurs within the reopen window (default 1 hour); the occurrence count increases and the seen flag is cleared |
  | dismissed, resolved | open | I reopen it |

  *Acceptance:* a table-driven test drives every row and checks the state, the actor and the time recorded for each transition.
- **FR-10.4** Each transition records the actor (me through UI, me through CLI, an agent through an approved request, or the system) and time. *Acceptance:* the alert history lists each transition with its actor.
- **FR-10.5** The unseen count is the number of active alerts that have not been seen; it is the same in the UI badge, the CLI status and the MCP status. *Acceptance:* the three report the same number for the fixture.
- **FR-10.6** Dedup: while an alert with a given key is active, a recurrence updates that alert (last occurrence time, occurrence count, latest evidence) instead of opening another. *Acceptance:* ten integration failure signals for one integration produce one active alert with count 10.
- **FR-10.7** Flapping suppression uses one definition of flapping: the [insights PRD](PRD-insights-v1.md) flapping detector (D5, FR-25.14) owns it. While a device has an active flapping finding, its presence events are still recorded but marked suppressed, and it gets no device offline alert and no notification. Suppression ends when the finding clears. The finding itself reaches me as a `finding` alert, so no separate flapping alert type exists here. *Acceptance:* a scripted 8-transition sequence in 20 minutes yields 8 recorded events, those after the flapping finding opens are marked suppressed, the device shows the active flapping finding, and no offline alert or notification is raised while the finding is active.
- **FR-10.8** Integration hysteresis: an `integration_failure` alert opens after 5 minutes of continuous failure (`integration_auth_locked` and `host_key_mismatch` open immediately) and auto-resolves after 5 minutes of continuous health (both configurable). *Acceptance:* a fake that fails for 4 minutes opens no alert; one that fails for 6 minutes and then recovers resolves 5 minutes after recovery.
- **FR-10.9** Presence transitions marked `resync` (return from away) open no alerts except new device. *Acceptance:* returning from away with three devices now absent opens no offline alerts.
- **FR-10.10** Interface correctness: no two handlers serve the same method and path; a literal path segment never competes with a parameter at the same position without a test proving the literal wins; and a contract test calls every alert and event read the UI, CLI and MCP use and asserts it returns the intended resource type (not a 404, not another resource). *Acceptance:* a route table check fails the build on a duplicate or an untested overlap; the contract test covers 100 percent of the alert and event calls found in the UI's API client.

### 3.3 Live updates (FR-11)

- **FR-11.1** One server-sent event stream carries every committed event to authenticated clients (overlay identity for the UI, local token for the CLI, as defined in the [platform PRD](PRD-platform-v1.md)). *Acceptance:* an unauthenticated request to the stream is refused.
- **FR-11.2** Each message carries its event's sequence number as the SSE event ID. Heartbeat comments every 15 seconds carry no ID. *Acceptance:* a captured stream shows an ID on every data message and on no heartbeat.
- **FR-11.3** The server enqueues each event exactly once per subscriber. *Acceptance:* with one subscriber and 1,000 events, the subscriber receives exactly 1,000 messages (a duplicate enqueue fails this test).
- **FR-11.4** Resume: a client that reconnects with the last sequence it applied receives every later event in order, from storage, before live events. The replay window is the last 24 hours or 10,000 events, whichever is larger. *Acceptance:* a client disconnected for 2 minutes during 200 events receives all 200 in order after reconnecting, with no gaps and no repeats.
- **FR-11.5** If the requested sequence is outside the replay window, the server sends a single `stream.reset` message with the current sequence; the client refetches its views and continues from there. *Acceptance:* a client resuming from a sequence 2 days old receives `stream.reset` and no replay.
- **FR-11.6** Clients apply an event only if its sequence is greater than the last one they applied, so a duplicate can never be applied twice. Together with FR-11.3 and FR-11.4 this gives exactly-once application. *Acceptance:* in a test with 20 forced disconnects across 5,000 events, the client applies each sequence exactly once and in order.
- **FR-11.7** A slow subscriber never blocks others or the writer. If a subscriber's buffer fills, the server closes that connection without `stream.reset`; the client reconnects with its last sequence and replays from storage. Events are never dropped silently. *Acceptance:* a stalled subscriber is disconnected while a second subscriber keeps receiving within 1 second per event; the stalled one resumes with no gap.
- **FR-11.8** Delivery latency from commit to receipt on a connected local client is under 1 second at the 95th percentile. *Acceptance:* timed test over 1,000 events.

### 3.4 Digest and health score (FR-12)

- **FR-12.1** A daily digest is produced at 07:00 local time (configurable) covering the previous 24 hours, and I can also ask for a digest of "today so far". *Acceptance:* with a fake clock, the digest is produced once at 07:00 and covers exactly the prior 24 hours.
- **FR-12.2** The digest contains: new devices; watched devices that left and did not return; alerts opened, resolved and still open by type; integration availability per integration (percent of time healthy); speed test count, median and minimum download and upload, and failures; open name sync drift per target; detector findings; the health score with its change from the previous day; and, if a local model is configured, its plain-language summary from the [insights PRD](PRD-insights-v1.md). Each section says "none" when empty. *Acceptance:* the digest for the fixture day matches a golden file section by section.
- **FR-12.3** Digests are stored and listable by date, and are available through the UI, CLI and MCP. *Acceptance:* the stored digest for a date is identical in all three.
- **FR-12.4** The health score is 0 to 100 and keeps v1's weights. Each component yields a fraction from 0 to 1 and is multiplied by its weight:

  | Component | Weight | Fraction |
  |---|---|---|
  | Devices | 30 | expected devices present now divided by expected devices. Expected devices are the watched devices; if none are watched, devices present in at least 90 percent of presence cycles over the previous 7 days |
  | Speed | 25 | `min(1, median download of successful tests over the last 24 hours / baseline)`; baseline default 100 Mbps, configurable; failed tests are left out of the median and count toward Uptime |
  | Signal | 15 | latest hourly mean RSRP mapped linearly from -110 dBm (0) to -80 dBm (1), clamped; both bounds configurable |
  | Uptime | 15 | `min(1, hours since the last internet outage / 168)`; an outage is the gateway reporting its cellular link down, or every speed test failing, for 2 minutes or more |
  | Stability | 15 | mean of (a) time-weighted fraction of enabled integrations healthy over the last 24 hours and (b) `1 - min(1, unsuppressed presence flaps of expected devices in the last 24 hours / 20)` |

  *Acceptance:* a golden test computes the score for three fixture days and matches hand-calculated values to one decimal.
- **FR-12.5** A component with no data in its window is excluded and the score is rescaled over the remaining weights: `score = 100 * sum(weight * fraction) / sum(weight of available components)`. If less than 50 of the 100 weight points are available, the score shows "insufficient data" instead of a number. *Acceptance:* with no speed tests, the score is rescaled over 75 points and names Speed as excluded; with only Devices and Signal available (45 points), it shows "insufficient data".
- **FR-12.6** Bands: 90 to 100 good, 70 to under 90 fair, under 70 poor. *Acceptance:* boundary values 69.9, 70.0, 89.9 and 90.0 map to the right bands.
- **FR-12.7** The score is recomputed hourly and on demand, and every result can be explained: each component's fraction, inputs, weight, contribution and whether it was excluded. *Acceptance:* the explanation's contributions sum to the score.
- **FR-12.8** The formula, weights and thresholds are documented in a reference page generated from the code (`docs/reference/health-score.md`); a test fails if they drift. *Acceptance:* the docs-truth check regenerates the page and fails if the committed copy differs from the configured defaults.

### 3.5 Notifications (FR-13)

- **FR-13.1** Notifications are posted to Notification Center on the host Mac. Other channels are later work. *Acceptance:* with the notifier fake, a qualifying alert produces one local notification request.
- **FR-13.2** Notifications are configured per alert type (on or off) and by minimum severity. Every type is off unless I turn it on, except the shipped defaults from the parent PRD's open decision 6: `new_device`, `integration_failure`, `integration_auth_locked` and `host_key_mismatch` are on. *Acceptance:* a fresh install notifies for a new device, a failed integration, a locked integration and a host key mismatch, and for nothing else.
- **FR-13.3** A notification is sent when an alert opens, when it reopens through a recurrence within the reopen window, and when a snooze ends with the condition active. It is not sent when an alert is marked seen, acknowledged or snoozed, for suppressed or `resync` alerts, or for recurrences that dedup into an active alert. *Acceptance:* the lifecycle test counts notifications per transition and matches this rule.
- **FR-13.4** At most 6 notifications per hour (configurable); beyond that, one summary notification says how many were held, and the rest appear only in the UI. Optional quiet hours hold notifications until they end (default: no quiet hours). *Acceptance:* 20 qualifying alerts in 10 minutes produce 6 notifications plus 1 summary.
- **FR-13.5** Notification text has the alert type, the subject's display name and the summary, with no secret, MAC address or IP address. (The macOS notification path cannot open the dashboard on click, so no click action is promised.) *Acceptance:* the notifier fake's captured text contains no MAC or IP pattern and no canary.
- **FR-13.6** If the Mac refuses notifications (permission off), the failure is shown in system health and the alerts stay in the UI. *Acceptance:* with the notifier fake refusing, system health shows "notifications blocked".

### 3.6 Observability (NFR-6)

- **NFR-6.10** The shared status (the same for UI and CLI) includes: open alerts by severity, the unseen count, the last event sequence, events in the last hour, connected stream subscribers, replays and resyncs in the last hour, and notification failures. *Acceptance:* the CLI status JSON and the UI status panel show identical values for the fixture.
- **NFR-6.11** Every integration health change is an event and updates the per-integration health and last-success time in the status. *Acceptance:* a fake that fails then recovers produces "failed" then "recovered" events and the status shows the new last-success time.
- **NFR-6.12** Every alert transition, stream connect, disconnect, replay and resync is logged as a structured line with IDs and no secrets. *Acceptance:* the log capture for the lifecycle test contains one line per transition and passes the canary check.
- **NFR-6.13** The digest and the hourly score job record their run time, duration and result; a failed run opens a `job_failed` alert. *Acceptance:* a digest job that throws opens one `job_failed` alert and logs the failure.

## 4. Controls and safety

Classes follow the [platform PRD](PRD-platform-v1.md). All writes are audited.

| Action | Class | Confirmation |
|---|---|---|
| list events, alerts, digests; explain health score | read | none |
| mark seen, acknowledge, snooze | safe write | none |
| dismiss one alert | safe write | none; undo offered for 10 seconds |
| dismiss or mark seen in bulk | safe write | dialog stating the count |
| resume an integration after a login block | safe write | the platform's reset action ([platform PRD](PRD-platform-v1.md) FR-31.5); this PRD defines no separate one |
| change watched devices, thresholds, notification settings, digest time, score baseline | safe write | none |

Agents acting through MCP can read everything here; in v2.0 MCP has read tools only for alerts and cannot change alert state. No action here is `disruptive` or `security`.

## 5. Data kept and retention

| Data | Default retention |
|---|---|
| Presence, integration, control, detector, alert and system events | 2 years (v1 kept 90 days) |
| Data events (registry changed, speed test completed, name sync checked, cycle completed) | 7 days |
| Active alerts | while active |
| Closed alerts with their transition history | 2 years |
| Digests | 400 days |
| Hourly health scores with their explanations | 400 days |
| Notification log (what was sent or held, never the text of secrets) | 30 days |

All values are configurable through the platform's retention settings (FR-34). The stream's replay window (FR-11.4) is always shorter than event retention. The audit log is kept by the platform PRD, not here.

## 6. Interfaces

- **UI.** Alerts and Events page (alert list with state filters and lifecycle actions, event log with filters, notification settings); unseen badge in the navigation on every page; Overview cards for the digest, health score with explanation and open alerts; device timeline on Device detail. See the [Dashboard UI PRD](PRD-dashboard-ui-v1.md).
- **CLI.** `hs` commands with `--json` to list and filter alerts and events, change alert state, follow the live stream with resume (the CLI keeps its last sequence), show or produce a digest, and show or explain the health score. Exact syntax is in the spec.
- **MCP.** Read tools for alerts, events, digests and the health score explanation. No alert state changes through MCP in v2.0.
- **Events in.** Presence changes, integration health, control results, detector findings, job results.
- **Events out.** The live stream for the UI and CLI.

## 7. Migration notes

The [migration PRD](PRD-migration-v1.md) importer carries the following from the snapshot. This component needs no credentials.

| v1 source | v2 destination |
|---|---|
| `device_events`, type `new_device` | device discovered |
| type `disconnected` or `offline` | device left |
| type `connected` or `online` | device joined |
| `description`, `metadata` | summary and evidence, marked `imported`; the original type is kept in the evidence |
| `device_alerts`, `alert_type` `new_device`, `device_offline` and `device_reconnected` | new device, device offline, imported as history; `device_reconnected` becomes an info event, not an alert |
| `dismissed = 1` | dismissed, at `dismissed_at` |
| not dismissed | resolved, as history (never open), with the seen flag kept |

- Imported alerts are history: none arrives open, so undismissed v1 offline alerts do not become open alerts in v2. v2's own rules raise any alert that applies now (for example for a watched device that is absent). Imported alerts never trigger notifications.
- Imported events are flagged `imported` and are never published or replayed on the live stream (v2 writes its own events from M1, before the M2 import, so imported events cannot rely on lower sequence numbers).
- v1 digests and health scores are computed on request. v2 does not import scores; because v1's component formulas are not documented, v2 scores are not expected to equal v1 scores, and the parity check compares only that both are produced daily.
- During the parallel run, v2 sends notifications under its defaults (v1 sends none, so nothing is duplicated).

## 8. Out of scope

- Notification channels other than macOS local notifications (for example email, a phone push service or chat).
- Alert routing rules, escalation or on-call schedules.
- User-defined alert rules beyond watched devices, thresholds and per-type settings; detector rules belong to the [insights PRD](PRD-insights-v1.md).
- Sending events to external log or metrics systems.

## 9. Open questions

1. Should system problems (backup failed, database check failed) notify by default? The parent's default limits notifications to new devices, integration failures and a router host key mismatch; I lean toward adding system problems.
2. Keep v1's health score "fun facts"? Default: dropped.
3. Should a new randomized MAC with a merge suggestion still open a new device alert, or only show the suggestion? Default: open the alert with the suggestion attached; merging resolves it.
4. Is 07:00 the right digest time, and should the digest also be posted as a notification? Default: 07:00, no notification.
5. Should open `warning` or `critical` detector findings lower the health score (the [insights PRD](PRD-insights-v1.md) leans yes)? Default for v2.0: no; the formula in FR-12.4 stays as stated so it remains comparable over time.

## 10. Acceptance tests

The MCP server arrives in milestone M5 (spec work unit M5-03). Requirements and tests here that name MCP (for example FR-10.5, FR-12.3 and AT-EVT-29) are proven through the UI, the CLI and the API with the MCP token at their own milestone, and over the MCP server itself at the M5 gate ([test plan](../../test-plan/TEST-PLAN-v1.md) section 1.2).

- **AT-EVT-01** Given every event type in FR-9.2, when the fakes produce it, then it validates against the event schema.
- **AT-EVT-02** Given a commit that fails, when an event is written, then nothing is published on the stream.
- **AT-EVT-03** Given the full fake suite with planted canaries, when all events are collected, then no canary appears.
- **AT-EVT-04** Given a watched device with a 15-minute threshold, when it is absent for 14 then 15 minutes, then no alert then one device offline alert.
- **AT-EVT-05** Given an unknown or away device, when its threshold passes, then no offline alert opens.
- **AT-EVT-06** Given every row of the lifecycle table, when driven, then the resulting state and the recorded actor match.
- **AT-EVT-07** Given ten failures of one integration, when processed, then one open alert with count 10 exists.
- **AT-EVT-08** Given 8 presence transitions in 20 minutes, when processed, then 8 events exist, those after the flapping finding (D5) opens are marked suppressed, and no offline alert or notification is raised while the finding is active.
- **AT-EVT-09** Given an integration failing 4 minutes, when processed, then no alert; failing 6 minutes then recovering, then the alert resolves 5 minutes after recovery.
- **AT-EVT-10** Given a return from away with three devices absent, when the resync cycle runs, then no offline alerts open.
- **AT-EVT-11** Given a dismissed alert, when its key recurs within an hour, then the same alert returns to `open`, not seen, with count incremented.
- **AT-EVT-12** Given the route table, when checked, then no duplicate method and path exists and every literal or parameter overlap has a passing precedence test.
- **AT-EVT-13** Given the UI's API client, when the contract test runs, then every alert and event call returns its intended resource type.
- **AT-EVT-14** Given an unauthenticated client, when it opens the stream, then it is refused.
- **AT-EVT-15** Given one subscriber and 1,000 events, when delivered, then exactly 1,000 messages arrive, each with an ID.
- **AT-EVT-16** Given a client disconnected for 200 events, when it reconnects with its last sequence, then it receives the 200 in order with no gap or repeat.
- **AT-EVT-17** Given a resume sequence outside the replay window, when the client reconnects, then it gets one `stream.reset` message and no replay.
- **AT-EVT-18** Given 20 forced disconnects across 5,000 events, when the client finishes, then each sequence was applied exactly once, in order.
- **AT-EVT-19** Given one stalled subscriber, when events flow, then the other subscriber still receives each within 1 second and the stalled one later resumes with no gap.
- **AT-EVT-20** Given 1,000 events, when timed, then commit-to-receipt latency is under 1 second at the 95th percentile.
- **AT-EVT-21** Given a fake clock at 07:00, when the digest job runs, then one digest covering the prior 24 hours matches the golden file.
- **AT-EVT-22** Given three fixture days, when the health score is computed, then it matches the hand-calculated values and the explanation's contributions sum to the score.
- **AT-EVT-23** Given no speed tests, when the score is computed, then it is rescaled over 75 points; given only 45 points available, then it shows "insufficient data".
- **AT-EVT-24** Given scores of 69.9, 70.0, 89.9 and 90.0, when banded, then they are poor, fair, fair and good.
- **AT-EVT-25** Given a fresh install, when a new device appears, an integration fails, an integration locks and the router host key changes, then four notifications are sent, and none for other alert types.
- **AT-EVT-26** Given 20 qualifying alerts in 10 minutes, when notified, then 6 notifications plus 1 summary are sent.
- **AT-EVT-27** Given a captured notification, when inspected, then it contains no MAC, IP or canary.
- **AT-EVT-28** Given notifications refused by the Mac, when an alert opens, then system health shows "notifications blocked" and the alert is in the UI.
- **AT-EVT-29** Given the fixture, when CLI status, UI status and MCP status are read, then the unseen count and open counts are identical.
- **AT-EVT-30** Given the v1 snapshot, when imported, then the event count matches the snapshot's, the alert count matches it less the `device_reconnected` rows (imported as events), states follow the mapping table with zero imported alerts open, imported events are flagged `imported` and never appear on the stream, and no notification is sent.
