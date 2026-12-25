-- ---------- Devices and registry ----------
CREATE TABLE devices (
  device_id              TEXT    PRIMARY KEY,                 -- dev_<ulid>
  primary_mac            TEXT    NOT NULL UNIQUE,
  mac_is_random          INTEGER NOT NULL DEFAULT 0 CHECK (mac_is_random IN (0,1)),
  merged_into            TEXT    REFERENCES devices(device_id),
  friendly_name          TEXT,
  device_type            TEXT    NOT NULL DEFAULT 'unknown',  -- validated against presence.device_types
  notes                  TEXT    NOT NULL DEFAULT '',
  vendor                 TEXT,
  hostname               TEXT,
  current_ip             TEXT,
  pinned_mesh_node_mac   TEXT,                                -- NULL = automatic
  offline_alert_after_s  INTEGER CHECK (offline_alert_after_s IS NULL OR offline_alert_after_s >= 60),
  watched                INTEGER NOT NULL DEFAULT 0 CHECK (watched IN (0,1)),         -- offline alerts on (events FR-10.2)
  always_on              INTEGER NOT NULL DEFAULT 0 CHECK (always_on IN (0,1)),       -- presence FR-4.7, insights D5 and D7
  roams                  INTEGER NOT NULL DEFAULT 0 CHECK (roams IN (0,1)),           -- excluded from D5
  is_infrastructure      INTEGER NOT NULL DEFAULT 0 CHECK (is_infrastructure IN (0,1)),
  origin                 TEXT    NOT NULL CHECK (origin IN ('router','arp','v1_import','manual')),
  first_seen_at          INTEGER NOT NULL,
  last_seen_at           INTEGER,
  created_at             INTEGER NOT NULL,
  updated_at             INTEGER NOT NULL
);
CREATE INDEX ix_devices_current_ip   ON devices(current_ip);
CREATE INDEX ix_devices_last_seen    ON devices(last_seen_at);
CREATE INDEX ix_devices_merged_into  ON devices(merged_into) WHERE merged_into IS NOT NULL;
CREATE INDEX ix_devices_name         ON devices(friendly_name COLLATE NOCASE);
CREATE INDEX ix_devices_hostname     ON devices(hostname COLLATE NOCASE);

CREATE TABLE device_macs (                                     -- every MAC ever seen, mapped to a device
  mac                 TEXT    PRIMARY KEY,
  device_id           TEXT    NOT NULL REFERENCES devices(device_id),
  original_device_id  TEXT    NOT NULL REFERENCES devices(device_id),  -- for unmerge
  is_random           INTEGER NOT NULL CHECK (is_random IN (0,1)),
  first_seen_at       INTEGER NOT NULL,
  last_seen_at        INTEGER,
  last_ip             TEXT
);
CREATE INDEX ix_device_macs_device ON device_macs(device_id);

CREATE TABLE device_merges (
  merge_id     TEXT    PRIMARY KEY,                          -- mrg_<ulid>
  survivor_id  TEXT    NOT NULL REFERENCES devices(device_id),
  merged_id    TEXT    NOT NULL REFERENCES devices(device_id),
  actor        TEXT    NOT NULL,                             -- principal id
  reason       TEXT,
  merged_at    INTEGER NOT NULL,
  undone_at    INTEGER
);
CREATE INDEX ix_device_merges_survivor ON device_merges(survivor_id);

CREATE TABLE device_ip_history (                             -- one row per contiguous IP stint
  id             INTEGER PRIMARY KEY,
  device_id      TEXT    NOT NULL REFERENCES devices(device_id),
  mac            TEXT    NOT NULL,
  ip             TEXT    NOT NULL,
  first_seen_at  INTEGER NOT NULL,
  last_seen_at   INTEGER NOT NULL,
  source         TEXT    NOT NULL CHECK (source IN ('router_neigh','router_lease','arp','v1_import'))
);
CREATE INDEX ix_ip_history_ip     ON device_ip_history(ip, last_seen_at);
CREATE INDEX ix_ip_history_device ON device_ip_history(device_id, last_seen_at);

CREATE TABLE device_tags (
  device_id  TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  kind       TEXT NOT NULL CHECK (kind IN ('owner','room','tag')),
  value      TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (device_id, kind, value)
);
CREATE INDEX ix_device_tags_value ON device_tags(kind, value);

CREATE TABLE device_suggestions (                            -- names and metadata never overwrite silently (FR-4)
  suggestion_id  TEXT    PRIMARY KEY,                        -- sug_<ulid>
  device_id      TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  source         TEXT    NOT NULL CHECK (source IN ('deco','hostname','agent','inferred','v1_import')),
  field          TEXT    NOT NULL CHECK (field IN ('friendly_name','device_type','notes','pinned_mesh_node_mac','always_on')),
  value          TEXT    NOT NULL,
  status         TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','rejected','superseded')),
  created_at     INTEGER NOT NULL,
  decided_at     INTEGER,
  decided_by     TEXT,
  UNIQUE (device_id, source, field, value)
);
CREATE INDEX ix_suggestions_pending ON device_suggestions(device_id) WHERE status = 'pending';

CREATE TABLE merge_suggestions (                             -- presence FR-3.2, FR-3.5
  merge_suggestion_id TEXT    PRIMARY KEY,                   -- mrs_<ulid>
  device_a            TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  device_b            TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  confidence          REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
  evidence_json       TEXT    NOT NULL,                      -- [{"kind":"client_id"|"hostname"|"deco_name"|"disjoint_timeline", ...}]
  status              TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','merged','dismissed')),
  created_at          INTEGER NOT NULL,
  decided_at          INTEGER,
  dismissed_at        INTEGER,
  dismissed_kinds_json TEXT,                                 -- evidence kinds present when dismissed; only a new kind re-suggests
  UNIQUE (device_a, device_b)
);

CREATE TABLE device_field_history (                          -- presence FR-4.6
  id          INTEGER PRIMARY KEY,
  device_id   TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  field       TEXT    NOT NULL,
  old_value   TEXT,
  new_value   TEXT,
  actor       TEXT    NOT NULL,                              -- principal id, or 'system'
  source      TEXT,                                          -- suggestion source when accepted from one
  at          INTEGER NOT NULL
);
CREATE INDEX ix_field_history_device ON device_field_history(device_id, at);

CREATE TABLE unmatched_observations (                        -- MACs seen only in mesh data (presence FR-2.2)
  mac            TEXT    NOT NULL,
  source         TEXT    NOT NULL CHECK (source IN ('deco')),
  name           TEXT,
  last_ip        TEXT,
  first_seen_at  INTEGER NOT NULL,
  last_seen_at   INTEGER NOT NULL,
  PRIMARY KEY (mac, source)
);

CREATE TABLE device_correlations (                           -- FR-5
  device_id     TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  source        TEXT    NOT NULL CHECK (source IN ('deco')),
  external_id   TEXT    NOT NULL,                            -- Deco client MAC
  confidence    REAL    NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
  evidence_json TEXT    NOT NULL,                            -- [{"kind":"mac_match","detail":...}, ...]
  status        TEXT    NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested','confirmed','rejected')),
  updated_at    INTEGER NOT NULL,
  PRIMARY KEY (device_id, source, external_id)
);
CREATE INDEX ix_correlations_external ON device_correlations(source, external_id);

CREATE TABLE groups (
  group_id     TEXT    PRIMARY KEY,                          -- grp_<ulid>
  name         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
  color        TEXT    NOT NULL DEFAULT '#3498db',
  description  TEXT    NOT NULL DEFAULT '',
  watched      INTEGER NOT NULL DEFAULT 0 CHECK (watched IN (0,1)),            -- events FR-10.2
  offline_alert_after_s INTEGER CHECK (offline_alert_after_s IS NULL OR offline_alert_after_s >= 60),
  created_at   INTEGER NOT NULL,
  updated_at   INTEGER NOT NULL
);
CREATE TABLE group_members (
  group_id   TEXT    NOT NULL REFERENCES groups(group_id) ON DELETE CASCADE,
  device_id  TEXT    NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
  added_at   INTEGER NOT NULL,
  PRIMARY KEY (group_id, device_id)
);
CREATE INDEX ix_group_members_device ON group_members(device_id);

-- ---------- Presence ----------
CREATE TABLE presence_cycles (
  cycle_id      INTEGER PRIMARY KEY,
  started_at    INTEGER NOT NULL,
  finished_at   INTEGER,
  location      TEXT    NOT NULL CHECK (location IN ('home','away','unknown')),
  source        TEXT    NOT NULL CHECK (source IN ('router','arp_fallback','skipped_away','failed')),
  devices_seen  INTEGER NOT NULL DEFAULT 0,
  present_count INTEGER NOT NULL DEFAULT 0,
  probed_count  INTEGER NOT NULL DEFAULT 0,
  parse_errors  INTEGER NOT NULL DEFAULT 0,
  gateway_rtt_ms REAL,                                       -- supplementary home signal (section 4.8)
  duration_ms   INTEGER,
  error_code    TEXT
);
CREATE INDEX ix_presence_cycles_started ON presence_cycles(started_at);

CREATE TABLE presence_observations (                         -- raw evidence, short retention
  id           INTEGER PRIMARY KEY,
  cycle_id     INTEGER NOT NULL REFERENCES presence_cycles(cycle_id) ON DELETE CASCADE,
  device_id    TEXT    NOT NULL,
  mac          TEXT    NOT NULL,
  ip           TEXT,
  source       TEXT    NOT NULL CHECK (source IN ('router_neigh','router_lease','arp','deco')),
  neigh_state  TEXT,                                         -- REACHABLE, STALE, FAILED, ... or NULL
  evidence     TEXT    NOT NULL CHECK (evidence IN ('present','stale','absent','info')),
  observed_at  INTEGER NOT NULL
);
CREATE INDEX ix_presence_obs_device ON presence_observations(device_id, observed_at);
CREATE INDEX ix_presence_obs_time   ON presence_observations(observed_at);

CREATE TABLE presence_state (                                -- current state, one row per device
  device_id            TEXT    PRIMARY KEY REFERENCES devices(device_id),
  state                TEXT    NOT NULL CHECK (state IN ('present','absent','unknown')),
  since_at             INTEGER NOT NULL,
  last_present_at      INTEGER,
  last_evidence_source TEXT,
  consecutive_misses   INTEGER NOT NULL DEFAULT 0,
  updated_at           INTEGER NOT NULL
);
CREATE INDEX ix_presence_state_state ON presence_state(state);

-- ---------- Events and alerts ----------
CREATE TABLE events (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,           -- SSE event id; never reused
  type          TEXT    NOT NULL,                            -- section 7 catalog
  occurred_at   INTEGER NOT NULL,
  severity      TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
  subject_kind  TEXT,                                        -- device, alert, integration, action, finding, ...
  subject_id    TEXT,
  device_id     TEXT,
  payload_json  TEXT    NOT NULL,
  evidence_json TEXT,
  imported      INTEGER NOT NULL DEFAULT 0 CHECK (imported IN (0,1))  -- v1 import (negative ids, migration spec 4.5); never published or replayed
);
CREATE INDEX ix_events_time    ON events(occurred_at);
CREATE INDEX ix_events_type    ON events(type, occurred_at);
CREATE INDEX ix_events_device  ON events(device_id, occurred_at) WHERE device_id IS NOT NULL;
CREATE INDEX ix_events_subject ON events(subject_kind, subject_id);

CREATE TABLE alerts (
  alert_id          TEXT    PRIMARY KEY,                     -- alr_<ulid>
  type              TEXT    NOT NULL CHECK (type IN (
                      'new_device','device_offline','integration_failure','integration_auth_locked',
                      'host_key_mismatch','finding','control_unverified','control_failed',
                      'sync_drift','action_request_pending','pin_lockout','header_spoof',
                      'funnel_detected',
                      'backup_failed','restore_drill_failed','audit_chain_broken','job_failed',
                      'keychain_access_failed')),
  severity          TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
  status            TEXT    NOT NULL CHECK (status IN ('open','acknowledged','snoozed','dismissed','resolved')),
  dedupe_key        TEXT    NOT NULL,                        -- e.g. 'device_offline:dev_...'
  subject_kind      TEXT,
  subject_id        TEXT,
  device_id         TEXT,
  title             TEXT    NOT NULL,
  detail            TEXT    NOT NULL DEFAULT '',
  raised_event_id   INTEGER REFERENCES events(id),
  first_raised_at   INTEGER NOT NULL,
  last_raised_at    INTEGER NOT NULL,
  occurrences       INTEGER NOT NULL DEFAULT 1,
  seen_at           INTEGER,
  acknowledged_at   INTEGER,
  snoozed_until     INTEGER,
  dismissed_at      INTEGER,
  resolved_at       INTEGER,
  updated_at        INTEGER NOT NULL
);
CREATE UNIQUE INDEX ux_alerts_active_dedupe ON alerts(dedupe_key)
  WHERE status IN ('open','acknowledged','snoozed');
CREATE INDEX ix_alerts_status ON alerts(status, last_raised_at);
CREATE INDEX ix_alerts_device ON alerts(device_id) WHERE device_id IS NOT NULL;
CREATE INDEX ix_alerts_unseen ON alerts(last_raised_at) WHERE seen_at IS NULL;

CREATE TABLE alert_transitions (
  id          INTEGER PRIMARY KEY,
  alert_id    TEXT    NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
  from_status TEXT,
  to_status   TEXT    NOT NULL,
  actor       TEXT    NOT NULL,                              -- principal id or 'system'
  note        TEXT,
  at          INTEGER NOT NULL
);
CREATE INDEX ix_alert_transitions_alert ON alert_transitions(alert_id, at);

-- ---------- Mesh (Deco) ----------
CREATE TABLE mesh_nodes (
  node_mac      TEXT    PRIMARY KEY,
  name          TEXT,
  model         TEXT,
  role          TEXT    CHECK (role IN ('main','satellite')),
  ip            TEXT,
  firmware      TEXT,
  backhaul      TEXT,                                        -- wired, wireless_2g, wireless_5g, ...
  parent_mac    TEXT,
  status        TEXT    NOT NULL CHECK (status IN ('online','degraded','offline','unknown')),
  status_reason TEXT,                                        -- e.g. internet_down, backhaul_weak, stale
  signal_level  INTEGER,
  client_count  INTEGER,
  last_seen_at  INTEGER,
  updated_at    INTEGER NOT NULL
);
CREATE TABLE mesh_clients (                                  -- latest client-to-node map
  client_mac       TEXT    PRIMARY KEY,
  node_mac         TEXT    REFERENCES mesh_nodes(node_mac),
  name             TEXT,
  band             TEXT,
  connection_type  TEXT,                                     -- wired, wireless
  steering_enabled INTEGER CHECK (steering_enabled IN (0,1)),
  online           INTEGER NOT NULL CHECK (online IN (0,1)),
  updated_at       INTEGER NOT NULL
);
CREATE INDEX ix_mesh_clients_node ON mesh_clients(node_mac);
CREATE TABLE mesh_node_samples (                             -- mesh PRD section 5
  id            INTEGER PRIMARY KEY,
  sampled_at    INTEGER NOT NULL,
  node_mac      TEXT    NOT NULL,
  status        TEXT    NOT NULL,
  uptime_s      INTEGER,
  client_count  INTEGER,
  backhaul      TEXT,
  signal_level  INTEGER
);
CREATE INDEX ix_mesh_node_samples ON mesh_node_samples(node_mac, sampled_at);
CREATE TABLE deco_client_names (                             -- Deco-side names for name sync (section 5.5)
  client_mac   TEXT    PRIMARY KEY,
  name         TEXT    NOT NULL,
  source       TEXT    NOT NULL CHECK (source IN ('poll','v1_import')),  -- v1_import: v1 deco_name, until the first poll
  observed_at  INTEGER NOT NULL
);

-- ---------- Name sync (FR-22) ----------
CREATE TABLE sync_items (                                    -- one row per Deco client name; rewritten by sync.drift_check
  item_id              TEXT    PRIMARY KEY,                  -- syn_<ulid>
  target               TEXT    NOT NULL CHECK (target IN ('deco')),
  target_ref           TEXT    NOT NULL,                     -- Deco client MAC
  device_id            TEXT    REFERENCES devices(device_id) ON DELETE CASCADE,  -- NULL when unmatched
  match_method         TEXT    NOT NULL CHECK (match_method IN ('mac','none')),
  kind                 TEXT    NOT NULL CHECK (kind IN ('in_sync','name_differs','canonical_missing','unmatched_target')),
  canonical_name       TEXT,                                 -- devices.friendly_name at check time
  target_name          TEXT,
  proposed_action      TEXT    NOT NULL CHECK (proposed_action IN ('sync.homesentinel_name.set','sync.deco_name.set',
                         'none')),
  write_supported      INTEGER NOT NULL CHECK (write_supported IN (0,1)),  -- capability of the proposed action at check time
  status               TEXT    NOT NULL CHECK (status IN ('open','ignored','closed')),  -- in_sync rows are closed
  ignored_names_sha256 TEXT,                                 -- sha256 of canonical and target name when ignored
  first_seen_at        INTEGER NOT NULL,
  last_checked_at      INTEGER NOT NULL,
  closed_at            INTEGER,
  UNIQUE (target, target_ref)
);
CREATE INDEX ix_sync_items_status ON sync_items(target, status);
CREATE INDEX ix_sync_items_device ON sync_items(device_id) WHERE device_id IS NOT NULL;

-- ---------- Router, cellular, speed ----------
CREATE TABLE dhcp_reservations (                             -- last read of the router's uci dhcp hosts
  mac           TEXT    PRIMARY KEY,
  uci_section   TEXT    NOT NULL,
  ip            TEXT    NOT NULL,
  name          TEXT,
  managed_by_hs INTEGER NOT NULL DEFAULT 0 CHECK (managed_by_hs IN (0,1)),  -- section name starts hs_
  observed_at   INTEGER NOT NULL
);

CREATE TABLE router_radio_samples (
  id               INTEGER PRIMARY KEY,
  sampled_at       INTEGER NOT NULL,
  source           TEXT    NOT NULL CHECK (source IN ('poll','speedtest','v1_import')),
  connection_type  TEXT,
  is_5g            INTEGER CHECK (is_5g IN (0,1)),
  band             TEXT,
  ca_bands_json    TEXT,
  ca_count         INTEGER,
  arfcn            INTEGER,
  pci              INTEGER,
  cell_id          TEXT,
  mcc              TEXT,
  mnc              TEXT,
  rsrp_dbm         REAL,
  rsrq_db          REAL,
  sinr_db          REAL,
  rssi_dbm         REAL
);
CREATE INDEX ix_radio_samples_time ON router_radio_samples(sampled_at);

CREATE TABLE speed_tests (
  test_id          TEXT    PRIMARY KEY,                      -- spd_<ulid>; v1 ids kept in v1_test_id
  started_at       INTEGER NOT NULL,
  finished_at      INTEGER,
  trigger          TEXT    NOT NULL CHECK (trigger IN ('schedule','manual','agent','v1_import')),
  status           TEXT    NOT NULL CHECK (status IN ('ok','failed','timeout')),
  download_mbps    REAL,
  upload_mbps      REAL,
  ping_ms          REAL,
  jitter_ms        REAL,
  packet_loss_pct  REAL,
  server_id        TEXT,
  server_name      TEXT,
  server_host      TEXT,
  isp              TEXT,
  external_ip      TEXT,
  bytes_sent       INTEGER,
  bytes_received   INTEGER,
  duration_s       REAL,
  error            TEXT,                                     -- redacted
  radio_sample_id  INTEGER REFERENCES router_radio_samples(id),
  action_id        TEXT,                                     -- set when run by a control action
  v1_test_id       TEXT UNIQUE
);
CREATE INDEX ix_speed_tests_time ON speed_tests(started_at);

-- ---------- Downsampled rollups ----------
CREATE TABLE rollup_radio_hourly (
  hour_at      INTEGER PRIMARY KEY,                          -- start of hour, ms
  n            INTEGER NOT NULL,
  rsrp_avg REAL, rsrp_min REAL, rsrp_max REAL,
  rsrq_avg REAL, rsrq_min REAL, rsrq_max REAL,
  sinr_avg REAL, sinr_min REAL, sinr_max REAL,
  dominant_band TEXT,
  ca_count_avg  REAL,
  cell_changes  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE rollup_radio_daily (                           -- same columns as rollup_radio_hourly, per local day
  day_at       INTEGER PRIMARY KEY,
  n            INTEGER NOT NULL,
  rsrp_avg REAL, rsrp_min REAL, rsrp_max REAL,
  rsrq_avg REAL, rsrq_min REAL, rsrq_max REAL,
  sinr_avg REAL, sinr_min REAL, sinr_max REAL,
  dominant_band TEXT,
  ca_count_avg  REAL,
  cell_changes  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE rollup_mesh_node_hourly (
  hour_at       INTEGER NOT NULL,
  node_mac      TEXT    NOT NULL,
  n             INTEGER NOT NULL,
  online_samples INTEGER NOT NULL,
  client_count_avg REAL,
  signal_level_avg REAL,
  PRIMARY KEY (hour_at, node_mac)
);
CREATE TABLE rollup_speed_daily (
  day_at        INTEGER PRIMARY KEY,                         -- local midnight, ms
  n             INTEGER NOT NULL,
  failures      INTEGER NOT NULL,
  download_avg REAL, download_min REAL, download_max REAL, download_p50 REAL,
  upload_avg   REAL, upload_min   REAL, upload_max   REAL, upload_p50   REAL,
  ping_avg     REAL, jitter_avg   REAL
);
CREATE TABLE rollup_presence_daily (
  day_at          INTEGER NOT NULL,
  device_id       TEXT    NOT NULL,
  present_seconds INTEGER NOT NULL,
  transitions     INTEGER NOT NULL,
  PRIMARY KEY (day_at, device_id)
);

-- ---------- Insights ----------
CREATE TABLE findings (
  finding_id      TEXT    PRIMARY KEY,                       -- fnd_<ulid>
  detector        TEXT    NOT NULL CHECK (detector IN ('speed_regression','signal_degradation',
                    'new_device_burst','flapping_device','integration_error_spike','unusual_absence')),
  rule_version    INTEGER NOT NULL,
  severity        TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
  status          TEXT    NOT NULL CHECK (status IN ('active','cleared')),
  dedupe_key      TEXT    NOT NULL,
  subject_kind    TEXT,
  subject_id      TEXT,
  title           TEXT    NOT NULL,
  summary         TEXT    NOT NULL,                          -- deterministic text from the rule
  window_start_at INTEGER NOT NULL,
  window_end_at   INTEGER NOT NULL,
  metrics_json    TEXT    NOT NULL,
  evidence_json   TEXT    NOT NULL,
  backfilled      INTEGER NOT NULL DEFAULT 0 CHECK (backfilled IN (0,1)),  -- post-import run; never alerted (insights FR-25.18)
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL,
  cleared_at      INTEGER
);
CREATE UNIQUE INDEX ux_findings_active ON findings(dedupe_key) WHERE status = 'active';
CREATE INDEX ix_findings_time ON findings(created_at);

CREATE TABLE model_summaries (
  summary_id     TEXT    PRIMARY KEY,                        -- sum_<ulid>
  kind           TEXT    NOT NULL CHECK (kind IN ('finding_explanation','weekly_summary')),
  subject_id     TEXT,                                       -- finding id, or the ISO week for weekly
  model          TEXT    NOT NULL,
  prompt_sha256  TEXT    NOT NULL,
  inputs_json    TEXT    NOT NULL,                           -- redacted inputs shown beside the output (FR-26)
  output         TEXT,
  status         TEXT    NOT NULL CHECK (status IN ('ok','failed')),
  error_code     TEXT,
  duration_ms    INTEGER,
  created_at     INTEGER NOT NULL
);
CREATE INDEX ix_summaries_kind ON model_summaries(kind, created_at);

CREATE TABLE health_scores_hourly (                         -- events FR-12.7
  hour_at         INTEGER PRIMARY KEY,
  score           REAL,                                      -- NULL when "insufficient data"
  components_json TEXT    NOT NULL,                          -- per component: fraction, inputs, weight, contribution, excluded
  created_at      INTEGER NOT NULL
);

CREATE TABLE notification_log (                              -- events FR-13; never secret text
  id          INTEGER PRIMARY KEY,
  alert_id    TEXT,
  alert_type  TEXT    NOT NULL,
  outcome     TEXT    NOT NULL CHECK (outcome IN ('sent','held','summarized','blocked','failed')),
  at          INTEGER NOT NULL
);
CREATE INDEX ix_notification_log ON notification_log(at);

CREATE TABLE daily_digests (
  day_at        INTEGER PRIMARY KEY,
  health_score  INTEGER NOT NULL CHECK (health_score BETWEEN 0 AND 100),
  components_json TEXT  NOT NULL,
  digest_json   TEXT    NOT NULL,
  created_at    INTEGER NOT NULL
);

-- ---------- Integrations ----------
CREATE TABLE integration_health (
  integration               TEXT    PRIMARY KEY,
  enabled                   INTEGER NOT NULL CHECK (enabled IN (0,1)),
  state                     TEXT    NOT NULL CHECK (state IN ('unknown','ok','degraded','failing','auth_failed','disabled')),
  breaker                   TEXT    NOT NULL CHECK (breaker IN ('closed','open','half_open','locked')),
  open_until_at             INTEGER,
  open_duration_s           INTEGER,
  next_attempt_at           INTEGER,
  consecutive_failures      INTEGER NOT NULL DEFAULT 0,
  consecutive_auth_failures INTEGER NOT NULL DEFAULT 0,
  last_success_at           INTEGER,
  last_failure_at           INTEGER,
  last_error_code           TEXT,
  last_error                TEXT,                            -- redacted
  capabilities_json         TEXT    NOT NULL DEFAULT '[]',
  updated_at                INTEGER NOT NULL
);
CREATE TABLE integration_health_log (
  id           INTEGER PRIMARY KEY,
  integration  TEXT    NOT NULL,
  from_state   TEXT,
  to_state     TEXT    NOT NULL,
  from_breaker TEXT,
  to_breaker   TEXT    NOT NULL,
  reason       TEXT,
  at           INTEGER NOT NULL
);
CREATE INDEX ix_health_log ON integration_health_log(integration, at);

CREATE TABLE adapter_login_attempts (                        -- persisted login budget ledger
  id           INTEGER PRIMARY KEY,
  integration  TEXT    NOT NULL,
  attempted_at INTEGER NOT NULL,
  outcome      TEXT    CHECK (outcome IN ('ok','auth_failed','error'))  -- NULL until the attempt finishes
);
CREATE INDEX ix_login_attempts ON adapter_login_attempts(integration, attempted_at);

-- ---------- Controls and audit ----------
CREATE TABLE control_actions (
  action_id               TEXT    PRIMARY KEY,               -- act_<ulid>
  action                  TEXT    NOT NULL,                  -- catalog name, section 6.9
  class                   TEXT    NOT NULL CHECK (class IN ('safe_write','disruptive','security')),
  target_kind             TEXT    NOT NULL,
  target_id               TEXT    NOT NULL,
  target_label            TEXT    NOT NULL,
  params_json             TEXT    NOT NULL,                  -- never secrets
  impact                  TEXT    NOT NULL,
  origin                  TEXT    NOT NULL CHECK (origin IN ('ui','cli','mcp','system')),
  requested_by            TEXT,                              -- principal that requested (MCP)
  prepared_by             TEXT,
  confirmed_by            TEXT,
  status                  TEXT    NOT NULL CHECK (status IN ('requested','prepared','executing',
                            'verified','unverified','failed','expired','rejected','cancelled')),
  request_reason          TEXT,
  request_expires_at      INTEGER,
  confirmation_hash       TEXT,                              -- sha256 of the confirmation id
  confirmation_expires_at INTEGER,
  idempotency_key         TEXT    UNIQUE,
  requested_at            INTEGER,
  prepared_at             INTEGER,
  confirmed_at            INTEGER,
  completed_at            INTEGER,
  result_json             TEXT,                              -- WriteResult
  error_code              TEXT
);
CREATE INDEX ix_actions_status ON control_actions(status, requested_at);
CREATE INDEX ix_actions_target ON control_actions(target_kind, target_id);
CREATE UNIQUE INDEX ux_actions_confirmation ON control_actions(confirmation_hash)
  WHERE confirmation_hash IS NOT NULL;

CREATE TABLE audit_log (                                     -- append-only, hash chained (FR-30)
  seq          INTEGER PRIMARY KEY,                          -- assigned by the writer, contiguous
  at           INTEGER NOT NULL,
  actor_kind   TEXT    NOT NULL CHECK (actor_kind IN ('owner_ui','owner_cli','agent_mcp','system','migration')),
  actor_id     TEXT    NOT NULL,                             -- overlay login, token id, or 'system'
  category     TEXT    NOT NULL CHECK (category IN ('control','credential','settings','auth','migration','backup','integration')),
  action       TEXT    NOT NULL,
  target       TEXT,
  outcome      TEXT    NOT NULL CHECK (outcome IN ('requested','prepared','confirmed','verified','unverified',
                 'failed','denied','rejected','expired','ok')),
  detail_json  TEXT    NOT NULL,                             -- redacted
  prev_hash    TEXT    NOT NULL,
  hash         TEXT    NOT NULL UNIQUE
);
CREATE INDEX ix_audit_time ON audit_log(at);
CREATE INDEX ix_audit_category ON audit_log(category, at);
CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-- ---------- Settings, secrets, jobs, misc ----------
CREATE TABLE settings (                                      -- runtime overrides of mutable keys only
  key         TEXT    PRIMARY KEY,                           -- dotted key from section 9
  value_json  TEXT    NOT NULL,
  updated_at  INTEGER NOT NULL,
  updated_by  TEXT    NOT NULL
);

CREATE TABLE secret_refs (                                   -- names and fingerprints only (ADR 0003)
  name             TEXT    PRIMARY KEY,                      -- '<integration>/<field>'
  integration      TEXT    NOT NULL,
  field            TEXT    NOT NULL,
  keychain_service TEXT    NOT NULL DEFAULT 'homesentinel-v2',
  username         TEXT,                                     -- non-secret account name or client id
  fingerprint      TEXT,                                     -- 'hmac256:' + 16 hex
  status           TEXT    NOT NULL CHECK (status IN ('present','missing','unverified','verified','failed','dormant')),  -- dormant: kept for a removed or disabled integration
  source           TEXT    NOT NULL CHECK (source IN ('migration','owner','generated')),
  last_set_at      INTEGER,
  last_verified_at INTEGER,
  UNIQUE (integration, field)
);

CREATE TABLE job_runs (
  id          INTEGER PRIMARY KEY,
  job         TEXT    NOT NULL,
  started_at  INTEGER NOT NULL,
  finished_at INTEGER,
  status      TEXT    NOT NULL CHECK (status IN ('running','ok','failed','timeout','skipped_mode','skipped_backoff',
                                                 'skipped_busy','skipped_paused')),
  detail      TEXT
);
CREATE INDEX ix_job_runs ON job_runs(job, started_at);
