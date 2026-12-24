# HomeSentinel v2 Acceptance Test Plan (v1)

| | |
|---|---|
| **Status** | Draft v1 |
| **Date** | 2026-10-18, revised 2026-12-24 (scope change 2) |
| **Covers** | [PRD v1](../prd/PRD-v1.md), its component PRDs, [Technical spec v1](../spec/SPEC-v1.md), [Migration spec v1](../migration/MIGRATION-SPEC-v1.md) |

This plan turns the requirements of the parent PRD and its nine component PRDs into one catalog of acceptance tests, assigns each test to a level, a milestone and the work units of the [technical spec](../spec/SPEC-v1.md) (section 15), and defines the gate that each milestone must pass. It reflects scope change 1 (2026-10-18: home security and smart home control removed) and scope change 2 (2026-12-24: Alexa removed completely, name sync kept for HomeSentinel and the Deco mesh only, HiBoost restored as an optional read-only integration that is off by default). Every removed ID stays reserved. All fixture sizes are chosen test sizes.

The PRDs own the requirements, the technical spec and the migration spec own every concrete name (paths, commands, settings keys, events, test files), and this plan owns the acceptance test IDs it adds, the test naming convention, and the milestone gates. Where this plan needed a name that no spec defined, section 9 records how the spec adopted it.

## 1. Purpose and how the build uses this plan

### 1.1 Purpose

1. One catalog (section 4) of every acceptance test, `AT-<AREA>-NN`, from all nine component PRDs, with the tests this plan adds to close coverage gaps.
2. One traceability matrix (section 5) that shows, for every requirement ID, the tests that prove it.
3. One gate per milestone (section 8) that says exactly which tests, live checks and owner checks must pass before the milestone exits.

### 1.2 How a work unit uses its tests

- Foreman builds v2 from the work breakdown in spec section 15: each work unit becomes one GitHub issue and one pull request, and CI runs on the pull request.
- Every row of the catalog names the work unit or units of spec section 15 that implement the behavior. Appendix A inverts this into a list of acceptance tests per work unit.
- A work unit is done only when (a) its acceptance commands from spec section 15 pass, (b) every acceptance test that Appendix A assigns to it exists, carries its ID by the convention in section 1.3, and passes inside those commands or inside `bash tools/ci.sh`, and (c) `bash tools/ci.sh` stays green. A test assigned to several units is written by the first of them to land and must stay green through the others.
- CI checks (b) by running the unit's acceptance commands with JUnit output (`--junitxml` for pytest, the JUnit reporter for Vitest and Playwright) and matching the IDs exactly as `hs migrate parity` does (migration spec 7.4): an ID passes when at least one case carries it and every case that carries it passes.
- A catalog row whose milestone column names a later leg (for example "M1; MCP leg M5") is written in its first unit with the leg that is possible then; the later unit extends the same test to the later surface, and the later milestone gate lists the leg.
- A milestone exits only when every test in its gate (section 8) is green in a full run, which includes every earlier gate, and its live and owner checks are recorded.

### 1.3 Test naming convention (owned by this plan; migration spec 7.4 refers to it)

| Runner | Rule | Example |
|---|---|---|
| pytest (`tests/`) | the test function name starts with `test_at_<area>_<nn>_` in lower case, or the test carries `@pytest.mark.at("AT-<AREA>-NN", ...)`, which a `conftest.py` hook writes to the JUnit property `at_ids` | `test_at_pres_01_one_observation_per_mac` |
| Vitest (`web/src/**/*.test.tsx`) | the test title starts with the ID or IDs, separated by spaces | `it("AT-UI-12 dialog follows the server class", ...)` |
| Playwright (`web/e2e/`) | the test title starts with the ID or IDs | `test("AT-UI-24 no horizontal overflow at 360 px", ...)` |
| Live checks (`-m live`) | the function name starts with `test_live_<nn>_` for check `LIVE-NN` (Appendix B) | `test_live_01_router_key_login` |

One acceptance test may be several cases (parametrized rows, one per page or per surface), and one case may carry several IDs. A case that carries no ID is an ordinary unit test and counts toward coverage, not toward a gate.

### 1.4 Notation in the catalog

- **Proves:** requirement IDs (component sub-IDs, or a parent ID where no sub-ID exists) and parity rows (`P-MIG-NN`, `P-PLAT-N`).
- **Level:** one of the levels of section 2.
- **Milestone:** the first milestone whose gate requires the test. A trailing `+` means the test's scope grows with later milestones (for example the canary scan covers each new endpoint as it lands) and it stays in every later gate. "leg Mx" names a part that can only pass at milestone Mx.
- **Work units:** spec section 15 ids.
- **CI:** `yes` runs in the CI pipeline (`.github/workflows/ci.yml`, which runs `bash tools/ci.sh`); `yes (macos job)` runs only in the `macos` job or on the owner's Mac; `no` never runs in CI.
- **Given / when / then:** copied from the PRD. "(tightened)" marks a line made more precise without changing its meaning; "(added in test plan)" marks a test this plan adds; removed tests keep their row and read "Removed in scope change 1" or "Removed in scope change 2; id reserved".

## 2. Test levels and environments

All automated levels run offline: CI blocks network egress (platform NFR-7.60), every adapter is a fake or a fixture replay (spec 4.6), secrets come from `MemorySecretStore`, and tests use the injected clock instead of sleeping (spec 14.1). The whole CI pipeline, with its jobs in parallel, finishes in under 10 minutes (NFR-7, AT-PLAT-30).

| Level | Where the tests live (spec 14.1) | Runs where | Time budget | May touch | Must never touch |
|---|---|---|---|---|---|
| `unit` | `tests/unit/`, pure web modules, tooling checks such as `tools/check_docs_truth.py` | CI `python`, `web` and `docs-truth` jobs; any developer machine | layer under 90 s; no single test over 1 s | process memory, `tmp_path` | network, real clock, `HS_HOME` of the owner, Keychain |
| `contract` | `tests/contract/` | CI `python` job | layer under 90 s | the adapter under test through `AdapterRunner`, its fake, read-only `fixtures/<integration>/<scenario>/` | network, real devices, real secrets |
| `integration` | `tests/integration/`, plus the sub-levels below | CI `python` job | layer under 4 minutes | a temporary `HS_HOME` (fake mode refuses the default, spec 4.6), a temporary database, both listeners on free loopback ports, fake adapters, `MemorySecretStore`, child processes started by the test | the owner's data, LaunchAgents, the real Keychain, the network beyond loopback |
| `integration/security` | `tests/security/` | CI `python` job (on Linux the proxy peer check uses the test hook of spec 6.4) | under 60 s | as `integration`, plus raw byte scans of every file the run wrote | as `integration` |
| `integration/perf` | `tests/perf/`, marker `perf` | CI `python` job; the owner's Mac run is authoritative for parity | under 90 s together | as `integration` | as `integration` |
| `integration/macos` | marker `macos` | CI `macos` job; the owner's Mac | under 3 minutes | `lsof`, `osascript`, `launchctl` against a test label; the Keychain only with `HS_KEYCHAIN_TESTS=1` and the test-only service name `homesentinel-v2-test` (spec 8.4) | production Keychain items, the v1 LaunchAgents |
| `web` | `web/src/**/*.test.tsx` (Vitest, jsdom, `msw`) | CI `web` job | under 2 minutes | jsdom, mocked API | the network, a running service |
| `e2e` | `web/e2e/` (Playwright, spec 13.7) | CI `e2e` job, Chromium and WebKit | under 6 minutes | the built UI served by `hs serve --adapters fake --scenario <name>` on ports 18765 and 18766 with `HS_HOME=.e2e-home` | anything outside `.e2e-home`; there is no test-only auth bypass |
| `e2e/perf` | `web/e2e/perf.spec.ts` | CI `e2e` job; repeated on the Mac | under 60 s | as `e2e`, with network throttling | as `e2e` |
| `migration` | `tests/migration/` against the synthetic v1 tree of `tests/migration/v1_builder.py` (migration spec 11.1) | CI `python` job | under 3 minutes including `migration/perf` (the 5-minute bound of NFR-3.80 applies to the host Mac) | a temporary v1 tree, a temporary `HS_HOME`, the fake `SystemRunner`, per-run Fernet keys and canaries | the real v1 tree, its database, its key file, its LaunchAgents, real launchd |
| `live` | marker `live`, run with `HS_LIVE=1` (spec 14.1), plus the commands of Appendix B | the owner's Mac only; never CI | minutes per check, scheduled by the owner | real router, Deco, HiBoost (only if enabled) and Tailscale, one supervised call each, within every login budget | anything beyond the stated calls; any check during a Deco lockout window |
| `owner` | Appendix B | the owner, judged by hand | owner's time | as the owner decides | |

Rules for live checks:

1. Each run needs the owner's explicit go-ahead at that time; an agent never starts one on its own.
2. Each check states its calls and budgets in Appendix B and stays within them; a check that would exceed a login budget or needs the Deco while v1 holds its session waits.
3. Results are JUnit files (`uv run pytest -m live --junitxml=...`) or command reports (`hs migrate verify`, `hs migrate compare`), kept with the milestone record, and are the "live" inputs of `hs migrate parity`.
4. A live check never writes a fixture except through `tools/record_fixtures.py`, whose sanitizer and secret scan run before any byte reaches disk (spec 4.6).

Rules for owner checks: the owner records the verdict (pass, fail, notes) in the milestone record or the cutover checklist; an owner check is never inferred from an automated result.

## 3. Cross-cutting tests that every milestone keeps green

These groups run in every full run from the milestone where they start. Each new endpoint, CLI command, MCP tool, adapter, event type or page joins them automatically, because the tests enumerate the route table, the CLI tree, the MCP tool list, the adapter registry and the page registry instead of hard-coding them; each group has a meta-assertion that its enumeration covers 100 percent of what is registered.

### 3.1 Listening sockets and network posture (NFR-1)

| Test | What it asserts | Starts |
|---|---|---|
| AT-PLAT-01 (`tests/security/test_sockets.py`) | the only listeners are `127.0.0.1:<server.port>` and the proxy listener (Unix socket or `127.0.0.1:<server.proxy_port>`), no UDP on non-loopback addresses (spec 8.7); on Linux from `/proc`, on macOS with `lsof` | M0 |
| AT-PLAT-29 (`tests/security/test_outbound.py`) | the outbound allowlist refuses and logs an unlisted host | M0 |
| AT-PLAT-33, AT-PLAT-75 | Funnel detection fails `hs doctor` with a critical alert; no telemetry host or SDK | M0 |
| AT-PRES-39, AT-INS-20 | the OUI import makes no outbound request; the model endpoint must be loopback | M1, M5 |
| LIVE-05, LIVE-06 | `hs doctor` on the Mac, and port scans from another overlay node and from the internet (NFR-1.63) | M0, repeated at M4 |

### 3.2 Secret redaction with planted canaries (NFR-2)

The canary run (`tests/security/test_canaries.py`, spec 8.5) fills `MemorySecretStore` with a unique `HSCANARY-<uuid4>` for every `KEYCHAIN_ITEMS` entry (`hiboost` and `alarmcom` items included), drives every fake through success, `AuthError`, `TransientError` and `ProtocolError` paths whose messages embed the canary, exercises every API endpoint, the SSE stream, every CLI command with `--json` and every MCP tool, then scans each sink as raw bytes for the canary and its derived forms (standard and URL-safe base64, percent encoding, hex, and each cookie fragment of 8 or more characters).

| Sink | Tests |
|---|---|
| logs | AT-PLAT-15, AT-PLAT-55, AT-PLAT-76, AT-EVT-39 |
| events and alerts | AT-EVT-03, AT-PLAT-55 |
| API responses and error envelopes | AT-PLAT-15, AT-PLAT-16 |
| CLI output | AT-PLAT-15, AT-PLAT-07 (rotated tokens) |
| MCP output | AT-PLAT-15 (from M5), AT-PLAT-65 |
| database file and WAL | AT-PLAT-15, AT-MIG-18 |
| fixtures and the git tree | AT-PLAT-15, AT-PLAT-56 (`tools/scan_secrets.py` and the pre-commit hook) |
| backups | AT-PLAT-69 |
| notifications | AT-EVT-27 |
| model prompts and stored model inputs | AT-INS-21 |
| adapter-specific runs | AT-MESH-20, AT-MESH-22, AT-CELL-28 |
| migration outputs (reports, plan file, snapshots, archives, process arguments) | AT-MIG-03, AT-MIG-18, AT-MIG-48 |

### 3.3 Adapter budget enforcement (NFR-5)

The contract suite (AT-PLAT-60) runs the shared budget cases against every registered adapter: on a simulated clock, the fake's login counter never exceeds `<integration>.login_budget_per_hour` in any sliding hour, a refused login makes no network call, and the ledger survives a restart (spec 4.2). Adapter-specific limits: AT-PLAT-18, AT-PLAT-62 (minimum backoff, retry now counts), AT-MESH-08, AT-MESH-12, AT-MESH-13, AT-MESH-44, AT-MESH-45 (Deco 3 per hour, cloud 1 per hour and 4 per day, 300 s gap, restart-safe, validated range), AT-CELL-03 (JSON-RPC 6 per hour), AT-ALX-38 (sync applies inside the Deco budget), AT-CELL-49 (HiBoost, when enabled), AT-MIG-21, AT-MIG-22, AT-MIG-35 (migration logins, NFR-5.80).

### 3.4 Route table and docs truth (NFR-10, events FR-10.10)

| Test | What it asserts |
|---|---|
| AT-EVT-12 | no duplicate method and path; every literal or parameter overlap at one position has a passing precedence test |
| AT-EVT-13 | every alert and event call in the UI's API client returns its intended resource type |
| AT-UI-06 | no `fetch` outside `web/src/api/client.ts` |
| AT-PLAT-31, AT-EVT-35 | `tools/gen_openapi.py --check`, `tools/gen_reference.py --check` (CLI, settings, events, actions, health score) and `tools/check_docs_truth.py` (README counts) fail on drift; `web/src/api/schema.d.ts` is regenerated and compared |
| AT-PLAT-28 | no private IP literal outside the defaults module and tests |

### 3.5 Performance (NFR-4) and fixture sizes

| Test | Fixture | Threshold |
|---|---|---|
| AT-PRES-30 (`tests/perf/test_device_list.py`) | 500 devices with tags, groups and presence; IP history of 20 intervals per device plus 5 devices at the 500-interval cap | p95 under 200 ms over 50 sequential `GET /api/v1/devices?limit=500`; search over the full IP history under 200 ms |
| AT-PRES-58 (`tests/perf/test_presence_cycle.py`) | router fake with 500 neighbor entries, 60 `STALE`, 100 ms per SSH exec | one full cycle with writes under 15 s (target under 5 s) |
| AT-UI-27, AT-UI-28 (`web/e2e/perf.spec.ts`) | `e2e` scenario, empty cache, overlay profile (60 ms round trip, 20 Mbps) | presence summary and health score visible within 2 s, median of 5 runs; initial JavaScript at most 250 KB gzip without the graph and chart libraries |
| AT-UI-29 | 500-device fixture | Devices renders within 500 ms of data arrival; filter or sort within 100 ms |
| AT-EVT-20 | 1,000 events, one local subscriber | commit-to-receipt p95 under 1 s |
| AT-INS-29 | 500 devices, 14 days of history | detector run under 2 s with one write batch |
| AT-MIG-52 | `full` synthetic scenario (sizes in migration spec 11.1) | full import under 5 minutes, incremental under 1 minute |
| AT-PLAT-30 | the whole pipeline with egress blocked | under 10 minutes |

### 3.6 Single writer and crash-restart integrity (NFR-3, ADR 0006)

AT-PLAT-02 (lock file), AT-PLAT-03 (integrity refusal), AT-PLAT-40 (20 parallel writes), AT-PLAT-41 (SIGTERM drains the writer), AT-PLAT-81 (SIGKILL at 20 random writer points, then a clean restart with `quick_check` ok and no partial batch), AT-PRES-29 (kill mid-cycle), AT-EVT-02 (publish only after commit), AT-CELL-25 and AT-PLAT-26 (interrupted downsampling), AT-PLAT-39 (crash loop hold), AT-MIG-11 (importer killed after any batch). Resilience to one integration's failure: AT-PRES-28, AT-PLAT-20.

### 3.7 Identity-header spoofing from a non-Tailscale local process (ADR 0007)

AT-PLAT-35 connects to the proxy listener (Unix socket and TCP) from a process that is not the allowed peer, sends an allowlisted `Tailscale-User-Login`, and expects 401. AT-PLAT-82 sends the same header on the local listener and expects 401, an `auth.header_spoof` log line and one `header_spoof` alert. AT-PLAT-46 shows that forged headers or the CLI token alone cannot confirm a disruptive action. In CI on Linux the peer is named by the test hook of spec 6.4; the `macos` job resolves the real peer PID (`LOCAL_PEERPID` and the TCP owner lookup), and LIVE-05 checks the real Tailscale daemon's path and team identifier on the Mac.

### 3.8 MCP never confirms and never sees security actions (ADR 0007 item 6)

AT-PLAT-83 calls every endpoint outside the `agent_mcp` scope with the MCP token (403 `scope_denied`, nothing changes) and checks that `tools/list` has no tool that confirms, resets, changes settings or names a security action. AT-PLAT-13 shows a security request is refused and never appears as pending; AT-PLAT-12 shows an approved safe write runs once with actor MCP and approver UI; AT-PLAT-37 shows MCP cannot reset an integration; AT-PLAT-65 checks that `hs_action_catalog` omits security actions. Until M5-03 lands, these run against the API with the MCP token; from M5 they also run over stdio.

## 4. Acceptance test catalog

Every test of every component PRD appears below in PRD order, followed by the tests this plan adds (IDs continue each area's numbering). Removed tests keep their reserved row. Counts per area are in section 5.4.

### 4.1 Presence and device registry (`AT-PRES`, [component PRD](../prd/components/PRD-presence-registry-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-PRES-01 | FR-1.1, FR-1.7; P-MIG-01 | integration | M1 | M1-04, M1-07 | yes | Given the router fake with 20 neighbor entries and 25 leases, when a cycle runs, then one observation per distinct MAC is recorded with source `router_neigh` or `router_lease`. |
| AT-PRES-02 | FR-1.2, FR-17.6 | contract | M1 | M1-02, M1-07 | yes | Given a router fake with a changed host key, when a cycle runs, then no command is sent, router health is `auth_failed` with reason `host_key_mismatch`, and one host key mismatch alert exists. |
| AT-PRES-03 | FR-1.5; P-MIG-01 | unit | M1 | M1-03 | yes | Given each neighbor state and lease combination, when graded, then the grade matches the FR-1.5 table. |
| AT-PRES-04 | FR-1.6; P-MIG-02 | integration | M1 | M1-05, M1-07 | yes | Given the router fake is down, when a cycle runs, then it completes in fallback mode, under 15 seconds, without invoking `sudo`. |
| AT-PRES-05 | FR-8.7; P-MIG-02 | unit | M1 | M1-07 | yes | Given fallback mode for longer than "unknown after", when a present device has no fallback evidence, then it becomes unknown, not absent. |
| AT-PRES-06 | FR-2.2, FR-14.5 | integration | M2 | M1-06, M2-06 | yes | Given a MAC reported only by the Deco fake, when a cycle runs, then an unmatched observation exists and no device record is created. |
| AT-PRES-07 | FR-2.1; P-MIG-04 | unit | M1 | M1-06 | yes | Given one MAC in three formats from three sources, when processed, then one device record exists. |
| AT-PRES-08 | FR-2.5; P-MIG-08 | integration | M1 | M1-06, M1-07 | yes | Given a device that moves A to B to A, when cycles run, then it has three IP intervals and two IP change events. |
| AT-PRES-09 | FR-2.7; P-MIG-05 | contract | M1 | M1-01 | yes | Given a MAC in an MA-S block, when the vendor is resolved, then the MA-S owner is returned. |
| AT-PRES-10 | FR-2.8 | contract | M1 | M1-01 | yes | Given malformed OUI files, when I run the import, then the previous database stays active and an error is reported. |
| AT-PRES-11 | FR-2.9, FR-3.1; P-MIG-05 | unit | M1 | M1-01, M1-06 | yes | Given a locally administered MAC, when it is recorded, then it is flagged randomized and its vendor shows "randomized address". |
| AT-PRES-12 | FR-3.2 | unit | M1 | M1-06 | yes | Given a phone that rotates to a new randomized MAC with the same hostname, when a cycle runs, then one merge suggestion with evidence exists and no merge happens. |
| AT-PRES-13 | FR-3.3 | unit | M1 | M1-06 | yes | Given I merge B into A, when B's MAC is next seen, then A's last seen updates and no new record appears. |
| AT-PRES-14 | FR-3.4 | unit | M1 | M1-06 | yes | Given a merge, when I undo it, then both records return with their original names and history counts. |
| AT-PRES-15 | FR-4.3, FR-22.11; P-MIG-06, P-MIG-07 | integration | M2 | M1-06, M2-06 | yes | Given a friendly name set by me, when the Deco reports a different name, then the friendly name is unchanged and the Deco name appears as a suggestion. |
| AT-PRES-16 | FR-4.5; P-MIG-07 | unit | M1 | M1-06 | yes | Given no friendly name, when names from different sources exist, then the display name follows the FR-4.5 order. |
| AT-PRES-17 | FR-5.2, FR-5.4 | unit | M1 | M1-06 | yes | Given exact MAC plus vendor evidence, when confidence is computed, then it is 0.96 and the band is high. |
| AT-PRES-18 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (Alexa match suggestion). |
| AT-PRES-19 | FR-5.3, FR-14.5 | integration | M2 | M2-06 | yes | Given a device absent at the router but online in the Deco fake, when a cycle runs, then the device stays absent. |
| AT-PRES-20 | FR-6.1, FR-6.4; P-MIG-08, P-MIG-09 | integration, e2e | M1; MCP leg M5 | M1-09, M1-11, M1-15, M5-03 | yes | Given a device that held an address last month, when I search that address, then the device is returned, identically through UI, CLI and MCP. |
| AT-PRES-21 | FR-6.2; P-MIG-09 | integration | M1 | M1-09 | yes | Given a partial MAC in three separator styles, when searched, then the results are identical. |
| AT-PRES-22 | FR-7.1, FR-7.2; P-MIG-10 | e2e | M1 | M1-11, M1-15 | yes | Given five selected devices, when I add them to a new group in the UI, then the CLI shows the group with five members after a restart. |
| AT-PRES-23 | FR-7.3; P-MIG-10 | integration | M1 | M1-09 | yes | Given a group with members, when I delete it, then no device is deleted. |
| AT-PRES-24 | FR-8.3, FR-8.4; P-MIG-03 | integration | M1 | M1-05, M1-07 | yes | Given a network with the right subnet but a different gateway MAC, when the home check runs, then the Mac is away and no SSH or ping is attempted. |
| AT-PRES-25 | FR-8.8; P-MIG-03 | integration | M1 | M1-07 | yes | Given the Mac returns home, when the first cycle runs, then its transitions are marked `resync`. |
| AT-PRES-26 | FR-8.6 | unit | M1 | M1-07 | yes | Given each row of the transition table, when the fakes drive it, then the resulting state matches. |
| AT-PRES-27 | FR-8.2; P-MIG-03 | unit | M1 | M0-07, M1-07 | yes | Given a 30 second interval and a 40 second fake cycle, when cycles are scheduled, then none overlap and skips are counted. |
| AT-PRES-28 | NFR-3.1, FR-31.4 | integration | M2 | M1-07, M2-05 | yes | Given the Deco fake hangs, when a cycle runs, then it completes under 15 seconds. |
| AT-PRES-29 | NFR-3.4 | integration | M1 | M0-05, M1-07 | yes | Given a process kill mid-cycle, when the service restarts, then either all or none of that cycle's changes are present. |
| AT-PRES-30 | NFR-4.2 | integration/perf | M1 | M1-16 | yes | Given 500 devices, when the device list and a search are requested, then each returns in under 200 ms. |
| AT-PRES-31 | NFR-8.1, NFR-8.2 | integration | M1 | M1-09, M1-11 | yes | Given the fixture registry, when exported to JSON and re-imported into an empty database and exported again, then the exports match apart from export time and contain no canary. |
| AT-PRES-32 | FR-38.6; P-MIG-04 | migration | M2 | M2-01 | yes | Given the v1 snapshot, when imported, then the device and friendly name counts equal the snapshot's and the parity check against v1 online devices passes within one "absent after" window. |
| AT-PRES-33 | FR-3.6 | migration | M2 | M2-01, M2-14 | yes | Given the full synthetic scenario with its chosen share of randomized MACs, when it is imported and the randomized filter is applied, then exactly those records return with their v1 names and pins, none is merged automatically, and each randomized device with a Deco name is matched by MAC in the name sync view (FR-3.6). |
| AT-PRES-34 | FR-1.4 | contract | M1 | M1-02, M1-04 | yes | Given the router fake with 10 `STALE` neighbor entries, 2 of them outside the home subnet, when a cycle runs with probing off, then the fake receives no probe command; with probing on, then it receives probes for the 8 in-subnet addresses only, never more than `presence.max_probes_per_cycle`, and no router configuration change. (added in test plan) |
| AT-PRES-35 | FR-1.7 | integration, e2e | M1; MCP leg M5 | M1-07, M1-11, M1-15, M5-03 | yes | Given a device seen only through ARP fallback, when it is shown in Device detail, in `hs devices show --json` and through the MCP device tool, then each shows source `arp` labelled as fallback evidence. (added in test plan) |
| AT-PRES-36 | FR-2.3 | integration | M1 | M1-09, M1-11 | yes | Given a device with alias MACs, IP history and metadata, when its detail is read through the API and `hs devices show --json`, then every field listed in FR-2.3 is present. (added in test plan) |
| AT-PRES-37 | FR-2.4 | unit | M1 | M1-06 | yes | Given a present device, when an `absent` observation and then an observation carrying a later first-seen time arrive, then last seen is unchanged by the `absent` observation and first seen does not move later. (added in test plan) |
| AT-PRES-38 | FR-2.6 | unit | M1 | M1-07 | yes | Given a scripted fake sequence of presence transitions, when the cycles run, then each transition emits exactly one change carrying previous state, new state, time, cycle number and evidence. (added in test plan) |
| AT-PRES-39 | FR-2.8 | contract | M1 | M1-01, M1-11 | yes | Given valid IEEE MA-L, MA-M and MA-S fixture files in a local folder, when `hs oui import <dir>` runs, then a vendor on an existing record changes, the new source date is recorded, the previous database is kept, and the outbound allowlist hook records no request. (added in test plan) |
| AT-PRES-40 | FR-3.1 | unit | M1 | M1-01 | yes | Given MACs whose first byte ends in each hexadecimal digit, when classified, then exactly those whose first byte ends in 2, 6, A or E are flagged randomized. (added in test plan) |
| AT-PRES-41 | FR-3.5 | unit | M1 | M1-06 | yes | Given a dismissed merge suggestion, when 10 more cycles of the same fake data run, then the pair is not suggested again; when evidence of a kind not in the dismissed set appears, then it is suggested once. (added in test plan) |
| AT-PRES-42 | FR-4.1, FR-4.2; P-MIG-06 | integration, e2e | M1 | M1-09, M1-11, M1-15 | yes | Given a device, when I set, change and clear its friendly name, type (including a type I added to `presence.device_types`), notes, owner tag, room tag and pinned node in the UI and in the CLI, then each value reads back identically through both and after a service restart. (added in test plan) |
| AT-PRES-43 | FR-4.4 | integration | M1 | M1-06, M1-09 | yes | Given pending name suggestions for one device from the Deco and from the v1 import, when I accept the Deco suggestion, then the friendly name equals it, the field history says "from Deco", and the other suggestion for that field is `superseded`. (added in test plan) |
| AT-PRES-44 | FR-4.6 | unit | M1 | M1-06 | yes | Given three renames by different actors, when the field history is read, then it has three entries in order, each with old value, new value, time and actor. (added in test plan) |
| AT-PRES-45 | FR-4.7 | integration, e2e | M1; inferred-suggestion leg M5 | M1-09, M1-11, M1-15, M5-01 | yes | Given a device, when I set and clear `always_on`, `roams` and `watched` in the UI and the CLI, then each round-trips through a restart; given an inferred always-on suggestion, then the flag stays unset until I accept it. (added in test plan) |
| AT-PRES-46 | FR-5.1, FR-5.3 | integration | M2 | M2-06 | yes | Given the Deco fake up and a device whose MAC appears in the Deco client list, when correlation runs, then the device shows the mesh correlation (confidence at least 0.95), which sets the mesh node and a Deco name suggestion without changing presence state. (added in test plan) |
| AT-PRES-47 | FR-5.2 | unit | M1 | M1-06 | yes | Given exact hostname plus normalized name evidence, when confidence is computed, then it is 0.65 and the band is medium; given evidence whose combination would exceed 1, then the confidence is 1. (added in test plan) |
| AT-PRES-48 | FR-5.5 | integration | M2; MCP leg M5 | M1-09, M2-06, M5-03 | yes | Given a correlated device, when it is read as JSON through the API, `hs devices show --json` and MCP, then each evidence item is listed with its weight. (added in test plan) |
| AT-PRES-49 | FR-6.3; P-MIG-09 | integration | M1 | M1-09 | yes | Given the search fixture, when each filter of FR-6.3 is applied alone and the combination "unnamed, randomized, present" is applied, then each query returns exactly the expected fixture devices. (added in test plan) |
| AT-PRES-50 | FR-7.1, FR-7.2 | e2e | M1 | M1-11, M1-15 | yes | Given a group, when I rename, recolor and delete it in the UI, and add and remove members from Device detail and from the group view, then the CLI shows each change and it survives a restart. (added in test plan) |
| AT-PRES-51 | FR-7.4 | integration | M1 | M1-08, M1-09 | yes | Given a group with members, when the device list is filtered by it, then exactly its members return; when the group is watched with a threshold, then a member absent past the threshold gets one `device_offline` alert. (added in test plan) |
| AT-PRES-52 | FR-8.1 | integration | M1 | M1-07 | yes | Given cycles that run home, in fallback and away, when the cycle summaries are read, then each has its number, start, duration, source (`router`, `arp_fallback`, `skipped_away` or `failed`) and counts, and the away cycle is recorded. (added in test plan) |
| AT-PRES-53 | FR-8.2 | unit | M1 | M0-02, M1-07 | yes | Given parallel-run mode and an imported v1 `polling_config` interval of 90 seconds, when settings with `presence.interval_s = 60` are validated, then validation fails naming the key. (added in test plan) |
| AT-PRES-54 | FR-8.4 | integration | M1 | M1-07 | yes | Given present, absent and unknown devices, when the home check turns away, then the location is `away`, each device keeps and shows its prior state, and no device state changes until the Mac is home again. (added in test plan) |
| AT-PRES-55 | FR-8.5; P-MIG-03 | integration | M1 | M1-07, M1-09 | yes | Given automatic cycles paused, when I request "scan now", then exactly one cycle runs as soon as no cycle is running, and the paused state stays set. (added in test plan) |
| AT-PRES-56 | NFR-3.2 | integration | M1 | M1-07 | yes | Given a router fake that hangs, when a cycle runs, then the router read times out after `router.timeout_s` (8 seconds), the same cycle completes in fallback, and the cycle takes under 15 seconds. (added in test plan) |
| AT-PRES-57 | NFR-3.3 | integration | M1 | M0-08, M1-07 | yes | Given the router breaker open, when cycles run, then the fake records no SSH attempt and every cycle runs in fallback until the breaker half-opens. (added in test plan) |
| AT-PRES-58 | NFR-4.1 | integration/perf | M1 | M1-16 | yes | Given the router fake with 500 neighbor entries, 60 of them `STALE`, and 100 ms simulated latency per SSH exec, when one full cycle runs including its writes, then it completes in under 15 seconds. (added in test plan) |
| AT-PRES-59 | NFR-8.1 | integration, e2e | M1 | M1-09, M1-15 | yes | Given the fixture registry, when I export devices, names, metadata, aliases, groups, IP history and presence history to JSON and to CSV from the UI and from the CLI, then the row counts match the fixture and the canary scan finds nothing. (added in test plan) |

### 4.2 Events, alerts and digest (`AT-EVT`, [component PRD](../prd/components/PRD-events-alerts-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-EVT-01 | FR-9.1, FR-9.2; P-MIG-11 | unit | M1+ | M0-11, M1-07 | yes | Given every event type in FR-9.2, when the fakes produce it, then it validates against the event schema. |
| AT-EVT-02 | FR-9.3 | integration | M0 | M0-05, M0-11 | yes | Given a commit that fails, when an event is written, then nothing is published on the stream. |
| AT-EVT-03 | FR-9.4, NFR-2.61 | integration/security | M1+ | M0-14, M1-07 | yes | Given the full fake suite with planted canaries, when all events are collected, then no canary appears. |
| AT-EVT-04 | FR-10.2; P-MIG-12 | unit | M1 | M1-08 | yes | Given a watched device with a 15-minute threshold, when it is absent for 14 then 15 minutes, then no alert then one device offline alert. |
| AT-EVT-05 | FR-10.2 | unit | M1 | M1-08 | yes | Given an unknown or away device, when its threshold passes, then no offline alert opens. |
| AT-EVT-06 | FR-10.3, FR-10.4; P-MIG-12 | unit | M1 | M1-08 | yes | Given every row of the lifecycle table, when driven, then the resulting state and the recorded actor match. |
| AT-EVT-07 | FR-10.6 | unit | M1 | M1-08 | yes | Given ten failures of one integration, when processed, then one open alert with count 10 exists. |
| AT-EVT-08 | FR-10.7, FR-25.14 | integration | M5 | M1-08, M5-01 | yes | Given 8 presence transitions in 20 minutes, when processed, then 8 events exist, those after the flapping finding (D5) opens are marked suppressed, and no offline alert or notification is raised while the finding is active. |
| AT-EVT-09 | FR-10.8 | unit | M1 | M1-08 | yes | Given an integration failing 4 minutes, when processed, then no alert; failing 6 minutes then recovering, then the alert resolves 5 minutes after recovery. |
| AT-EVT-10 | FR-10.9 | integration | M1 | M1-07, M1-08 | yes | Given a return from away with three devices absent, when the resync cycle runs, then no offline alerts open. |
| AT-EVT-11 | FR-10.3 | unit | M1 | M1-08 | yes | Given a dismissed alert, when its key recurs within an hour, then the same alert returns to `open`, not seen, with count incremented. |
| AT-EVT-12 | FR-10.10 | unit | M0+ | M0-10, M0-16 | yes | Given the route table, when checked, then no duplicate method and path exists and every literal or parameter overlap has a passing precedence test. |
| AT-EVT-13 | FR-10.10, FR-36.7 | integration | M1 | M1-10, M1-13 | yes | Given the UI's API client, when the contract test runs, then every alert and event call returns its intended resource type. |
| AT-EVT-14 | FR-11.1 | integration | M0 | M0-11 | yes | Given an unauthenticated client, when it opens the stream, then it is refused. |
| AT-EVT-15 | FR-11.2, FR-11.3; P-MIG-13 | integration | M0 | M0-11 | yes | Given one subscriber and 1,000 events, when delivered, then exactly 1,000 messages arrive, each with an ID, and the heartbeat comments sent every 15 seconds carry no ID. (tightened) |
| AT-EVT-16 | FR-11.4; P-MIG-13 | integration | M0 | M0-11 | yes | Given a client disconnected for 200 events, when it reconnects with its last sequence, then it receives the 200 in order with no gap or repeat. |
| AT-EVT-17 | FR-11.5 | integration | M0 | M0-11 | yes | Given a resume sequence outside the replay window, when the client reconnects, then it gets one `stream.reset` message and no replay. |
| AT-EVT-18 | FR-11.6 | integration, web | M1 | M0-11, M1-13 | yes | Given 20 forced disconnects across 5,000 events, when the client finishes, then each sequence was applied exactly once, in order. |
| AT-EVT-19 | FR-11.7 | integration | M0 | M0-11 | yes | Given one stalled subscriber, when events flow, then the other subscriber still receives each within 1 second and the stalled one later resumes with no gap. |
| AT-EVT-20 | FR-11.8 | integration/perf | M0 | M0-11 | yes | Given 1,000 events, when timed, then commit-to-receipt latency is under 1 second at the 95th percentile. |
| AT-EVT-21 | FR-12.1, FR-12.2; P-MIG-14 | unit | M1+ | M1-10 | yes | Given a fake clock at 07:00, when the digest job runs, then one digest covering the prior 24 hours matches the golden file. |
| AT-EVT-22 | FR-12.4, FR-12.7; P-MIG-14 | unit | M1 | M1-10 | yes | Given three fixture days, when the health score is computed, then it matches the hand-calculated values and the explanation's contributions sum to the score. |
| AT-EVT-23 | FR-12.5 | unit | M1 | M1-10 | yes | Given no speed tests, when the score is computed, then it is rescaled over 75 points; given only 45 points available, then it shows "insufficient data". |
| AT-EVT-24 | FR-12.6 | unit | M1 | M1-10 | yes | Given scores of 69.9, 70.0, 89.9 and 90.0, when banded, then they are poor, fair, fair and good. |
| AT-EVT-25 | FR-13.1, FR-13.2 | integration | M1 | M1-02, M1-08 | yes | Given a fresh install, when a new device appears, an integration fails, an integration locks and the router host key changes, then four notifications are sent, and none for other alert types. |
| AT-EVT-26 | FR-13.4 | unit | M1 | M1-08 | yes | Given 20 qualifying alerts in 10 minutes, when notified, then 6 notifications plus 1 summary are sent. |
| AT-EVT-27 | FR-13.5 | unit | M1 | M1-08 | yes | Given a captured notification, when inspected, then it contains no MAC address or part of one (including the last three bytes in the display name of an unnamed device), no IP address and no canary. (tightened) |
| AT-EVT-28 | FR-13.6 | integration | M1 | M1-08 | yes | Given notifications refused by the Mac, when an alert opens, then system health shows "notifications blocked" and the alert is in the UI. |
| AT-EVT-29 | FR-10.5, NFR-6.10; P-MIG-12, P-MIG-34 | integration, e2e | M1; MCP leg M5 | M1-10, M1-14, M5-03 | yes | Given the fixture, when CLI status, UI status and MCP status are read, then the unseen count and open counts are identical. |
| AT-EVT-30 | FR-38.10; P-MIG-11 | migration | M2 | M2-01 | yes | Given the v1 snapshot, when imported, then the event count matches the snapshot's, the alert count matches it less the `device_reconnected` rows (imported as events), states follow the mapping table with zero imported alerts open, imported events are flagged `imported` and never appear on the stream, and no notification is sent. |
| AT-EVT-31 | FR-9.5; P-MIG-11 | integration | M1 | M1-09, M1-10 | yes | Given the event fixture and a device with a scripted 7-day presence sequence, when events are listed by time range, category, type, subject, severity and group, then each query returns exactly the expected events, and the 1, 7 and 30 day timelines match the script. (added in test plan) |
| AT-EVT-32 | FR-9.6 | integration | M1 | M1-07 | yes | Given a router fake neighbor entry that turns `FAILED`, when the "device left" event is produced, then its evidence shows source `router_neigh`, the neighbor state, the evidence grade and the cycle number; a resync transition keeps its `resync` mark. (added in test plan) |
| AT-EVT-33 | FR-10.1 | integration | M1+ | M0-10, M1-08, M2-14, M3-01, M5-01 | yes | Given each alert type in the FR-10.1 table, when its fake condition is driven, then the alert opens with the listed dedup key and severity, and auto-resolves under the listed condition, or stays open where the table says never. (added in test plan) |
| AT-EVT-34 | FR-12.3 | integration, e2e | M1; MCP leg M5 | M1-10, M1-11, M1-14, M5-03 | yes | Given a stored digest for a date, when it is read through the UI, `hs digest --date <date> --json` and MCP, then the three are identical. (added in test plan) |
| AT-EVT-35 | FR-12.8, NFR-10.60 | unit | M1 | M0-16, M1-10 | yes | Given a changed health score default without a regenerated `docs/reference/health-score.md`, when the docs-truth check runs, then it fails. (added in test plan) |
| AT-EVT-36 | FR-13.3 | unit | M1 | M1-08 | yes | Given the alert lifecycle test with the notifier fake, when every transition of FR-10.3 runs, then a notification is sent only on open, on reopen by recurrence and on snooze end with the condition active, and never on seen, acknowledge, snooze, suppressed or `resync` alerts, or deduplicated recurrences. (added in test plan) |
| AT-EVT-37 | NFR-6.10 | integration, e2e | M1 | M0-10, M1-10, M1-14 | yes | Given the fixture, when `hs status --json` and the UI status panel are read, then open alerts by severity, the unseen count, the last event sequence, events in the last hour, stream subscribers, replays and resyncs in the last hour, and notification failures are identical. (added in test plan) |
| AT-EVT-38 | NFR-6.11 | integration | M1 | M0-08, M1-08 | yes | Given an integration fake that fails and then recovers, when its health changes, then a failed event and a recovered event are recorded and the status shows the new last-success time. (added in test plan) |
| AT-EVT-39 | NFR-6.12 | integration | M1 | M0-11, M1-08 | yes | Given the lifecycle test plus stream connects, disconnects, replays and resyncs, when the log is captured, then it has one structured line per transition and per stream change, each with IDs, and the canary check passes. (added in test plan) |
| AT-EVT-40 | NFR-6.13 | integration | M1 | M0-07, M1-10 | yes | Given a digest job that throws, when it runs, then the run is recorded with time, duration and result `failed`, one `job_failed` alert opens, and the failure is logged. (added in test plan) |
| AT-EVT-41 | FR-34.2; P-MIG-15 | integration | M1 | M1-12 | yes | Given presence events aged 89, 91 and 729 days, a data event aged 8 days and a presence event aged 731 days, when a confirmed retention run executes, then the first three remain and the last two are deleted. (added in test plan) |

### 4.3 Mesh Wi-Fi (Deco) (`AT-MESH`, [component PRD](../prd/components/PRD-mesh-wifi-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-MESH-01 | FR-14.1, FR-14.2; P-MIG-16 | contract | M2 | M2-05 | yes | Given a node-list fixture, when a poll runs, then node records, roles, firmware and health match the fixture. |
| AT-MESH-02 | FR-14.3; P-MIG-16 | contract | M2 | M2-05, M2-06 | yes | Given a satellite with wireless backhaul and no signal field, when topology is read, then the edge is wireless and signal is "not reported". |
| AT-MESH-03 | FR-14.4; P-MIG-17 | contract | M2 | M2-05 | yes | Given the client list endpoint is unavailable, when the map is built, then it comes from per-node queries and is labelled `per_node`. |
| AT-MESH-04 | FR-14.5 | integration | M2 | M2-06 | yes | Given a client MAC not in the registry, when the map is applied, then no device record and no presence event are created. |
| AT-MESH-05 | FR-14.6 | integration | M2 | M2-06 | yes | Given a client seen on node A then node B, when two polls run, then one roam event is recorded. |
| AT-MESH-06 | FR-14.7, FR-4.2; P-MIG-06 | integration | M2 | M1-06, M2-06 | yes | Given a device pinned to node A and connected to node B, when the device is read, then pin match is `mismatch` and pin mode is `intent_only`. |
| AT-MESH-07 | FR-14.9 | integration | M2 | M2-06 | yes | Given the adapter is stalled, when topology is read, then the last snapshot and its age return within 200 ms and no login occurs. |
| AT-MESH-08 | NFR-5.20, NFR-5.60 | contract | M2 | M0-08, M2-05 | yes | Given repeated session loss, when 10 re-logins are needed in one simulated hour, then at most 3 logins happen and the rest are refused and logged. |
| AT-MESH-09 | FR-15.6 | contract | M2 | M2-05 | yes | Given two consecutive auth failures, when the next poll is due, then no login is attempted, the breaker is `locked` with health `auth_failed` and reason `lockout_guard`, and one alert exists. |
| AT-MESH-10 | FR-15.6 | contract | M2 | M2-05 | yes | Given an "account locked" response, when it is received, then the adapter stops immediately regardless of the failure count. |
| AT-MESH-11 | FR-15.3, FR-15.4 | contract | M2 | M2-05 | yes | Given the cloud fallback is off, when the local API fails repeatedly, then the cloud fake receives zero requests. |
| AT-MESH-12 | FR-15.4, NFR-5.21 | contract | M2 | M2-05 | yes | Given the cloud fallback is on, when local logins keep failing, then cloud logins stay within 1 per hour and 4 per day. |
| AT-MESH-13 | NFR-5.24, NFR-5.60 | integration | M2 | M0-08, M2-05 | yes | Given the service restarts mid-hour, when logins are attempted, then the budget count from before the restart still applies. |
| AT-MESH-14 | FR-15.8, FR-16.1; P-MIG-19 | integration, e2e | M3; MCP leg M5 | M3-04, M3-07, M5-03 | yes | Given mesh steering is unverified (not supported, reason `not_verified`), when the UI, CLI and MCP list actions, then none offers steering. |
| AT-MESH-15 | FR-16.2, FR-16.6, FR-31.3; P-MIG-19 | contract | M3 | M3-04 | yes | Given a steering write the fake accepts but does not apply, when read-back runs, then the result is `failed` and audited. |
| AT-MESH-16 | FR-16.4, FR-16.6; P-MIG-20 | contract | M3 | M3-04 | yes | Given a single-node reboot, when the node goes offline and returns in 2 minutes, then the result is `verified` and audited. |
| AT-MESH-17 | FR-16.4 | contract | M3 | M3-04 | yes | Given a reboot whose node never returns, when 5 minutes pass, then the result is `failed` and an alert is raised. |
| AT-MESH-18 | FR-16.3, FR-28.7 | integration | M3 | M3-01, M3-04 | yes | Given a request to reboot all nodes, when confirmed without the PIN or without the typed scope, then it is refused. |
| AT-MESH-19 | FR-16.8 | integration | M3; MCP leg M5 | M2-05, M3-04, M5-03 | yes | Given no proven Wi-Fi write path, when any surface lists Wi-Fi actions, then only reads are offered. |
| AT-MESH-20 | FR-16.8, FR-15.9 | contract | M2 | M2-05 | yes | Given a Wi-Fi settings fixture with a password, when it is read, then the password is absent from storage, logs and responses. |
| AT-MESH-21 | FR-16.9 | integration | M2 | M1-06, M2-06 | yes | Given rename is unproven, when I rename a device, then the name changes in HomeSentinel and no Deco call is made. |
| AT-MESH-22 | FR-15.9, NFR-2.61 | integration/security | M3 | M2-05, M3-04 | yes | Given planted canary tokens in the Deco fake, when a full poll, control and failure cycle runs, then no canary appears in any output. |
| AT-MESH-23 | FR-16.11, FR-40.1 | integration | M2 | M2-06 | yes | Given parallel-run mode, when 24 simulated hours pass, then the Deco fake records zero requests. |
| AT-MESH-24 | FR-16.12, FR-39.8 | integration | M2 | M2-05, M2-10 | yes | Given parallel-run mode, when I run the supervised verification login, then exactly one login and no writes occur and the adapter is disabled again. |
| AT-MESH-25 | FR-16.13, FR-40.6 | migration | M4 | M4-05 | yes | Given cutover, when the cutover command runs, then Deco polling starts only after v1 is confirmed stopped. |
| AT-MESH-26 | FR-15.7 | contract | M2 | M2-05 | yes | Given the firmware version changes between polls, when the next session starts, then capabilities are re-detected and an `integration.capabilities_changed` event is recorded. |
| AT-MESH-27 | FR-14.1, FR-16.9; P-MIG-18 | integration | M2 | M2-06 | yes | Given I name a mesh node in HomeSentinel, when later polls run, then the node keeps my name, the Deco fake receives no rename, and the name survives a restart (FR-14.1, FR-16.9; parity P-MIG-18). |
| AT-MESH-28 | FR-16.14, FR-22.16 | contract | M3 | M2-13, M3-09 | yes | Given the client rename capability is unproven, when a sync apply to the Deco is requested, then it is refused naming the unverified write path and the Deco fake receives no call (FR-16.14). |
| AT-MESH-29 | FR-16.14, FR-22.18 | contract | M3 | M3-09 | yes | Given a proven rename on a fake that keeps the name for one poll and reverts it on the next, when the apply is verified, then the result is `failed`; given a fake that keeps it for both polls, then `verified` (FR-16.14). |
| AT-MESH-30 | FR-14.2 | contract | M2 | M2-05 | yes | Given node fixtures for `online`, `degraded` (a backhaul problem, and a stale reading) and `offline`, when a poll runs, then each node reports the expected health and reason. (added in test plan) |
| AT-MESH-31 | FR-14.7 | integration | M2 | M2-06 | yes | Given a pinned device and the Deco adapter disabled (parallel-run mode), when the device is read, then pin match is `unknown` and pin mode is `intent_only`. (added in test plan) |
| AT-MESH-32 | FR-14.8 | unit, integration | M2 | M2-06 | yes | Given the topology fixture, when topology is read, then the response is structured data (nodes, clients, edges, edge type, backhaul attributes), and a dependency check finds no plotting or image library in the lock file. (added in test plan) |
| AT-MESH-33 | FR-14.10 | unit | M2 | M0-07, M2-06 | yes | Given a 120 second poll interval and a fake poll that takes 150 seconds, when the scheduler runs, then no second poll starts while one runs; given an interval of 30 seconds, then settings validation fails with the 60 second minimum. (added in test plan) |
| AT-MESH-34 | FR-15.1 | contract | M3 | M2-05, M3-04 | yes | Given concurrent node, client and topology reads plus one control action, when they run against the Deco fake, then the fake records exactly one login. (added in test plan) |
| AT-MESH-35 | FR-15.2 | contract | M2 | M2-05 | yes | Given a non-authentication error fixture, when it is returned, then the adapter backs off and makes no login. (added in test plan) |
| AT-MESH-36 | FR-15.3 | contract, integration | M2 | M2-05, M2-10 | yes | Given repeated failures of the local endpoint, when polls continue, then no endpoint rediscovery runs; when I run the explicit rediscover action, then it runs once and is audited. (added in test plan) |
| AT-MESH-37 | FR-15.5 | unit | M2 | M0-08, M2-05 | yes | Given a Deco failure sequence on a simulated clock, when the runner computes delays, then each delay lies between 0 and `min(1800, 30 * 2^(n-1))` seconds for the n-th consecutive failure. (added in test plan) |
| AT-MESH-38 | FR-15.10 | integration | M2 | M2-05, M2-10 | yes | Given the Deco fake after two logins and one failure, when Deco health is read, then state, last success, redacted last error, consecutive failures, logins used against each budget and breaker state match the fake. (added in test plan) |
| AT-MESH-39 | FR-16.3 | contract | M3 | M3-04 | yes | Given firmware with a per-node reboot, when I reboot one named satellite, then the fake receives one reboot for that node only, and reboot-all is a separate catalog action with its own confirmation. (added in test plan) |
| AT-MESH-40 | FR-16.4 | contract | M3 | M3-04 | yes | Given a reboot whose node is never seen offline before it reports online, when the verify window ends, then the result is `unverified`. (added in test plan) |
| AT-MESH-41 | FR-16.5 | contract | M3 | M3-04 | yes | Given a main-node reboot during which the Deco endpoint is unreachable for 3 minutes, when verification resumes, then the failure counter is unchanged, no `integration_failure` alert opens, and the prepare response carries the connectivity warning. (added in test plan) |
| AT-MESH-42 | FR-16.7 | integration | M3 | M3-01, M3-04 | yes | Given one Deco control in flight, when a second control request arrives, then one is accepted and the other is rejected with a message naming the running action. (added in test plan) |
| AT-MESH-43 | FR-16.10 | integration | M2 | M2-06, M2-14 | yes | Given a Deco client name that differs from my friendly name, when a poll runs, then a suggestion is created, my name is unchanged, and the sync view shows the Deco name with its poll time. (added in test plan) |
| AT-MESH-44 | NFR-5.22 | unit | M2 | M0-08, M2-05 | yes | Given repeated session loss on a simulated clock, when re-logins are attempted, then no two Deco logins in the attempt log are less than 300 seconds apart. (added in test plan) |
| AT-MESH-45 | NFR-5.23 | unit | M2 | M0-02, M2-05 | yes | Given settings with `deco.login_budget_per_hour` of 0, 11 or 50, when validated, then each fails with a message naming the 1 to 10 range. (added in test plan) |

### 4.4 Cellular: gateway and speed (`AT-CELL`, [component PRD](../prd/components/PRD-cellular-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-CELL-01 | FR-17.2; P-MIG-21 | contract | M2 | M2-03 | yes | Given a gateway cellular fixture, when status is read, then band, CA bands and count, RSRP, RSRQ, SINR, PCI, cell ID, MCC and MNC are returned with units. |
| AT-CELL-02 | FR-17.3; P-MIG-21 | integration | M2 | M2-03 | yes | Given the default schedule, when one simulated hour passes, then 12 radio samples are stored. |
| AT-CELL-03 | FR-17.4 | contract | M2 | M2-03 | yes | Given a read that is only available over JSON-RPC and repeated session expiry, when 10 re-logins are needed in an hour, then at most 6 JSON-RPC logins happen; given every read available over SSH, then no JSON-RPC login happens. |
| AT-CELL-04 | FR-17.5, FR-17.6, FR-1.2 | contract | M1 | M1-02 | yes | Given a changed host key on the fake, when SSH connects, then the connection is refused, a security alert shows both fingerprints, and no command runs. |
| AT-CELL-05 | FR-17.5, FR-17.7 | unit, contract | M1+ | M1-02, M3-02 | yes | Given the code under test, when SSH connections are created, then none auto-accepts a host key and none uses password auth except the key reinstall handler (static check plus fake). |
| AT-CELL-06 | FR-17.7 | contract | M3 | M1-04, M3-02 | yes | Given the fake rejects the key after an uptime reset, when presence or radio reads run, then health is `auth_failed` with reason `key_rejected` and the reinstall action is offered. |
| AT-CELL-07 | FR-17.5, FR-39.11 | contract | M3 | M3-02 | yes | Given a reinstall action with the PIN and step-up, when it runs, then the key is reinstalled using the Keychain password over the pinned host key and the next key login succeeds. |
| AT-CELL-08 | FR-18.1, FR-1.3; P-MIG-22 | integration | M2 | M2-16 | yes | Given a reservation on the gateway that is not in the database, when the device is read, then the reservation is shown. |
| AT-CELL-09 | FR-18.3 | unit | M3 | M3-02 | yes | Given a reservation request for an IP outside the subnet, already reserved for another MAC, equal to the gateway, or equal to the network or broadcast address, when validated, then it is rejected with a reason and no write. (tightened) |
| AT-CELL-10 | FR-18.5, FR-30.1; P-MIG-22 | contract | M3 | M3-02 | yes | Given a valid reservation write, when read-back matches, then the result is `verified` and one audit entry exists. |
| AT-CELL-11 | FR-18.5, FR-31.3 | contract | M3 | M3-02 | yes | Given a fake that ignores the reservation write, when read-back runs, then the result is `failed`. |
| AT-CELL-12 | FR-18.7, FR-40.1 | integration | M3 | M3-01, M3-02 | yes | Given parallel-run mode, when a reservation write is requested, then it is refused. |
| AT-CELL-13 | FR-19.1, FR-19.2; P-MIG-23 | contract | M2 | M2-04 | yes | Given an Ookla JSON fixture, when a test completes, then the stored result has all fields and a radio snapshot from within 60 seconds before the start. |
| AT-CELL-14 | FR-19.4; P-MIG-23 | integration | M2 | M2-04 | yes | Given a running test, when an on-demand test is requested, then the running test is returned and no second test starts. |
| AT-CELL-15 | FR-19.5 | contract | M2 | M2-04 | yes | Given another speed test process on the gateway, when a scheduled test is due, then it is recorded as `skipped_busy`. |
| AT-CELL-16 | FR-19.3 | unit | M2 | M0-02, M2-04 | yes | Given an interval of 10 minutes, when settings are validated, then they fail with the 15-minute minimum. |
| AT-CELL-17 | FR-19.8; P-MIG-24 | unit | M2 | M2-04 | yes | Given a month of fixture tests, when hourly profiles are computed, then they match the reference calculation. |
| AT-CELL-18 | FR-19.9 | unit | M2 | M2-04 | yes | Given 29 tests in the window, when correlation is requested, then "not enough data" is returned. |
| AT-CELL-19 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (booster poll). |
| AT-CELL-20 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (booster response shape). |
| AT-CELL-21 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (MGC write). |
| AT-CELL-22 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (RF switch automatic revert). |
| AT-CELL-23 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (RF switch PIN). |
| AT-CELL-24 | FR-20.12, FR-34.3 | integration | M2 | M1-12, M2-03 | yes | Given 60 days of radio samples, when downsampling runs, then raw rows older than 30 days (other than those linked to a kept speed test) are replaced by hourly summaries that match the reference. |
| AT-CELL-25 | FR-20.14, FR-34.3 | integration | M2 | M1-12 | yes | Given downsampling is interrupted, when it reruns, then summaries are identical and no hour is lost. |
| AT-CELL-26 | FR-20.15, FR-38.11 | migration | M2 | M2-01 | yes | Given the v1 snapshot, when the import runs, then the report counts every speed test before retention runs. |
| AT-CELL-27 | FR-19.10, FR-40.1 | integration | M2 | M2-04 | yes | Given parallel-run mode, when a simulated day passes, then v2 runs no scheduled speed test. |
| AT-CELL-28 | NFR-2.61 | integration/security | M2 | M0-14, M2-03 | yes | Given planted canary credentials for the gateway, when a full cycle runs, then no canary appears in any output. |
| AT-CELL-29 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (booster "keep"). |
| AT-CELL-30 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (booster control classes). |
| AT-CELL-31 | FR-17.1 | contract | M2 | M2-03 | yes | Given a gateway status fixture with some fields absent, when status is read, then model, firmware version, uptime, WAN state, connection type, external IP and data counters are returned where reported, and the absent ones read "not reported". (added in test plan) |
| AT-CELL-32 | FR-17.6 | contract, integration | M3 | M1-02, M3-02 | yes | Given a host key mismatch, when presence, radio and reservation jobs run, then no SSH command executes; when I re-pin with the PIN and the typed target, then one audit entry exists and the next read succeeds. (added in test plan) |
| AT-CELL-33 | FR-17.8 | contract | M2 | M2-03 | yes | Given a firmware-change fixture, when the next connection starts, then gateway capabilities (JSON-RPC modules, reservation write path, Ookla CLI presence and version) are re-detected and an `integration.capabilities_changed` event is recorded. (added in test plan) |
| AT-CELL-34 | FR-17.9 | unit | M1 | M0-02, M1-02 | yes | Given `router.host` set to a public address, or to an address outside `site.subnet`, when settings are validated, then validation fails naming the key. (added in test plan) |
| AT-CELL-35 | FR-17.10 | integration | M2 | M1-02, M2-03, M2-16 | yes | Given a presence cycle and a reservation read in the same minute, when both run, then the router fake records one SSH connection. (added in test plan) |
| AT-CELL-36 | FR-18.2 | contract | M3 | M3-02 | yes | Given add, change and remove requests for one device, when each is confirmed, then the gateway fake records exactly one reservation change per action. (added in test plan) |
| AT-CELL-37 | FR-18.4 | integration | M3 | M3-01, M3-02 | yes | Given a reservation change, when it is prepared, then the prepare response contains the before and after states. (added in test plan) |
| AT-CELL-38 | FR-18.6 | integration | M2 | M2-16 | yes | Given gateway reservations for a MAC unknown to the registry and for a MAC unseen for 91 days, when reservations are read, then both are listed under "orphaned or stale" and no write is sent. (added in test plan) |
| AT-CELL-39 | FR-19.3 | unit | M2 | M2-04 | yes | Given quiet hours from 01:00 to 06:00 on a fake clock, when a day of scheduled tests runs, then no test starts inside the quiet hours. (added in test plan) |
| AT-CELL-40 | FR-19.6 | contract | M2 | M2-04 | yes | Given an Ookla CLI error fixture, when a scheduled test fails, then a result with status `failed` and the redacted error is stored, and no retry runs before the next interval. (added in test plan) |
| AT-CELL-41 | FR-19.7 | unit | M2 | M2-04 | yes | Given recent tests with known byte counts, when the monthly estimate is computed, then it equals average bytes per test times tests per month at the current interval, within 1 percent. (added in test plan) |
| AT-CELL-42 | FR-19.9 | unit | M2 | M2-04 | yes | Given a synthetic set of 60 tests in which download rises with SINR, when correlation is requested, then the SINR rank correlation is positive and the sample count is 60. (added in test plan) |
| AT-CELL-43 | FR-19.10 | migration | M4 | M2-01, M4-05 | yes | Given v1 speed tests recorded during the parallel run, when the final incremental import of cutover runs, then each is imported once and none is duplicated. (added in test plan) |
| AT-CELL-44 | FR-20.13 | integration | M2 | M1-12, M2-04 | yes | Given a 3-year speed test fixture, when retention runs, then results from the last 2 years are kept and older results are replaced by daily summaries. (added in test plan) |
| AT-CELL-45 | FR-20.16 | integration | M2 | M1-12, M2-03 | yes | Given radio state-change events older than 30 days, when the raw radio purge runs, then the events remain. (added in test plan) |
| AT-CELL-46 | FR-20.17; P-MIG-26 | integration, e2e | M2 | M2-07 | yes | Given the default settings, when a simulated day passes, then the HiBoost fake records zero calls and the Cellular and Speed page has no booster section (FR-20.17). |
| AT-CELL-47 | FR-20.18, FR-20.19, FR-40.1; P-MIG-26 | contract, integration | M2 | M2-07 | yes | Given HiBoost enabled, primary mode and a recorded fixture, when polls run for a simulated hour, then status and every field of FR-20.18 are stored per band with 12 readings each, and a missing field shows "not reported"; given parallel-run mode, then no poll runs, `POST /integrations/hiboost/test` and `POST /secrets/verify` for `hiboost` return 409 `shadow_mode`, `POST /secrets/verify` without a name leaves HiBoost out, and the HiBoost fake records zero calls; when retention runs, then raw samples older than 365 days are deleted and no summary is written (FR-20.18, FR-20.19). (tightened) |
| AT-CELL-48 | FR-20.20; P-MIG-26 | contract | M2; MCP leg M5 | M2-07, M5-03 | yes | Given HiBoost enabled, when the action catalog, the adapter's capabilities and the UI, CLI and MCP surfaces are listed, then none offers a booster write (FR-20.20). |
| AT-CELL-49 | FR-20.21; P-MIG-26 | contract, integration | M2 | M2-07 | yes | Given HiBoost enabled and a fake that fails, repeats login errors or returns a renamed field, when polls run, then logins stay within budget, health shows the reason, the last reading is kept, and gateway and speed reads succeed (FR-20.21). |
| AT-CELL-50 | FR-20.22; P-MIG-26 | unit | M2 | M2-07 | yes | Given the import graph, when it is checked, then only the adapter registry and the hosting page depend on the HiBoost modules (FR-20.22). |
| AT-CELL-51 | FR-20.23, FR-38.11; P-MIG-26 | migration | M2 | M2-07 | yes | Given a snapshot with booster history, when the import runs with HiBoost on, then the imported count equals the snapshot's; when it runs with HiBoost off, then no booster row is imported and the archive file holds every row (FR-20.23). |

### 4.5 Name sync (`AT-ALX`, [component PRD](../prd/components/PRD-alexa-smart-home-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-ALX-01 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (endpoint import). |
| AT-ALX-02 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (inventory refresh). |
| AT-ALX-03 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (link suggestions). |
| AT-ALX-04 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (identify wizard). |
| AT-ALX-05 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (one link per endpoint). |
| AT-ALX-06 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (smart home power control). |
| AT-ALX-07 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (lock PIN check). |
| AT-ALX-08 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (lock control surfaces). |
| AT-ALX-09 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (session expiry). |
| AT-ALX-10 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (session renewal). |
| AT-ALX-11 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (discovery parity). |
| AT-ALX-12 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (snapshot canary scan). |
| AT-ALX-13 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (bridge signatures). |
| AT-ALX-14 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (command deduplication). |
| AT-ALX-15 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (home side paused). |
| AT-ALX-16 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (voice reboot request). |
| AT-ALX-17 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (home side offline). |
| AT-ALX-18 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (no security device in discovery). |
| AT-ALX-19 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (legacy account link token). |
| AT-ALX-20 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (migrated refresh token). |
| AT-ALX-21 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (strict token mode). |
| AT-ALX-22 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (rejected token request). |
| AT-ALX-23 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (authorization endpoint). |
| AT-ALX-24 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (bridge deployment rollback). |
| AT-ALX-25 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (home security adapter). |
| AT-ALX-26 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (cloud store canary scan). |
| AT-ALX-27 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (end of the token migration window). |
| AT-ALX-28 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (account link unchanged). |
| AT-ALX-29 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (unverified command result). |
| AT-ALX-30 | FR-22.12, FR-22.22, FR-38.18; P-MIG-41 | migration | M2 | M2-01, M2-14 | yes | Given the synthetic full scenario imported, when the first drift check runs, then every Deco name is matched by MAC, and the in-sync and drift counts equal the counts computed from the scenario's data (FR-22.12, FR-22.22). |
| AT-ALX-31 | FR-22.13, FR-22.14; P-MIG-41 | integration, e2e | M2; MCP leg M5 | M2-14, M2-15, M5-03 | yes | Given a fixture with one item of each drift kind, when the sync view is read in the UI, the CLI with `--json` and MCP, then each kind shows its proposed action and the three surfaces report the same counts (FR-22.13, FR-22.14). |
| AT-ALX-32 | FR-22.14 | integration | M2 | M2-14 | yes | Given a counting Deco fake, when the sync view loads and a drift check runs, then no Deco call is made (FR-22.14). |
| AT-ALX-33 | FR-22.15; P-MIG-41 | integration | M3 | M3-08 | yes | Given a device without a friendly name and a Deco name, when I apply the HomeSentinel name, then the friendly name is set, the result is `verified` and the field history says "from Deco" (FR-22.15). |
| AT-ALX-34 | FR-22.16; P-MIG-41 | integration | M3 | M2-14, M3-09 | yes | Given the Deco write capability unproven, when I open a name-differs item and try to apply it to the Deco, then the item shows Deco app instructions and the apply is refused naming the unverified write path (FR-22.16). |
| AT-ALX-35 | FR-22.18, FR-22.16 | contract | M3 | M3-09 | yes | Given a proven Deco write on the fake, when an apply runs and the next poll shows the name but the poll after it shows the old name, then the result is `failed`; when both polls show it, `verified` (FR-22.18). |
| AT-ALX-36 | FR-22.19, FR-22.11 | integration | M3; alert leg M2 | M2-14, M3-08 | yes | Given auto-apply off, when a check finds 5 new drift items for Deco, then one `sync_drift` alert exists and no name changed; given auto-apply on for HomeSentinel, then only items without a friendly name are applied, each audited with the system as confirmer (FR-22.19). |
| AT-ALX-37 | FR-22.20 | unit | M2 | M2-14 | yes | Given an ignored item, when a check runs with unchanged names, then it stays ignored; when the Deco name changes, then it reopens (FR-22.20). |
| AT-ALX-38 | FR-22.21, FR-16.7 | integration | M3 | M3-09 | yes | Given 20 queued Deco applies with a proven write, when they run, then they run one at a time and logins stay within the Deco budget; given parallel-run mode, a Deco apply is refused and a HomeSentinel apply succeeds (FR-22.21). |
| AT-ALX-39 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (speaker MAC import). |
| AT-ALX-40 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (hand-set endpoint MAC). |
| AT-ALX-41 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (inventory request budget). |
| AT-ALX-42 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (apply an Alexa name). |
| AT-ALX-43 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (link audit entries). |
| AT-ALX-44 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (linked pair display). |
| AT-ALX-45 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (session check). |
| AT-ALX-46 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (changed response shape). |
| AT-ALX-47 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (capability probe). |
| AT-ALX-48 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (candidate link). |
| AT-ALX-49 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (Alexa rename). |
| AT-ALX-50 | FR-22.18 | contract | M3 | M3-09 | yes | Given a proven Deco write and a verify window that holds only one poll after the apply, when the window ends with the name present, then the result is `unverified` (FR-22.18). |
| AT-ALX-51 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (periodic pushes). |
| AT-ALX-52 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (exposed endpoint settings). |
| AT-ALX-53 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (command latency). |
| AT-ALX-54 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (expired command). |
| AT-ALX-55 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (expired voice request). |
| AT-ALX-56 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (forged directive). |
| AT-ALX-57 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (state while away). |
| AT-ALX-58 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (voice answers). |
| AT-ALX-59 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (bridge backoff). |
| AT-ALX-60 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (recorded directive replay). |
| AT-ALX-61 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (token issue). |

### 4.6 Insights (`AT-INS`, [component PRD](../prd/components/PRD-insights-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-INS-01 | FR-25.2 | unit | M5 | M5-01 | yes | Given the same fixture and settings, when each detector runs twice, then the findings are identical. |
| AT-INS-02 | FR-25.10; P-MIG-25 | unit | M5 | M5-01 | yes | Given 6 tests with median download at 65 percent of the bucket baseline, when D1 runs, then one `warning` finding with test IDs and both medians is opened. |
| AT-INS-03 | FR-25.10 | unit | M5 | M5-01 | yes | Given 6 tests at 72 percent of baseline, when D1 runs, then no finding is opened. |
| AT-INS-04 | FR-25.10; P-MIG-25 | unit | M5 | M5-01 | yes | Given 3 failed tests out of the last 6, when D1 runs, then a finding is opened with the failures as evidence. |
| AT-INS-05 | FR-25.11 | unit | M5 | M5-01 | yes | Given RSRP 7 dB below its 7-day median for 30 minutes, when D2 runs, then a finding is opened; given 5 dB, none is. |
| AT-INS-06 | FR-25.11 | unit | M5 | M5-01 | yes | Given a CA count drop sustained for 30 minutes, when D2 runs, then a finding cites the CA change. |
| AT-INS-07 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (D3 booster overload). |
| AT-INS-08 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (D3 booster oscillation). |
| AT-INS-09 | FR-25.13 | unit | M5 | M5-01 | yes | Given 3 new devices within 20 minutes including 2 randomized MACs, when D4 runs, then one finding reports 3 devices with 2 randomized. |
| AT-INS-10 | FR-25.14 | unit | M5 | M5-01 | yes | Given 6 join or leave transitions within an hour for one device, when D5 runs, then one finding is opened; for a device flagged "roams", none is. |
| AT-INS-11 | FR-25.15 | unit | M5 | M5-01 | yes | Given 6 errors in 15 minutes against a 7-day average of 1, when D6 runs, then a finding is opened; an authentication failure alone opens a `critical` finding. |
| AT-INS-12 | FR-25.16 | unit | M5 | M5-01 | yes | Given a flagged always-on device absent for 45 minutes with a longest prior absence of 5 minutes, when D7 runs, then a finding is opened. |
| AT-INS-13 | FR-25.16 | unit | M5 | M5-01 | yes | Given a watched device (events FR-10.2), when it is absent, then D7 opens no finding. |
| AT-INS-14 | FR-25.6 | unit | M5 | M5-01 | yes | Given the app reports "away", when presence detectors run, then D4, D5 and D7 open no findings. |
| AT-INS-15 | FR-25.3 | unit | M5 | M5-01 | yes | Given a condition that persists for 6 hours, when detectors run repeatedly, then one finding exists with an updated last confirmed time. |
| AT-INS-16 | FR-25.4 | unit | M5 | M5-01 | yes | Given a cleared finding whose condition returns after 30 minutes, when the detector runs, then nothing reopens; after 2 hours a new finding is created. |
| AT-INS-17 | FR-25.9 | unit | M5 | M5-01 | yes | Given a new finding, when it is produced, then one hand-off event reaches the events component and this component raises no alert. |
| AT-INS-18 | FR-25.18 | migration | M5 | M2-01, M5-01 | yes | Given the v1 import completes, when the backfill runs, then findings are flagged `backfilled` and no alert is raised. |
| AT-INS-19 | FR-26.1 | contract | M5 | M5-02 | yes | Given no model configured, when a finding is explained, then the deterministic text is returned and no model request is made. |
| AT-INS-20 | FR-26.2 | unit | M5 | M5-02 | yes | Given a non-loopback model endpoint, when settings load, then validation fails. |
| AT-INS-21 | FR-26.6, NFR-2.61 | unit | M5 | M5-02 | yes | Given planted canaries, MACs, a public IP and cell identity in evidence, when a prompt is built, then none of them appears in it. |
| AT-INS-22 | FR-26.8 | unit | M5 | M5-02 | yes | Given a fake model output with a number not in the input, when the guard runs, then the output is discarded and the template text is shown with a note. |
| AT-INS-23 | FR-26.9 | contract | M5 | M5-02 | yes | Given a fake model that hangs, when an explanation is requested, then the template text is returned after 60 seconds and model health shows the timeout. |
| AT-INS-24 | FR-26.7 | integration, e2e | M5 | M5-02, M5-03, M5-04 | yes | Given a model explanation, when it is shown in the UI, CLI or MCP, then it carries the "model-written" label, the model name and the viewable input. |
| AT-INS-25 | FR-26.11 | integration | M5 | M5-02 | yes | Given the model is off at the weekly time, when the weekly job runs, then a deterministic summary with every facts field is stored. |
| AT-INS-26 | FR-26.12 | web, integration | M5 | M5-03, M5-04 | yes | Given a model output containing HTML markup, when it is rendered, then it shows as literal text. |
| AT-INS-27 | FR-26.14, FR-26.16 | integration | M5 | M5-02 | yes | Given the golden set and a fake model, when the evaluation command runs in CI, then the automatic rubric items are scored and the run needs no model endpoint. |
| AT-INS-28 | FR-25.1 | unit | M5 | M5-01 | yes | Given the golden set, when every detector runs, then each finding has detector ID and version, subject, severity, window, rule text with the thresholds used, evidence values and references, opened and last confirmed times, and state. (added in test plan) |
| AT-INS-29 | FR-25.5 | integration/perf | M5 | M5-01 | yes | Given the full fixture (500 devices, 14 days of history), when a detector run starts after a presence cycle and in the 5-minute sweep, then each run completes in under 2 seconds and submits one write batch. (added in test plan) |
| AT-INS-30 | FR-25.6 | unit | M5 | M5-01 | yes | Given the gateway adapter unhealthy, when detectors run on data that would fire them, then D1, D2, D4, D5 and D7 open no new findings and D6 does. (added in test plan) |
| AT-INS-31 | FR-25.7 | unit | M5 | M5-01 | yes | Given a changed threshold, a disabled detector and an out-of-range threshold, when settings load and detectors run, then the next finding records the new rule text, the disabled detector produces nothing, and the out-of-range value fails validation. (added in test plan) |
| AT-INS-32 | FR-25.8 | unit | M5 | M5-01 | yes | Given every golden finding, when its deterministic explanation renders, then it has no empty placeholder and contains one "what to check" line. (added in test plan) |
| AT-INS-33 | FR-25.17 | unit | M5 | M5-01 | yes | Given the golden suite, when it is inventoried, then D1, D2 and D4 to D7 each have at least one positive case, one negative case and one case on each threshold boundary, and all pass. (added in test plan) |
| AT-INS-34 | FR-26.3 | contract | M5 | M5-02 | yes | Given a fake model, when explanations and a weekly summary are produced, then every stored output records the model name and the version that Ollama reported. (added in test plan) |
| AT-INS-35 | FR-26.4 | unit | M5 | M0-14, M5-02 | yes | Given the import graph, when `tests/unit/test_import_graph.py` runs, then neither `domain/detectors/` nor `domain/actions.py` imports `domain/summaries.py`, and the model adapter offers no tool or action call. (added in test plan) |
| AT-INS-36 | FR-26.5 | unit | M5 | M5-02 | yes | Given each golden finding, when its prompt is built, then the prompt contains only allowlisted fields (the finding, the rule text, the evidence values needed and friendly names). (added in test plan) |
| AT-INS-37 | FR-26.8 | unit | M5 | M5-02 | yes | Given fake outputs longer than 120 words, naming a device or band not in the input, or containing a number not in the input, when the guard runs, then each is discarded and the deterministic text is shown with a note. (added in test plan) |
| AT-INS-38 | FR-26.10 | contract | M5 | M5-02 | yes | Given an unchanged finding, when an explanation is requested twice, then the fake model receives one request; after the evidence changes, then a new request is made. (added in test plan) |
| AT-INS-39 | FR-26.13 | unit | M5 | M5-01, M5-02 | yes | Given the golden fixture set, when it is inventoried and scanned, then it holds at least 20 findings covering D1, D2 and D4 to D7 and both severities, at least 3 weekly facts records, and passes the redaction check. (added in test plan) |
| AT-INS-40 | FR-26.15 | unit | M5 | M5-02 | yes | Given a score sheet with automatic and manual items, when the evaluation report is computed, then it marks a change accepted only if every output passes the automatic items and at least 90 percent pass the manual items. (added in test plan) |

### 4.7 Platform (`AT-PLAT`, [component PRD](../prd/components/PRD-platform-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-PLAT-01 | FR-27.2, NFR-1.60, NFR-4.73 | integration/security | M0+ | M0-10, M0-14 | yes | Given the service running with test config, when the socket test lists its listeners, then they are exactly `127.0.0.1:<server.port>` and the proxy listener (`127.0.0.1:<server.proxy_port>` or the Unix socket). |
| AT-PLAT-02 | FR-27.3; P-MIG-34 | integration | M0 | M0-07 | yes | Given a running instance, when a second start is attempted, then it exits with the "already running" code. |
| AT-PLAT-03 | FR-27.5; P-MIG-34 | integration | M0 | M0-07 | yes | Given a corrupted database copy, when the service starts, then it refuses and prints the restore command. |
| AT-PLAT-04 | FR-28.2 | integration | M0 | M0-10 | yes | Given a loopback request with no identity and no token, when it reaches the API, then it gets 401. |
| AT-PLAT-05 | FR-28.2, FR-28.3 | integration | M0 | M0-10 | yes | Given identity headers for a login not on the allowlist, when the request arrives, then it gets 403. |
| AT-PLAT-06 | FR-28.4 | integration/security | M0 | M0-10 | yes | Given valid identity headers, when a cross-origin POST arrives without the anti-CSRF token, then it is rejected. |
| AT-PLAT-07 | FR-28.5 | integration | M0 | M0-10, M0-13, M0-17 | yes | Given a rotated CLI token, when the old token is used, then it gets 401 and no output contains either token. |
| AT-PLAT-08 | FR-28.10 | integration | M3 | M3-01 | yes | Given a security action with a correct PIN but without the typed target name, when it is submitted, then it is refused. |
| AT-PLAT-09 | FR-28.8 | integration | M3 | M3-01 | yes | Given five wrong PINs within 15 minutes, when the correct PIN is sent, then it is refused and one alert exists. |
| AT-PLAT-10 | FR-28.11 | unit | M3+ | M3-01 | yes | Given the registry of actions, when the class check runs, then every action has exactly one class. |
| AT-PLAT-11 | FR-32.4 | integration | M3 | M3-06 | yes | Given a disruptive CLI command with no TTY, when it runs, then it exits 9 and nothing changes. |
| AT-PLAT-12 | FR-32.6 | integration | M3; MCP leg M5 | M3-01, M3-07, M5-03 | yes | Given an MCP request for a safe write, when I approve it in the UI, then it executes once and the audit shows actor MCP and approver UI. |
| AT-PLAT-13 | FR-32.6 | integration/security | M3; MCP leg M5 | M3-01, M5-03 | yes | Given an MCP request for a router host key re-pin (a security action), when it is submitted, then it is refused and never appears as pending. |
| AT-PLAT-14 | FR-28.13 | integration | M3 | M3-01 | yes | Given an approved MCP request past its expiry, when execution is attempted, then it is refused as `expired`. |
| AT-PLAT-15 | NFR-2.61, FR-29.2 | integration/security | M0+ | M0-14 | yes | Given planted canaries, when the full suite and canary scan run, then no canary appears in any sink, backup, fixture or the git tree. |
| AT-PLAT-16 | NFR-2.62 | integration | M0 | M0-04, M0-08 | yes | Given a fake error body containing a canary, when the adapter logs the failure, then the canary appears nowhere. |
| AT-PLAT-17 | FR-30.3 | integration | M0 | M0-12 | yes | Given a copy of the database with one audit entry altered, or one entry deleted, when `hs audit verify` runs, then it fails and names the first broken entry. (tightened) |
| AT-PLAT-18 | NFR-5.60, NFR-5.61 | contract | M0 | M0-08 | yes | Given a fake that always fails login, when an hour passes, including a service restart in the middle of it, then at most the configured budget of attempts is made and one alert is raised. (tightened) |
| AT-PLAT-19 | FR-31.3 | contract, integration | M3 | M0-08, M3-06 | yes | Given a fake whose write is accepted but state is unchanged, when the write runs, then the result is `unverified` and exit code 8. |
| AT-PLAT-20 | FR-31.4 | integration | M1 | M1-07, M1-14 | yes | Given every non-router adapter failing, when a presence cycle runs, then it completes and the UI loads. |
| AT-PLAT-21 | FR-32.1 | integration | M0+ | M0-13, M1-11, M1-12, M2-03, M2-06, M2-07, M5-02 | yes | Given every CLI command (from M2 including `hs hiboost status` and `hs hiboost history`, with HiBoost on), when run with `--json`, then each output validates against its schema. (tightened) |
| AT-PLAT-22 | FR-32.3 | integration | M1 | M1-11 | yes | Given the service stopped, when `hs devices list` and a write command run, then the read succeeds and the write exits 5. |
| AT-PLAT-23 | FR-33.1 | integration | M1 | M1-12 | yes | Given a write load, when the nightly backup runs, then the backup passes its integrity check. |
| AT-PLAT-24 | FR-33.3 | integration | M1 | M1-12 | yes | Given a backup, when data changes and `hs restore` runs, then counts and checksums equal the backup and a pre-restore copy exists. |
| AT-PLAT-25 | FR-34.4; P-MIG-15 | integration | M2 | M1-12, M2-01 | yes | Given a fresh v1 import, when the first retention run happens, then nothing is deleted and a dry-run report exists. |
| AT-PLAT-26 | FR-34.3; P-MIG-15 | integration | M1 | M1-12 | yes | Given an interrupted downsampling run, when it is inspected, then no raw rows were deleted without a verified aggregate. |
| AT-PLAT-27 | FR-35.1, FR-35.3 | unit | M0 | M0-02 | yes | Given a settings file with an invalid field or a secret-like field, when the service starts, then it refuses and names the field. |
| AT-PLAT-28 | FR-35.2 | unit | M0 | M0-01 | yes | Given a code change adding a private IP literal outside the defaults module, when CI runs, then it fails. |
| AT-PLAT-29 | NFR-1.61 | integration/security | M0 | M0-09, M0-14 | yes | Given an outbound call to a host not in configuration, when it is attempted, then it is refused and logged. |
| AT-PLAT-30 | NFR-7.60 | integration | M0+ | M0-01 | yes | Given CI with network egress blocked, when the full pipeline runs, then it passes in under 10 minutes. |
| AT-PLAT-31 | NFR-10.60, NFR-10.61 | unit | M0+ | M0-16 | yes | Given a route change without regenerated docs, or a wrong README count, when CI runs, then it fails. |
| AT-PLAT-32 | NFR-9.61 | integration | M0 | M0-01, M0-07 | yes | Given a different Python minor version, when the service or CLI starts, then it exits naming the pinned version. |
| AT-PLAT-33 | FR-28.1 | integration | M0 | M0-07, M0-13 | yes | Given a Funnel configured for the service, when `hs doctor` runs, then it fails and a critical alert is raised. |
| AT-PLAT-34 | FR-29.4 | live | M0 | M0-03 | no | Given the service on the Mac for 24 hours after install, when Keychain prompts are counted, then there are none. |
| AT-PLAT-35 | FR-28.2, FR-28.7 | integration/security | M0 | M0-10, M0-14 | yes | Given a local process that is not the Tailscale daemon, when it connects to the proxy listener with an allowlisted identity header, then the request is unauthenticated (401). |
| AT-PLAT-36 | FR-28.7, FR-28.12 | integration, e2e | M3 | M3-01, M3-07 | yes | Given a prepared disruptive action in the UI, when it is confirmed without the PIN, then it is refused and nothing changes. |
| AT-PLAT-37 | FR-31.5 | integration | M2; MCP leg M5 | M2-10, M5-03 | yes | Given a locked integration, when I reset it, then one login is attempted within budget and one audit entry exists; the same reset from MCP is refused. |
| AT-PLAT-38 | FR-27.1; P-MIG-34 | integration, integration/macos | M0 | M0-13 | yes (part in macos job) | Given `hs service install` in the harness with launchd faked, when the service starts, then exactly one HomeSentinel v2 process exists and it serves both the built UI and the API; on the Mac, the macos job confirms the agent is loaded. (added in test plan) |
| AT-PLAT-39 | FR-27.4; P-MIG-34 | integration | M0 | M0-07 | yes | Given a fault-injection build that crashes on start, when launchd restarts it, then the fourth start within 600 seconds holds with `startup-refused.json` reason `crash_loop`, a notification request and exit 0, and `hs service start` clears the hold. (added in test plan) |
| AT-PLAT-40 | FR-27.6 | integration | M0 | M0-05 | yes | Given 20 parallel write requests, when they run through the API, then all commit and no "database is locked" error occurs. (added in test plan) |
| AT-PLAT-41 | FR-27.7 | integration | M0 | M0-05, M0-07 | yes | Given SIGTERM during a write batch, when the process stops, then it exits within 10 seconds and every committed write is present; given a simulated 3-hour sleep, then each job runs once on wake. (added in test plan) |
| AT-PLAT-42 | FR-27.8 | integration | M0 | M0-15 | yes | Given the running service with Node absent from `PATH`, when the UI and a path that traverses outside the build folder are requested, then the UI loads and the traversal returns 404. (added in test plan) |
| AT-PLAT-43 | FR-27.9; P-PLAT-6 | integration | M0 | M0-13 | yes | Given the test harness, when install, upgrade, rollback and uninstall run in turn, then each completes, upgrade keeps the previous release, and each leaves a valid plist, or none after uninstall. (added in test plan) |
| AT-PLAT-44 | FR-28.3 | integration | M0 | M0-10 | yes | Given a changed `auth.overlay_allowed_logins` in `settings.toml`, when the service restarts, then a request from the removed login gets 403 and one from the added login succeeds; before the restart the old allowlist still applies, and no API call or environment variable can change it. (added in test plan) |
| AT-PLAT-45 | FR-28.6 | integration/security | M0 | M0-10 | yes | Given 11 failed authentications from one source within a minute, when the eleventh arrives, then it gets 429 `rate_limited` without evaluation, and the failures are audited. (added in test plan) |
| AT-PLAT-46 | FR-28.7 | integration/security | M3 | M3-01 | yes | Given only the CLI token, or forged identity headers from a non-Tailscale process, when a disruptive action is confirmed through the API without the PIN, then it is refused (412 `pin_required` or 401) and nothing changes. (added in test plan) |
| AT-PLAT-47 | FR-28.8 | unit | M0 | M0-17 | yes | Given `hs secrets set-pin`, when a 5-digit PIN is offered, then it is refused; when a 6-digit PIN is set, then `platform/security_pin` holds only an `scrypt$` hash with a 16-byte salt, and verification time does not depend on how many leading digits are correct. (added in test plan) |
| AT-PLAT-48 | FR-28.9 | integration | M3 | M3-01 | yes | Given a fresh install with no PIN, when a host key re-pin and a node reboot are confirmed, then both are refused with 412 `pin_not_set` ("set a security PIN first"). (added in test plan) |
| AT-PLAT-49 | FR-28.10 | integration | M3 | M3-01 | yes | Given one security action confirmed with the PIN, when a second security action is confirmed without its own PIN entry, then it is refused; the server caches no PIN success. (added in test plan) |
| AT-PLAT-50 | FR-28.12 | unit | M3 | M3-01 | yes | Given a component handler for a disruptive action, when it is invoked without a confirmation record, then the platform layer refuses it before the handler runs. (added in test plan) |
| AT-PLAT-51 | FR-28.13 | integration | M3 | M3-01 | yes | Given a confirmation id issued by prepare, when it is used 121 seconds later, then the confirm is refused with 410 `confirmation_expired`. (added in test plan) |
| AT-PLAT-52 | FR-29.1, FR-29.2 | migration | M2 | M2-02, M2-10 | yes | Given a completed credential migration, when `hs secrets list --json` runs and the data folder is listed, then one reference exists per expected Keychain item, the database holds only references and fingerprints, and no key file exists. (added in test plan) |
| AT-PLAT-53 | FR-29.3 | contract | M1 | M1-02 | yes | Given `router.ssh_key_path` with mode 0644, when the router adapter starts, then health is `auth_failed` with reason `key_permissions` and no SSH connection is attempted. (added in test plan) |
| AT-PLAT-54 | FR-29.5; P-MIG-33, P-PLAT-4 | integration, e2e | M3 | M2-10, M2-12, M3-06 | yes | Given the Settings page and `hs secrets set`, when a credential is set or replaced with the PIN and the typed name, then only metadata (reference, fingerprint, last verified, source) is returned and `hs integrations test` reports the result; without the PIN or the typed name, the set is refused. (added in test plan) |
| AT-PLAT-55 | NFR-2.60 | unit | M0 | M0-04 | yes | Given each secret shape (a Keychain value, cookies, a bearer token, `stok`, `sysauth`, an SSH key), when it passes through each sink (log, event, alert, API response, CLI output, MCP output, error message, fixture recorder), then no match remains. (added in test plan) |
| AT-PLAT-56 | NFR-2.63 | integration | M0 | M0-01, M0-09 | yes | Given a file with a planted token pattern, when it is committed with the pre-commit hook installed, and when `tools/scan_secrets.py` runs in CI, then both fail. (added in test plan) |
| AT-PLAT-57 | FR-30.1 | integration | M0+ | M0-12 | yes | Given the harness, when each audited operation runs once (control action, approval, denial, credential set, replace, migrate, verify and rotate, authentication failure, settings change, backup, restore), then each produces exactly one audit entry. (added in test plan) |
| AT-PLAT-58 | FR-30.2 | unit | M0+ | M0-12 | yes | Given the full suite, when every audit entry it writes is validated, then each matches the schema, confirmation evidence holds only its type, and outcomes use the spec's names. (added in test plan) |
| AT-PLAT-59 | FR-30.4 | integration | M1 | M0-12, M1-12 | yes | Given audit entries older than every retention period, when a confirmed retention run executes, then no audit entry is removed, and a direct `UPDATE` or `DELETE` on `audit_log` fails. (added in test plan) |
| AT-PLAT-60 | FR-31.1 | contract | M0+ | M0-08, M0-09 | yes | Given the adapter registry, when the contract suite runs, then every registered adapter and its fake pass the shared contract cases, and an adapter without a fake or recorded fixtures fails the suite. (added in test plan) |
| AT-PLAT-61 | FR-31.2 | integration, e2e | M2; MCP leg M5 | M0-08, M2-10, M2-12, M5-03 | yes | Given a fake forced into each health state and reason code, when `hs status --json`, the Integrations page and the MCP integrations tool are read, then all show the same state, breaker, reason, last success and budget remaining. (added in test plan) |
| AT-PLAT-62 | NFR-5.61 | contract | M0 | M0-08 | yes | Given a fake that always fails, when an hour passes on a simulated clock and "retry now" is pressed twice, then no two attempts are closer than the adapter's minimum backoff, both retries count against the budget, and an authentication failure keeps the circuit open with one alert. (added in test plan) |
| AT-PLAT-63 | FR-32.2 | integration | M3 | M0-13, M3-06 | yes | Given the exit-code table of spec 10.2, when the CLI suite runs, then each code is produced by at least one test case. (added in test plan) |
| AT-PLAT-64 | FR-32.4 | integration | M3 | M3-06 | yes | Given each disruptive and security command, when it is called with `--yes` or any flag meant to skip confirmation, then it is refused, and the generated CLI reference lists no such flag for those commands. (added in test plan) |
| AT-PLAT-65 | FR-32.5 | integration | M5 | M5-03 | yes | Given an MCP client over stdio, when it lists tools, then the tool set equals spec 11.2, including the read-only `hs_hiboost_status` and `hs_hiboost_history`, which return `integration_disabled` while HiBoost is off, and every tool returns redacted data with network-sourced strings under `_untrusted_text` keys. (added in test plan) |
| AT-PLAT-66 | FR-32.7 | integration | M5 | M5-03 | yes | Given 61 MCP calls within one minute, when the sixty-first is made, then it returns `rate_limited`, and the audit shows the calls with actor MCP. (added in test plan) |
| AT-PLAT-67 | FR-33.2 | integration | M1 | M1-12 | yes | Given 200 simulated days of nightly backups, when backup retention applies, then exactly 7 daily, 4 weekly and 6 monthly backups remain; and a backup is taken before an import, an upgrade, a restore and a cutover. (added in test plan) |
| AT-PLAT-68 | FR-33.4 | integration | M1 | M1-12 | yes | Given the monthly drill on a fake clock, when it runs, then it restores the latest backup into a temporary folder, writes an audit entry and leaves the live database unchanged; a corrupted backup raises `restore_drill_failed`. (added in test plan) |
| AT-PLAT-69 | FR-33.5 | integration | M1 | M0-14, M1-12 | yes | Given a backup taken after the canary suite, when it is scanned, then no canary appears and its mode is 0600; a forced backup failure raises one `backup_failed` alert. (added in test plan) |
| AT-PLAT-70 | FR-34.1 | integration | M1 | M1-12 | yes | Given a time series registered without a retention policy, when the service starts, then the startup check fails naming it; `hs retention status` and `hs retention run --dry-run` report the effective policies and would-delete counts. (added in test plan) |
| AT-PLAT-71 | FR-34.2; P-PLAT-5 | unit | M1+ | M1-12 | yes | Given the effective policy table from `hs retention status --json`, when it is compared with the expected table built from the component PRDs, then every series matches, and the platform fallbacks apply only to series that state "default". (added in test plan) |
| AT-PLAT-72 | FR-34.4 | integration | M2 | M1-12 | yes | Given a policy change that would delete more than 10 percent of a series, when the scheduled run executes, then it records a dry run only, and deletes happen only after `hs retention run --confirm` with the PIN. (added in test plan) |
| AT-PLAT-73 | FR-35.3 | unit | M0 | M0-02 | yes | Given an environment override of an `auth.*` key or of `runtime.mode`, when the service starts, then it exits 78 naming the key. (added in test plan) |
| AT-PLAT-74 | FR-35.4 | integration | M0 | M0-02, M0-13 | yes | Given a settings file, when `hs config show --json` and `hs config validate --json` run, then each output validates against its schema and shows each value's source. (added in test plan) |
| AT-PLAT-75 | NFR-1.62 | unit | M0 | M0-01, M0-09 | yes | Given the outbound allowlist and the locked dependency files, when the telemetry audit runs, then no analytics, telemetry or crash-reporting host or SDK is present. (added in test plan) |
| AT-PLAT-76 | NFR-6.60; P-PLAT-2 | integration | M0+ | M0-04 | yes | Given the full test run, when every log line is parsed, then each is JSON with time, level, component, correlation ID and message, and the handler rotates at 10 MB with 10 files. (added in test plan) |
| AT-PLAT-77 | NFR-6.61; P-PLAT-2, P-PLAT-3 | integration, web | M1 | M0-10, M1-14 | yes | Given the status contract test, when the UI status view and `hs status --json` are rendered, then both come from the same `/api/v1/status` response and show version, uptime, database health, writer queue depth, jobs, adapter health, backups and home or away. (added in test plan) |
| AT-PLAT-78 | NFR-6.62 | integration | M0 | M0-13 | yes | Given mixed log lines, when `hs service logs --component presence --level warning` runs, then only presence lines at warning level or above are returned. (added in test plan) |
| AT-PLAT-79 | NFR-7.61 | unit | M0 | M0-01 | yes | Given the CI configuration, when it is checked, then its trigger branch equals the repository default branch, and `tools/ci.sh` runs lint, type checks, backend tests, frontend tests, UI build, contract suite, socket test, canary scan, secret scan and docs-truth checks. (added in test plan) |
| AT-PLAT-80 | NFR-9.60 | unit | M0 | M0-01, M0-13 | yes | Given `.python-version`, `.nvmrc` and the lock files, when CI and `hs service install` resolve runtimes, then both read the same pin files and install the same versions. (added in test plan) |
| AT-PLAT-81 | FR-27.5, FR-27.6; NFR-3 | integration | M1 | M0-05, M0-07 | yes | Given a fault hook that kills the service with SIGKILL at 20 random points during writer operations of the full fake suite, when it restarts after each kill, then `PRAGMA quick_check` is `ok`, startup succeeds, and no writer operation is partially applied. (added in test plan) |
| AT-PLAT-82 | FR-28.2, FR-28.7 | integration/security | M1 | M0-10, M1-08 | yes | Given a request on the local listener that carries an allowlisted `Tailscale-User-Login` header and no token, when it arrives, then it gets 401, an `auth.header_spoof` line is logged, and one `header_spoof` alert is raised (at most once per hour). (added in test plan) |
| AT-PLAT-83 | FR-32.6, FR-28.7 | integration/security | M3; MCP leg M5 | M0-14, M3-01, M5-03 | yes | Given the MCP token, when every endpoint outside the `agent_mcp` scope is called (including prepare, confirm, integration reset and secrets and settings writes), then each returns 403 `scope_denied` and nothing changes; and the MCP `tools/list` holds no tool that confirms, resets, changes settings or names a security action. (added in test plan) |
| AT-PLAT-84 | FR-27.9, FR-33.2 | integration | M0 | M0-06, M0-07 | yes | Given a database at schema version N and one pending migration, when the service starts, then it takes a `pre-upgrade-<from>-<to>-<timestamp>.db` backup before applying the migration; given an applied migration whose checksum has changed, then startup refuses with exit 70 and the database stays at version N. (added in test plan) |
| AT-PLAT-85 | FR-28.9, FR-29.5 | migration | M2 | M2-02 | yes | Given no PIN, when `hs migrate credentials` runs with only `migrate` typed, then the migrated items are written, the report names `hs secrets set-pin` as the required next step, and `hs migrate verify --deco` then refuses with `pin_not_set`; given a PIN, when `hs migrate credentials` runs without it, then it refuses before writing any item. (added in test plan) |
| AT-PLAT-86 | FR-35.1, FR-35.2 | integration | M0 | M0-02, M0-07 | yes | Given a settings file without `site.subnet`, or without `router.host`, when `hs serve` starts, then it refuses with exit 78 and names the missing key. (added in test plan) |

### 4.8 Dashboard UI (`AT-UI`, [component PRD](../prd/components/PRD-dashboard-ui-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-UI-01 | FR-36.1 | web | M1+; exact nine-page count M3 | M1-13, M3-07 | yes | Given the page registry, when listed, then it contains exactly the nine pages of FR-36.1 (from the M3 gate on; earlier gates check the pages built so far), and every route maps to one of them as the page or one of its tabs. |
| AT-UI-02 | FR-36.2; P-MIG-16, P-MIG-24, P-MIG-35 | e2e | M1+ | M1-14, M1-15, M2-11, M2-12, M2-15, M3-07, M5-04 | yes | Given the fakes, when each page loads, then every element listed for it in FR-36.2 is present. |
| AT-UI-03 | FR-36.3, FR-36.6 | e2e | M1+ | M1-13, M1-14, M1-15, M2-11, M2-12, M2-15, M3-07 | yes | Given Overview, when the crawl follows only navigation and in-page links, then every registered route is visited, including Device detail from each page that names a device. |
| AT-UI-04 | FR-36.6 | web | M1 | M1-13 | yes | Given a new page module that is not registered, when CI runs, then the build fails. |
| AT-UI-05 | FR-36.6 | web | M1 | M1-13 | yes | Given a component imported only by its test, when CI runs, then the dead-code check fails. |
| AT-UI-06 | FR-36.7 | web | M1 | M1-13 | yes | Given a direct `fetch` outside the API client, when lint runs, then it fails. |
| AT-UI-07 | FR-36.5 | e2e | M1 | M1-15 | yes | Given a Device detail URL in a fresh tab, when opened, then that device shows, and back returns to the prior page. |
| AT-UI-08 | FR-36.8 | e2e | M1 | M1-14, M1-15 | yes | Given a presence change in the fake, when it is committed, then Devices and Overview update within 2 seconds, once, without a reload. |
| AT-UI-09 | FR-36.9 | e2e | M1 | M1-13 | yes | Given the stream is cut and restored, when events occurred meanwhile, then the indicator goes reconnecting then live and the missed events are applied once. |
| AT-UI-10 | FR-36.10 | e2e | M1 | M1-13 | yes | Given 10 minutes with no events, when the network log is read, then no polling occurred beyond two consistency refreshes per visible page. |
| AT-UI-11 | FR-36.11 | e2e | M2 | M2-11 | yes | Given a frozen cellular fake, when three poll intervals pass, then the stale badge shows its age. |
| AT-UI-12 | FR-36.12 | web | M3 | M3-07 | yes | Given a fake action whose class changes, when I trigger it, then the dialog matches the new class. |
| AT-UI-13 | FR-36.13 | e2e | M3 | M3-07 | yes | Given a disruptive action, when the dialog opens, then it names the action, target and effect, Cancel has focus, and the confirm button names the action. |
| AT-UI-14 | FR-36.13 | e2e | M3 | M3-07 | yes | Given a security action, when the dialog closes, then the PIN field is empty and browser storage holds no PIN. |
| AT-UI-15 | FR-36.14 | e2e | M3 | M3-07 | yes | Given a fake read-back of unverified, when the action completes, then the UI shows "unverified" and links the audit entry. |
| AT-UI-16 | FR-36.15 | e2e | M3 | M3-07 | yes | Given a double click on confirm, when the action runs, then exactly one audit entry exists. |
| AT-UI-17 | FR-36.17, FR-36.18 | e2e | M1+ | M1-13 | yes | Given every registered page, every integration fake and every state of FR-36.17, when rendered, then the expected state component shows, no uncaught error occurs, and panels bound to unaffected integrations still show ready data. (tightened) |
| AT-UI-18 | FR-36.19 | e2e | M1+ | M1-13 | yes | Given the presence fake set to away, or automatic scans paused, when any registered page is open, then the away banner, or the paused-scan banner, shows. (tightened) |
| AT-UI-19 | FR-36.20 | e2e | M1 | M1-13 | yes | Given Blue Steel selected, when the page reloads, then no frame renders in Deep Slate. |
| AT-UI-20 | FR-36.21 | unit | M1 | M1-13 | yes | Given the style check, when run, then no hard-coded color exists outside the theme files. |
| AT-UI-21 | FR-36.22 | e2e | M1+ | M1-13 | yes | Given every page in both themes, when the accessibility check runs, then it reports zero serious or critical violations. |
| AT-UI-22 | FR-36.23; P-MIG-06 | e2e | M3; rename and snooze legs M1 | M1-14, M1-15, M3-07 | yes | Given keyboard only, when I rename a device, snooze an alert and cancel a disruptive dialog, then each succeeds with visible focus throughout. |
| AT-UI-23 | FR-36.25 | e2e | M2 | M2-11 | yes | Given reduced motion, when Topology opens, then the graph is static; given any chart, then a table view is available. |
| AT-UI-24 | FR-37.1 | e2e | M1+ | M1-13 | yes | Given 360 by 780 and 390 by 844 viewports, when each page loads, then the document does not overflow horizontally. |
| AT-UI-25 | FR-37.2, FR-37.4 | e2e | M1 | M1-13 | yes | Given a 390 pixel viewport, when the navigation renders, then the bottom bar has four items and "More" lists five pages, and every interactive element is at least 44 by 44 pixels. |
| AT-UI-26 | FR-37.5 | e2e | M1+ | M1-13 | yes | Given the WebKit and Chromium engines, when the end-to-end suite runs, then it passes in both. |
| AT-UI-27 | NFR-4.70 | e2e/perf | M1 | M1-16 | yes | Given an empty cache and the overlay profile, when Overview is opened, then the presence summary and health score appear within 2 seconds (median of 5). |
| AT-UI-28 | NFR-4.71 | unit | M1 | M1-16 | yes | Given the production build, when measured, then the initial JavaScript is at most 250 KB gzipped and contains neither the graph nor the chart library. |
| AT-UI-29 | NFR-4.72 | web | M1 | M1-15 | yes | Given 500 devices, when Devices renders and I filter, then render completes within 500 ms and filtering within 100 ms. |
| AT-UI-30 | FR-40.1 | e2e | M3 | M2-11, M2-12, M3-07 | yes | Given parallel-run mode, when any page with device or network controls loads, then those controls are disabled and the banner shows, except "run speed test now". |
| AT-UI-31 | P-MIG-35 | e2e | M4 | M4-05 | yes | Given the v1 parity table, when the parity checklist runs, then each "v2 page" entry has a passing end-to-end check and each dropped entry appears in section 2.4 of this PRD or in the parent's non-goals. |
| AT-UI-32 | FR-28.13, FR-36.2 | e2e | M3 | M3-07 | yes | Given a pending request from the MCP fake, when Overview and the Approvals tab load, then both show it with target and impact, and approving it opens the confirmation dialog for its class. |
| AT-UI-33 | FR-22.14, FR-22.16 | e2e | M3; summary leg M2 | M2-15, M3-08 | yes | Given the sync fakes with one item of each drift kind and the Deco write unproven, when the Sync page loads, then the per-target summary matches `hs sync status --json`, each item shows its proposed action, the Deco item offers only "apply to HomeSentinel", ignore and the Deco app instructions, and applying to HomeSentinel shows the verified result. |
| AT-UI-34 | FR-22.21 | e2e | M3 | M2-15, M3-08, M3-09 | yes | Given parallel-run mode, when the Sync page loads, then Deco apply controls are disabled with the parallel-run reason, the Deco names show their v1-import age, and HomeSentinel apply stays enabled. |
| AT-UI-35 | FR-36.4 | e2e | M1+ | M1-13 | yes | Given any registered page, when the navigation renders, then the eight entries each open their page, the current page is marked, and the badge equals the unseen count from `/api/v1/status`. (added in test plan) |
| AT-UI-36 | FR-36.16 | web | M3 | M3-07 | yes | Given the UI class test, when it runs over the controls of the FR-36.16 table, then at least one control of each class present (safe write, disruptive, security) renders the dialog its class requires. (added in test plan) |
| AT-UI-37 | FR-36.24 | e2e | M1+ | M1-13 | yes | Given every registered page, when the accessibility check and a grayscale screenshot run, then no button lacks an accessible name and every presence, health and alert state shows a text label or a labelled icon. (added in test plan) |
| AT-UI-38 | FR-36.26 | web | M1 | M1-13, M1-14 | yes | Given three new alerts arriving on the stream, when the live region is observed, then exactly three polite announcements occur, one per alert. (added in test plan) |
| AT-UI-39 | FR-36.27 | unit | M0 | M0-15 | yes | Given a failing frontend unit test, when `bash tools/ci.sh` runs, then it fails. (added in test plan) |
| AT-UI-40 | FR-37.3 | e2e | M1 | M1-15 | yes | Given a 390 pixel viewport, when Devices loads and I search, then it shows cards, keeps search, filters and the main actions, and returns the same devices as the desktop layout. (added in test plan) |
| AT-UI-41 | FR-37.4 | e2e | M3 | M3-07 | yes | Given a 390 pixel viewport, when a disruptive dialog opens, then it is full-screen and its PIN field has `inputmode="numeric"`. (added in test plan) |

### 4.9 Migration from v1 (`AT-MIG`, [component PRD](../prd/components/PRD-migration-v1.md))

| ID | Proves | Level | Milestone | Work units | CI | Given / when / then |
|---|---|---|---|---|---|---|
| AT-MIG-01 | FR-38.1 | migration | M2+ | M2-01, M2-02, M2-17, M4-05 | yes | Given a synthetic v1 tree, when every migration command except retirement runs, then the tree's hash and mtime manifest (excluding the `-shm` file) is unchanged. |
| AT-MIG-02 | FR-38.5 | migration | M2 | M2-01 | yes | Given two v1 databases each held open by a v1 process, when the plan runs, then it exits with a blocking finding naming both and no later step will start. |
| AT-MIG-03 | FR-38.2, NFR-2.81 | migration | M2 | M2-01 | yes | Given a fake writer committing every 100 ms, when a snapshot is taken, then the copy passes the integrity check, holds every row committed before it started and has zero `app_settings` rows. |
| AT-MIG-04 | FR-38.6, FR-38.7; P-MIG-04, P-MIG-06, P-MIG-36 | migration | M2 | M2-01 | yes | Given the full-magnitude synthetic database, when the import runs, then every v1 device ID resolves to one v2 device, the named count equals the snapshot's, and the name, type and notes checksums match. |
| AT-MIG-05 | FR-38.9; P-MIG-08, P-MIG-36 | migration | M2 | M2-01 | yes | Given IP history as lists of `{ip, seen_at}` objects plus malformed entries and foreign shapes, when imported, then valid entries become intervals and each malformed entry or field is in the issue log with its reason. |
| AT-MIG-06 | FR-38.6; P-MIG-36 | migration | M2 | M2-01 | yes | Given two v1 rows whose MACs differ only in case or separators, when imported, then one v2 device exists, both v1 IDs resolve to it, and the merge is reported. |
| AT-MIG-07 | FR-38.7, FR-40.10; P-MIG-06, P-MIG-36 | migration | M2 | M2-01 | yes | Given a name I edited in v2 and a later v1 name change, when the incremental import runs, then my name stays and the v1 name is a pending suggestion. |
| AT-MIG-08 | FR-38.10; P-MIG-11, P-MIG-36 | migration | M2 | M2-01 | yes | Given v1 events and alerts including undismissed offline alerts, when imported with a stream client connected, then AT-EVT-30 holds, no imported alert is open, the client receives nothing and detectors raise no alert. |
| AT-MIG-09 | FR-38.11, FR-34.4; P-MIG-36 | migration | M2 | M2-01 | yes | Given the full scenario's speed tests, when imported, then counts reconcile, every test with cellular columns links a radio record, and the first retention run deletes nothing. |
| AT-MIG-10 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 1 (booster overlap). |
| AT-MIG-11 | FR-38.3; P-MIG-36 | migration | M2 | M2-01 | yes | Given an import killed after an arbitrary batch, when re-run, then the result equals a clean run with no duplicate rows. |
| AT-MIG-12 | FR-38.3; P-MIG-36 | migration | M2 | M2-01 | yes | Given an import run twice on one snapshot, when compared, then the second adds zero rows and its report matches apart from run IDs and times. |
| AT-MIG-13 | FR-38.5 | migration | M2 | M2-01 | yes | Given a v1 database that records a migration newer than 019, or whose recorded migrations skip one, when the plan runs, then it stops with a schema finding. (tightened) |
| AT-MIG-14 | FR-39.1, FR-39.4, FR-39.10, FR-29.1; P-MIG-37, P-MIG-40 | migration | M2 | M2-02 | yes | Given canaries in every credential source, when the credential step runs, then every mapped Keychain item exists with the canary's fingerprint and status `migrated`, or `migrated (dormant)` for home security and, while it is off, HiBoost; every Alexa record is listed as `not migrated` and creates no item. (tightened) |
| AT-MIG-15 | FR-39.2; P-MIG-37 | migration | M2 | M2-02 | yes | Given different canaries for one credential (username and password) in the v1 environment and the database, when migrated, then the environment's is carried; given only the password or only the username in the environment, then the database's pair is carried and the lone variable is a finding; given a database record with only a password, then the password is carried and the missing username is a finding, also when `.env` holds a full pair; a credential found only in `.env` is carried and marked `dotenv`. |
| AT-MIG-16 | FR-39.3; P-MIG-37 | migration | M2 | M2-02 | yes | Given credential rows stored encrypted and one stored as plain JSON, when migrated with the right key, then all are carried; with a wrong key, the step stops before writing any item. |
| AT-MIG-17 | FR-39.4, FR-39.6; P-MIG-37 | migration | M2 | M2-02 | yes | Given a completed credential step, when re-run unchanged, then every item is `unchanged`; after one v1 value changes, only that item updates; an item I set in v2 is `kept (set in v2)`. |
| AT-MIG-18 | NFR-2.80, FR-39.3; P-MIG-37 | migration | M2 | M2-02 | yes | Given planted canaries and a full plan, snapshot, import, credential and verify run, when every output, report, log, snapshot, database and WAL is scanned as bytes, then no canary or derived form appears. |
| AT-MIG-19 | FR-39.7; P-MIG-37 | migration | M2 | M2-02 | yes | Given a 6-digit v1 PIN, when migrated, then only a PIN hash that verifies it is stored; given a 4-digit PIN, then nothing is stored and the report says why. |
| AT-MIG-20 | FR-39.5, FR-39.8; P-MIG-37, P-MIG-38 | migration | M2 | M2-02 | yes | Given the router fake with the pinned host key, when verification runs, then one key login succeeds (plus one JSON-RPC login only when a read is on JSON-RPC) and both key files are unchanged. |
| AT-MIG-21 | FR-39.8, NFR-5.80; P-MIG-37 | migration | M2 | M2-02 | yes | Given verification with fakes and HiBoost off, when it runs, then the router sees its stated logins, and Deco, HiBoost and home security see nothing; with HiBoost on in shadow mode it still sees nothing and its result is `postponed`. |
| AT-MIG-22 | FR-39.8, FR-16.12, NFR-5.80; P-MIG-37 | migration | M2 | M2-02 | yes | Given the supervised Deco check, when I run it, then the fake sees one login and no write and the adapter is off afterwards; it refuses if a Deco login happened in the last hour or v1's log shows a lockout. |
| AT-MIG-23 | FR-40.1, FR-8.2 | migration | M2 | M2-17 | yes | Given parallel-run mode for 24 simulated hours, when fakes count calls, then Deco and HiBoost (enabled) get none, presence cycles are no more frequent than v1's interval, and no write reaches any fake. |
| AT-MIG-24 | FR-40.3; P-MIG-01, P-MIG-22 | migration | M2 | M2-17 | yes | Given one device only in v2, one v1-online MAC absent in v2 beyond the window, and one v1 reservation missing on the router, when the comparison runs, then all three are listed and presence parity is red. |
| AT-MIG-25 | FR-40.4 | migration | M4 | M4-05 | yes | Given a parity row with a failing test, when cutover runs, then it refuses before any step and names the row. |
| AT-MIG-26 | FR-40.6 | migration | M4 | M4-05 | yes | Given green preconditions in the harness, when cutover runs, then the steps run in order, Deco and enabled HiBoost polling start only after v1 is confirmed stopped, no other cloud service is contacted, and one audit entry marks cutover. (tightened) |
| AT-MIG-27 | FR-40.7 | migration | M4 | M4-05 | yes | Given any cutover step failing, when it fails, then the completed steps are reversed and v1 runs. |
| AT-MIG-28 | reserved | n/a | n/a | n/a | n/a | Removed in scope change 2; id reserved (account link step of cutover). |
| AT-MIG-29 | FR-40.9 | migration | M4 | M4-05 | yes | Given a completed cutover and v2-only changes, when rollback runs, then v1 runs, v2 is stopped in parallel-run mode, every change is listed, all within 10 minutes; a v1 agent that was not loaded before cutover stays stopped, and a cutover killed after v1 was stopped can be rolled back too. (tightened) |
| AT-MIG-30 | FR-40.10 | migration | M4 | M4-05 | yes | Given a rollback and new v1 rows during it, when cutover runs again, then v2 keeps its own edits and imports v1's new rows. |
| AT-MIG-31 | FR-40.5 | migration | M4 | M4-05 | yes | Given no successful rollback rehearsal on record, when cutover runs, then it refuses. |
| AT-MIG-32 | FR-40.11 | migration | M4 | M4-05 | yes | Given retirement before the stable period, when it runs, then it refuses; after it, the plists are archived, the archive opens read-only with zero credential rows, and each removal asked me first. |
| AT-MIG-33 | FR-39.9 | migration | M4 | M4-05 | yes | Given the harness from plan to cutover, when the only inputs are the confirmations of section 1, then it completes with no prompt for a password, cookie, token or key. |
| AT-MIG-34 | FR-38.11; P-MIG-26 | migration | M2 | M2-01 | yes | Given HiBoost off and the full scenario's booster history, when the import runs twice, then one archive file holds every row, its row count and checksum are in the report, the gzip read-back matches both, and no v2 table holds booster data. |
| AT-MIG-35 | FR-39.10, NFR-5.80; P-MIG-40 | migration | M2 | M2-02 | yes | Given HiBoost off and canaries in the HiBoost and home security credentials, when the credential and verify steps run, then both items exist with status `migrated (dormant)` and the HiBoost and home security fakes record zero calls. |
| AT-MIG-36 | FR-40.6, FR-40.9, FR-16.12 | migration | M4 | M2-02, M4-05 | yes | Given a completed cutover, when rollback, cutover, the rehearsal or the Deco check is run without the PIN, or during a PIN lockout, then it refuses before any step and names the PIN rule. |
| AT-MIG-37 | FR-39.11 | migration | M2 | M2-02 | yes | Given `CHESTER_SSH_PASSWORD` set in the v1 environment, when credentials migrate, then `router/ssh_password` exists with its canary's fingerprint and the key reinstall handler uses it; given it unset, then the item is absent and the handler uses `router/password`. |
| AT-MIG-38 | FR-38.20, FR-38.5 | migration | M2 | M2-01 | yes | Given tables whose naive timestamps match zoned values written in the same minute under UTC, and one table that fits neither UTC nor local time, when the plan runs, then it reports UTC per table and stops with a finding for the misfit table unless I pass a naive-time choice. |
| AT-MIG-39 | FR-38.19 | migration | M2 | M2-01 | yes | Given every v1 device with type `unknown` plus one device with an unlisted type, when imported, then the `unknown` devices keep `unknown`, the other becomes `other` with tag `v1-type:<value>`, and the type list is unchanged. |
| AT-MIG-40 | FR-38.4 | migration | M2+ | M2-01, M2-02, M2-17, M4-05 | yes | Given each migration step (plan, snapshot, import, credentials, verify, compare, cutover, rollback), when it ends, then it writes a report with names, counts, checksums and statuses and no secret, and a failing verification ends the step with its documented exit code instead of a warning. (added in test plan) |
| AT-MIG-41 | FR-38.8 | migration | M2 | M2-01 | yes | Given v1 Deco names and v1 `alexa_name` values, when imported, then the Deco names become suggestions with source `deco`, the report lists the `alexa_*` columns by name as `not migrated`, and no `alexa_name` value appears in v2. (added in test plan) |
| AT-MIG-42 | FR-38.12 | migration | M2 | M2-01 | yes | Given an empty `device_groups` table, 40 rows in `alexa_devices` and, in the `malformed` scenario, 3 home security rows, when imported, then the empty table imports cleanly, the report lists the Alexa rows as `not migrated` with their count, and the 3 home security rows are archived without the `raw_data` column. (added in test plan) |
| AT-MIG-43 | FR-38.13 | migration | M2 | M2-01 | yes | Given v1 polling, subnet, router, latency and speed test settings and a HiBoost poll interval, when imported, then the mapped values become database overrides or entries in `settings-proposed.toml`, an existing `settings.toml` is not overwritten, the HiBoost poll interval is carried only while HiBoost is on, and `integrations.hiboost.enabled` is unchanged. (added in test plan) |
| AT-MIG-44 | FR-38.14 | migration | M2 | M2-01 | yes | Given the `full` scenario, when imported, then `speed_insights` (500 rows) and the local service tables (500 and 5,000 rows) are listed in the report with counts and reason, and nothing from them is written. (added in test plan) |
| AT-MIG-45 | FR-38.15 | migration | M2 | M2-01 | yes | Given the `malformed` scenario, when imported, then every table balances (source rows equal imported plus archived plus merged plus skipped plus rejected plus not migrated) with every reject reason present, and a forced imbalance exits 11. (added in test plan) |
| AT-MIG-46 | FR-38.16 | migration | M2 | M2-01 | yes | Given v2 presence cycles since time H and v1 presence events before and after H, when imported, then no v1 event dated at or after H is imported and those rows are counted `skipped_overlap`. (added in test plan) |
| AT-MIG-47 | FR-38.17 | migration | M2 | M2-01 | yes | Given a completed import and new v1 devices, events and speed tests added afterwards, when the incremental import runs, then exactly the new rows are added. (added in test plan) |
| AT-MIG-48 | FR-39.3 | migration | M2 | M2-02 | yes | Given canaries in every credential source, when the credential step runs under the fake `SystemRunner` with a process-table recorder, then no canary appears in any argument list or environment of a child process, and no file under `HS_HOME` contains the v1 key. (added in test plan) |
| AT-MIG-49 | FR-40.4 | migration | M4 | M4-05 | yes | Given 6 days of parallel run, or 7 days with a red comparison on one of the last 3 days, when cutover runs, then it refuses before any step and names the precondition. (added in test plan) |
| AT-MIG-50 | FR-40.6 | migration | M4 | M4-05 | yes | Given the cutover harness on a simulated clock, when a step exceeds twice its target, then the step fails and the automatic rollback runs; a passing run reports a total time within 30 minutes and a monitoring gap within 10 minutes. (added in test plan) |
| AT-MIG-51 | FR-40.12 | migration | M4 | M4-05 | yes | Given retirement, when its report is produced, then it lists every migrated credential with optional rotation guidance, and completes without requiring any rotation. (added in test plan) |
| AT-MIG-52 | NFR-3.80 | migration/perf | M2 | M2-01 | yes | Given the `full` synthetic scenario, when a full import and then an incremental import run, then they finish in under 5 minutes and under 1 minute respectively. (added in test plan) |
| AT-MIG-53 | reserved | n/a | n/a | n/a | n/a | Merged into AT-CELL-51; id reserved. |
| AT-MIG-54 | FR-38.5 | migration | M2 | M2-01 | yes | Given synthetic v1 databases that record migrations 001 only, 001 to 012, and 001 to 019, when the plan and the import run on each, then the plan has no schema finding, tables and columns that a database does not have yet count as empty, and every import report balances. (added in test plan) |
| AT-MIG-55 | FR-38.3 | migration | M2 | M2-01 | yes | Given `hs migrate snapshot --pause-v1` killed after v1's agents stop, or a pause whose read fails, when the pause ends or is run again, then v1 runs, every agent is loaded and enabled or disabled as it was before the first pause, and no record is left; given a v1 that is already stopped, when a pause is asked for, then it refuses, changes no agent and leaves no record; given a v1 whose commits reach only its WAL, when it is started again, then it counts as healthy; given a killed pause that is run again while the v2 lock is held or the audit write fails, then v1 is restored from the record, and the record is kept until v1 is healthy; every pause that stopped v1 has its `migration.pause` audit entries. (added in test plan) |
| AT-MIG-56 | FR-40.7, FR-40.9 | migration | M4 | M4-05 | yes | Given a cutover that failed and was reversed, when v1's agents change and a second cutover is rolled back, then the cutover time and the agents are those of the second one; given an agent that was not loaded or was disabled before, when a rollback, a rehearsal or a reversed cutover ends, then it is as it was, also after the next login; given a cutover, rehearsal or pause that was killed after v1 stopped, then a new cutover refuses and names the rollback, and the rollback starts v1; given a v1 that is stopped before a cutover or rehearsal stops it, then the command fails, changes no agent and leaves no record. (added in test plan) |

## 5. Traceability matrix

Built by inverting the Proves column of section 4, so the two cannot disagree. "added" after a test ID means the test was added by this plan to fill a gap; a requirement whose only proofs are added tests was a gap in the PRDs.

### 5.1 Parent requirements

| Parent ID | Elaborated by | Tests | Status |
|---|---|---|---|
| FR-1 | FR-1.1 to FR-1.7 | 8 tests | every active sub-ID covered |
| FR-2 | FR-2.1 to FR-2.9 | 10 tests | every active sub-ID covered |
| FR-3 | FR-3.1 to FR-3.6 | 7 tests | every active sub-ID covered |
| FR-4 | FR-4.1 to FR-4.7 | 7 tests | every active sub-ID covered |
| FR-5 | FR-5.1 to FR-5.5 | 5 tests | every active sub-ID covered |
| FR-6 | FR-6.1 to FR-6.4 | 3 tests | every active sub-ID covered |
| FR-7 | FR-7.1 to FR-7.4 | 4 tests | every active sub-ID covered |
| FR-8 | FR-8.1 to FR-8.8 | 10 tests | every active sub-ID covered |
| FR-9 | FR-9.1 to FR-9.6 | 5 tests | every active sub-ID covered |
| FR-10 | FR-10.1 to FR-10.10 | 12 tests | every active sub-ID covered |
| FR-11 | FR-11.1 to FR-11.8 | 7 tests | every active sub-ID covered |
| FR-12 | FR-12.1 to FR-12.8 | 6 tests | every active sub-ID covered |
| FR-13 | FR-13.1 to FR-13.6 | 5 tests | every active sub-ID covered |
| FR-14 | FR-14.1 to FR-14.10 | 14 tests | every active sub-ID covered |
| FR-15 | FR-15.1 to FR-15.10 | 13 tests | every active sub-ID covered |
| FR-16 | FR-16.1 to FR-16.14 | 22 tests | every active sub-ID covered |
| FR-17 | FR-17.1 to FR-17.10 | 13 tests | every active sub-ID covered |
| FR-18 | FR-18.1 to FR-18.7 | 8 tests | every active sub-ID covered |
| FR-19 | FR-19.1 to FR-19.10 | 12 tests | every active sub-ID covered |
| FR-20 | FR-20.12 to FR-20.16 (cellular retention) and FR-20.17 to FR-20.23 (HiBoost, optional and read-only); FR-20.1 to FR-20.11 reserved | 11 tests | every active sub-ID covered |
| FR-21 | none | none | Removed in scope change 2; id reserved |
| FR-22 | FR-22.11 to FR-22.22 (FR-22.17 reserved; FR-22.1 to FR-22.10 reserved) | 15 tests | every active sub-ID covered |
| FR-23 | none | none | Removed in scope change 2; id reserved |
| FR-24 | none | none | reserved (scope change 1) |
| FR-25 | FR-25.1 to FR-25.18 (FR-25.12 reserved) | 23 tests | every active sub-ID covered |
| FR-26 | FR-26.1 to FR-26.16 | 16 tests | every active sub-ID covered |
| FR-27 | FR-27.1 to FR-27.9 | 11 tests | every active sub-ID covered |
| FR-28 | FR-28.1 to FR-28.13 | 24 tests | every active sub-ID covered |
| FR-29 | FR-29.1 to FR-29.5 | 7 tests | every active sub-ID covered |
| FR-30 | FR-30.1 to FR-30.4 | 5 tests | every active sub-ID covered |
| FR-31 | FR-31.1 to FR-31.5 | 8 tests | every active sub-ID covered |
| FR-32 | FR-32.1 to FR-32.7 | 10 tests | every active sub-ID covered |
| FR-33 | FR-33.1 to FR-33.5 | 6 tests | every active sub-ID covered |
| FR-34 | FR-34.1 to FR-34.4 | 9 tests | every active sub-ID covered |
| FR-35 | FR-35.1 to FR-35.4 | 5 tests | every active sub-ID covered |
| FR-36 | FR-36.1 to FR-36.27 | 30 tests | every active sub-ID covered |
| FR-37 | FR-37.1 to FR-37.5 | 5 tests | every active sub-ID covered |
| FR-38 | FR-38.1 to FR-38.20 | 30 tests | every active sub-ID covered |
| FR-39 | FR-39.1 to FR-39.11 | 15 tests | every active sub-ID covered |
| FR-40 | FR-40.1 to FR-40.12 (FR-40.2 and FR-40.8 reserved) | 21 tests | every active sub-ID covered |

| Parent ID | Component sub-IDs | Tests |
|---|---|---|
| NFR-1 Privacy | NFR-1.60, NFR-1.61, NFR-1.62, NFR-1.63 | AT-PLAT-01, AT-PLAT-29, AT-PLAT-75; live: LIVE-05, LIVE-06 |
| NFR-2 Secret hygiene | NFR-2.60, NFR-2.61, NFR-2.62, NFR-2.63, NFR-2.80, NFR-2.81 | AT-EVT-03, AT-MESH-22, AT-CELL-28, AT-INS-21, AT-PLAT-15, AT-PLAT-16, AT-PLAT-55, AT-PLAT-56, AT-MIG-03, AT-MIG-18 |
| NFR-3 Resilience | NFR-3.1, NFR-3.2, NFR-3.3, NFR-3.4, NFR-3.80 | AT-PRES-28, AT-PRES-29, AT-PRES-56, AT-PRES-57, AT-PLAT-81, AT-MIG-52 |
| NFR-4 Performance | NFR-4.1, NFR-4.2, NFR-4.70, NFR-4.71, NFR-4.72, NFR-4.73 | AT-PRES-30, AT-PRES-58, AT-PLAT-01, AT-UI-27, AT-UI-28, AT-UI-29 |
| NFR-5 Account safety | NFR-5.20, NFR-5.21, NFR-5.22, NFR-5.23, NFR-5.24, NFR-5.60, NFR-5.61, NFR-5.80 | AT-MESH-08, AT-MESH-12, AT-MESH-13, AT-MESH-44, AT-MESH-45, AT-PLAT-18, AT-PLAT-62, AT-MIG-21, AT-MIG-22, AT-MIG-35 |
| NFR-6 Observability | NFR-6.10, NFR-6.11, NFR-6.12, NFR-6.13, NFR-6.60, NFR-6.61, NFR-6.62 | AT-EVT-29, AT-EVT-37, AT-EVT-38, AT-EVT-39, AT-EVT-40, AT-PLAT-76, AT-PLAT-77, AT-PLAT-78 |
| NFR-7 Testability | NFR-7.60, NFR-7.61 | AT-PLAT-30, AT-PLAT-60, AT-PLAT-79 |
| NFR-8 Portability of data | NFR-8.1, NFR-8.2 | AT-PRES-31, AT-PRES-59 |
| NFR-9 Single supported runtime | NFR-9.60, NFR-9.61, NFR-9.62 | AT-PLAT-32, AT-PLAT-80; live: LIVE-22 |
| NFR-10 Documentation truth | NFR-10.60, NFR-10.61 | AT-EVT-35, AT-PLAT-31 |

### 5.2 Goals

| Goal | Evidence |
|---|---|
| G1 Parity on what works | the parity checklist of section 6 green in `hs migrate parity` (AT-MIG-25, LIVE-17); OWN-08 |
| G2 Zero re-entry migration | AT-MIG-33, AT-MIG-14, AT-MIG-20, AT-MIG-35, AT-MIG-37; LIVE-09; OWN-04 |
| G3 Private by construction | section 3.1 and 3.7 groups; LIVE-05, LIVE-06 |
| G4 Safe controls | AT-PLAT-08 to AT-PLAT-14, AT-PLAT-36, AT-PLAT-46 to AT-PLAT-51, AT-UI-12 to AT-UI-16; section 3.8 |
| G5 Honest, resilient integrations | section 3.3 group; AT-PLAT-20, AT-PLAT-60, AT-PLAT-61; OWN-12 (no TP-Link lockout in 30 days) |
| G6 Real insights | AT-INS-01 to AT-INS-40; OWN-10 (judged by the owner, not measured) |
| G7 Agent-operable | AT-PLAT-21, AT-PLAT-65, AT-PLAT-66, AT-PLAT-83; OWN-11 |
| G8 Maintainable | AT-PLAT-30, AT-PLAT-31, AT-PLAT-60, AT-PLAT-79, AT-PLAT-80, AT-UI-39 |
| G9 One name per device | AT-ALX-30 to AT-ALX-38, AT-ALX-50, AT-MESH-28, AT-MESH-29, AT-UI-33, AT-UI-34; LIVE-11, LIVE-19 |


### 5.3 Component requirements

#### 5.3.1 Presence and device registry

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-1.1 | Each presence cycle reads the router's neighbor table (IPv4 entries with their state; IPv6 is not used in v2.0, ADR ... | AT-PRES-01 | also LIVE-01 |
| FR-1.2 | Router SSH uses key authentication with the migrated key file and the migrated pinned host key, under the router SSH ... | AT-PRES-02, AT-CELL-04 |  |
| FR-1.3 | A device's static DHCP reservation is shown from the latest reservation read, which the cellular PRD owns (FR-18.1 ... | AT-CELL-08 |  |
| FR-1.4 | Before reading, a cycle may ask the router to re-probe neighbor entries in `STALE` state so their state is fresh at ... | AT-PRES-34 (added) | gap in the PRD, filled |
| FR-1.5 | Evidence is graded per observation (table in the PRD) | AT-PRES-03 |  |
| FR-1.6 | When the router cannot be read in a cycle, the cycle uses the ARP fallback: a ping sweep of the configured home ... | AT-PRES-04 |  |
| FR-1.7 | Every observation records its source using the spec's names (`router_neigh`, `router_lease` or `arp`), and fallback ... | AT-PRES-01, AT-PRES-35 (added) |  |
| FR-2.1 | One device record exists per physical device | AT-PRES-07 |  |
| FR-2.2 | A device record is created only from router evidence (strong or weak) or fallback strong evidence | AT-PRES-06 |  |
| FR-2.3 | Each record holds: primary MAC, alias MACs, randomized flag, vendor, hostname, current IP, IP history, first seen ... | AT-PRES-36 (added) | gap in the PRD, filled |
| FR-2.4 | First seen never moves later; last seen updates only on strong or weak evidence | AT-PRES-37 (added) | gap in the PRD, filled |
| FR-2.5 | IP history is a list of intervals (IP, first seen at that IP, last seen at that IP, source) | AT-PRES-08 |  |
| FR-2.6 | Every presence state change is emitted with its previous state, new state, time, cycle number and evidence | AT-PRES-38 (added) | gap in the PRD, filled |
| FR-2.7 | Vendor comes from a bundled OUI database covering the IEEE MA-L, MA-M and MA-S registries, using longest-prefix match | AT-PRES-09 |  |
| FR-2.8 | I can update the OUI database on demand by importing local IEEE registry files (`hs oui import <dir>`) | AT-PRES-10, AT-PRES-39 (added) |  |
| FR-2.9 | Randomized MACs get no vendor lookup; their vendor shows as "randomized address" | AT-PRES-11 |  |
| FR-3.1 | A MAC with the locally administered bit set (second-least-significant bit of the first byte) is flagged randomized | AT-PRES-11, AT-PRES-40 (added) |  |
| FR-3.2 | The registry suggests merges and never merges on its own | AT-PRES-12 |  |
| FR-3.3 | When I merge record B into record A, A keeps its names and metadata, gains B's MAC as an alias, and takes the union ... | AT-PRES-13 |  |
| FR-3.4 | A merge can be undone: Undo restores B as its own record with the history it had at merge time plus any sightings of ... | AT-PRES-14 |  |
| FR-3.5 | I can dismiss a merge suggestion, and the same pair is not suggested again unless new evidence of a different kind ... | AT-PRES-41 (added) | gap in the PRD, filled |
| FR-3.6 | Randomized devices carry over from v1 and behave like any other device | AT-PRES-33 |  |
| FR-4.1 | I can set, change and clear a friendly name, a type (from a controlled list I can extend in settings), notes, owner ... | AT-PRES-42 (added) | gap in the PRD, filled |
| FR-4.2 | I can set a pinned mesh node or "auto" per device | AT-PRES-42 (added), AT-MESH-06 |  |
| FR-4.3 | The friendly name is the canonical name of the device, which name sync keeps the Deco name aligned with ... | AT-PRES-15 |  |
| FR-4.4 | Accepting a suggestion copies it into the friendly name and records which source it came from | AT-PRES-43 (added) | gap in the PRD, filled |
| FR-4.5 | When no friendly name is set, the display name falls back, in order, to the newest Deco suggestion, hostname ... | AT-PRES-16 |  |
| FR-4.6 | Every metadata change keeps a field history (old value, new value, time, actor) | AT-PRES-44 (added) | gap in the PRD, filled |
| FR-4.7 | I can flag a device `always_on`, `roams` and `watched` | AT-PRES-45 (added) | gap in the PRD, filled |
| FR-5.1 | Correlation matches a device record with mesh clients | AT-PRES-46 (added) | gap in the PRD, filled |
| FR-5.2 | Each correlation has a confidence from 0 to 1 and a list of evidence items | AT-PRES-17, AT-PRES-47 (added) |  |
| FR-5.3 | Mesh correlations at confidence 0.95 or higher are applied automatically as enrichment (mesh node, Deco name suggestion) | AT-PRES-19, AT-PRES-46 (added) |  |
| FR-5.4 | Confidence bands: confirmed (1.0), high (0.9 or more), medium (0.6 to under 0.9), low (under 0.6) | AT-PRES-17 |  |
| FR-5.5 | Every correlation shows its evidence in the device detail, CLI and MCP output | AT-PRES-48 (added) | gap in the PRD, filled |
| FR-6.1 | Free-text search matches friendly name, suggestions, hostname, vendor, notes, tags, current IP, any historical IP ... | AT-PRES-20 |  |
| FR-6.2 | MAC search accepts partial MACs in any separator style or none | AT-PRES-21 |  |
| FR-6.3 | Filters combine with search: presence state, type, vendor, group, owner tag, room tag, mesh node, randomized flag ... | AT-PRES-49 (added) | gap in the PRD, filled |
| FR-6.4 | Search is server-side and is the same search for the UI, CLI and MCP | AT-PRES-20 |  |
| FR-7.1 | I can create, rename, recolor and delete a group in the UI and the CLI | AT-PRES-22, AT-PRES-50 (added) |  |
| FR-7.2 | I can add and remove members from the device detail, from a multi-select on the device list, and from the group view | AT-PRES-22, AT-PRES-50 (added) |  |
| FR-7.3 | Deleting a group removes memberships only, never devices | AT-PRES-23 |  |
| FR-7.4 | Groups are usable as a filter and as an alert scope in the events PRD | AT-PRES-51 (added) | gap in the PRD, filled |
| FR-8.1 | A presence cycle is one run of: (1) home check, (2) router read or, if it fails, fallback, (3) observation grading ... | AT-PRES-52 (added) | gap in the PRD, filled |
| FR-8.2 | Cycles run every 60 seconds by default (configurable, minimum 30 seconds) | AT-PRES-27, AT-PRES-53 (added), AT-MIG-23 |  |
| FR-8.3 | The Mac is "home" only when both hold: a local interface has an address in the configured home subnet (default ... | AT-PRES-24 | also LIVE-02 |
| FR-8.4 | When away, no router reads or scans run, the presence location is `away`, every device is shown as away, and each ... | AT-PRES-24, AT-PRES-54 (added) |  |
| FR-8.5 | I can pause and resume automatic cycles and request one cycle now | AT-PRES-55 (added) | gap in the PRD, filled |
| FR-8.6 | The registry implements exactly the transitions above | AT-PRES-26 |  |
| FR-8.7 | Fallback never makes a device absent | AT-PRES-05 |  |
| FR-8.8 | Transitions marked `resync` are emitted with that mark so the events component can suppress alerts for them | AT-PRES-25 |  |
| NFR-3.1 | A failure or timeout of Deco or any other non-router integration never delays or fails a presence cycle | AT-PRES-28 |  |
| NFR-3.2 | A router read has a timeout (default 8 seconds); on timeout the cycle switches to fallback in the same cycle | AT-PRES-56 (added) | gap in the PRD, filled |
| NFR-3.3 | Router reads respect the router adapter's request budget and backoff (ADR 0005); while the circuit is open, cycles ... | AT-PRES-57 (added) | gap in the PRD, filled |
| NFR-3.4 | A crash or kill during a cycle leaves the registry consistent: a cycle's state changes are written in one batch ... | AT-PRES-29 |  |
| NFR-4.1 | A full presence cycle completes in under 15 seconds for 500 devices with the router fake at recorded latency | AT-PRES-58 (added) | gap in the PRD, filled |
| NFR-4.2 | The device list for 500 devices returns in under 200 ms, and a search over 500 devices with full IP history returns ... | AT-PRES-30 |  |
| NFR-8.1 | I can export all devices, names, metadata, aliases, groups, IP history and presence history to JSON and to CSV at ... | AT-PRES-31, AT-PRES-59 (added) |  |
| NFR-8.2 | The JSON export can be re-imported into an empty v2 database without loss of names, metadata, aliases or groups | AT-PRES-31 |  |

#### 5.3.2 Events, alerts and digest

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-9.1 | An event has: a sequence number (strictly increasing across all events), a unique ID, a time, a category, a type, a ... | AT-EVT-01 |  |
| FR-9.2 | Categories and representative types (table in the PRD) | AT-EVT-01 |  |
| FR-9.3 | Events are written through the single writer and published only after they are committed, so the live stream and the ... | AT-EVT-02 |  |
| FR-9.4 | Event summaries and evidence pass the redaction layer; no secret, token, cookie or session fragment can appear in an ... | AT-EVT-03 |  |
| FR-9.5 | I can list events by time range, category, type, subject, severity and group, and see a device's presence history as ... | AT-EVT-31 (added) | gap in the PRD, filled |
| FR-9.6 | Presence events carry the evidence from the presence PRD (source, evidence grade, cycle number) and keep its ... | AT-EVT-32 (added) | gap in the PRD, filled |
| FR-10.1 | Alert types (the spec's names), each with a dedup key, default severity, auto-resolve condition and default ... | AT-EVT-33 (added) | gap in the PRD, filled |
| FR-10.2 | Device offline alerts apply only to devices or groups I mark as watched, with a threshold per device or group ... | AT-EVT-04, AT-EVT-05 |  |
| FR-10.3 | The lifecycle states are the spec's: `open`, `acknowledged`, `snoozed`, `dismissed` and `resolved` | AT-EVT-06, AT-EVT-11 |  |
| FR-10.4 | Each transition records the actor (me through UI, me through CLI, an agent through an approved request, or the ... | AT-EVT-06 |  |
| FR-10.5 | The unseen count is the number of active alerts that have not been seen; it is the same in the UI badge, the CLI ... | AT-EVT-29 |  |
| FR-10.6 | Dedup: while an alert with a given key is active, a recurrence updates that alert (last occurrence time, occurrence ... | AT-EVT-07 |  |
| FR-10.7 | Flapping suppression uses one definition of flapping: the insights PRD flapping detector (D5, FR-25.14) owns it | AT-EVT-08 |  |
| FR-10.8 | Integration hysteresis: an `integration_failure` alert opens after 5 minutes of continuous failure ... | AT-EVT-09 |  |
| FR-10.9 | Presence transitions marked `resync` (return from away) open no alerts except new device | AT-EVT-10 |  |
| FR-10.10 | Interface correctness: no two handlers serve the same method and path; a literal path ... | AT-EVT-12, AT-EVT-13 |  |
| FR-11.1 | One server-sent event stream carries every committed event to authenticated clients (overlay identity for the UI ... | AT-EVT-14 |  |
| FR-11.2 | Each message carries its event's sequence number as the SSE event ID. Heartbeat comments every 15 seconds carry no ID | AT-EVT-15 |  |
| FR-11.3 | The server enqueues each event exactly once per subscriber | AT-EVT-15 |  |
| FR-11.4 | Resume: a client that reconnects with the last sequence it applied receives every later event in order, from ... | AT-EVT-16 |  |
| FR-11.5 | If the requested sequence is outside the replay window, the server sends a single `stream.reset` message with the ... | AT-EVT-17 |  |
| FR-11.6 | Clients apply an event only if its sequence is greater than the last one they applied, so a duplicate can never be ... | AT-EVT-18 |  |
| FR-11.7 | A slow subscriber never blocks others or the writer | AT-EVT-19 |  |
| FR-11.8 | Delivery latency from commit to receipt on a connected local client is under 1 second at the 95th percentile | AT-EVT-20 |  |
| FR-12.1 | A daily digest is produced at 07:00 local time (configurable) covering the previous 24 hours, and I can also ask for ... | AT-EVT-21 |  |
| FR-12.2 | The digest contains: new devices; watched devices that left and did not return; alerts opened, resolved and still ... | AT-EVT-21 |  |
| FR-12.3 | Digests are stored and listable by date, and are available through the UI, CLI and MCP | AT-EVT-34 (added) | gap in the PRD, filled |
| FR-12.4 | The health score is 0 to 100 and keeps v1's weights | AT-EVT-22 |  |
| FR-12.5 | A component with no data in its window is excluded and the score is rescaled over the remaining weights: `score = 100 | AT-EVT-23 |  |
| FR-12.6 | Bands: 90 to 100 good, 70 to under 90 fair, under 70 poor | AT-EVT-24 |  |
| FR-12.7 | The score is recomputed hourly and on demand, and every result can be explained: each component's fraction, inputs ... | AT-EVT-22 |  |
| FR-12.8 | The formula, weights and thresholds are documented in a reference page generated from the code ... | AT-EVT-35 (added) | gap in the PRD, filled |
| FR-13.1 | Notifications are posted to Notification Center on the host Mac | AT-EVT-25 |  |
| FR-13.2 | Notifications are configured per alert type (on or off) and by minimum severity | AT-EVT-25 |  |
| FR-13.3 | A notification is sent when an alert opens, when it reopens through a recurrence within the reopen window, and when ... | AT-EVT-36 (added) | gap in the PRD, filled |
| FR-13.4 | At most 6 notifications per hour (configurable); beyond that, one summary notification says how many were held, and ... | AT-EVT-26 |  |
| FR-13.5 | Notification text has the alert type, the subject's display name and the summary, with no secret, MAC address or IP ... | AT-EVT-27 |  |
| FR-13.6 | If the Mac refuses notifications (permission off), the failure is shown in system health and the alerts stay in the UI | AT-EVT-28 |  |
| NFR-6.10 | The shared status (the same for UI and CLI) includes: open alerts by severity, the unseen count, the last event ... | AT-EVT-29, AT-EVT-37 (added) |  |
| NFR-6.11 | Every integration health change is an event and updates the per-integration health and last-success time in the status | AT-EVT-38 (added) | gap in the PRD, filled |
| NFR-6.12 | Every alert transition, stream connect, disconnect, replay and resync is logged as a structured line with IDs and no ... | AT-EVT-39 (added) | gap in the PRD, filled |
| NFR-6.13 | The digest and the hourly score job record their run time, duration and result; a failed run opens a `job_failed` alert | AT-EVT-40 (added) | gap in the PRD, filled |

#### 5.3.3 Mesh Wi-Fi (Deco)

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-14.1 | Keep a mesh node record per node: MAC, my name for it, model, firmware version, role (main or satellite), IP, online ... | AT-MESH-01, AT-MESH-27 |  |
| FR-14.2 | Report node health as `online`, `degraded` (online but reporting an internet or backhaul problem, or a stale ... | AT-MESH-01, AT-MESH-30 (added) |  |
| FR-14.3 | Report backhaul per satellite node: type (wired or wireless), parent node, and, when the firmware exposes them, link ... | AT-MESH-02 |  |
| FR-14.4 | Keep a client-to-node map: for each connected client MAC, the node, band, and signal and connection time when reported | AT-MESH-03 |  |
| FR-14.5 | Feed the client-to-node map to the registry as enrichment (node, band, Deco name suggestion) | AT-PRES-06, AT-PRES-19, AT-MESH-04 |  |
| FR-14.6 | Record a roam event when a known client moves from one node to another, with both nodes and the time | AT-MESH-05 |  |
| FR-14.7 | For each device with a pin (FR-4, stored by the registry), report two separate values next to the pin, plus the ... | AT-MESH-06, AT-MESH-31 (added) |  |
| FR-14.8 | Provide topology as data (nodes, clients, edges, edge type, backhaul attributes) for the UI to render client-side | AT-MESH-32 (added) | gap in the PRD, filled |
| FR-14.9 | Serve node, map and topology reads from the latest snapshot with its age; a read never triggers a Deco login or ... | AT-MESH-07 |  |
| FR-14.10 | Poll on a schedule: node status and client map every 120 seconds by default (configurable, minimum 60) | AT-MESH-33 (added) | gap in the PRD, filled |
| FR-15.1 | One shared Deco session per process | AT-MESH-34 (added) | gap in the PRD, filled |
| FR-15.2 | Re-login only when the session is missing or the device reports it expired, never as a retry for a non-auth error | AT-MESH-35 (added) | gap in the PRD, filled |
| FR-15.3 | Local API first: The local endpoint is configuration (default: the discovered main node address), and re-discovery ... | AT-MESH-11, AT-MESH-36 (added) |  |
| FR-15.4 | The TP-Link cloud API is used only when I have enabled it as a fallback (off by default), and only for reads | AT-MESH-11, AT-MESH-12 |  |
| FR-15.5 | Exponential backoff with jitter on errors (default base 30 seconds, cap 30 minutes), per ADR 0005 | AT-MESH-37 (added) | gap in the PRD, filled |
| FR-15.6 | Lockout guard: after a configurable number of consecutive authentication failures (default 2), or on any response ... | AT-MESH-09, AT-MESH-10 |  |
| FR-15.7 | Detect firmware capabilities at session start and whenever the reported firmware version changes: client list ... | AT-MESH-26 |  |
| FR-15.8 | The UI, CLI and MCP offer only capabilities that are supported | AT-MESH-14 |  |
| FR-15.9 | Session tokens, cookies and passwords never appear in logs, events, API responses or fixtures (NFR-2) | AT-MESH-20, AT-MESH-22 |  |
| FR-15.10 | Report adapter health: state, last success, last error (redacted), consecutive failures, logins used in the current ... | AT-MESH-38 (added) | gap in the PRD, filled |
| FR-16.1 | Per-client mesh steering on or off, offered only when the capability is supported | AT-MESH-14 |  |
| FR-16.2 | After a steering write, read the client's setting back and report `verified`, `unverified` (could not read back) or ... | AT-MESH-15 |  |
| FR-16.3 | Node reboot for one named node, when the firmware supports a per-node reboot | AT-MESH-18, AT-MESH-39 (added) |  |
| FR-16.4 | Reboot verification: the node is expected to go offline and return | AT-MESH-16, AT-MESH-17, AT-MESH-40 (added) |  |
| FR-16.5 | A reboot of the main node, or of all nodes, warns that this Mac and my remote access may drop if they depend on the ... | AT-MESH-41 (added) | gap in the PRD, filled |
| FR-16.6 | Every control action writes an audit entry (FR-30) with the requested change, the read-back result and the ... | AT-MESH-15, AT-MESH-16 |  |
| FR-16.7 | At most one Deco control action runs at a time; a second request is rejected with a clear message while one is in flight | AT-MESH-42 (added), AT-ALX-38 |  |
| FR-16.8 | Wi-Fi settings (SSIDs, bands, guest network state) are read-only | AT-MESH-19, AT-MESH-20 |  |
| FR-16.9 | Device and node names live in HomeSentinel | AT-MESH-21, AT-MESH-27 |  |
| FR-16.10 | Deco client names are imported as suggestions; they never overwrite a name I set (FR-4) | AT-MESH-43 (added) | gap in the PRD, filled |
| FR-16.14 | Deco client rename for name sync | AT-MESH-28, AT-MESH-29 | live proof after cutover: LIVE-19 |
| FR-16.11 | While the app is in parallel-run mode, the Deco adapter is disabled: no polling, no logins, no controls | AT-MESH-23 |  |
| FR-16.12 | One supervised verification login is allowed during the parallel run, started by me with an explicit command | AT-MESH-24, AT-MIG-22, AT-MIG-36 | also LIVE-10 |
| FR-16.13 | At cutover, enabling the Deco adapter is part of the cutover command, after v1 is stopped | AT-MESH-25 |  |
| NFR-5.20 | Combined Deco login budget (local plus cloud): default 3 per rolling hour | AT-MESH-08 |  |
| NFR-5.21 | Cloud sub-budget, inside the combined budget: default 1 login per rolling hour and 4 per rolling day | AT-MESH-12 |  |
| NFR-5.22 | No tight retry loop: the minimum gap between two Deco logins is 5 minutes, and the minimum gap between two failed ... | AT-MESH-44 (added) | gap in the PRD, filled |
| NFR-5.23 | Budgets, the failure threshold and backoff limits are configuration, validated at startup (Deco budget at least 1 ... | AT-MESH-45 (added) | gap in the PRD, filled |
| NFR-5.24 | Budget counters survive a service restart, so restarting cannot reset the budget | AT-MESH-13 |  |

#### 5.3.4 Cellular: gateway and speed

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-17.1 | Read gateway status: model, firmware version, uptime, WAN state, connection type (4G or 5G, SA or NSA when ... | AT-CELL-31 (added) | gap in the PRD, filled |
| FR-17.2 | Read radio metrics: serving band, carrier aggregation (bands and count), RSRP, RSRQ, SINR, ARFCN, PCI, cell ID, MCC ... | AT-CELL-01 |  |
| FR-17.3 | Sample radio metrics on a schedule (default every 5 minutes, configurable, minimum 1 minute), independent of speed ... | AT-CELL-02 |  |
| FR-17.4 | Read gateway status and radio metrics over SSH with key authentication by default | AT-CELL-03 |  |
| FR-17.5 | This component owns the router SSH policy for every router use, presence included (FR-17.5 to FR-17.7, FR-17.10) | AT-CELL-04, AT-CELL-05, AT-CELL-07 |  |
| FR-17.6 | On a host key mismatch, set router health `auth_failed` with reason `host_key_mismatch`, raise the security alert ... | AT-PRES-02, AT-CELL-04, AT-CELL-32 (added) |  |
| FR-17.7 | Detect "key not accepted" after a gateway reboot (the firmware may wipe `authorized_keys`) and report it as health ... | AT-CELL-05, AT-CELL-06 |  |
| FR-17.8 | Detect gateway capabilities at first connect and after a firmware change: JSON-RPC modules available, reservation ... | AT-CELL-33 (added) | gap in the PRD, filled |
| FR-17.9 | Treat the gateway API as a LAN-only endpoint at a configurable address | AT-CELL-34 (added) | gap in the PRD, filled |
| FR-17.10 | Share the SSH connection policy and connection with the presence adapter so one component never causes a second ... | AT-CELL-35 (added) | gap in the PRD, filled |
| FR-18.1 | Read all static reservations from the gateway (MAC, IP, hostname) and show them per device | AT-CELL-08 |  |
| FR-18.2 | Add, change or remove a reservation for one device per action | AT-CELL-36 (added) | gap in the PRD, filled |
| FR-18.3 | Validate before writing: the IP is inside the configured LAN subnet, is not ... | AT-CELL-09 |  |
| FR-18.4 | Show the change as a diff (before and after) in the confirmation | AT-CELL-37 (added) | gap in the PRD, filled |
| FR-18.5 | After the write and the DHCP service reload, read the reservation back and report `verified`, `unverified` or `failed` | AT-CELL-10, AT-CELL-11 |  |
| FR-18.6 | Report reservations that exist on the gateway for MACs unknown to the registry, and reservations whose MAC has not ... | AT-CELL-38 (added) | gap in the PRD, filled |
| FR-18.7 | No reservation writes in parallel-run mode | AT-CELL-12 |  |
| FR-19.1 | Run speed tests on the gateway with the Ookla CLI over SSH and record download, upload, ping, jitter, server, ISP ... | AT-CELL-13 |  |
| FR-19.2 | Capture a radio snapshot (FR-17.2) at the start of each test and store it with the result | AT-CELL-13 |  |
| FR-19.3 | Schedule tests at a configurable interval (default 30 minutes, minimum 15 minutes), with optional quiet hours | AT-CELL-16, AT-CELL-39 (added) |  |
| FR-19.4 | Run a test on demand: Only one test runs at a time; an on-demand request during a running test returns the running ... | AT-CELL-14 |  |
| FR-19.5 | Before starting, check that no other speed test process is running on the gateway; if one is, skip and record ... | AT-CELL-15 |  |
| FR-19.6 | Record failed tests as results with an error, so failure rate is visible; do not retry a failed test immediately | AT-CELL-40 (added) | gap in the PRD, filled |
| FR-19.7 | Show estimated monthly data used by scheduled tests at the current interval, based on recent bytes per test | AT-CELL-41 (added) | gap in the PRD, filled |
| FR-19.8 | Provide history over a chosen window, the latest result with change versus the previous one, and hourly profiles ... | AT-CELL-17 |  |
| FR-19.9 | Correlate speed with radio data: for a chosen window, show download and upload against RSRP, SINR, band and CA ... | AT-CELL-18, AT-CELL-42 (added) |  |
| FR-19.10 | In parallel-run mode, scheduled tests are off in v2 (v1 keeps running its own); on-demand tests are allowed and ... | AT-CELL-27, AT-CELL-43 (added) |  |
| FR-20.11 | Removed in scope change 1 (booster history retention) | none | reserved (scope change 1) |
| FR-20.12 | Radio samples: keep raw samples for 30 days, hourly summaries (min, average, max per numeric field; dominant band ... | AT-CELL-24 |  |
| FR-20.13 | Speed tests: keep every result for 2 years, then daily summaries indefinitely | AT-CELL-44 (added) | gap in the PRD, filled |
| FR-20.14 | Downsampling writes the summary before deleting any raw row, in small batches through the single writer (ADR 0006) ... | AT-CELL-25 |  |
| FR-20.15 | Imported v1 speed tests and their radio records follow the same policy after the import verification report has been ... | AT-CELL-26 |  |
| FR-20.16 | Radio state-change events are kept for 2 years regardless of raw retention | AT-CELL-45 (added) | gap in the PRD, filled |
| FR-20.17 | HiBoost is optional: `integrations.hiboost.enabled` is `false` by default; when it is off, nothing polls or logs in and its page section is hidden | AT-CELL-46 |  |
| FR-20.18 | When it is on, read booster status and the RF values per band, each with the reading time; fields not reported read "not reported" | AT-CELL-47 |  |
| FR-20.19 | Poll on a schedule (default every 5 minutes) and store the readings in the integration's own table; raw samples are kept for 365 days, with no summaries | AT-CELL-47 |  |
| FR-20.20 | Read-only: the adapter has no write method and no surface offers a booster control | AT-CELL-48 |  |
| FR-20.21 | The adapter follows the shared contract; a booster failure never affects any other component | AT-CELL-49 |  |
| FR-20.22 | Self-contained: its own adapter folder, table and page section; no other component reads its data | AT-CELL-50 |  |
| FR-20.23 | v1's booster history is imported only when the integration is enabled at import time; otherwise it goes to the archive file | AT-CELL-51 | archive details: AT-MIG-34 |
| FR-20.1 to FR-20.10 | the earlier HiBoost requirements | none | reserved (scope change 1) |

#### 5.3.5 Name sync

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-21, FR-21.1 to FR-21.7 | Removed in scope change 2; id reserved | none | reserved (scope change 2) |
| FR-21.8 | Removed in scope change 1; id reserved | none | reserved (scope change 1) |
| FR-21.9 to FR-21.16 | Removed in scope change 2; id reserved | none | reserved (scope change 2) |
| FR-22.11 | HomeSentinel holds one canonical name per device: the friendly name in the registry (presence FR-4.3) | AT-PRES-15, AT-ALX-36 |  |
| FR-22.12 | Matching: A Deco client matches a device by MAC (any MAC of the device, including merged aliases) | AT-ALX-30 |  |
| FR-22.13 | Drift: the sync view lists, per Deco item: in sync, name differs, no HomeSentinel name (the target has ... | AT-ALX-31 |  |
| FR-22.14 | The sync view exists in the UI (Sync page), in the CLI (`hs sync` with `--json`) and as an MCP read tool, with the ... | AT-ALX-31, AT-ALX-32, AT-UI-33 |  |
| FR-22.15 | Applying the HomeSentinel name (adopt a Deco name) is always available | AT-ALX-33 |  |
| FR-22.16 | Applying the canonical name to the Deco client is offered only when a verified persistent write path exists (mesh ... | AT-MESH-28, AT-ALX-34, AT-ALX-35, AT-UI-33 | live proof after cutover: LIVE-19 |
| FR-22.17 | Removed in scope change 2; id reserved | none | reserved (scope change 2) |
| FR-22.18 | Every apply is a `safe write` verified by reading the target back, and reports `verified`, `unverified` or `failed` ... | AT-MESH-29, AT-ALX-35, AT-ALX-50 |  |
| FR-22.19 | A drift check runs on a schedule (default daily, before the digest) and on demand | AT-ALX-36 |  |
| FR-22.20 | I can ignore a drift item; it stays out of counts and alerts until either name changes, and then it reopens | AT-ALX-37 |  |
| FR-22.21 | Budgets and the parallel run: Deco applies go through the shared Deco session and its login budget, one at a time ... | AT-ALX-38, AT-UI-34 |  |
| FR-22.22 | Baseline: after the v1 import, the first check reproduces the v1 name baseline | AT-ALX-30 | also LIVE-11 |
| FR-23 (FR-23.1 to FR-23.22) | Removed in scope change 2; id reserved | none | reserved (scope change 2) |
| FR-22.1 to FR-22.10 | Removed in scope change 1; ids reserved | none | reserved (scope change 1) |

#### 5.3.6 Insights

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-25.1 | A finding records: detector ID and version, subject (device, band, integration or the uplink), severity (`info` ... | AT-INS-28 (added) | gap in the PRD, filled |
| FR-25.2 | Detectors are deterministic: the same inputs and settings always produce the same findings | AT-INS-01 |  |
| FR-25.3 | Deduplicate: while a finding for the same detector and subject is active, new evidence updates it instead of ... | AT-INS-15 |  |
| FR-25.4 | A finding clears when its clear rule holds (stated per detector), and a cleared finding cannot reopen within its ... | AT-INS-16 |  |
| FR-25.5 | Detectors run when their inputs arrive (after a speed test, a radio sample, a presence cycle or an integration ... | AT-INS-29 (added) | gap in the PRD, filled |
| FR-25.6 | Suppress detectors whose inputs are not trustworthy: presence detectors pause while the app reports "away" (FR-8) or ... | AT-INS-14, AT-INS-30 (added) |  |
| FR-25.7 | Every threshold is configuration with the default stated below, validated at startup; each detector can be disabled | AT-INS-31 (added) | gap in the PRD, filled |
| FR-25.8 | Each finding includes a deterministic explanation: a fixed template per detector filled from the evidence, plus one ... | AT-INS-32 (added) | gap in the PRD, filled |
| FR-25.9 | Findings are handed to the events component, which decides alerting (FR-10), digest inclusion and health score ... | AT-INS-17 |  |
| FR-25.10 | D1 Speed regression | AT-INS-02, AT-INS-03, AT-INS-04 |  |
| FR-25.11 | D2 Signal degradation | AT-INS-05, AT-INS-06 |  |
| FR-25.12 | D3 Removed in scope change 1 (booster oscillation or overload; not used by me) | none | reserved (scope change 1) |
| FR-25.13 | D4 New-device burst | AT-INS-09 |  |
| FR-25.14 | D5 Flapping device | AT-EVT-08, AT-INS-10 |  |
| FR-25.15 | D6 Integration error spike | AT-INS-11 |  |
| FR-25.16 | D7 Unusual absence of an always-on device | AT-INS-12, AT-INS-13 |  |
| FR-25.17 | Each detector has golden fixtures with at least one positive case, one negative case and one case on each threshold ... | AT-INS-33 (added) | gap in the PRD, filled |
| FR-25.18 | When the detectors first run (milestone M5), they run once over the last 30 days of the history imported from v1 ... | AT-INS-18 |  |
| FR-26.1 | The model layer is off by default | AT-INS-19 |  |
| FR-26.2 | The endpoint is Ollama on loopback (default `http://127.0.0.1:11434`, configurable) | AT-INS-20 |  |
| FR-26.3 | Model sizing: a 27B-class model is the target when the host has enough memory; smaller models are acceptable | AT-INS-34 (added) | gap in the PRD, filled |
| FR-26.4 | The model only explains findings and writes the weekly summary | AT-INS-35 (added) | gap in the PRD, filled |
| FR-26.5 | Inputs are minimized: the prompt contains only the finding (or the weekly facts), the rule text, the evidence values ... | AT-INS-36 (added) | gap in the PRD, filled |
| FR-26.6 | Inputs are redacted: no secrets (NFR-2 canaries), no MAC addresses (replaced by friendly names or stable tokens such ... | AT-INS-21 |  |
| FR-26.7 | Every model output is labelled "model-written" with the model name and time, and is shown next to the exact input it ... | AT-INS-24 |  |
| FR-26.8 | A guard checks each output before it is shown: every number in the output must appear in the input (allowing ... | AT-INS-22, AT-INS-37 (added) |  |
| FR-26.9 | Timeouts: 60 seconds per explanation, 5 minutes for the weekly summary; one model request at a time; model work runs ... | AT-INS-23 |  |
| FR-26.10 | Explanations are generated on demand, and automatically for new `warning` and `critical` findings when enabled ... | AT-INS-38 (added) | gap in the PRD, filled |
| FR-26.11 | Weekly summary: every week (default Sunday 18:00 local, configurable), a deterministic weekly facts record is built ... | AT-INS-25 |  |
| FR-26.12 | Model outputs stored in the database are treated as untrusted text: rendered as plain text, never as HTML, and never ... | AT-INS-26 |  |
| FR-26.13 | A golden set of at least 20 findings (covering D1, D2 and D4 to D7 and both severities) and at least 3 weekly facts ... | AT-INS-39 (added) | gap in the PRD, filled |
| FR-26.14 | A rubric scores each output: (a) factual consistency (only facts from the input; automatic via FR-26.8), (b) states ... | AT-INS-27 | manual items b to d: OWN-09 |
| FR-26.15 | A model or prompt change is accepted only if every output passes the automatic items and at least 90 percent pass ... | AT-INS-40 (added) | gap in the PRD, filled; manual rubric items are owner-judged: OWN-09 |
| FR-26.16 | CI uses a fake model and runs only the automatic checks; the real-model evaluation is a local command run on the Mac ... | AT-INS-27 |  |

#### 5.3.7 Platform

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-27.1 | One launchd user agent runs one process that serves the API and the built UI and runs all scheduled jobs (ADR 0006) | AT-PLAT-38 (added) | gap in the PRD, filled |
| FR-27.2 | The process listens only on `127.0.0.1`, on a port distinct from v1's ports so both can run side by side ... | AT-PLAT-01 |  |
| FR-27.3 | A lock file prevents a second instance; a second start exits with a clear message and a non-zero code | AT-PLAT-02 |  |
| FR-27.4 | launchd restarts the process after a crash with a throttle; three crashes within 10 minutes raise an alert (through ... | AT-PLAT-39 (added) | gap in the PRD, filled |
| FR-27.5 | On start the process runs a quick integrity check and a WAL checkpoint and refuses to start on corruption, printing ... | AT-PLAT-03, AT-PLAT-81 (added) |  |
| FR-27.6 | All writes go through one writer task; long jobs compute first and submit small batches | AT-PLAT-40 (added), AT-PLAT-81 (added) | gap in the PRD, filled |
| FR-27.7 | On SIGTERM the process stops accepting requests, drains the writer queue, checkpoints and exits within 10 seconds | AT-PLAT-41 (added) | gap in the PRD, filled |
| FR-27.8 | Production needs no Node runtime: the UI is built at install time and served as static files, with path ... | AT-PLAT-42 (added) | gap in the PRD, filled |
| FR-27.9 | Install, upgrade and uninstall are CLI commands; an upgrade keeps the previous release for one-command rollback | AT-PLAT-43 (added), AT-PLAT-84 (added) | gap in the PRD, filled |
| FR-28.1 | Overlay access is only through `tailscale serve`, which terminates TLS on the tailnet name and forwards to ... | AT-PLAT-33 |  |
| FR-28.2 | Overlay identity headers are trusted only on connections whose peer process is the Tailscale daemon (ADR 0007) | AT-PLAT-04, AT-PLAT-05, AT-PLAT-35, AT-PLAT-82 (added) |  |
| FR-28.3 | UI access requires the overlay login to be on an allowlist in the settings file; a change takes effect when the ... | AT-PLAT-05, AT-PLAT-44 (added) |  |
| FR-28.4 | Every state-changing UI request must carry an anti-CSRF token and an `Origin` equal to the service's tailnet origin | AT-PLAT-06 |  |
| FR-28.5 | The CLI and the MCP server authenticate with separate local tokens, generated at install, stored in the Keychain and ... | AT-PLAT-07 |  |
| FR-28.6 | Authentication failures are rate-limited (default 10 per minute per source) and audited | AT-PLAT-45 (added) | gap in the PRD, filled |
| FR-28.7 | Threat model, stated so tests target it: there are two protected boundaries | AT-MESH-18, AT-PLAT-35, AT-PLAT-36, AT-PLAT-46 (added), AT-PLAT-82 (added), AT-PLAT-83 (added) |  |
| FR-28.8 | The security PIN lives in the Keychain only as a salted slow hash, has at least 6 digits, and is checked in constant ... | AT-PLAT-09, AT-PLAT-47 (added) |  |
| FR-28.9 | If no PIN exists, disruptive and security actions are disabled until I set one; changing the PIN is itself a ... | AT-PLAT-48 (added), AT-PLAT-85 (added) | gap in the PRD, filled |
| FR-28.10 | Step-up for `security` actions (ADR 0007): the PIN re-entered for that action within the last 60 seconds plus the ... | AT-PLAT-08, AT-PLAT-49 (added) |  |
| FR-28.11 | Every action that changes anything is declared with one class, `read`, `safe write`, `disruptive` or `security`, by ... | AT-PLAT-10 |  |
| FR-28.12 | The confirmation rules in section 4 are enforced by the platform, not by each component | AT-PLAT-36, AT-PLAT-50 (added) |  |
| FR-28.13 | Pending requests (from MCP) are listed in the dashboard's Approvals ... | AT-PLAT-14, AT-PLAT-51 (added), AT-UI-32 |  |
| FR-29.1 | Every secret is a generic password item in the login Keychain under one service name, one item per integration field ... | AT-PLAT-52 (added), AT-MIG-14 |  |
| FR-29.2 | The database stores only references and non-secret metadata (username, last verified time, a keyed fingerprint that ... | AT-PLAT-15, AT-PLAT-52 (added) |  |
| FR-29.3 | The router SSH private key stays a file with mode 0600 referenced by path, with its pinned known-hosts file; the ... | AT-PLAT-53 (added) | gap in the PRD, filled |
| FR-29.4 | Normal operation causes no Keychain prompts after install | AT-PLAT-34 | also LIVE-04 |
| FR-29.5 | Settings and the CLI can set, replace and test a credential; neither ever shows a value | AT-PLAT-54 (added), AT-PLAT-85 (added) |  |
| NFR-2.60 | A redaction layer sits in front of logs, events, alerts, API responses, CLI output, MCP output, error messages and ... | AT-PLAT-55 (added) | gap in the PRD, filled |
| NFR-2.61 | Canary tests plant unique canary secrets in test Keychain items and fake adapters, run the full offline suite, then ... | AT-EVT-03, AT-MESH-22, AT-CELL-28, AT-INS-21, AT-PLAT-15 |  |
| NFR-2.62 | Upstream error bodies are never returned or logged in full; only a status, a redacted summary and a correlation ID | AT-PLAT-16 |  |
| NFR-2.63 | A secret scan runs in CI and in a pre-commit hook | AT-PLAT-56 (added) | gap in the PRD, filled |
| FR-30.1 | The audit log records every control action, every approval and denial, every credential change (set, replaced ... | AT-CELL-10, AT-PLAT-57 (added) |  |
| FR-30.2 | Each entry has time, actor (UI login, CLI, MCP, scheduler), action, class, target, redacted parameters ... | AT-PLAT-58 (added) | gap in the PRD, filled |
| FR-30.3 | The log is append-only and hash-chained: each entry includes the hash of the previous one | AT-PLAT-17 |  |
| FR-30.4 | Audit entries are excluded from downsampling and kept for at least 2 years (configurable upward only) | AT-PLAT-59 (added) | gap in the PRD, filled |
| FR-31.1 | Every integration implements the contract of ADR 0005: capabilities, health, login and request budgets, backoff with ... | AT-PLAT-60 (added) | gap in the PRD, filled |
| FR-31.2 | Health uses the spec's states (`unknown`, `ok`, `degraded`, `failing`, `auth_failed`, `disabled`) and breaker states ... | AT-PLAT-61 (added) | gap in the PRD, filled |
| NFR-5.60 | The runtime, not the adapter, enforces login budgets (default Deco 3 per hour; each adapter states its own) | AT-MESH-08, AT-MESH-13, AT-PLAT-18 |  |
| NFR-5.61 | No adapter retries faster than its minimum backoff (each adapter's `backoff_base_s` in spec section 9.2, doubling ... | AT-PLAT-18, AT-PLAT-62 (added) |  |
| FR-31.3 | A write that cannot be confirmed by read-back reports `unverified`, never success | AT-MESH-15, AT-CELL-11, AT-PLAT-19 |  |
| FR-31.4 | One adapter's failure never stops discovery, the UI or other adapters | AT-PRES-28, AT-PLAT-20 |  |
| FR-31.5 | The platform owns the one reset (resume) action for an integration whose breaker is open or locked, including after ... | AT-PLAT-37 |  |
| FR-32.1 | `hs` covers every read the UI offers and every action allowed outside the UI; every command accepts `--json` and ... | AT-PLAT-21 |  |
| FR-32.2 | Exit codes are stable and documented | AT-PLAT-63 (added) | gap in the PRD, filled |
| FR-32.3 | Reads work with the service down by opening the database read-only; writes always go through the running service ... | AT-PLAT-22 |  |
| FR-32.4 | A disruptive action from the CLI needs an interactive confirmation that shows the target and impact and asks for the ... | AT-PLAT-11, AT-PLAT-64 (added) |  |
| FR-32.5 | The MCP server runs over stdio, launched by the agent client, and talks to the service with the MCP token | AT-PLAT-65 (added) | gap in the PRD, filled |
| FR-32.6 | MCP may request `safe write` and `disruptive` actions only as pending requests that I approve in the UI or CLI; it ... | AT-PLAT-12, AT-PLAT-13, AT-PLAT-83 (added) |  |
| FR-32.7 | MCP calls are rate-limited (default 60 per minute) and audited as actor MCP | AT-PLAT-66 (added) | gap in the PRD, filled |
| FR-33.1 | A nightly online backup (SQLite backup API, consistent while running) writes to a configurable folder, then runs an ... | AT-PLAT-23 |  |
| FR-33.2 | Retention: 7 daily, 4 weekly and 6 monthly backups (configurable) | AT-PLAT-67 (added), AT-PLAT-84 (added) | gap in the PRD, filled |
| FR-33.3 | `hs restore <backup>` stops the service, keeps the current database as a pre-restore copy, swaps in the backup ... | AT-PLAT-24 |  |
| FR-33.4 | The restore path is tested in CI, and a monthly drill on the Mac restores the latest backup into a temporary folder ... | AT-PLAT-68 (added) | gap in the PRD, filled; monthly drill on the Mac: LIVE-20 |
| FR-33.5 | Backups contain no secrets (ADR 0003); moving to a new Mac uses a Keychain export runbook | AT-PLAT-69 (added) | gap in the PRD, filled |
| FR-34.1 | Retention is a platform service: each component registers a policy per time series (raw age, aggregate levels and ... | AT-PLAT-70 (added) | gap in the PRD, filled |
| FR-34.2 | Component PRDs set their values | AT-EVT-41 (added), AT-PLAT-71 (added) | gap in the PRD, filled |
| FR-34.3 | Downsampling writes and verifies the aggregate before deleting the raw rows it covers | AT-CELL-24, AT-CELL-25, AT-PLAT-26 |  |
| FR-34.4 | The first run after a v1 import, and any policy change that would delete more than 10 percent of a series, runs as a ... | AT-PLAT-25, AT-PLAT-72 (added), AT-MIG-09 |  |
| FR-35.1 | One typed settings file holds all configuration; every field has a type, a default and a description, and the ... | AT-PLAT-27, AT-PLAT-86 (added) |  |
| FR-35.2 | Site specifics are configuration: subnets, router address, mesh endpoint ... | AT-PLAT-28, AT-PLAT-86 (added) |  |
| FR-35.3 | The settings file contains no secrets; validation rejects fields that look like secrets | AT-PLAT-27, AT-PLAT-73 (added) |  |
| FR-35.4 | `hs config show` prints effective values and their source; `hs config validate` checks a file without starting the ... | AT-PLAT-74 (added) | gap in the PRD, filled |
| NFR-1.60 | The socket test starts the service with a test configuration and asserts that its only listening sockets are ... | AT-PLAT-01 |  |
| NFR-1.61 | Outbound calls go through one client that allows only hosts named in configuration (integration endpoints ... | AT-PLAT-29 |  |
| NFR-1.62 | No telemetry, analytics or crash reporting leaves the Mac | AT-PLAT-75 (added) | gap in the PRD, filled |
| NFR-1.63 | A manual acceptance check runs a port scan from another overlay node (only the proxy answers) and from the internet ... | none (see note) | live: LIVE-06 (port scans recorded in the cutover checklist) |
| NFR-6.60 | Logs are structured JSON lines with time, level, component, correlation ID and message, rotated by size (default 10 ... | AT-PLAT-76 (added) | gap in the PRD, filled |
| NFR-6.61 | One status model is shared by the UI and `hs status`: version, uptime, database health (last integrity check, size ... | AT-PLAT-77 (added) | gap in the PRD, filled |
| NFR-6.62 | `hs service logs` tails and filters logs by component and level | AT-PLAT-78 (added) | gap in the PRD, filled |
| NFR-7.60 | Every adapter has a fake and recorded, sanitized fixtures; the fixture recorder runs through the redaction layer | AT-PLAT-30 |  |
| NFR-7.61 | One CI command runs the same pipeline locally and, once a remote exists, on every push and pull request to `main` ... | AT-PLAT-79 (added) | gap in the PRD, filled |
| NFR-10.60 | The API reference, the CLI reference and the settings reference are generated from code; CI fails if the committed ... | AT-EVT-35 (added), AT-PLAT-31 |  |
| NFR-10.61 | README counts (routes, migrations, pages, adapters, CLI commands) are checked against the code | AT-PLAT-31 |  |
| NFR-9.60 | One Python minor version (3.12, per the parent PRD) and one Node LTS line are pinned in the repository, with locked ... | AT-PLAT-80 (added) | gap in the PRD, filled |
| NFR-9.61 | The service and the CLI refuse to run on a different Python minor version | AT-PLAT-32 |  |
| NFR-9.62 | A runtime upgrade is a deliberate change with its own work unit; because the interpreter path can change Keychain ... | none (see note) | live: LIVE-22 (runbook step and repeated soak after a runtime upgrade) |

#### 5.3.8 Dashboard UI

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-36.1 | The UI has exactly these nine pages, each with its own URL: Overview, Devices, Device detail, Topology, Cellular and ... | AT-UI-01 |  |
| FR-36.2 | Page contents (table in the PRD) | AT-UI-02, AT-UI-32 |  |
| FR-36.3 | Device detail is reachable from every place a device is named (Devices, Overview, Topology, Sync ... | AT-UI-03 |  |
| FR-36.4 | A persistent navigation lists every page except Device detail, shows the unseen alert badge, and marks the current page | AT-UI-35 (added) | gap in the PRD, filled |
| FR-36.5 | URLs are deep-linkable and the browser back and forward buttons work; an alert, event or audit entry links straight ... | AT-UI-07 |  |
| FR-36.6 | No orphaned pages or components, enforced by tests that run in CI: (a) a crawl starting at Overview, following only ... | AT-UI-03, AT-UI-04, AT-UI-05 |  |
| FR-36.7 | Every UI call to the backend goes through one API client, so the contract tests in the events PRD (FR-10.10) and the ... | AT-EVT-13, AT-UI-06 |  |
| FR-36.8 | Each browser tab opens one event stream connection shared by all pages and updates the visible data in place when ... | AT-UI-08 |  |
| FR-36.9 | A connection indicator shows live, reconnecting or offline, with the time of the last event | AT-UI-09 |  |
| FR-36.10 | The UI does not poll data that has events | AT-UI-10 |  |
| FR-36.11 | Data older than its expected freshness (for example a cellular reading older than three poll intervals) shows a ... | AT-UI-11 |  |
| FR-36.12 | The server reports each action's class (`read`, `safe write`, `disruptive`, `security`) as defined in the platform ... | AT-UI-12 |  |
| FR-36.13 | Rendering by class (table in the PRD) | AT-UI-13, AT-UI-14 |  |
| FR-36.14 | After confirmation, the action shows pending, then verified, unverified or failed from the server's read-back (ADR ... | AT-UI-15 |  |
| FR-36.15 | A repeated click or a resubmitted form cannot run an action twice | AT-UI-16 |  |
| FR-36.16 | Classes the owning PRDs are expected to assign to v1's controls, listed here only so the UI tests cover each class ... | AT-UI-36 (added) | gap in the PRD, filled |
| FR-36.17 | Each panel bound to an integration renders exactly one of these states, driven by the integration's health and the ... | AT-UI-17 |  |
| FR-36.18 | A failure in one panel never blanks the page or other panels | AT-UI-17 |  |
| FR-36.19 | The away banner and the paused-scan banner appear on every page while they apply | AT-UI-18 |  |
| FR-36.20 | v2 keeps the two v1 themes, Deep Slate and Blue Steel, with colors carried from v1's stylesheet | AT-UI-19 | also OWN-01 |
| FR-36.21 | Charts, graph colors and state colors come from theme tokens, so both themes style every page | AT-UI-20 |  |
| FR-36.22 | Text and essential icons meet WCAG 2.1 AA contrast (4.5:1 for body text, 3:1 for large text and UI components) in ... | AT-UI-21 |  |
| FR-36.23 | Every control is reachable and usable by keyboard, with a visible focus indicator; dialogs trap focus and return it ... | AT-UI-22 |  |
| FR-36.24 | State is never shown by color alone: presence, health and alert states pair color with text or an icon with a label ... | AT-UI-37 (added) | gap in the PRD, filled |
| FR-36.25 | Charts have a text summary or a table view; the topology graph has the node list as its text equivalent | AT-UI-23 |  |
| FR-36.26 | New alerts are announced politely to screen readers, at most once per alert | AT-UI-38 (added) | gap in the PRD, filled |
| FR-37.1 | Every page works at widths from 360 to 430 pixels with no horizontal scrolling of the page; the topology graph and ... | AT-UI-24 |  |
| FR-37.2 | On narrow screens the navigation becomes a bottom bar with Overview, Devices, Alerts and Events, and a "More" menu ... | AT-UI-25 |  |
| FR-37.3 | Tables become card lists on narrow screens, keeping search, filters and the main actions | AT-UI-40 (added) | gap in the PRD, filled |
| FR-37.4 | Touch targets are at least 44 by 44 CSS pixels; dialogs are full-screen on narrow screens; the PIN field opens a ... | AT-UI-25, AT-UI-41 (added) |  |
| FR-37.5 | The UI works in current Safari on iOS and current Chrome and Safari on macOS over the overlay network | AT-UI-26 | also OWN-02 |
| NFR-4.70 | With an empty cache and the "overlay" network profile (60 ms round trip, 20 Mbps), Overview shows its presence ... | AT-UI-27 |  |
| NFR-4.71 | The initial JavaScript is at most 250 KB gzipped; the topology graph and chart libraries load only on the pages that ... | AT-UI-28 |  |
| NFR-4.72 | With 500 devices, Devices renders within 500 ms of data arrival, and filtering or sorting updates within 100 ms | AT-UI-29 |  |
| NFR-4.73 | The UI is the built bundle served by the backend process; no dev server runs in production (ADR 0006) | AT-PLAT-01 |  |
| FR-36.27 | The frontend has a unit test runner and an end-to-end suite against the backend with fakes, and both run in CI on ... | AT-UI-39 (added) | gap in the PRD, filled |

#### 5.3.9 Migration from v1

| Requirement | Summary (abridged from the PRD) | Proven by | Note |
|---|---|---|---|
| FR-38.1 | No migration step writes, renames, changes permissions on or deletes any file of v1 (its tree, its data directory ... | AT-MIG-01 |  |
| FR-38.2 | The v1 database is read only through a consistent snapshot taken while v1 keeps running, never by queries against ... | AT-MIG-03 |  |
| FR-38.3 | Every step is idempotent and resumable: re-running a finished step changes nothing, and re-running an interrupted ... | AT-MIG-11, AT-MIG-12, AT-MIG-55 (added) |  |
| FR-38.4 | Every step ends with its own verification and a report that contains names, counts, checksums and statuses, never a ... | AT-MIG-40 (added) | gap in the PRD, filled |
| FR-38.5 | A preflight plan finds v1 (default path configurable), decides which database the running v1 uses, checks the schema ... | AT-MIG-02, AT-MIG-13, AT-MIG-38, AT-MIG-54 (added) |  |
| FR-38.6 | Every v1 device becomes a v2 device keyed by its normalized MAC. v1 rows whose MACs differ only in case or ... | AT-PRES-32, AT-MIG-04, AT-MIG-06 |  |
| FR-38.7 | My curated fields (friendly name, type, notes, preferred node) are carried exactly | AT-MIG-04, AT-MIG-07 |  |
| FR-38.8 | Deco names from v1 become suggestions with their source | AT-MIG-41 (added) | gap in the PRD, filled |
| FR-38.9 | IP history is a list of `{ip, seen_at}` objects and becomes intervals | AT-MIG-05 |  |
| FR-38.10 | Events and alerts follow the events PRD mapping | AT-EVT-30, AT-MIG-08 |  |
| FR-38.11 | All speed tests (with carrier aggregation columns and a linked radio record) are imported and follow the cellular ... | AT-CELL-26, AT-MIG-09, AT-MIG-34, AT-CELL-51 |  |
| FR-38.12 | Groups are carried, including tables that are empty; Alexa tables are not migrated and are listed in the report | AT-MIG-42 (added) |  |
| FR-38.13 | v1 settings that mean something in v2 are carried: polling interval, subnet, router address and ports, home latency ... | AT-MIG-43 (added) | gap in the PRD, filled |
| FR-38.14 | `speed_insights` and the local service tables are not migrated; the report lists them with their row counts and the ... | AT-MIG-44 (added) | gap in the PRD, filled |
| FR-38.15 | The verification report balances for every table (source rows equal imported plus merged plus skipped plus rejected) ... | AT-MIG-45 (added) | gap in the PRD, filled |
| FR-38.16 | Where v2 already collects its own data during the parallel run (presence), v1 rows from that period are not imported ... | AT-MIG-46 (added) | gap in the PRD, filled |
| FR-38.17 | An incremental re-import brings in what v1 recorded since the last import, so v2 catches up before cutover | AT-MIG-47 (added) | gap in the PRD, filled |
| FR-38.18 | The v1 name baseline lands in name sync: each v1 Deco name becomes the Deco side of the sync view until the first ... | AT-ALX-30 |  |
| FR-38.19 | Device types: a v1 type of `unknown` stays `unknown` | AT-MIG-39 |  |
| FR-38.20 | Timestamps come in mixed formats | AT-MIG-38 |  |
| FR-39.1 | Every v1 credential that v2 uses moves into the Keychain item the spec names; Alexa credentials are not migrated ... | AT-MIG-14 |  |
| FR-39.2 | Precedence matches v1: a value in v1's process environment wins over the database; a value found only in `.env` ... | AT-MIG-15 |  |
| FR-39.3 | Values are decrypted in memory with v1's key, written only through the Keychain mechanism, and never displayed ... | AT-MIG-16, AT-MIG-18, AT-MIG-48 (added) |  |
| FR-39.4 | The result is a table of item names with a status (`migrated`, `migrated (dormant)`, `unchanged`, `absent in v1` ... | AT-MIG-14, AT-MIG-17 |  |
| FR-39.5 | The router SSH key and pinned host-key file are used where they are; nothing is installed on the router, and v1 ... | AT-MIG-20 | also LIVE-01, LIVE-09 |
| FR-39.6 | Re-running the credential step updates only items whose v1 value changed and never overwrites a value I set in v2 | AT-MIG-17 |  |
| FR-39.7 | v1's security PIN, if set and if it meets the platform rule (at least 6 digits, FR-28.8), becomes the v2 PIN hash | AT-MIG-19 |  |
| FR-39.8 | After migration, each active integration proves it can authenticate within its budget: router SSH (and JSON-RPC when ... | AT-MESH-24, AT-MIG-20, AT-MIG-21, AT-MIG-22 |  |
| FR-39.9 | The whole path from plan to cutover asks me for no password, token or key | AT-MIG-33 | also OWN-04 |
| FR-39.10 | The HiBoost (while off) and home security credentials move into the Keychain as dormant items (status `migrated (dormant)`), listed ... | AT-MIG-14, AT-MIG-35 |  |
| FR-39.11 | If v1 has a separate router SSH password (`CHESTER_SSH_PASSWORD` set; v1 then uses it instead of the router password ... | AT-CELL-07, AT-MIG-37 |  |
| FR-40.1 | While v1 runs, v2 does not poll the Deco (except the supervised check) or HiBoost (even when it is on), does not poll the router faster than v1 ... | AT-MESH-23, AT-CELL-12, AT-CELL-27, AT-CELL-47, AT-UI-30, AT-MIG-23 |  |
| FR-40.2 | Removed in scope change 1 (parallel booster reads) | none | reserved (scope change 1) |
| FR-40.3 | A comparison report shows device lists, presence agreement within the presence window, names and notes, speed ... | AT-MIG-24 | also LIVE-14 |
| FR-40.4 | The parallel run lasts at least 7 days by default; I decide the length | AT-MIG-25, AT-MIG-49 (added) | also LIVE-14 |
| FR-40.5 | Rollback is rehearsed at least once before cutover, end to end, in a window I choose | AT-MIG-31 | also LIVE-16 |
| FR-40.6 | Cutover is one command with ordered steps: final credential re-sync, stop v1 without uninstalling it, final ... | AT-MESH-25, AT-MIG-26, AT-MIG-36, AT-MIG-50 (added) | also LIVE-18 |
| FR-40.7 | If any cutover step fails, the steps already done are reversed automatically and v1 runs again | AT-MIG-27, AT-MIG-56 (added) |  |
| FR-40.8 | Removed in scope change 2; id reserved | none | reserved (scope change 2) |
| FR-40.9 | Rollback is one command that stops v2 and starts v1's services ... | AT-MIG-29, AT-MIG-36, AT-MIG-56 (added) |  |
| FR-40.10 | After a rollback, the next cutover keeps v2's own changes and imports what v1 recorded in the meantime | AT-MIG-07, AT-MIG-30 |  |
| FR-40.11 | Retirement, after a stable period (default 30 days, my decision), archives v1's LaunchAgents and an archive copy of ... | AT-MIG-32 | also OWN-13 |
| FR-40.12 | Retirement lists the migrated credentials and offers optional rotation at my own pace; rotation is never ... | AT-MIG-51 (added) | gap in the PRD, filled |
| NFR-2.80 | No v1 secret, in any encoding the redactor knows, appears in command output, logs, reports, the plan file, snapshot ... | AT-MIG-18 |  |
| NFR-2.81 | Snapshots written to disk hold no credential rows; reads of credential rows happen in memory only | AT-MIG-03 |  |
| NFR-3.80 | A full import of the `full` synthetic scenario takes under 5 minutes on the host Mac; an incremental import under 1 minute | AT-MIG-52 (added) | gap in the PRD, filled |
| NFR-5.80 | No migration step exceeds an integration's login budget; the Deco check uses exactly one login and refuses to run if ... | AT-MIG-21, AT-MIG-22, AT-MIG-35 |  |

### 5.4 Gaps found and filled, and test counts

Some component requirement IDs had no acceptance test in their PRD; each active one now has at least one test added by this plan (marked "gap in the PRD, filled" above). Further tests were added where a PRD test covered only part of its requirement's acceptance criterion (for example AT-PRES-47 for the second case of FR-5.2), and for cross-cutting properties that no PRD test stated (AT-PLAT-81 to AT-PLAT-83), plus AT-PLAT-84 so that work unit M0-06 has an acceptance test, and AT-PLAT-85 for the first credential entry rule of platform FR-28.9. AT-MIG-55 and AT-MIG-56 cover the way back to v1 after an interrupted pause or cutover. AT-MIG-54 covers the range of v1 schemas the importer accepts, and AT-PLAT-86 the two settings that have no default. The cellular PRD defines AT-CELL-46 to AT-CELL-51 for the optional HiBoost integration (scope change 2). Two requirements are proven only by live checks, because they need the real network or a runtime upgrade on the Mac: NFR-1.63 (LIVE-06) and NFR-9.62 (LIVE-22). The manual rubric items of FR-26.14 and FR-26.15 are owner-judged (OWN-09); their automatic parts are tested.

| Area | IDs in range | Removed (reserved) | From the PRD (active) | Added in this plan | Active tests |
|---|---|---|---|---|---|
| PRES | 01 to 59 | 1 | 32 | 26 | 58 |
| EVT | 01 to 41 | 0 | 30 | 11 | 41 |
| MESH | 01 to 45 | 0 | 29 | 16 | 45 |
| CELL | 01 to 51 | 7 | 29 | 15 | 44 |
| ALX | 01 to 61 | 51 | 10 | 0 | 10 |
| INS | 01 to 40 | 2 | 25 | 13 | 38 |
| PLAT | 01 to 86 | 0 | 37 | 49 | 86 |
| UI | 01 to 41 | 0 | 34 | 7 | 41 |
| MIG | 01 to 56 | 3 | 37 | 16 | 53 |
| total | | 64 | 263 | 153 | 416 |

### 5.5 Registry of allocated IDs

The parent PRD (section 5) makes this plan the registry of allocated IDs.

| Kind | Allocation |
|---|---|
| FR sub-IDs | owned by the component that owns the parent FR (parent PRD section 5) |
| NFR sub-ID blocks | presence .1 to .9 (used: NFR-3.1 to 3.4, NFR-4.1, 4.2, NFR-8.1, 8.2); events .10 to .19 (NFR-6.10 to 6.13); mesh .20 to .29 (NFR-5.20 to 5.24); cellular .30 to .39 (none used); name sync .40 to .49 (none used); insights .50 to .59 (none used); platform .60 to .69 (NFR-1.60 to 1.63, NFR-2.60 to 2.63, NFR-5.60, 5.61, NFR-6.60 to 6.62, NFR-7.60, 7.61, NFR-9.60 to 9.62, NFR-10.60, 10.61); dashboard .70 to .79 (NFR-4.70 to 4.73); migration .80 to .89 (NFR-2.80, 2.81, NFR-3.80, NFR-5.80) |
| Acceptance tests | `AT-PRES`, `AT-EVT`, `AT-MESH`, `AT-CELL`, `AT-ALX`, `AT-INS`, `AT-PLAT`, `AT-UI`, `AT-MIG`; the next free number in each area follows the last row of section 4 |
| Live and owner checks | `LIVE-01` to `LIVE-22`, `OWN-01` to `OWN-13` (Appendix B) |
| Reserved by scope change 1, never reused | FR-20.1 to FR-20.11, FR-24, FR-21.8, FR-22.1 to FR-22.10, FR-25.12 (D3), FR-40.2; AT-CELL-19 to 23, 29, 30; AT-ALX-04, 06, 07, 08, 25; AT-INS-07, 08; AT-MIG-10; P-MIG-27, 31; P-ALX-5, 7, 11; work units M2-09, M3-03, M3-05 |
| Reserved by scope change 2, never reused | FR-21, FR-21.1 to FR-21.7, FR-21.9 to FR-21.16, FR-22.17, FR-23 (all sub-IDs), FR-40.8; AT-PRES-18; AT-ALX-01 to 03, 05, 09 to 24, 26 to 29, 39 to 49, 51 to 61; AT-MIG-28; P-MIG-28, 29, 30, 32, 39; P-ALX-1 to 4, 6, 8 to 10; LIVE-15; OWN-05 to OWN-07; work units M2-08, M4-01 to M4-04 |
| Reserved after a merge, never reused | AT-MIG-53 (merged into AT-CELL-51) |
| Restored by scope change 2 | FR-20 (HiBoost, optional and read-only), P-MIG-26, work unit M2-07 |


## 6. Migration parity checklist

The rows and their "Proven by" sets are the [migration PRD](../prd/components/PRD-migration-v1.md) section 2.3, which `PARITY_ROWS` mirrors (migration spec 7.4). A row is green when every listed test passes in the latest full run on the Mac and, for rows with a live check, the latest report for that check passes. The "Added by this plan" column lists tests that close a weak or missing proof; the migration PRD has adopted them into its "Proven by" sets (open issue 11, resolved), so they count toward the row and `PARITY_ROWS` carries them.

| Row | v1 capability | Proven by (the migration PRD's original set) | Live check | Added by this plan (now in the migration PRD) | Status |
|---|---|---|---|---|---|
| P-MIG-01 | Presence from the router's neighbor table and leases | AT-PRES-01, AT-PRES-03 | latest comparison report (LIVE-14); LIVE-01 | none | covered |
| P-MIG-02 | ARP fallback | AT-PRES-04, AT-PRES-05 | | AT-PRES-56 (router hang) | covered |
| P-MIG-03 | Home or away gating, scan now, auto-scan pause | AT-PRES-24, AT-PRES-25, AT-PRES-27 | LIVE-02 | AT-PRES-55 (pause and scan now; AT-PRES-27 tests only overlap) | weak, fixed by the addition |
| P-MIG-04 | MAC-keyed registry with first seen, last seen and status | AT-PRES-07, AT-PRES-32, AT-MIG-04 | | AT-PRES-37 | covered |
| P-MIG-05 | OUI vendor lookup | AT-PRES-09, AT-PRES-11 | | none | covered |
| P-MIG-06 | Friendly name, type, notes and preferred node, edited inline | AT-PRES-15, AT-MESH-06, AT-UI-22, AT-MIG-04, AT-MIG-07 | | AT-PRES-42 (round trip of every field) | covered |
| P-MIG-07 | Deco names as a name source | AT-PRES-15, AT-PRES-16 | | none | covered |
| P-MIG-08 | IP history and MAC/IP correlation | AT-PRES-08, AT-PRES-20, AT-MIG-05 | | none | covered |
| P-MIG-09 | Device search with field filters | AT-PRES-20, AT-PRES-21 | | AT-PRES-49 (the field filters themselves) | weak, fixed by the addition |
| P-MIG-10 | Device groups | AT-PRES-22, AT-PRES-23 | | AT-PRES-50 | covered |
| P-MIG-11 | Presence events and the 7-day history per device | AT-EVT-01, AT-EVT-30, AT-MIG-08 | | AT-EVT-31 (the 7-day timeline) | weak, fixed by the addition |
| P-MIG-12 | New-device and offline alerts, mark seen, dismiss, unseen count | AT-EVT-04, AT-EVT-06, AT-EVT-29 | | none | covered |
| P-MIG-13 | Live updates over SSE, exactly once | AT-EVT-15, AT-EVT-16 | | none | covered |
| P-MIG-14 | Daily digest and health score | AT-EVT-21, AT-EVT-22 | | none | covered |
| P-MIG-15 | At least 90 days of event history | AT-PLAT-25, AT-PLAT-26 | | AT-EVT-41 (events older than 90 days survive retention) | weak: the cited tests prove the dry run and downsampling, not the retention length |
| P-MIG-16 | Mesh nodes, status and topology graph | AT-MESH-01, AT-MESH-02 | | AT-UI-02 (Topology page), AT-UI-23 (graph) | covered (UI part added) |
| P-MIG-17 | Client-to-node map with the per-node fallback | AT-MESH-03 | | none | covered |
| P-MIG-18 | Local naming of mesh nodes | AT-MESH-27 | | none | covered |
| P-MIG-19 | Per-client mesh steering, if it verifies | AT-MESH-14, AT-MESH-15 | LIVE-19 (after cutover) | none | covered |
| P-MIG-20 | Mesh node reboot | AT-MESH-16 | LIVE-19 (after cutover) | AT-MESH-39 | covered |
| P-MIG-21 | Gateway status and radio metrics | AT-CELL-01, AT-CELL-02 | | AT-CELL-31 (status fields) | covered |
| P-MIG-22 | DHCP static reservations | AT-CELL-08, AT-CELL-10 | latest comparison report (LIVE-14); LIVE-19 | AT-CELL-36 | covered |
| P-MIG-23 | Scheduled and on-demand speed tests with a radio snapshot | AT-CELL-13, AT-CELL-14 | LIVE-12 | none | covered |
| P-MIG-24 | Speed history, latest with change, hourly averages, scheduler status | AT-CELL-17, AT-UI-02 | | none | covered |
| P-MIG-25 | Speed trend and anomaly statistics | AT-INS-02, AT-INS-04 | | none | covered |
| P-MIG-26 | Booster status and RF history, as the optional HiBoost integration (not a condition for cutover) | AT-CELL-46 to AT-CELL-51, AT-MIG-34 | | none | covered (restored in scope change 2) |
| P-MIG-27 | Booster MGC and RF switch | removed | | none | removed (scope change 1) |
| P-MIG-28 | Endpoint and speaker inventory | removed | | none | Removed in scope change 2; id reserved |
| P-MIG-29 | Linking tools | removed | | none | Removed in scope change 2; id reserved |
| P-MIG-30 | Speaker MAC import | removed | | none | Removed in scope change 2; id reserved |
| P-MIG-31 | Smart home on/off and brightness | removed | | none | removed (scope change 1) |
| P-MIG-32 | Voice answers | removed | | none | Removed in scope change 2; id reserved |
| P-MIG-33 | Store, replace and test credentials without displaying them | AT-PLAT-15 | | AT-PLAT-54 (set, replace and test flow) | weak: AT-PLAT-15 is the canary scan, not the flow; fixed by the addition |
| P-MIG-34 | Starts at login, restarts on failure, health check | AT-PLAT-02, AT-PLAT-03, AT-EVT-29 | | AT-PLAT-38 (one process after install), AT-PLAT-39 (restart and crash-loop hold) | weak: no cited test covers restart on failure |
| P-MIG-35 | Every reachable v1 page has a v2 page | AT-UI-31 | | none | covered |
| P-MIG-36 | All v1 data carried, with a verification report | AT-MIG-04 to AT-MIG-12 (AT-MIG-10 removed) | LIVE-09 | AT-MIG-45, AT-MIG-47 | covered |
| P-MIG-37 | Every credential carried; each integration authenticates | AT-MIG-14 to AT-MIG-22 | verification report (LIVE-09, LIVE-10); an enabled HiBoost passes as `postponed` when its Keychain item is present | AT-MIG-48 | covered |
| P-MIG-38 | Router SSH key and pinned host key keep working | AT-MIG-20 | verification report (LIVE-09) | none | covered |
| P-MIG-39 | Account link of the voice skill | removed | | none | Removed in scope change 2; id reserved |
| P-MIG-40 | HiBoost and home security credentials carried as dormant items | AT-MIG-14, AT-MIG-35 | | none | covered |
| P-MIG-41 | Name sync from the v1 baseline | AT-ALX-30, AT-ALX-31, AT-ALX-33, AT-ALX-34 | first check after import (LIVE-11) | none | covered |

Result: no active P-MIG row lacks a test. Six rows (P-MIG-03, P-MIG-09, P-MIG-11, P-MIG-15, P-MIG-33 and P-MIG-34) have original proofs that do not test the capability named in the row; the additions above fix that.

Component parity lists with their own IDs:

| Row | Proven by |
|---|---|
| P-ALX-12 Deco names beside mine | AT-ALX-30, AT-ALX-31 |
| P-ALX-1 to P-ALX-4, P-ALX-6, P-ALX-8 to P-ALX-10 | Removed in scope change 2; ids reserved |
| P-ALX-5, P-ALX-7, P-ALX-11 | removed (scope change 1); ids reserved |
| P-PLAT-1 starts at login, restarts on failure | AT-PLAT-38, AT-PLAT-39 |
| P-PLAT-2 health check | AT-PLAT-76, AT-PLAT-77 |
| P-PLAT-3 self-observability | AT-PLAT-77 |
| P-PLAT-4 credentials from Settings without display | AT-PLAT-54 |
| P-PLAT-5 daily retention | AT-PLAT-71, AT-EVT-41 |
| P-PLAT-6 rollback of the runtime install | AT-PLAT-43 |

## 7. Fixtures and fakes

Conventions (spec 4.6): one exchange per file, `fixtures/<integration>/<scenario>/NNN-<operation>.json`, with `meta` (integration, operation, recorded time, adapter version, firmware), `request` and `response`; SSH exchanges record the command template id, parameters, exit status, stdout and stderr. Every adapter package has a `fake.py` with the adapter's interface and programmable state; a fake can replay any scenario below. Recording runs only on the Mac (`tools/record_fixtures.py`, LIVE-07) and never in CI.

**Base sanitization rule (every fixture, spec 4.6):** (1) every registered secret and its base64, URL-encoded and hex forms become `REDACTED`; (2) deny-listed fields (cookies, tokens, `stok`, `sysauth`, `sid`, `csrf`, `Authorization`, passwords, serial numbers) become `REDACTED`; (3) MACs keep their OUI and get the last three octets from `sha256("hs-fixture:" + mac)`; (4) LAN addresses in `site.subnet` map into `10.77.0.0/24` (gateway `10.77.0.1`), public addresses into `203.0.113.x`; (5) hostnames, device names, SSIDs, account emails, cell ids, PCIs and serials become stable placeholders (`host-07`, `ssid-1`, `user@example.invalid`, `cell-1`); (6) `tools/scan_secrets.py` must find nothing or recording fails. The column "Extra rule" adds to this base rule. Fixtures that a test needs to contain a secret (for example a Wi-Fi password, to prove it is discarded) get a synthetic canary injected by the test at load time; no recorded secret ever remains in a file.

| Integration | Fixture directory | Must contain | Used by | Extra rule |
|---|---|---|---|---|
| router | `fixtures/router/presence-basic/` | `neigh_show` with 20 IPv4 entries (plus IPv6 lines and lines without `lladdr`, to be ignored) and `leases_read` with 25 leases | AT-PRES-01, AT-PRES-07 | lease client identifiers become placeholders |
| router | `fixtures/router/presence-states/` | one neighbor entry per state (`REACHABLE`, `DELAY`, `PROBE`, `PERMANENT`, `NOARP`, `STALE`, `FAILED`, `INCOMPLETE`) and leases with and without neighbor entries | AT-PRES-03, AT-PRES-26, AT-EVT-32 | |
| router | `fixtures/router/presence-stale-probe/` | `STALE` entries inside and outside the subnet and the `neigh_probe` exchanges | AT-PRES-34 | |
| router | `fixtures/router/presence-randomized/` | a randomized MAC rotating with the same hostname and client identifier | AT-PRES-12, AT-PRES-41 | the pseudonymized MAC keeps the locally administered bit |
| router | `fixtures/router/presence-malformed/` | one read with under 10 percent malformed lines and one with more (`ProtocolError`) | parser unit tests, AT-PRES-03 | |
| router | `fixtures/router/host-key-mismatch/` | a presented host key whose fingerprint differs from the pinned one | AT-PRES-02, AT-CELL-04, AT-CELL-32 | host key fingerprints are public and kept as synthetic keys generated for the fixture, never the router's real key |
| router | `fixtures/router/key-rejected/` | key authentication refused after an uptime reset | AT-CELL-06 | |
| router | `fixtures/router/key-install/` | the password session and `authorized_keys_install` exchange | AT-CELL-07, AT-MIG-37 | the password is never recorded: the exchange is synthesized by the fake (write paths cannot be recorded before cutover, spec 4.6) |
| router | `fixtures/router/dhcp-reservations/` | `uci_dhcp_show` with named and anonymous `host` sections and one section holding two MACs | AT-CELL-08 (which also proves FR-1.3) | reservation names become placeholders |
| router | `fixtures/router/dhcp-orphans/` | reservations for a MAC unknown to the registry and for one unseen for 91 days | AT-CELL-38 | |
| router | `fixtures/router/reservation-write-ok/`, `reservation-write-ignored/` | `reservation_set` and `reservation_delete` followed by `uci_dhcp_show` and `uci_changes` read-backs, one that matches and one that keeps the old value | AT-CELL-10, AT-CELL-11, AT-CELL-36 | synthesized until LIVE-19 can record them |
| router | `fixtures/router/status-ssh/`, `radio-ssh/` | the `status_read` and `radio_read` outputs chosen in M2-03 (spec Appendix A item 11) | AT-CELL-01, AT-CELL-31 | external IP to `203.0.113.x`; cell id, PCI and ARFCN to placeholders |
| router | `fixtures/router/jsonrpc-status/`, `jsonrpc-session-expiry/` | JSON-RPC session login, system, cellular, band and counter reads, and an expired session (spec names this family `jsonrpc-*`) | AT-CELL-03 | session ids `REDACTED`; the base64 password never appears |
| router | `fixtures/router/firmware-change/` | two status reads with different firmware versions and capability sets | AT-CELL-33 | |
| router | `fixtures/router/speedtest-ok/`, `speedtest-error/`, `speedtest-busy/`, `speedtest-missing/` | Ookla JSON output (bandwidth in bytes per second), a `type = "log"` error line, `pidof speedtest` exit 0, and a missing binary | AT-CELL-13, AT-CELL-15, AT-CELL-40 | `interface.externalIp` to `203.0.113.x`; server host kept (public Ookla data) |
| arp | `fixtures/arp/sweep-basic/`, `sweep-no-replies/` | `ping` results and `arp -an` output with answered, unanswered and `(incomplete)` entries | AT-PRES-04, AT-PRES-05 | |
| oui | `fixtures/oui/import-valid/`, `import-malformed/` | small MA-L, MA-M and MA-S subsets, including an MA-S block inside an MA-L block, and a malformed file | AT-PRES-09, AT-PRES-10, AT-PRES-39 | public IEEE data; no extra rule |
| deco | `fixtures/deco/login-ok/`, `session-expired/`, `auth-fail/`, `account-locked/`, `non-auth-error/` | the RSA and AES handshake, a successful login, an expiry, a wrong-password response, an "account locked" response and a non-authentication error | AT-MESH-08 to AT-MESH-10, AT-MESH-35 | `stok`, AES key material and the encrypted password `REDACTED`; the device's public RSA key may stay |
| deco | `fixtures/deco/nodes-basic/`, `node-health-states/`, `backhaul-wireless-nosignal/` | node list with main and satellite roles; online, degraded and offline nodes; a wireless backhaul without signal fields | AT-MESH-01, AT-MESH-02, AT-MESH-30 | node names to placeholders |
| deco | `fixtures/deco/client-list/`, `client-list-unavailable/`, `roam/` | the global client list; its absence with per-node client lists; two polls with one client on different nodes | AT-MESH-03, AT-MESH-05, AT-MESH-43 | client names to placeholders, consistent with the router fixtures for the same MAC |
| deco | `fixtures/deco/firmware-change/` | two sessions with different firmware versions | AT-MESH-26 | |
| deco | `fixtures/deco/wifi-settings/` | SSIDs, bands and guest state, with the password field present but empty | AT-MESH-19, AT-MESH-20 | Wi-Fi passwords are removed at recording; the test injects a canary into the field |
| deco | `fixtures/deco/steering-ok/`, `steering-accepted-not-applied/`, `reboot-verified/`, `reboot-never-offline/`, `reboot-not-back/` | write calls with their read-backs and node status sequences | AT-MESH-15 to AT-MESH-17, AT-MESH-39 to AT-MESH-41 | synthesized from the read fixtures until LIVE-19 records them (spec 4.6) |
| deco | `fixtures/deco/client-rename-persists/`, `client-rename-reverts/` (spec family `client-rename-*`) | a candidate rename path and two later client-list polls | AT-MESH-28, AT-MESH-29, AT-ALX-35, AT-ALX-50 | exist only if M2-13 finds a path; until then the fake alone drives these tests |
| speedtest | uses the router fixtures above (the adapter runs over the router's SSH connection, spec 4.12) | | | |
| hiboost | `fixtures/hiboost/status-ok/`, `auth-fail/`, `response-changed/` | login and booster status with RF values on 4 bands; a refused login; a response with a renamed field | AT-CELL-46 to AT-CELL-49 | account names, device ids and serials to placeholders; recorded only if the owner enables the integration, otherwise synthesized |
| ollama | `fixtures/ollama/explain-ok/`, `weekly-ok/`, `invented-number/`, `over-length/`, `unknown-device/`, `markup/`, `tags-missing-model/` | `/api/chat` and `/api/tags` exchanges | AT-INS-22, AT-INS-26, AT-INS-34, AT-INS-37 | prompts hold only already-redacted inputs; the fake covers the hang case |
| insights (domain) | `fixtures/insights/golden/<detector>/<case>.json` and `fixtures/insights/weekly-facts/` (spec 4.6) | at least 20 findings over D1, D2 and D4 to D7 with positive, negative and boundary cases, and at least 3 weekly facts records | AT-INS-01 to AT-INS-17, AT-INS-28 to AT-INS-33, AT-INS-39 | synthetic series only; friendly names are placeholders |
| v1 (migration) | `fixtures/v1/schema/` (migrations 001 to 019, the SQL files of `backend/migrations/` in the v1 repository) and `fixtures/v1/scenarios/<name>.json` (spec names) | the scenarios of migration spec 11.1: `full`, `malformed`, `plain_json`, `wrong_key`, `two_live_dbs`, `unmanaged_v1`, `stopped_v1`, `hiboost_on`, `empty` | every `AT-MIG`, AT-PRES-32, AT-PRES-33, AT-ALX-30, AT-EVT-30, AT-CELL-26 | scenario files hold generator parameters only; canaries and the encryption key are generated per run in the temporary tree and never committed; never real v1 data |

Fakes without recorded fixtures: the notifier (`runtime/notify.py` in fake mode records each request and can refuse permission, AT-EVT-25 to AT-EVT-28, AT-EVT-36), the `SystemRunner` fake (launchd, `lsof`, `ps`, `ssh-keygen`).

Fake scenarios for `hs serve --adapters fake --scenario <name>`: `e2e` (spec 13.7: devices joining and leaving, a locked Deco breaker, Deco name drift, a pending MCP request, a test-only PIN), plus `perf-500` (section 3.5 sizes), `states-matrix` (every integration state of FR-36.17, for AT-UI-17), `parallel-run` (shadow mode with imported Deco names, for AT-UI-30 and AT-UI-34) and `canary` (section 3.2).

## 8. Milestone exit gates

Each gate is cumulative: it includes every test of every earlier gate, re-run in the same full run. A gate passes when `bash tools/ci.sh` is green on `main`, every test listed below passes (by the ID matching of section 1.2), the live checks are recorded as passed, and the owner checks are recorded. Tests marked `+` in section 4 grow with each milestone and are listed only at their first gate. The `macos` job and, from M2, a full run on the Mac with JUnit output are part of every gate.

### 8.1 M0 Foundations

Parent exit: CI green on `main`; socket and redaction tests pass (parent PRD section 10).

| Part | Required |
|---|---|
| New acceptance tests (53) | AT-EVT-02, AT-EVT-12, AT-EVT-14 to AT-EVT-17, AT-EVT-19, AT-EVT-20; AT-PLAT-01 to AT-PLAT-07, AT-PLAT-15 to AT-PLAT-18, AT-PLAT-21, AT-PLAT-27 to AT-PLAT-33, AT-PLAT-35, AT-PLAT-38 to AT-PLAT-45, AT-PLAT-47, AT-PLAT-55 to AT-PLAT-58, AT-PLAT-60, AT-PLAT-62, AT-PLAT-73 to AT-PLAT-76, AT-PLAT-78 to AT-PLAT-80, AT-PLAT-84, AT-PLAT-86; AT-UI-39 |
| Cross-cutting groups (section 3) | 3.1 (AT-PLAT-01, AT-PLAT-29, AT-PLAT-33, AT-PLAT-75), 3.2 (canary run over everything that exists at M0), 3.3 (AT-PLAT-18, AT-PLAT-60, AT-PLAT-62), 3.4 (AT-EVT-12, AT-PLAT-28, AT-PLAT-31), 3.6 (AT-PLAT-02, AT-PLAT-03, AT-PLAT-39 to AT-PLAT-41), 3.7 (AT-PLAT-35) |
| Live checks (Appendix B) | LIVE-04 (Keychain round trip; the 24-hour no-prompt soak, which is AT-PLAT-34), LIVE-05 (`hs doctor` and proxy peer verification on the Mac), LIVE-06 (port scans) |
| Owner checks (Appendix B) | none |

### 8.2 M1 Presence core

Parent exit: v2 runs read-only beside v1; device lists match v1 within the presence window.

| Part | Required |
|---|---|
| New acceptance tests (124) | AT-PRES-01 to AT-PRES-05, AT-PRES-07 to AT-PRES-14, AT-PRES-16, AT-PRES-17, AT-PRES-20 to AT-PRES-27, AT-PRES-29 to AT-PRES-31, AT-PRES-34 to AT-PRES-45, AT-PRES-47, AT-PRES-49 to AT-PRES-59; AT-EVT-01, AT-EVT-03 to AT-EVT-07, AT-EVT-09 to AT-EVT-11, AT-EVT-13, AT-EVT-18, AT-EVT-21 to AT-EVT-29, AT-EVT-31 to AT-EVT-41; AT-CELL-04, AT-CELL-05, AT-CELL-34; AT-PLAT-20, AT-PLAT-22 to AT-PLAT-24, AT-PLAT-26, AT-PLAT-53, AT-PLAT-59, AT-PLAT-67 to AT-PLAT-71, AT-PLAT-77, AT-PLAT-81, AT-PLAT-82; AT-UI-01 to AT-UI-10, AT-UI-17 to AT-UI-21, AT-UI-24 to AT-UI-29, AT-UI-35, AT-UI-37, AT-UI-38, AT-UI-40 |
| Legs required here (tests whose main milestone differs) | AT-UI-22 (rename and snooze) |
| Cross-cutting groups (section 3) | all of section 3 that exists at M1, now including 3.5 (AT-PRES-30, AT-PRES-58, AT-UI-27 to AT-UI-29, AT-EVT-20) and 3.6 (AT-PLAT-81, AT-PRES-29), and AT-PLAT-82 for 3.7 |
| Live checks (Appendix B) | LIVE-01 (router key login and a real presence cycle), LIVE-02 (home check, router MAC confirmed once), LIVE-03 (presence parity with v1 within one "absent after" window, a recorded manual comparison, because `hs migrate compare` arrives with M2-17), LIVE-07 for `router` and `arp`, LIVE-20 (first monthly restore drill) |
| Owner checks (Appendix B) | OWN-01 (themes), OWN-02 (phone use over the overlay) |

### 8.3 M2 Migration and read integrations

Parent exit: import report clean; every active integration authenticates with migrated credentials, with no re-entry; the sync view shows the v1 name baseline.

| Part | Required |
|---|---|
| New acceptance tests (122) | AT-PRES-06, AT-PRES-15, AT-PRES-19, AT-PRES-28, AT-PRES-32, AT-PRES-33, AT-PRES-46, AT-PRES-48; AT-EVT-30; AT-MESH-01 to AT-MESH-13, AT-MESH-20, AT-MESH-21, AT-MESH-23, AT-MESH-24, AT-MESH-26, AT-MESH-27, AT-MESH-30 to AT-MESH-33, AT-MESH-35 to AT-MESH-38, AT-MESH-43 to AT-MESH-45; AT-CELL-01 to AT-CELL-03, AT-CELL-08, AT-CELL-13 to AT-CELL-18, AT-CELL-24 to AT-CELL-28, AT-CELL-31, AT-CELL-33, AT-CELL-35, AT-CELL-38 to AT-CELL-42, AT-CELL-44 to AT-CELL-51; AT-ALX-30 to AT-ALX-32, AT-ALX-37; AT-PLAT-25, AT-PLAT-37, AT-PLAT-52, AT-PLAT-61, AT-PLAT-72, AT-PLAT-85; AT-UI-11, AT-UI-23; AT-MIG-01 to AT-MIG-09, AT-MIG-11 to AT-MIG-24, AT-MIG-34, AT-MIG-35, AT-MIG-37 to AT-MIG-48, AT-MIG-52, AT-MIG-54, AT-MIG-55 |
| Legs required here (tests whose main milestone differs) | AT-ALX-36 (alert), AT-UI-33 (summary) |
| Cross-cutting groups (section 3) | all of section 3; the canary run now covers the migration outputs (AT-MIG-18) and the new adapters; 3.3 adds the Deco, JSON-RPC and HiBoost budgets |
| Live checks (Appendix B) | LIVE-07 for `deco` (inside the supervised login) and `speedtest`, LIVE-08 (plan against the real v1), LIVE-09 (import, credentials and verify), LIVE-10 (supervised Deco verification), LIVE-11 (baseline reproduced), LIVE-12 (one real speed test), LIVE-13 (M2-13 read-only rename spike); from here on, the daily comparisons of LIVE-14 run with `hs migrate compare` (M2-17) |
| Owner checks (Appendix B) | OWN-03 (name baseline review), OWN-04 (no re-entry so far) |

### 8.4 M3 Controls

Parent exit: every control verified by read-back in a test (no external write can run in shadow mode, so the live proofs are part of the M4 exit).

| Part | Required |
|---|---|
| New acceptance tests (59) | AT-MESH-14 to AT-MESH-19, AT-MESH-22, AT-MESH-28, AT-MESH-29, AT-MESH-34, AT-MESH-39 to AT-MESH-42; AT-CELL-06, AT-CELL-07, AT-CELL-09 to AT-CELL-12, AT-CELL-32, AT-CELL-36, AT-CELL-37; AT-ALX-33 to AT-ALX-36, AT-ALX-38, AT-ALX-50; AT-PLAT-08 to AT-PLAT-14, AT-PLAT-19, AT-PLAT-36, AT-PLAT-46, AT-PLAT-48 to AT-PLAT-51, AT-PLAT-54, AT-PLAT-63, AT-PLAT-64, AT-PLAT-83; AT-UI-12 to AT-UI-16, AT-UI-22, AT-UI-30, AT-UI-32 to AT-UI-34, AT-UI-36, AT-UI-41 |
| Legs required here (tests whose main milestone differs) | AT-UI-01 (exact nine-page count) |
| Cross-cutting groups (section 3) | all of section 3, now including 3.8 against the API with the MCP token (AT-PLAT-12, AT-PLAT-13, AT-PLAT-83) |
| Live checks (Appendix B) | none can run in shadow mode: router writes are refused and the Deco adapter is off (FR-18.7, FR-16.11, FR-40.1). The live control proofs are LIVE-19, in the M4 gate |
| Owner checks (Appendix B) | OWN-02 repeated for the confirmation dialogs on the phone |

### 8.5 M4 Cutover

Parent exit: v1 stopped; rollback rehearsed; after cutover, every control proven once live (Deco name writes only where a write path exists).

| Part | Required |
|---|---|
| New acceptance tests (16) | AT-MESH-25; AT-CELL-43; AT-UI-31; AT-MIG-25 to AT-MIG-27, AT-MIG-29 to AT-MIG-33, AT-MIG-36, AT-MIG-49 to AT-MIG-51, AT-MIG-56 |
| Cross-cutting groups (section 3) | all of section 3 |
| Live checks (Appendix B) | LIVE-14 (daily compares, 3 green days), LIVE-16 (rehearsal), LIVE-17 (full run on the Mac and `hs migrate parity`), LIVE-18 (cutover), LIVE-06 repeated for the cutover checklist, and after cutover LIVE-19 (the live control proofs of the parent exit; it also records the write fixtures, spec 4.6) and LIVE-07 for `hiboost`, if it is enabled |
| Owner checks (Appendix B) | OWN-08 (parity review), OWN-04 (no re-entry through cutover); after the milestone: OWN-12 (30 days without a TP-Link lockout), OWN-13 (retirement decision) |

### 8.6 M5 Insights and agents

Parent exit: weekly summary produced locally; MCP read tools used by Claude and Codex.

| Part | Required |
|---|---|
| New acceptance tests (41) | AT-EVT-08; AT-INS-01 to AT-INS-06, AT-INS-09 to AT-INS-40; AT-PLAT-65, AT-PLAT-66 |
| Legs required here (tests whose main milestone differs) | AT-ALX-31 (MCP), AT-CELL-48 (MCP), AT-EVT-29 (MCP), AT-EVT-34 (MCP), AT-MESH-14 (MCP), AT-MESH-19 (MCP), AT-PLAT-12 (MCP), AT-PLAT-13 (MCP), AT-PLAT-37 (MCP), AT-PLAT-61 (MCP), AT-PLAT-83 (MCP), AT-PRES-20 (MCP), AT-PRES-35 (MCP), AT-PRES-45 (inferred-suggestion), AT-PRES-48 (MCP) |
| Cross-cutting groups (section 3) | all of section 3, with 3.2 and 3.8 now over the MCP stdio server (AT-PLAT-15, AT-PLAT-65, AT-PLAT-83) |
| Live checks (Appendix B) | LIVE-21 (real-model evaluation with Ollama, once a local model is configured) |
| Owner checks (Appendix B) | OWN-09 (manual rubric items), OWN-10 (one actionable insight a week, over the first month), OWN-11 (Claude and Codex use the MCP read tools) |

## 9. Open issues found while writing this plan

Each issue named the document that had to change. The final review of 2026-10-18 changed those documents; the Status column says what changed. No question is open.

| # | Issue | Document changed | Status |
|---|---|---|---|
| 1 | The MCP server is work unit M5-03, but PRD tests at M1 to M3 require identical results through MCP (AT-PRES-20, AT-PRES-35, AT-PRES-48, AT-EVT-29, AT-EVT-34, AT-ALX-31, AT-CELL-48, AT-MESH-14, AT-MESH-19, AT-PLAT-12, AT-PLAT-13, AT-PLAT-37, AT-PLAT-61, AT-PLAT-83), and FR-22 lists an MCP read tool as part of the M2 sync view. | Parent PRD section 10; presence, events, mesh, name sync and platform PRDs (section 10, and FR-22.14) | resolved: MCP parity is proven at M5. The parent PRD's milestone section and each affected component PRD state that requirements naming MCP are proven through the API with the MCP token at their own milestone and over the MCP server at the M5 gate; the MCP legs stay in the M5 gate. |
| 2 | PIN verification (hash, lockout, confirmation check) lands in M3-01, but earlier units need it: `hs token rotate` (M0-13, AT-PLAT-07), `hs retention run --confirm` (AT-PLAT-72) and `hs migrate verify --deco` (AT-MIG-22). | Technical spec sections 2.1, 6.6 and 15 | resolved: new work unit M0-17 (`domain/pin.py`, `hs secrets set-pin`, the PIN prompt) owns the hash, the check and a lockout shared by the API and the CLI (read from the audit log); M1-12, M2-02, M2-10 and M3-01 depend on it, and M3-01 keeps the action catalog and step-up. AT-PLAT-47 moved to the M0 gate; AT-PLAT-72, AT-MIG-22 and AT-PLAT-54 no longer list M3-01. |
| 3 | Flapping suppression (events FR-10.7, AT-EVT-08) uses the D5 finding, which arrives with M5-01, but the alerts engine ships in M1-08. | Technical spec section 15 (M1-08) | resolved: M1-08's acceptance note says suppression is tested with an injected `flapping_device` finding until M5-01; AT-EVT-08 stays in the M5 gate. |
| 4 | The parent M3 exit asks for every control to be verified "once live", but in shadow mode no external write can happen before cutover (cellular FR-18.7, mesh FR-16.11, migration FR-40.1, spec 6.6). | Parent PRD section 10 | resolved: the M3 exit is "every control verified by read-back in a test"; the M4 exit adds "after cutover, every control proven once live", which is LIVE-19 in the M4 gate. |
| 5 | The migration PRD and spec let `hs migrate credentials` run before any PIN exists by typing `migrate`, calling it "the first-set exception of platform FR-28.9", but FR-28.9 exempted only the first PIN set, and FR-29.5 makes every credential set security class. | Platform PRD FR-28.9, FR-29.5 and section 4.2; ADR 0007 item 5; technical spec 6.6; migration PRD section 4; migration spec sections 0.1 and 5.1 | resolved: FR-28.9 grants the first credential entry, an interactive `hs migrate credentials` while no PIN exists, without step-up (typed `migrate` only), and makes PIN setup the required next step before any other disruptive or security step; FR-29.5, ADR 0007 and both migration documents refer to it by the name "first credential entry exception". AT-PLAT-85 (added, M2 gate) tests the rule. |
| 6 | Platform FR-28.3 said an allowlist change takes effect on the next request without restart, but the spec gives `auth.overlay_allowed_logins` mutability `file` (restart required) and forbids environment overrides of `auth.*`. | Platform PRD FR-28.3; this plan (AT-PLAT-44) | resolved: the spec wins. FR-28.3 now says the allowlist is changed only in the settings file and takes effect at the next start; AT-PLAT-44 asserts the change after a restart and no change before it. |
| 7 | Reserved. | none | Removed in scope change 2. |
| 8 | No work unit named the `router.dhcp_sync` job or the reservations read API; M3-02 covers writes and M2-03 cellular status. | Technical spec sections 9.2 and 15 | resolved: new work unit M2-16 (the `router.dhcp_sync` job, `GET /router/reservations`, the `reservation` field of `Device`, `hs router reservations`, the stale threshold `router.reservation_stale_days`); AT-CELL-08 and AT-CELL-38 moved from M2-03 to M2-16, and AT-CELL-35 lists M2-16 too. |
| 9 | `hs migrate compare` lived in M4-05, but the parallel run with daily comparisons starts at M2. | Technical spec section 15; migration spec section 11 | resolved: new work unit M2-17 (`hs migrate compare`, selector `compare`, test file `tests/migration/test_compare.py`); AT-MIG-23 and AT-MIG-24 moved to the M2 gate. `parity` stays in M4-05. The M1 exit still uses LIVE-03, a recorded manual comparison. |
| 10 | AT-UI-01 asserted the exact page count from M1, but pages arrive from M1 to M3 and the Findings tab at M5, and FR-36.6 forbids registering a page early. | Dashboard PRD FR-36.1 and AT-UI-01; technical spec 13.2; this plan (AT-UI-01, M3 gate) | resolved: the page registry grows by milestone; the exact nine-page count is required from the M3 gate (listed there as a leg), and earlier gates check the pages registered so far. |
| 11 | Several parity rows cited tests that did not prove the row's capability (P-MIG-03, P-MIG-09, P-MIG-11, P-MIG-15, P-MIG-33, P-MIG-34), and `PARITY_ROWS` mirrors the PRD. | Migration PRD section 2.3 | resolved: every test of section 6's "Added by this plan" column is now in the PRD's "Proven by" sets; P-MIG-36 no longer includes the reserved AT-MIG-10, and the live checks of P-MIG-01 and P-MIG-22 name the latest comparison report. |
| 12 | Events FR-13.5 forbids MAC addresses in notification text, but a device without a name is displayed as vendor plus the last three MAC bytes (presence FR-4.5), which a new-device notification would show. | this plan (AT-EVT-27) | resolved (owner decision, 2026-12-24): a notification never contains a MAC address or part of one, so for an unnamed device it leaves out the three MAC bytes that the display name shows elsewhere. FR-13.5 stands, and AT-EVT-27 tests this case. |
| 13 | Presence section 3.9 allowed a per-device "absent after" override from 60 s to 24 h, but the spec has no column for it and requires `presence.absent_after_s` to be at least twice the interval. | Presence PRD section 3.9 | resolved: "absent after" is one value for all devices, at least twice the cycle interval; per-device and per-group thresholds exist only for offline alerts (events FR-10.2, `offline_alert_after_s`). |
| 14 | Platform NFR-5.61 stated a default minimum backoff of 2 seconds, while spec 9.2 sets per-adapter `backoff_base_s` defaults. | Platform PRD NFR-5.61 | resolved: NFR-5.61 refers to each adapter's `backoff_base_s` and `backoff_max_s`; AT-PLAT-62 already uses each adapter's configured base. |
| 15 | The Keychain round-trip test did not say which service name it uses; run on the owner's Mac it could touch production items under `homesentinel-v2`. | Technical spec section 8.4 | resolved: the test uses the service name `homesentinel-v2-test` and deletes every item it created when the run ends (LIVE-04 and section 2 updated). |
| 16 | The spec named no fixture directories for detector golden sets or extra fake scenarios. | Technical spec sections 4.6 and 13.7 | resolved: spec 4.6 adopts `fixtures/insights/golden/<detector>/<case>.json` and `fixtures/insights/weekly-facts/`; spec 13.7 adopts the scenarios `perf-500`, `states-matrix`, `parallel-run` and `canary`. Section 7 no longer marks them proposed. |
| 17 | Write-path fixtures cannot be recorded before cutover, because shadow mode refuses external writes and the Deco is off; Deco read fixtures can be recorded only inside the supervised verification login. | Technical spec sections 4.6 and 15 | resolved: spec 4.6 says write contract tests use the fakes and fixtures synthesized from read fixtures (marked `synthesized` in `meta`) until cutover, Deco read fixtures are recorded during the supervised login, and LIVE-19 records the write fixtures after cutover and re-runs the contract suites; spec 15's introduction says the same for M3-02, M3-04 and M3-09. |
| 18 | Insights FR-25.18 ran the backfill "after the v1 import" (M2), but the detectors arrive at M5. | Insights PRD FR-25.18 | resolved: the backfill runs once, when the detectors first run (M5), over the imported history; AT-INS-18 stays in the M5 gate. |

## Appendix A. Work units and their acceptance tests

Generated from the Work units column of section 4. A unit's acceptance commands (spec section 15) must run, or be extended to run, every test listed here; a test listed under several units is written by the first unit to land. Reserved units M2-08, M2-09, M3-03, M3-05 and M4-01 to M4-04 have no tests.

| Work unit | Acceptance tests |
|---|---|
| M0-01 | AT-PLAT-28, AT-PLAT-30, AT-PLAT-32, AT-PLAT-56, AT-PLAT-75, AT-PLAT-79, AT-PLAT-80 |
| M0-02 | AT-PRES-53; AT-MESH-45; AT-CELL-16, AT-CELL-34; AT-PLAT-27, AT-PLAT-73, AT-PLAT-74, AT-PLAT-86 |
| M0-03 | AT-PLAT-34 |
| M0-04 | AT-PLAT-16, AT-PLAT-55, AT-PLAT-76 |
| M0-05 | AT-PRES-29; AT-EVT-02; AT-PLAT-40, AT-PLAT-41, AT-PLAT-81 |
| M0-06 | AT-PLAT-84 |
| M0-07 | AT-PRES-27; AT-EVT-40; AT-MESH-33; AT-PLAT-02, AT-PLAT-03, AT-PLAT-32, AT-PLAT-33, AT-PLAT-39, AT-PLAT-41, AT-PLAT-81, AT-PLAT-84, AT-PLAT-86 |
| M0-08 | AT-PRES-57; AT-EVT-38; AT-MESH-08, AT-MESH-13, AT-MESH-37, AT-MESH-44; AT-PLAT-16, AT-PLAT-18, AT-PLAT-19, AT-PLAT-60 to AT-PLAT-62 |
| M0-09 | AT-PLAT-29, AT-PLAT-56, AT-PLAT-60, AT-PLAT-75 |
| M0-10 | AT-EVT-12, AT-EVT-33, AT-EVT-37; AT-PLAT-01, AT-PLAT-04 to AT-PLAT-07, AT-PLAT-35, AT-PLAT-44, AT-PLAT-45, AT-PLAT-77, AT-PLAT-82 |
| M0-11 | AT-EVT-01, AT-EVT-02, AT-EVT-14 to AT-EVT-20, AT-EVT-39 |
| M0-12 | AT-PLAT-17, AT-PLAT-57 to AT-PLAT-59 |
| M0-13 | AT-PLAT-07, AT-PLAT-21, AT-PLAT-33, AT-PLAT-38, AT-PLAT-43, AT-PLAT-63, AT-PLAT-74, AT-PLAT-78, AT-PLAT-80 |
| M0-14 | AT-EVT-03; AT-CELL-28; AT-INS-35; AT-PLAT-01, AT-PLAT-15, AT-PLAT-29, AT-PLAT-35, AT-PLAT-69, AT-PLAT-83 |
| M0-15 | AT-PLAT-42; AT-UI-39 |
| M0-16 | AT-EVT-12, AT-EVT-35; AT-PLAT-31 |
| M0-17 | AT-PLAT-07, AT-PLAT-47 |
| M1-01 | AT-PRES-09 to AT-PRES-11, AT-PRES-39, AT-PRES-40 |
| M1-02 | AT-PRES-02, AT-PRES-34; AT-EVT-25; AT-CELL-04, AT-CELL-05, AT-CELL-32, AT-CELL-34, AT-CELL-35; AT-PLAT-53 |
| M1-03 | AT-PRES-03 |
| M1-04 | AT-PRES-01, AT-PRES-34; AT-CELL-06 |
| M1-05 | AT-PRES-04, AT-PRES-24 |
| M1-06 | AT-PRES-06 to AT-PRES-08, AT-PRES-11 to AT-PRES-17, AT-PRES-37, AT-PRES-41, AT-PRES-43, AT-PRES-44, AT-PRES-47; AT-MESH-06, AT-MESH-21 |
| M1-07 | AT-PRES-01, AT-PRES-02, AT-PRES-04, AT-PRES-05, AT-PRES-08, AT-PRES-24 to AT-PRES-29, AT-PRES-35, AT-PRES-38, AT-PRES-52 to AT-PRES-57; AT-EVT-01, AT-EVT-03, AT-EVT-10, AT-EVT-32; AT-PLAT-20 |
| M1-08 | AT-PRES-51; AT-EVT-04 to AT-EVT-11, AT-EVT-25 to AT-EVT-28, AT-EVT-33, AT-EVT-36, AT-EVT-38, AT-EVT-39; AT-PLAT-82 |
| M1-09 | AT-PRES-20, AT-PRES-21, AT-PRES-23, AT-PRES-31, AT-PRES-36, AT-PRES-42, AT-PRES-43, AT-PRES-45, AT-PRES-48, AT-PRES-49, AT-PRES-51, AT-PRES-55, AT-PRES-59; AT-EVT-31 |
| M1-10 | AT-EVT-13, AT-EVT-21 to AT-EVT-24, AT-EVT-29, AT-EVT-31, AT-EVT-34, AT-EVT-35, AT-EVT-37, AT-EVT-40 |
| M1-11 | AT-PRES-20, AT-PRES-22, AT-PRES-31, AT-PRES-35, AT-PRES-36, AT-PRES-39, AT-PRES-42, AT-PRES-45, AT-PRES-50; AT-EVT-34; AT-PLAT-21, AT-PLAT-22 |
| M1-12 | AT-EVT-41; AT-CELL-24, AT-CELL-25, AT-CELL-44, AT-CELL-45; AT-PLAT-21, AT-PLAT-23 to AT-PLAT-26, AT-PLAT-59, AT-PLAT-67 to AT-PLAT-72 |
| M1-13 | AT-EVT-13, AT-EVT-18; AT-UI-01, AT-UI-03 to AT-UI-06, AT-UI-09, AT-UI-10, AT-UI-17 to AT-UI-21, AT-UI-24 to AT-UI-26, AT-UI-35, AT-UI-37, AT-UI-38 |
| M1-14 | AT-EVT-29, AT-EVT-34, AT-EVT-37; AT-PLAT-20, AT-PLAT-77; AT-UI-02, AT-UI-03, AT-UI-08, AT-UI-22, AT-UI-38 |
| M1-15 | AT-PRES-20, AT-PRES-22, AT-PRES-35, AT-PRES-42, AT-PRES-45, AT-PRES-50, AT-PRES-59; AT-UI-02, AT-UI-03, AT-UI-07, AT-UI-08, AT-UI-22, AT-UI-29, AT-UI-40 |
| M1-16 | AT-PRES-30, AT-PRES-58; AT-UI-27, AT-UI-28 |
| M2-01 | AT-PRES-32, AT-PRES-33; AT-EVT-30; AT-CELL-26, AT-CELL-43; AT-ALX-30; AT-INS-18; AT-PLAT-25; AT-MIG-01 to AT-MIG-09, AT-MIG-11 to AT-MIG-13, AT-MIG-34, AT-MIG-38 to AT-MIG-47, AT-MIG-52, AT-MIG-54, AT-MIG-55 |
| M2-02 | AT-PLAT-52, AT-PLAT-85; AT-MIG-01, AT-MIG-14 to AT-MIG-22, AT-MIG-35 to AT-MIG-37, AT-MIG-40, AT-MIG-48 |
| M2-03 | AT-CELL-01 to AT-CELL-03, AT-CELL-24, AT-CELL-28, AT-CELL-31, AT-CELL-33, AT-CELL-35, AT-CELL-45; AT-PLAT-21 |
| M2-04 | AT-CELL-13 to AT-CELL-18, AT-CELL-27, AT-CELL-39 to AT-CELL-42, AT-CELL-44 |
| M2-05 | AT-PRES-28; AT-MESH-01 to AT-MESH-03, AT-MESH-08 to AT-MESH-13, AT-MESH-19, AT-MESH-20, AT-MESH-22, AT-MESH-24, AT-MESH-26, AT-MESH-30, AT-MESH-34 to AT-MESH-38, AT-MESH-44, AT-MESH-45 |
| M2-06 | AT-PRES-06, AT-PRES-15, AT-PRES-19, AT-PRES-46, AT-PRES-48; AT-MESH-02, AT-MESH-04 to AT-MESH-07, AT-MESH-21, AT-MESH-23, AT-MESH-27, AT-MESH-31 to AT-MESH-33, AT-MESH-43; AT-PLAT-21 |
| M2-07 | AT-CELL-46 to AT-CELL-51; AT-PLAT-21 |
| M2-10 | AT-MESH-24, AT-MESH-36, AT-MESH-38; AT-PLAT-37, AT-PLAT-52, AT-PLAT-54, AT-PLAT-61 |
| M2-11 | AT-UI-02, AT-UI-03, AT-UI-11, AT-UI-23, AT-UI-30 |
| M2-12 | AT-PLAT-54, AT-PLAT-61; AT-UI-02, AT-UI-03, AT-UI-30 |
| M2-13 | AT-MESH-28 |
| M2-14 | AT-PRES-33; AT-EVT-33; AT-MESH-43; AT-ALX-30 to AT-ALX-32, AT-ALX-34, AT-ALX-36, AT-ALX-37 |
| M2-15 | AT-ALX-31; AT-UI-02, AT-UI-03, AT-UI-33, AT-UI-34 |
| M2-16 | AT-CELL-08, AT-CELL-35, AT-CELL-38 |
| M2-17 | AT-MIG-01, AT-MIG-23, AT-MIG-24, AT-MIG-40 |
| M3-01 | AT-EVT-33; AT-MESH-18, AT-MESH-42; AT-CELL-12, AT-CELL-37; AT-PLAT-08 to AT-PLAT-10, AT-PLAT-12 to AT-PLAT-14, AT-PLAT-36, AT-PLAT-46, AT-PLAT-48 to AT-PLAT-51, AT-PLAT-83 |
| M3-02 | AT-CELL-05 to AT-CELL-07, AT-CELL-09 to AT-CELL-12, AT-CELL-32, AT-CELL-36, AT-CELL-37 |
| M3-04 | AT-MESH-14 to AT-MESH-19, AT-MESH-22, AT-MESH-34, AT-MESH-39 to AT-MESH-42 |
| M3-06 | AT-PLAT-11, AT-PLAT-19, AT-PLAT-54, AT-PLAT-63, AT-PLAT-64 |
| M3-07 | AT-MESH-14; AT-PLAT-12, AT-PLAT-36; AT-UI-01 to AT-UI-03, AT-UI-12 to AT-UI-16, AT-UI-22, AT-UI-30, AT-UI-32, AT-UI-36, AT-UI-41 |
| M3-08 | AT-ALX-33, AT-ALX-36; AT-UI-33, AT-UI-34 |
| M3-09 | AT-MESH-28, AT-MESH-29; AT-ALX-34, AT-ALX-35, AT-ALX-38, AT-ALX-50; AT-UI-34 |
| M4-05 | AT-MESH-25; AT-CELL-43; AT-UI-31; AT-MIG-01, AT-MIG-25 to AT-MIG-27, AT-MIG-29 to AT-MIG-33, AT-MIG-36, AT-MIG-40, AT-MIG-49 to AT-MIG-51, AT-MIG-56 |
| M5-01 | AT-PRES-45; AT-EVT-08, AT-EVT-33; AT-INS-01 to AT-INS-06, AT-INS-09 to AT-INS-18, AT-INS-28 to AT-INS-33, AT-INS-39 |
| M5-02 | AT-INS-19 to AT-INS-25, AT-INS-27, AT-INS-34 to AT-INS-40; AT-PLAT-21 |
| M5-03 | AT-PRES-20, AT-PRES-35, AT-PRES-48; AT-EVT-29, AT-EVT-34; AT-MESH-14, AT-MESH-19; AT-CELL-48; AT-ALX-31; AT-INS-24, AT-INS-26; AT-PLAT-12, AT-PLAT-13, AT-PLAT-37, AT-PLAT-61, AT-PLAT-65, AT-PLAT-66, AT-PLAT-83 |
| M5-04 | AT-INS-24, AT-INS-26; AT-UI-02 |

## Appendix B. Live and owner check register

Live checks run on the owner's Mac against real systems, never in CI, each only with the owner's go-ahead at that time (section 2). Owner checks are judged by hand.

| ID | Check | Calls and budget | Proves | Gate |
|---|---|---|---|---|
| LIVE-01 | One router SSH login with the migrated key and pinned host key, then one presence cycle against the real router (`-m live`) | 1 SSH login of 30 per hour | FR-1.1, FR-1.2, FR-39.5; P-MIG-01 | M1 |
| LIVE-02 | Home check on the home network, router MAC confirmed once with `hs presence confirm-router-mac`; away reported on another network | local only | FR-8.3, FR-8.4 | M1 |
| LIVE-03 | Presence parity with v1: for every MAC v1 reports online, v2 reports present within one "absent after" window, and the reverse (recorded comparison) | v2 polls no faster than v1 | presence section 7; parent M1 exit | M1 |
| LIVE-04 | Keychain round trip with `HS_KEYCHAIN_TESTS=1` and the test-only service name `homesentinel-v2-test` (spec 8.4), and the 24-hour no-prompt soak after install (AT-PLAT-34) | none external | FR-29.4; ADR 0003 | M0 |
| LIVE-05 | `hs doctor` on the Mac: listeners on loopback only (`lsof`), `tailscale serve` targets the proxy listener, the stored Tailscale daemon path and team identifier match the running daemon, no Funnel | local only | NFR-1.60, FR-28.1, FR-28.2; spec Appendix A items 3 and 12 | M0 |
| LIVE-06 | Port scan from another overlay node (only the proxy answers on 443) and from the internet (nothing answers); results recorded in the cutover checklist | none | NFR-1.63; G3 | M0, repeated at M4 |
| LIVE-07 | Fixture recording with `tools/record_fixtures.py` per adapter; the Deco recording happens inside the supervised verification login | within each adapter's budget | NFR-7.60 | M1 (router, arp), M2 (others), M4 (`hiboost`, if it is enabled, only after cutover, FR-39.8) |
| LIVE-08 | `hs migrate plan` against the real v1 (`tests/migration/test_live_plan.py`) | read-only; in-memory snapshot | FR-38.5 | M2 |
| LIVE-09 | Real import, credential migration (PIN plus `migrate`, or `migrate` before any PIN) and `hs migrate verify`; router `ok`, HiBoost `dormant` (or `postponed` if it is enabled), home security `dormant`, Alexa data listed as `not migrated`; no prompt for any secret | 1 SSH login, no other login | FR-38, FR-39; P-MIG-36 to P-MIG-38, P-MIG-40 | M2 |
| LIVE-10 | `hs migrate verify --deco` at a quiet time (PIN, then `deco`) | exactly 1 Deco login; refused within an hour of another Deco login or after a v1 lockout | FR-16.12, FR-39.8, NFR-5.80 | M2 |
| LIVE-11 | First drift check after the real import reproduces the v1 name baseline (the counts equal those of the import report) | stored data only | FR-22.22; P-MIG-41 | M2 |
| LIVE-12 | One on-demand speed test on the real gateway in shadow mode | one test (cellular data) | FR-19.4, FR-19.10 | M2 |
| LIVE-13 | M2-13 spike: read-only examination of candidate Deco client rename paths, no Deco write | no Deco login outside LIVE-10 | FR-16.14 | M2 |
| LIVE-14 | Daily `hs migrate compare` during the parallel run (available from M2, work unit M2-17); three green days before cutover | read-only | FR-40.3, FR-40.4; P-MIG-01, P-MIG-22 | M4 |
| LIVE-15 | Removed in scope change 2; id reserved | none | none | none |
| LIVE-16 | Rollback rehearsal `hs migrate cutover --rehearsal` in a window the owner picks, at least an hour after the last Deco login | the cutover's calls, then the rollback's | FR-40.5 | M4 |
| LIVE-17 | Full test run on the Mac with JUnit output (including `macos`) and `hs migrate parity --results` | none external | G1; FR-40.4 | M4 |
| LIVE-18 | `hs migrate cutover` (PIN, then `cutover`) | the cutover's calls (1 Deco login, 1 router SSH login and, if it is enabled, 1 HiBoost login) | FR-40.6 | M4 |
| LIVE-19 | After cutover: one DHCP reservation added and removed (`verified`), steering if the capability is supported, one single-satellite reboot, the first supervised Deco name apply (proves or refutes the persistent path across two polls); each write is recorded with `tools/record_fixtures.py`, the recordings replace the synthesized write fixtures (spec 4.6), and the contract suites run again | within the Deco and router budgets; disruptive steps with the PIN | parent M4 exit; FR-16.14, FR-18.5, FR-22.16 | M4 (post-cutover) |
| LIVE-20 | Monthly restore drill on the Mac | local only | FR-33.4 | from M1 |
| LIVE-21 | `hs insights eval` with the real local model | loopback Ollama only | FR-26.15, FR-26.16 | M5 |
| LIVE-22 | After a runtime upgrade: the runbook re-grants Keychain access without re-entering a secret, and the 24-hour no-prompt soak is repeated | local only | NFR-9.62 | when an upgrade happens |
| OWN-01 | Deep Slate and Blue Steel look like v1's themes | | FR-36.20 | M1 |
| OWN-02 | Every page is usable on the owner's phone over the overlay, including the confirmation dialogs | | FR-37 | M1, M3 |
| OWN-03 | The Sync view shows the v1 name baseline as expected | | parent M2 exit | M2 |
| OWN-04 | No step asked for a password, token or key | | G2; FR-39.9 | M2, M4 |
| OWN-05 | Removed in scope change 2; id reserved | | none | none |
| OWN-06 | Removed in scope change 2; id reserved | | none | none |
| OWN-07 | Removed in scope change 2; id reserved | | none | none |
| OWN-08 | Parity report reviewed: every row green, every dropped item acceptable | | G1 | M4 |
| OWN-09 | Manual rubric items b to d scored; at least 90 percent pass | | FR-26.14, FR-26.15 | M5 |
| OWN-10 | At least one actionable insight a week that the owner did not have to dig for | | G6 | M5 (first month) |
| OWN-11 | Claude and Codex answer real questions through the MCP read tools | | G7; parent M5 exit | M5 |
| OWN-12 | No TP-Link account lockout in the first 30 days after cutover | | G5 success metric | after M4 |
| OWN-13 | Retirement decision after the stable period | | FR-40.11 | after M4 |
