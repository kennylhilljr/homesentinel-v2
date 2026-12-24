# HomeSentinel v2 Component PRD: Insights (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Events, alerts and digest](PRD-events-alerts-v1.md), [Cellular](PRD-cellular-v1.md), [Presence and device registry](PRD-presence-registry-v1.md), [Mesh Wi-Fi (Deco)](PRD-mesh-wifi-v1.md), [Dashboard UI](PRD-dashboard-ui-v1.md), [Platform](PRD-platform-v1.md), [Migration from v1](PRD-migration-v1.md), [Name sync](PRD-alexa-smart-home-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-25, FR-26; FR-12 where it overlaps (the events PRD owns the daily digest and the health score) |

**Scope change 1 (2026-10-18).** The booster detector D3 (FR-25.12) is removed; its ID is reserved and the other detector IDs keep their numbers (D1, D2, D4 to D7). **Scope change 2 (2026-12-24)** brings HiBoost back as an optional read-only integration, but without a detector: no detector reads booster data (cellular FR-20.22).

## 1. Purpose

I want HomeSentinel to tell me when something in my network changed for the worse, with the evidence, so I do not have to dig through charts. That is two layers:

1. **Detectors.** Deterministic rules with stated thresholds that run over the data the other components collect and produce **findings**: a claim, the rule that fired, and the evidence. Same input, same output. Detectors are the source of truth.
2. **Explanations (optional).** A local model (Ollama on this Mac) explains a finding in plain language and writes a weekly summary. It only explains; it never detects, decides or acts. It is off by default, never a cloud model by default, and when it is off or fails I still get deterministic text.

Ownership with the [events PRD](PRD-events-alerts-v1.md): this component owns detectors, findings, model explanations and the weekly summary. The events PRD owns alerts (FR-10), the daily digest and the network health score (FR-12). Findings are handed to the events component, which decides whether a finding becomes an alert and how the digest and score use it.

## 2. v1 today

### 2.1 What v1 calls "AI insights"

v1's "AI insights" are rule-based statistics with no machine learning or language model. After each speed test, v1 computes a trend over the last 10 tests, peak and off-peak hours, anomalies and recommendations, and stores them with a confidence value and an expiry (table `speed_insights`). The dashboard's insights panel shows them next to the daily digest and the health score. The rows can be regenerated.

They are useful, and the label is wrong. v2 keeps the useful parts as explicit detectors and stops calling statistics "AI".

| Capability | v1 status |
|---|---|
| Speed trend, peak and off-peak hours, anomalies, recommendations | working, rule-based, speed only |
| Insight storage with confidence and expiry | working |
| Daily digest and health score | working (owned by the events PRD in v2) |
| Signal, presence or integration anomaly detection | none |
| Any language model | none |

### 2.2 Parity list (must carry)

1. Speed trend over recent tests becomes the speed regression detector (D1).
2. Speed anomalies become D1 findings with evidence.
3. Peak and off-peak hours move to the hourly profiles of the [Cellular PRD](PRD-cellular-v1.md) (FR-19.8).
4. An insights view on the dashboard (now: active findings, explanations and the weekly summary).

### 2.3 Deliberately dropped

| v1 behavior | Why dropped |
|---|---|
| The "AI" label on statistics | dishonest; model-written text is labelled as such, and only model-written text |
| Generic recommendations not tied to evidence | replaced by findings with evidence and a fixed "what to check" line per detector |
| A per-insight "confidence" number with no stated meaning | replaced by stated thresholds and evidence |
| Regenerating insights after every speed test only | detectors run on every relevant data arrival plus a sweep |
| Importing v1 insight rows | different semantics; findings are backfilled from imported history instead (FR-25.18) |

## 3. Requirements

### 3.1 Findings and the detector framework (FR-25)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-25.1 | A finding records: detector ID and version, subject (device, band, integration or the uplink), severity (`info`, `warning`, `critical`), window evaluated, the rule as text with the thresholds actually used, evidence (values and references to the underlying records), opened time, last confirmed time, and state (the spec's `active` or `cleared`). | Every finding produced by the golden set has all fields populated. |
| FR-25.2 | Detectors are deterministic: the same inputs and settings always produce the same findings. They do not use wall-clock time except through an injected clock. | Running each detector twice on the same fixture yields identical findings. |
| FR-25.3 | Deduplicate: while a finding for the same detector and subject is active, new evidence updates it instead of creating a second one. | A condition holding for 6 hours produces one finding with an updated last confirmed time. |
| FR-25.4 | A finding clears when its clear rule holds (stated per detector), and a cleared finding cannot reopen within its cooldown (default 1 hour); after the cooldown a new finding is created. | A condition that clears and returns within 30 minutes reopens nothing; after 2 hours it creates a new finding. |
| FR-25.5 | Detectors run when their inputs arrive (after a speed test, a radio sample, a presence cycle or an integration health change) and in a sweep every 5 minutes. A detector run never blocks the database writer (ADR 0006). | A detector run on the full fixture (500 devices, 14 days of history) completes in under 2 seconds and submits one write batch. |
| FR-25.6 | Suppress detectors whose inputs are not trustworthy: presence detectors pause while the app reports "away" (FR-8) or the gateway adapter is unhealthy; speed and signal detectors pause while the gateway adapter is unhealthy. The integration error detector (D6) covers those gaps. | With the gateway adapter unhealthy, D1, D2, D4, D5 and D7 produce no new findings. |
| FR-25.7 | Every threshold is configuration with the default stated below, validated at startup; each detector can be disabled. The finding records the thresholds in force. | Changing a threshold changes the next finding's recorded rule text. |
| FR-25.8 | Each finding includes a deterministic explanation: a fixed template per detector filled from the evidence, plus one "what to check" line. | Every golden finding renders a template text with no empty placeholders. |
| FR-25.9 | Findings are handed to the events component, which decides alerting (FR-10), digest inclusion and health score effects (FR-12). This component does not raise alerts itself. | A new finding produces one hand-off event and no direct alert. |

### 3.2 Detectors (FR-25)

All windows and thresholds are defaults. "Baseline" excludes the window being evaluated.

| ID | Detector | Rule (fires when) | Clears when | Severity | Evidence |
|---|---|---|---|---|---|
| FR-25.10 (D1) | Speed regression | Over the last 6 successful tests (at least 4 required), median download is below 70 percent of the baseline median, where the baseline is the 14-day median for the same 3-hour time-of-day bucket (or the 14-day overall median if that bucket has fewer than 10 tests). Upload is evaluated the same way separately. Also fires when 3 or more of the last 6 tests failed. | the last 4 successful tests have a median at or above 85 percent of baseline, and failures are under 2 of the last 6 | `warning`; `critical` when below 40 percent of baseline or 5 of 6 failed | test IDs, current and baseline medians, ratio, radio snapshots of the tests |
| FR-25.11 (D2) | Signal degradation | Any of, sustained for 30 minutes: the 30-minute median RSRP is at least 6 dB below its 7-day median; the 30-minute median SINR is at least 5 dB below its 7-day median; the CA count is below its 7-day mode; the serving band differs from the 7-day modal band. At least 6 radio samples in the window and 3 days of baseline are required. | all fired conditions are back within half their thresholds (3 dB, 2.5 dB) or back to the mode for 30 minutes | `warning`; `critical` when RSRP is below -115 dBm or SINR below 0 dB (configurable absolute floors) | sample references, current and baseline values, band and cell changes in the window |
| FR-25.12 (D3) | Removed in scope change 1; id reserved. | none | none | none | none |
| FR-25.13 (D4) | New-device burst | 3 or more new devices (first ever seen) within 30 minutes, or 8 or more within 24 hours. Randomized MACs (FR-3) are counted and reported separately. | no new device for 2 hours | `warning` | the new device records, vendors, randomized flags, times |
| FR-25.14 (D5) | Flapping device | One device has 6 or more joined or left transitions within 60 minutes. Devices I flag as `roams` ([presence FR-4.7](PRD-presence-registry-v1.md)) are excluded. The [events PRD](PRD-events-alerts-v1.md) (FR-10.7) suppresses offline alerts while this finding is active. | fewer than 2 transitions in 60 minutes | `info`; `warning` for a device I flag `always_on` | presence event references, counts, the mesh node of each join when known |
| FR-25.15 (D6) | Integration error spike | For one adapter: at least 5 errors within 15 minutes **and** at least 3 times its 7-day average for a 15-minute window; or its breaker opens; or it reports an authentication or API-changed state. | no errors for 30 minutes and breaker closed | `warning`; `critical` for authentication, lockout or host key states | adapter, error counts and classes (redacted), breaker state, last success |
| FR-25.16 (D7) | Unusual absence of an always-on device | A device that is always-on (flagged `always_on` by me on its device record, presence FR-4.7, or present at least 98 percent of the last 14 days with no absence longer than 30 minutes) has been absent for more than 30 minutes or 3 times its longest absence in the last 14 days, whichever is longer. Devices that are watched for offline alerts in the events PRD (FR-10.2) are excluded, so they are not alerted twice. | the device is present again | `warning` | last seen, presence ratio, longest previous absence, last node and IP |

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-25.17 | Each detector has golden fixtures with at least one positive case, one negative case and one case on each threshold boundary. | The golden suite contains these cases for D1, D2 and D4 to D7 and passes in CI. |
| FR-25.18 | When the detectors first run (milestone M5), they run once over the last 30 days of the history imported from v1, and the findings are flagged `backfilled` and are not handed to alerting. The backfill runs once. | A post-import run creates backfilled findings and zero alerts. |

### 3.3 Optional local model layer (FR-26)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-26.1 | The model layer is off by default. It turns on only when I configure a model name and the endpoint health check passes. | With no model configured, no request leaves the process toward any model endpoint. |
| FR-26.2 | The endpoint is Ollama on loopback (default `http://127.0.0.1:11434`, configurable). A non-loopback endpoint is always rejected; v2.0 has no remote model endpoint and ships no cloud model provider (section 8). | A settings file with a non-loopback endpoint fails validation. |
| FR-26.3 | Model sizing: a 27B-class model is the target when the host has enough memory; smaller models are acceptable. The model name is configuration and is recorded on every output. | Every model output records the model name and version reported by Ollama. |
| FR-26.4 | The model only explains findings and writes the weekly summary. It has no tools, cannot trigger actions, cannot create or change findings, and its output never feeds back into detectors or the health score. | An import-graph test shows that the model-text module is not imported by the detector modules or the control-action module (module names in the spec). |
| FR-26.5 | Inputs are minimized: the prompt contains only the finding (or the weekly facts), the rule text, the evidence values needed, and friendly names. | The prompt for each golden finding contains only allowlisted fields. |
| FR-26.6 | Inputs are redacted: no secrets (NFR-2 canaries), no MAC addresses (replaced by friendly names or stable tokens such as `device-17`), no public IP, no cell ID, ARFCN, PCI, MCC or MNC, and no hostnames that are not also my friendly names. | With planted canaries and real-looking identifiers in the evidence, none appears in any prompt. |
| FR-26.7 | Every model output is labelled "model-written" with the model name and time, and is shown next to the exact input it received (viewable) and the deterministic text. | The UI and CLI responses for an explanation include the label, the input and the template text. |
| FR-26.8 | A guard checks each output before it is shown: every number in the output must appear in the input (allowing rounding), every device or band named must be in the input, and length must be within a limit (default 120 words for an explanation, 400 for the weekly summary). An output that fails is discarded and the deterministic text is shown with a note. | A fake model output containing an invented number is discarded. |
| FR-26.9 | Timeouts: 60 seconds per explanation, 5 minutes for the weekly summary; one model request at a time; model work runs at low priority and never delays detectors or polling. On timeout or error, the deterministic text is used and the model health shows the error. | A fake model that hangs yields the template text after 60 seconds and a health error. |
| FR-26.10 | Explanations are generated on demand, and automatically for new `warning` and `critical` findings when enabled (default: on demand only). Each explanation is cached against the finding's evidence version. | Asking twice for the same unchanged finding makes one model request. |
| FR-26.11 | Weekly summary: every week (default Sunday 18:00 local, configurable), a deterministic weekly facts record is built first: findings opened and cleared by detector, speed medians and change versus the prior week, signal medians and change, new devices, open name sync drift per target, integration uptime per adapter. The model, when on, writes prose from those facts only. When off or failing, a deterministic rendering of the facts is the summary. | With the model off, the weekly summary exists and contains every facts field. |
| FR-26.12 | Model outputs stored in the database are treated as untrusted text: rendered as plain text, never as HTML, and never executed or used as instructions by the MCP server. | An output containing markup renders as literal text. |

### 3.4 Evaluation (FR-26)

| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR-26.13 | A golden set of at least 20 findings (covering D1, D2 and D4 to D7 and both severities) and at least 3 weekly facts records, stored as sanitized fixtures. | The fixture set exists and passes the redaction check. |
| FR-26.14 | A rubric scores each output: (a) factual consistency (only facts from the input; automatic via FR-26.8), (b) states what fired and why, citing the rule, (c) gives the "what to check" step, (d) no speculation presented as fact, (e) within length, (f) no redacted identifier or canary (automatic). Items b to d are scored by me on a short form; items a, e and f are automatic. | The evaluation command produces a per-output score sheet with automatic items filled in. |
| FR-26.15 | A model or prompt change is accepted only if every output passes the automatic items and at least 90 percent pass the manual items. | The evaluation report shows pass or fail against these thresholds. |
| FR-26.16 | CI uses a fake model and runs only the automatic checks; the real-model evaluation is a local command run on the Mac when the model or prompt changes. | CI completes with no model endpoint available. |

## 4. Controls and safety

This component changes no device or network setting.

| Action | Class | Confirmation rule |
|---|---|---|
| Read findings, explanations and weekly summaries | `read` | none |
| Request an explanation, regenerate the weekly summary | `read` (local compute only) | none |
| Change detector thresholds or disable a detector | `safe write` | one explicit confirmation; audited |
| Enable the model layer or change the model name | `safe write` | one explicit confirmation; audited |

## 5. Data kept and retention

| Data | Kept as | Retention (default, configurable) |
|---|---|---|
| Findings with evidence references | one record per finding | 2 years; evidence references may point to raw data that has been downsampled, so each finding also stores the evidence values it used |
| Deterministic explanation text | with the finding | same as the finding |
| Model explanations | text, model name, time, input payload (already redacted) | 1 year |
| Weekly facts records | one per week, stored with the weekly summary | 1 year |
| Weekly summaries (model or deterministic) | one per week | 1 year |
| Evaluation reports | files in the repository's eval output folder, not the database | kept by me |

No secrets are stored or sent anywhere by this component.

## 6. Interfaces

- **UI** (see the [Dashboard UI PRD](PRD-dashboard-ui-v1.md)): the top findings and the latest weekly summary on the Overview page; findings with evidence, deterministic text, model explanation (labelled) and the input viewer in the Findings tab of the Alerts and Events page; detector thresholds and model settings on the Integrations and Settings page. FR-36 has no separate Insights page and this PRD adds none.
- **CLI** (`hs`, JSON with `--json`): list and show findings, show evidence, request an explanation, show or regenerate the weekly summary, run detectors over a time range (dry run, no hand-off), run the model evaluation. Exact command names are in the spec.
- **MCP**: read tools for findings, evidence and weekly summaries. Model-written text is returned with its label so agents can tell it apart from facts.
- **Events** (spec names): `finding.created`, `finding.updated`, `finding.cleared` (to the [events PRD](PRD-events-alerts-v1.md)); model health changes as `integration.health_changed` for `ollama`.
- **Inputs** from other components: speed tests and radio samples ([Cellular](PRD-cellular-v1.md)), presence events and device records ([Presence](PRD-presence-registry-v1.md)), roam events ([Mesh](PRD-mesh-wifi-v1.md)), adapter health (all adapters, [Platform](PRD-platform-v1.md)).

## 7. Migration notes

- No credentials are involved; the local model needs none.
- v1's `speed_insights` rows are not imported as findings; the [migration PRD](PRD-migration-v1.md) may archive them in the import report. Detectors backfill findings from imported speed and event history instead (FR-25.18). Booster history is not an input.
- Speed peak and off-peak information is recomputed from imported speed tests by the cellular hourly profiles.
- During the parallel run, detectors run on v2's own data and imported history; their findings are handed to events but alert delivery outside the UI follows the events PRD's parallel-run rule.

## 8. Out of scope

- Machine-learned anomaly detection (models trained on my data) in v2.0.
- Any cloud model provider or remote (non-loopback) model endpoint in v2.0; adding one needs a parent PRD and ADR change.
- The model choosing or executing actions, or answering free-form questions about the network (agents use the MCP read tools for that).
- The daily digest and health score formula (events PRD).

## 9. Open questions

1. Should explanations be generated automatically for new `warning` and `critical` findings once a larger model runs locally? Default: on demand only until then.
2. Should D7's inferred always-on list be shown for me to confirm before it alerts? Default: yes, inferred devices appear as suggestions on the device page, and D7 alerts only for confirmed or flagged devices after the first 14 days. The `always_on` and `roams` flags are device record fields carried by [presence FR-4.7](PRD-presence-registry-v1.md).
3. Is the time-of-day bucket in D1 (3 hours) right for my usage? Default: yes; revisit after a month of findings.
4. Should the weekly summary also be delivered as a macOS notification? Default: no; it appears on the Overview page.
5. Closed: whether detector findings lower the health score is decided by the events PRD (no, in v2.0; events open question 5).

## 10. Acceptance tests

| ID | Test |
|---|---|
| AT-INS-01 | Given the same fixture and settings, when each detector runs twice, then the findings are identical. |
| AT-INS-02 | Given 6 tests with median download at 65 percent of the bucket baseline, when D1 runs, then one `warning` finding with test IDs and both medians is opened. |
| AT-INS-03 | Given 6 tests at 72 percent of baseline, when D1 runs, then no finding is opened. |
| AT-INS-04 | Given 3 failed tests out of the last 6, when D1 runs, then a finding is opened with the failures as evidence. |
| AT-INS-05 | Given RSRP 7 dB below its 7-day median for 30 minutes, when D2 runs, then a finding is opened; given 5 dB, none is. |
| AT-INS-06 | Given a CA count drop sustained for 30 minutes, when D2 runs, then a finding cites the CA change. |
| AT-INS-07 | Removed in scope change 1 (D3 booster overload). |
| AT-INS-08 | Removed in scope change 1 (D3 booster oscillation). |
| AT-INS-09 | Given 3 new devices within 20 minutes including 2 randomized MACs, when D4 runs, then one finding reports 3 devices with 2 randomized. |
| AT-INS-10 | Given 6 join or leave transitions within an hour for one device, when D5 runs, then one finding is opened; for a device flagged "roams", none is. |
| AT-INS-11 | Given 6 errors in 15 minutes against a 7-day average of 1, when D6 runs, then a finding is opened; an authentication failure alone opens a `critical` finding. |
| AT-INS-12 | Given a flagged always-on device absent for 45 minutes with a longest prior absence of 5 minutes, when D7 runs, then a finding is opened. |
| AT-INS-13 | Given a watched device (events FR-10.2), when it is absent, then D7 opens no finding. |
| AT-INS-14 | Given the app reports "away", when presence detectors run, then D4, D5 and D7 open no findings. |
| AT-INS-15 | Given a condition that persists for 6 hours, when detectors run repeatedly, then one finding exists with an updated last confirmed time. |
| AT-INS-16 | Given a cleared finding whose condition returns after 30 minutes, when the detector runs, then nothing reopens; after 2 hours a new finding is created. |
| AT-INS-17 | Given a new finding, when it is produced, then one hand-off event reaches the events component and this component raises no alert. |
| AT-INS-18 | Given the v1 import completes, when the backfill runs, then findings are flagged `backfilled` and no alert is raised. |
| AT-INS-19 | Given no model configured, when a finding is explained, then the deterministic text is returned and no model request is made. |
| AT-INS-20 | Given a non-loopback model endpoint, when settings load, then validation fails. |
| AT-INS-21 | Given planted canaries, MACs, a public IP and cell identity in evidence, when a prompt is built, then none of them appears in it. |
| AT-INS-22 | Given a fake model output with a number not in the input, when the guard runs, then the output is discarded and the template text is shown with a note. |
| AT-INS-23 | Given a fake model that hangs, when an explanation is requested, then the template text is returned after 60 seconds and model health shows the timeout. |
| AT-INS-24 | Given a model explanation, when it is shown in the UI, CLI or MCP, then it carries the "model-written" label, the model name and the viewable input. |
| AT-INS-25 | Given the model is off at the weekly time, when the weekly job runs, then a deterministic summary with every facts field is stored. |
| AT-INS-26 | Given a model output containing HTML markup, when it is rendered, then it shows as literal text. |
| AT-INS-27 | Given the golden set and a fake model, when the evaluation command runs in CI, then the automatic rubric items are scored and the run needs no model endpoint. |
