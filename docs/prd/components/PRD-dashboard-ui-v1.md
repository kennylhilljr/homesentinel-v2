# HomeSentinel v2 Component PRD: Dashboard UI (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18 |
| **Parent** | [HomeSentinel v2 PRD v1](../PRD-v1.md) |
| **Siblings** | [Presence and device registry](PRD-presence-registry-v1.md), [Events, alerts and digest](PRD-events-alerts-v1.md), [Mesh Wi-Fi](PRD-mesh-wifi-v1.md), [Cellular](PRD-cellular-v1.md), [Name sync](PRD-alexa-smart-home-v1.md), [Insights](PRD-insights-v1.md), [Platform](PRD-platform-v1.md), [Migration](PRD-migration-v1.md) |
| **Spec** | [Technical spec v1](../../spec/SPEC-v1.md) |
| **Parent requirements elaborated** | FR-36, FR-37; NFR-4 |

**Scope change 1 (2026-10-18).** The Booster page, the smart home controls and the home security section are removed. The Sync page is the view for name sync (parent FR-22).

**Scope change 2 (2026-12-24).** The Smart Home page is removed with Alexa, so the UI has nine pages. HiBoost, when enabled, is a section of the Cellular and Speed page and has no page of its own.

## 1. Purpose

The dashboard is where I look at HomeSentinel, at my desk or on my phone over the overlay network. It shows the state that the other components own, lets me name and organize devices, and gives me the controls those components expose, with a confirmation that matches how disruptive each control is. It must stay usable when an integration is down, tell me plainly what is missing and why, and never hide a page I cannot reach.

This PRD owns the page list, navigation, layout, live update behavior, confirmation dialogs, empty and error states, themes and UI performance. It does not own the data or the controls; each page section names the PRD that does.

## 2. v1 today

### 2.1 What works

- React 18 with Vite, plain CSS with two themes, "Deep Slate" and "Blue Steel".
- The Dashboard combines a status strip, system status, cellular and speed cards, the insights panel (digest, health score, anomaly insights) and the device table with inline editing.
- Live refresh from the `device_update` stream event plus polling tiers, paused when the tab is hidden.

### 2.2 What is missing

- **Orphaned pages.** Some pages and components are reached only by tests: device naming, event log, Deco nodes, the Wi-Fi config editor, the QoS view, device search and the device alert component.
- **No router.** One URL for everything; the current page is held in state and hidden pages stay mounted. No deep links, no back button.
- **Controls that do nothing:** "optimize network".
- **Unproven control:** the Wi-Fi name and password write has not been proven on the real device and is not checked by reading it back.
- **No frontend test runner.**
- Some components call `fetch('/api/...')` directly instead of the shared API client.
- Mobile behavior, accessibility and first-load time have not been measured.

### 2.3 Parity table

Every v1 page and feature that v2 considers maps to a v2 page or is listed as dropped. Orphaned v1 pages are included so their intent is not lost.

| v1 page or feature | v1 reachable | v2 page | Owning PRD |
|---|---|---|---|
| Dashboard: status strip, system status card | yes | Overview (integration health strip) | Platform |
| Dashboard: cellular card | yes | Overview; Cellular and Speed | Cellular |
| Dashboard: speed test card | yes | Overview; Cellular and Speed | Cellular |
| Dashboard: insights panel (digest, health score, anomaly insights) | yes | Overview | Events, Insights |
| Dashboard: device table with sort | yes | Devices | Presence |
| Dashboard: inline rename, type, notes | yes | Devices (inline) and Device detail | Presence |
| Dashboard: Deco node pin ("preferred node") | yes | Device detail | Presence (stored), Mesh (applied) |
| Dashboard: per-client mesh toggle | yes | Device detail | Mesh |
| Dashboard: static IP toggle | yes | Device detail | Cellular |
| Dashboard: scan now, auto-scan pause | yes | Devices | Presence |
| Dashboard: optimize network | yes (no effect) | dropped (parent non-goal) | |
| Dashboard: alerts and new-device badge | yes | Alerts and Events; unseen badge in navigation; Overview | Events |
| Dashboard: device detail card with 7-day presence history | yes | Device detail | Presence, Events |
| Dashboard: groups display | yes (display only) | Devices (full group management) | Presence |
| Home status, polling interval | yes | away banner on every page; Integrations and Settings | Presence |
| Topology: force-directed mesh graph | yes | Topology | Mesh |
| Topology: server-rendered SVG graph | yes | dropped (client graph only; the server graph needed matplotlib and NetworkX) | |
| Local Services: health, latency, connections of its own services | yes | Integrations and Settings (system health) | Platform |
| Local Services: event list | yes | Alerts and Events (system category) | Events |
| Local Services: restart and stop buttons | yes (only with a flag) | dropped from the UI; service control is a CLI concern (open question 3) | Platform |
| Speed Insights: history charts, hourly averages, rule-based insights | yes | Cellular and Speed (charts, hourly averages); detector findings in the Findings tab of Alerts and Events | Cellular, Insights |
| Speed Insights: run test now, scheduler status | yes | Cellular and Speed | Cellular |
| Speed Insights: gateway cellular info | yes | Cellular and Speed | Cellular |
| Speed Insights: HiBoost overlay | yes | dropped | |
| HiBoost: bands, RF parameters, history | yes | Cellular and Speed (booster section, only when HiBoost is on) | Cellular |
| HiBoost: MGC attenuation and RF switch controls | yes | dropped (read-only integration) | |
| Settings: credentials and test for Deco, the router, HiBoost | yes | Integrations and Settings (status and test; HiBoost is listed as dormant while it is off; values never shown) | Platform |
| Settings: theme | yes | Integrations and Settings; also in the header menu | this PRD |
| Home security page | no (orphaned) | dropped (scope change 1); Integrations lists its credential as dormant | |
| Device naming page | no | Devices ("unnamed" filter with suggestions) | Presence |
| Event log page and component | no | Alerts and Events | Events |
| Deco nodes page and node card | no | Topology (node list) | Mesh |
| Wi-Fi config editor | no | Topology, Wi-Fi settings read-only; editable only if the mesh PRD proves a write path (FR-16) | Mesh |
| Wi-Fi QoS view | no | dropped (parent non-goal) | |
| Device search component | no | Devices (server-side search, including historical IPs) | Presence |
| Device alert component | no | Alerts and Events; Overview | Events |
| (new) Audit log | n/a | Audit log | Platform |
| (new) Name sync | n/a | Sync | Name sync, Mesh, Presence |

v1 pages for features removed in scope change 2 have no v2 page.

### 2.4 Deliberately dropped

Optimize network, the QoS view, the server-rendered topology SVG, and the restart and stop buttons for HomeSentinel's own services, as listed above; the HiBoost overlay and booster controls; the home security page and smart home control (scope change 1); and the v1 pages of the features removed in scope change 2. Mounting every page and hiding it with `display:none` is also dropped in favor of URL routing.

## 3. Requirements

### 3.1 Pages (FR-36)

- **FR-36.1** The UI has exactly these nine pages, each with its own URL: Overview, Devices, Device detail, Topology, Cellular and Speed, Sync, Alerts and Events, Integrations and Settings, Audit log. A page may have tabs; tabs are sub-routes of their page and are not separate pages. The page registry grows by milestone: a page or tab is registered in the milestone that builds it, never earlier (FR-36.6), so all nine pages exist from M3 (the Audit log is the last), and the Findings tab of Alerts and Events joins in M5. *Acceptance:* from the M3 gate on, the page registry lists these nine pages and no others; at every gate, every route in the route table belongs to exactly one of the pages registered so far.
- **FR-36.2** Page contents:

  | Page | Shows and lets me do | Data from |
  |---|---|---|
  | Overview | presence summary (present, absent, unknown counts; away banner), health score with its explanation, today's digest, open alerts (top 5), Approvals panel (pending requests from MCP, each with target and impact; approve or reject), integration health strip, cellular summary, latest speed test, name sync summary (open drift per target), top detector findings (5 most recent active) and the weekly summary (model-written when a local model is configured, deterministic otherwise) | Presence, Events, Cellular, Insights, Platform |
  | Devices | device list with server search, filters, sort, multi-select, "new" and "unnamed" filters with suggestions, groups (create, edit, members), scan now, pause and resume, export to JSON and CSV | Presence |
  | Device detail | identity (MAC, aliases, randomized flag, vendor), name and metadata editing with field history, suggestions, correlation evidence, current IP and IP history, presence timeline (1, 7, 30 days), events and alerts for the device, watched flag and offline threshold, merge and undo; mesh node, pin and steering; DHCP reservation; the device's sync state with the Deco | Presence, Events, Mesh, Cellular, Name sync |
  | Topology | mesh graph, node list with health and backhaul, client-to-node map, Wi-Fi settings (read-only unless proven), node reboot, Deco session and budget status | Mesh |
  | Cellular and Speed | gateway status, radio metrics (band, carrier aggregation, RSRP, RSRQ, SINR, cell identity), speed history and hourly profile, run now, schedule, correlation with radio metrics; booster status and RF history in their own section, shown only when `integrations.hiboost.enabled` is `true` (read-only) | Cellular |
  | Sync | per-target summary for HomeSentinel and Deco (matched, in sync, open drift, ignored, unmatched, whether the target can be written, auto-apply state, and the age of the Deco names during the parallel run); drift items with filters by target, kind and status; for each item the canonical name, the target name, how it matched, the proposed action, apply (to HomeSentinel, or to the target when its write path is verified), ignore and unignore, and report-only instructions for the Deco app; check now | Name sync, Mesh, Presence |
  | Alerts and Events | tabs: Alerts (alert list by state with lifecycle actions, notification settings), Events (event log with filters), Findings (detector findings with evidence, deterministic text and the labelled model explanation with its input), Approvals (pending requests from MCP with target and impact; approve or reject) | Events, Insights, Platform |
  | Integrations and Settings | per-integration health (state, last success, last error, budget use, circuit state), credential status (set or not, last verified; values never shown; write-only update), test connection, enable or disable an adapter, presence and home network settings, thresholds, retention, theme, system health (service, database, backups, version, notifications), OUI database version and source date (updated by importing local files; no download from the UI) | Platform, every adapter |
  | Audit log | every control action and credential change with actor, target, class, result and read-back outcome; filters; export | Platform |

  *Acceptance:* an end-to-end test per page, run against the fakes, finds each listed element.
- **FR-36.3** Device detail is reachable from every place a device is named (Devices, Overview, Topology, Sync, alerts, events, audit entries). *Acceptance:* the crawl test (FR-36.6) reaches Device detail from each of those pages.

### 3.2 Navigation and no orphans

- **FR-36.4** A persistent navigation lists every page except Device detail, shows the unseen alert badge, and marks the current page. *Acceptance:* each of the eight navigation entries opens its page; the badge equals the unseen count.
- **FR-36.5** URLs are deep-linkable and the browser back and forward buttons work; an alert, event or audit entry links straight to its record. *Acceptance:* opening a Device detail URL in a fresh tab shows that device; back returns to the previous page.
- **FR-36.6** No orphaned pages or components, enforced by tests that run in CI: (a) a crawl starting at Overview, following only navigation and in-page links with the fakes, visits every route in the registry; (b) every page module is registered in the route registry; (c) a dead-code check fails when a UI component or module is imported only by tests or by nothing. *Acceptance:* adding an unregistered page, or a component used only by its test, fails CI.
- **FR-36.7** Every UI call to the backend goes through one API client, so the contract tests in the [events PRD](PRD-events-alerts-v1.md) (FR-10.10) and the spec cover all of them. *Acceptance:* a lint rule fails on direct `fetch` calls outside the client.

### 3.3 Live updates

- **FR-36.8** Each browser tab opens one event stream connection shared by all pages and updates the visible data in place when events arrive, following the exactly-once rules of the [events PRD](PRD-events-alerts-v1.md) (FR-11). *Acceptance:* a presence change in the fake appears on Devices and Overview within 2 seconds without a reload, and is applied once.
- **FR-36.9** A connection indicator shows live, reconnecting or offline, with the time of the last event. On `stream.reset` the UI refetches the visible views. *Acceptance:* killing the stream shows "reconnecting"; restoring it replays missed events and returns to "live".
- **FR-36.10** The UI does not poll data that has events. It does a full consistency refresh of the visible page every 5 minutes. When the tab has been hidden for 5 minutes it closes the stream and resumes from its last sequence when visible again. *Acceptance:* over 10 minutes with no events, the network log shows at most two refreshes per visible page and no other polling.
- **FR-36.11** Data older than its expected freshness (for example a cellular reading older than three poll intervals) shows a "stale" badge with its age. *Acceptance:* freezing the cellular fake shows the stale badge after three intervals.

### 3.4 Confirmation dialogs for gated actions

- **FR-36.12** The server reports each action's class (`read`, `safe write`, `disruptive`, `security`) as defined in the [platform PRD](PRD-platform-v1.md); the UI renders by that class and never decides it. *Acceptance:* changing an action's class in the fake changes the dialog the UI shows, with no UI code change.
- **FR-36.13** Rendering by class:

  | Class | UI behavior |
  |---|---|
  | read | no dialog |
  | safe write | no dialog unless the owning PRD asks for one (for example merges and deletes); an undo is offered where the owning PRD supports it |
  | disruptive | dialog naming the action, the exact target and the expected effect and duration, with PIN entry ([platform PRD](PRD-platform-v1.md) section 4, ADR 0007); Cancel is focused by default; the confirm button names the action (for example "Reboot node"), never "OK"; when the owning PRD requires it, a typed confirmation of the scope |
  | security | the disruptive dialog plus step-up: the PIN re-entered for this action and the target name typed; the PIN field is cleared on close and never stored in the browser |

  *Acceptance:* for one fake action of each class, the end-to-end test checks the dialog elements, focus and wording rules above.
- **FR-36.14** After confirmation, the action shows pending, then verified, unverified or failed from the server's read-back ([ADR 0005](../../adr/0005-adapter-contract.md)), with a link to its audit entry. "Unverified" is never shown as success. *Acceptance:* with the fake returning unverified, the UI shows "unverified" in warning style and links the audit entry.
- **FR-36.15** A repeated click or a resubmitted form cannot run an action twice. *Acceptance:* double-clicking confirm on a fake disruptive action produces one audit entry.
- **FR-36.16** Classes the owning PRDs are expected to assign to v1's controls, listed here only so the UI tests cover each class; the owning PRD wins on any difference:

  | Control | Owning PRD | Expected class |
  |---|---|---|
  | rename, notes, groups, accept suggestion | Presence | safe write |
  | alert acknowledge, snooze, dismiss | Events | safe write |
  | per-client mesh steering, node pin | Mesh | per mesh PRD |
  | mesh node reboot | Mesh | disruptive |
  | DHCP reservation | Cellular | per cellular PRD |
  | name sync apply (HomeSentinel or Deco target) | Name sync | safe write |
  | router host key re-pin, SSH key reinstall | Cellular | security |
  | credential update, adapter enable or disable | Platform | per platform PRD |

  *Acceptance:* the UI's class test covers at least one control of each class present in this table.

### 3.5 Empty and error states

- **FR-36.17** Each panel bound to an integration renders exactly one of these states, driven by the integration's health and the data:

  | State | What the panel shows |
  |---|---|
  | loading | a placeholder of the panel's size (no layout jump) |
  | ready | the data |
  | empty | why there is nothing yet and when there will be (for example "No speed tests yet; the next one runs at 14:30") |
  | stale | the last data with its age |
  | degraded | the data that is available and which part is missing |
  | failed | the last error in plain words (redacted), last success time, and a link to the integration in Integrations and Settings |
  | disabled | that the adapter is off (for example the Deco adapter during the parallel run, or the local model) and where to enable it |
  | login blocked | that the lockout guard stopped logins, what to check, and the reset action from the [platform PRD](PRD-platform-v1.md) (FR-31.5) |
  | away | that the Mac is away from home and the last known state is shown |

  *Acceptance:* a matrix test renders every page with every integration fake in every state and asserts the expected state component.
- **FR-36.18** A failure in one panel never blanks the page or other panels. *Acceptance:* in the matrix test, no page has an uncaught error and unaffected panels still show ready data.
- **FR-36.19** The away banner and the paused-scan banner appear on every page while they apply. *Acceptance:* setting the presence fake to away shows the banner on all nine pages.

### 3.6 Themes

- **FR-36.20** v2 keeps the two v1 themes, Deep Slate and Blue Steel, with colors carried from v1's stylesheet. The choice is stored in the browser and applied before first paint. *Acceptance:* reloading with Blue Steel selected shows no flash of the other theme.
- **FR-36.21** Charts, graph colors and state colors come from theme tokens, so both themes style every page. *Acceptance:* a style check finds no hard-coded color outside the theme files.

### 3.7 Accessibility basics

- **FR-36.22** Text and essential icons meet WCAG 2.1 AA contrast (4.5:1 for body text, 3:1 for large text and UI components) in both themes. *Acceptance:* an automated accessibility check reports zero serious or critical violations on every page in both themes.
- **FR-36.23** Every control is reachable and usable by keyboard, with a visible focus indicator; dialogs trap focus and return it on close; Escape cancels a dialog. *Acceptance:* a keyboard-only end-to-end test completes rename, snooze and a disruptive dialog cancel.
- **FR-36.24** State is never shown by color alone: presence, health and alert states pair color with text or an icon with a label; icon-only buttons have accessible names. *Acceptance:* the accessibility check finds no unlabeled buttons, and a grayscale screenshot test shows state labels.
- **FR-36.25** Charts have a text summary or a table view; the topology graph has the node list as its text equivalent. Animations stop when the OS asks for reduced motion. *Acceptance:* with reduced motion set, the topology graph renders static; each chart has a table toggle.
- **FR-36.26** New alerts are announced politely to screen readers, at most once per alert. *Acceptance:* a live region test records one announcement per new alert.

### 3.8 Mobile (FR-37)

- **FR-37.1** Every page works at widths from 360 to 430 pixels with no horizontal scrolling of the page; the topology graph and charts pan inside their own frames. *Acceptance:* an end-to-end test at 360 by 780 and 390 by 844 asserts no document overflow on all nine pages.
- **FR-37.2** On narrow screens the navigation becomes a bottom bar with Overview, Devices, Alerts and Events, and a "More" menu for the rest; the unseen badge stays visible. *Acceptance:* at 390 pixels the bar shows four items and "More" lists the other five pages.
- **FR-37.3** Tables become card lists on narrow screens, keeping search, filters and the main actions. *Acceptance:* at 390 pixels, Devices shows cards and search returns the same devices as on desktop.
- **FR-37.4** Touch targets are at least 44 by 44 CSS pixels; dialogs are full-screen on narrow screens; the PIN field opens a numeric keypad. *Acceptance:* a layout test measures target sizes on every interactive element at 390 pixels.
- **FR-37.5** The UI works in current Safari on iOS and current Chrome and Safari on macOS over the overlay network. *Acceptance:* the end-to-end suite runs in WebKit and Chromium.

### 3.9 Performance (NFR-4)

- **NFR-4.70** With an empty cache and the "overlay" network profile (60 ms round trip, 20 Mbps), Overview shows its presence summary and health score within 2 seconds of navigation. *Acceptance:* a throttled end-to-end timing test, median of 5 runs.
- **NFR-4.71** The initial JavaScript is at most 250 KB gzipped; the topology graph and chart libraries load only on the pages that use them. *Acceptance:* a build check fails above the budget or if those libraries are in the initial bundle.
- **NFR-4.72** With 500 devices, Devices renders within 500 ms of data arrival, and filtering or sorting updates within 100 ms. *Acceptance:* timed component test on the 500-device fixture.
- **NFR-4.73** The UI is the built bundle served by the backend process; no dev server runs in production ([ADR 0006](../../adr/0006-single-process-single-writer.md)). *Acceptance:* the socket test ([platform NFR-1.60](PRD-platform-v1.md)) finds no listener other than the service's local and proxy listeners.

### 3.10 Build and test

- **FR-36.27** The frontend has a unit test runner and an end-to-end suite against the backend with fakes, and both run in CI on the default branch. *Acceptance:* CI fails when a frontend unit test fails.

## 4. Controls and safety

The UI owns no controls of its own beyond view preferences. It renders each control from its owning PRD with the class the server reports (FR-36.12 to FR-36.16) and never stores a secret, a PIN or a credential value in the browser. Credential fields in Integrations and Settings are write-only: after saving, the UI shows only "set" and the last verified time. Changing the theme or other view preferences is local to the browser and not audited.

## 5. Data kept and retention

The browser keeps only: theme, sort and filter choices per page, the last applied event sequence, and the last page visited. It caches no device data beyond the open session and stores no secrets. Everything else lives in the service, with retention set by the owning PRDs.

## 6. Interfaces

- **Uses:** the service's API through one client, the event stream, and the identity and step-up flows of the [platform PRD](PRD-platform-v1.md).
- **Auth screens:** an "access denied" screen for an overlay identity that is not on the allowlist, and the step-up prompt; both are defined by the platform PRD and are not pages in the navigation.
- **No CLI or MCP surface** of its own; the CLI and MCP share the same API and status (NFR-6).

## 7. Migration notes

- No credentials or data belong to the UI. All page data arrives through the other components' imports ([migration PRD](PRD-migration-v1.md)).
- v1's theme choice is not migrated; I pick a theme once.
- v1 has a single URL on its own port; there are no v1 deep links to preserve. v1 bookmarks keep working until v1 is stopped at cutover.
- During the parallel run the UI shows a "parallel run, read-only" banner, and every control that changes a device or network setting renders disabled with that reason (Deco name sync applies included; a HomeSentinel name apply is a local edit and stays enabled), except during a supervised verification that the migration PRD allows and except the on-demand speed test, which the [cellular PRD](PRD-cellular-v1.md) allows in parallel-run mode (FR-19.10) because it changes no setting. *Acceptance:* with the service in parallel-run mode, every such control renders disabled with the banner, and "run speed test now" stays enabled.

## 8. Out of scope

- Native iOS or macOS apps, offline mode and installable web app behavior.
- Customizable dashboards, widgets or layouts.
- Languages other than English.
- Multi-user views or roles.
- Editing vendor settings that the router or mesh apps handle better (parent non-goal).
- Booster controls, smart home controls and a home security page.

## 9. Open questions

1. Which theme is the default? Default: Deep Slate. Should v2 add a "follow system" option, which needs one light theme? Whether Blue Steel can serve as the light theme is to be checked in v1's stylesheet.
2. Closed: there is no Insights page. Findings live in the Findings tab of Alerts and Events; the weekly summary and the top findings are shown on Overview. FR-36 is unchanged.
3. Should restarting the HomeSentinel service return to the UI as a disruptive action? Default: CLI only.
4. Phone "More" menu order: default is Topology, Cellular and Speed, Sync, Integrations and Settings, Audit log, with Sync promoted to the bar if I use it more.

## 10. Acceptance tests

- **AT-UI-01** Given the page registry, when listed, then it contains exactly the nine pages of FR-36.1 (from the M3 gate on; earlier gates check the pages built so far), and every route maps to one of them as the page or one of its tabs.
- **AT-UI-02** Given the fakes, when each page loads, then every element listed for it in FR-36.2 is present.
- **AT-UI-03** Given Overview, when the crawl follows only navigation and in-page links, then every registered route is visited, including Device detail from each page that names a device.
- **AT-UI-04** Given a new page module that is not registered, when CI runs, then the build fails.
- **AT-UI-05** Given a component imported only by its test, when CI runs, then the dead-code check fails.
- **AT-UI-06** Given a direct `fetch` outside the API client, when lint runs, then it fails.
- **AT-UI-07** Given a Device detail URL in a fresh tab, when opened, then that device shows, and back returns to the prior page.
- **AT-UI-08** Given a presence change in the fake, when it is committed, then Devices and Overview update within 2 seconds, once, without a reload.
- **AT-UI-09** Given the stream is cut and restored, when events occurred meanwhile, then the indicator goes reconnecting then live and the missed events are applied once.
- **AT-UI-10** Given 10 minutes with no events, when the network log is read, then no polling occurred beyond two consistency refreshes per visible page.
- **AT-UI-11** Given a frozen cellular fake, when three poll intervals pass, then the stale badge shows its age.
- **AT-UI-12** Given a fake action whose class changes, when I trigger it, then the dialog matches the new class.
- **AT-UI-13** Given a disruptive action, when the dialog opens, then it names the action, target and effect, Cancel has focus, and the confirm button names the action.
- **AT-UI-14** Given a security action, when the dialog closes, then the PIN field is empty and browser storage holds no PIN.
- **AT-UI-15** Given a fake read-back of unverified, when the action completes, then the UI shows "unverified" and links the audit entry.
- **AT-UI-16** Given a double click on confirm, when the action runs, then exactly one audit entry exists.
- **AT-UI-17** Given every page, every integration fake and every state of FR-36.17, when rendered, then the expected state component shows and no uncaught error occurs.
- **AT-UI-18** Given the presence fake set to away, when any page is open, then the away banner shows.
- **AT-UI-19** Given Blue Steel selected, when the page reloads, then no frame renders in Deep Slate.
- **AT-UI-20** Given the style check, when run, then no hard-coded color exists outside the theme files.
- **AT-UI-21** Given every page in both themes, when the accessibility check runs, then it reports zero serious or critical violations.
- **AT-UI-22** Given keyboard only, when I rename a device, snooze an alert and cancel a disruptive dialog, then each succeeds with visible focus throughout.
- **AT-UI-23** Given reduced motion, when Topology opens, then the graph is static; given any chart, then a table view is available.
- **AT-UI-24** Given 360 by 780 and 390 by 844 viewports, when each page loads, then the document does not overflow horizontally.
- **AT-UI-25** Given a 390 pixel viewport, when the navigation renders, then the bottom bar has four items and "More" lists five pages, and every interactive element is at least 44 by 44 pixels.
- **AT-UI-26** Given the WebKit and Chromium engines, when the end-to-end suite runs, then it passes in both.
- **AT-UI-27** Given an empty cache and the overlay profile, when Overview is opened, then the presence summary and health score appear within 2 seconds (median of 5).
- **AT-UI-28** Given the production build, when measured, then the initial JavaScript is at most 250 KB gzipped and contains neither the graph nor the chart library.
- **AT-UI-29** Given 500 devices, when Devices renders and I filter, then render completes within 500 ms and filtering within 100 ms.
- **AT-UI-30** Given parallel-run mode, when any page with device or network controls loads, then those controls are disabled and the banner shows, except "run speed test now".
- **AT-UI-31** Given the v1 parity table, when the parity checklist runs, then each "v2 page" entry has a passing end-to-end check and each dropped entry appears in section 2.4 of this PRD or in the parent's non-goals.
- **AT-UI-32** Given a pending request from the MCP fake, when Overview and the Approvals tab load, then both show it with target and impact, and approving it opens the confirmation dialog for its class.
- **AT-UI-33** Given the sync fakes with one item of each drift kind and the Deco write unproven, when the Sync page loads, then the per-target summary matches `hs sync status --json`, each item shows its proposed action, the Deco item offers only "apply to HomeSentinel", ignore and the Deco app instructions, and applying to HomeSentinel shows the verified result.
- **AT-UI-34** Given parallel-run mode, when the Sync page loads, then Deco apply controls are disabled with the parallel-run reason, the Deco names show their v1-import age, and HomeSentinel apply stays enabled.
