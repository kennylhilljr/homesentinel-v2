"""Every settings key of spec 9.2, with its type, range, default, description and mutability."""

import ipaddress
import re
import socket
import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import SplitResult, urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from pydantic.fields import FieldInfo

from homesentinel.config.mutability import Mutability

FILE, API, COMMAND = Mutability.FILE, Mutability.API, Mutability.COMMAND

DEFAULT_DEVICE_TYPES = (
    "unknown", "phone", "tablet", "computer", "tv", "streaming", "speaker", "camera", "doorbell",
    "light", "plug", "switch", "thermostat", "lock", "appliance", "printer", "console", "wearable",
    "network", "iot", "other",
)  # fmt: skip

AlertType = Literal[
    "new_device", "device_offline", "integration_failure", "integration_auth_locked",
    "host_key_mismatch", "finding", "control_unverified", "control_failed", "sync_drift",
    "action_request_pending", "pin_lockout", "header_spoof", "funnel_detected", "backup_failed",
    "restore_drill_failed", "audit_chain_broken", "job_failed", "keychain_access_failed",
]  # fmt: skip


def _key(
    default: Any,
    description: str,
    mutability: Mutability = API,
    *,
    ge: int | None = None,
    le: int | None = None,
    note: str = "",
    local_path: bool = False,
) -> Any:
    """Declare one key. ``local_path`` marks a path on this Mac, where ``~`` is expanded."""
    extra: dict[str, Any] = {"mutability": mutability.value, "note": note, "local_path": local_path}
    if isinstance(default, list | dict):
        return Field(
            default_factory=lambda: type(default)(default),
            description=description,
            json_schema_extra=extra,
        )
    return Field(default, description=description, ge=ge, le=le, json_schema_extra=extra)


def _check(test: Callable[[str], bool], message: str) -> AfterValidator:
    """Validate a string. The message must never include the value."""

    def validate(value: str) -> str:
        if not test(value):
            raise ValueError(message)
        return value

    return AfterValidator(validate)


def _matches(pattern: str, message: str) -> AfterValidator:
    compiled = re.compile(pattern)
    return _check(lambda value: compiled.fullmatch(value) is not None, message)


def _ipv4(text: str) -> ipaddress.IPv4Address | None:
    try:
        return ipaddress.IPv4Address(text)
    except ValueError:
        return None


def _is_subnet(text: str) -> bool:
    # IPv4Network also takes netmasks and hostmasks, which are not CIDR form.
    if re.fullmatch(r"[0-9.]+/(?:1[6-9]|2[0-9]|30)", text) is None:
        return False
    try:
        ipaddress.IPv4Network(text)
    except ValueError:
        return False
    return True


def _is_host_in(address: ipaddress.IPv4Address, subnet: ipaddress.IPv4Network) -> bool:
    """Tell whether a device can have the address: not the network or broadcast address."""
    return address in subnet and address not in (subnet.network_address, subnet.broadcast_address)


def _is_loopback_host(host: str) -> bool:
    """Tell, without a lookup, whether the host is ``localhost`` or a loopback literal."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _resolves_to_loopback(host: str) -> bool:
    """Like ``_is_loopback_host``, but look up any other name; every answer must be loopback."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if host != "localhost":
            try:
                answers = socket.getaddrinfo(host, None)
            except (OSError, UnicodeError):
                return False
            return bool(answers) and all(_is_loopback_host(str(a[4][0])) for a in answers)
    return _is_loopback_host(host)


def _split_url(text: str, *schemes: str) -> SplitResult | None:
    """Split a URL with a host and no credentials, or return None."""
    if "\\" in text or "@" in text or any(c.isspace() or not c.isprintable() for c in text):
        return None
    try:
        parts = urlsplit(text)
        _ = parts.port  # raises for a port that is not a number in range
    except ValueError:
        return None
    return parts if parts.scheme in schemes and parts.hostname else None


def _is_origin(text: str) -> bool:
    parts = _split_url(text, "http", "https")
    return parts is not None and text == f"{parts.scheme}://{parts.netloc}"


def _is_deco_endpoint(text: str) -> bool:
    if text == "":
        return True
    return text.startswith("http://") and _ipv4(text.removeprefix("http://")) is not None


_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"

Name = Annotated[str, _check(lambda v: v.strip() != "", "must not be empty")]
PathText = Name
TimeOfDay = Annotated[str, _matches(_TIME, "must be a time, HH:MM")]
TimeRange = Annotated[str, _matches(f"{_TIME}-{_TIME}", "must be a range, HH:MM-HH:MM")]
DrillTime = Annotated[
    str,
    _matches(
        rf"(?:[1-9]|1[0-9]|2[0-8]) {_TIME}", "must be a day of month (1 to 28) and a time, D HH:MM"
    ),
]
Days = Annotated[int, Field(ge=1)]


class _Section(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class RuntimeSettings(_Section):
    mode: Literal["shadow", "primary"] = _key("shadow", "Run mode", COMMAND)
    adapters: Literal["real", "fake"] = _key("real", "Real or fake adapters", FILE)
    timezone: Annotated[
        str,
        _check(
            lambda v: v == "system" or v in zoneinfo.available_timezones(),
            'must be "system" or an IANA time zone',
        ),
    ] = _key("system", "Time zone for local times", FILE)


class SiteSettings(_Section):
    subnet: (
        Annotated[str, _check(_is_subnet, "must be an IPv4 network in CIDR form, /16 to /30")]
        | None
    ) = _key(None, "LAN subnet (required to serve)", FILE)


class ServerSettings(_Section):
    host: Annotated[str, _check(_is_loopback_host, "must be a loopback address")] = _key(
        "127.0.0.1", "Address of the local listener", FILE
    )
    port: int = _key(8765, "Port of the local listener", FILE, ge=1024, le=65535)
    proxy_listener: Literal["unix", "tcp"] = _key("unix", "Kind of proxy listener", COMMAND)
    proxy_port: int = _key(8766, "Proxy port when the listener is tcp", FILE, ge=1024, le=65535)
    proxy_socket: PathText = _key(
        "$HS_HOME/run/proxy.sock", "Proxy Unix socket", FILE, local_path=True
    )
    log_level: Literal["debug", "info", "warning", "error"] = _key("info", "Log level")


class AuthSettings(_Section):
    overlay_allowed_logins: list[Name] = _key([], "Tailscale logins allowed in", FILE)
    overlay_hostname: Annotated[
        str,
        _matches(rf"(?:{_LABEL}(?:\.{_LABEL})*)?", "must be a DNS name or empty"),
    ] = _key("", "DNS name served over the overlay", FILE)
    extra_allowed_origins: list[
        Annotated[str, _check(_is_origin, "must be an origin, scheme://host[:port]")]
    ] = _key([], "Further allowed origins", FILE)
    proxy_peer_path: Annotated[
        str,
        _check(lambda v: v == "" or v.startswith("/"), "must be an absolute path or empty"),
    ] = _key("", "Executable of the Tailscale daemon", COMMAND)
    proxy_peer_team_id: Annotated[
        str, _matches(r"(?:[A-Z0-9]{10})?", "must be an Apple team identifier or empty")
    ] = _key("", "Apple team identifier of the Tailscale daemon", COMMAND)
    confirmation_ttl_s: Literal[120] = _key(120, "Life of a confirmation id (fixed)", FILE)
    pending_request_ttl_s: Literal[600] = _key(600, "Life of a pending request (fixed)", FILE)
    failure_rate_per_min: int = _key(10, "Allowed auth failures per minute", FILE, ge=3, le=100)
    pin_max_attempts: int = _key(5, "Wrong PINs before lockout", FILE, ge=3, le=10)
    pin_lockout_s: int = _key(900, "PIN lockout time", FILE, ge=60, le=86400)


class PresenceSettings(_Section):
    interval_s: int = _key(60, "Time between presence cycles", ge=30, le=600)
    absent_after_s: int = _key(300, "Silence before a device is absent")
    weak_confirmations: int = _key(2, "Weak sightings needed", ge=1, le=10)
    unknown_after_s: int = _key(300, "Time without data before state is unknown")
    paused: bool = _key(False, "Presence detection is paused", COMMAND)
    router_mac: Annotated[
        str,
        _matches(r"(?:[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})?", "must be a MAC address or empty"),
    ] = _key("", "Confirmed MAC of the home router", COMMAND)
    device_types: list[Name] = _key(list(DEFAULT_DEVICE_TYPES), "Device types (extend only)")
    lan_interfaces: list[Name] = _key(["br-lan"], "LAN interfaces of the router", FILE)
    probe_stale: bool = _key(True, "Probe stale neighbors")
    max_probes_per_cycle: int = _key(64, "Probes per cycle", ge=0, le=256)
    home_check_max_rtt_ms: int = _key(10, "Home check round trip limit", ge=1, le=100)
    new_device_alert: bool = _key(True, "Raise an alert for a new device")
    offline_alert_after_s: int = _key(900, "Absence before an offline alert", ge=300, le=604800)


class _AdapterSettings(_Section):
    """The common adapter keys (spec 9.2). Every subclass gives each of them a default."""

    enabled: bool
    login_budget_per_hour: int
    request_budget_per_hour: int
    max_failed_logins: int
    timeout_s: int
    breaker_failure_threshold: int
    breaker_open_s: int
    backoff_base_s: int
    backoff_max_s: int


def _enabled(default: bool, mutability: Mutability = API) -> Any:
    return _key(default, "The integration is on", mutability)


def _logins(default: int) -> Any:
    return _key(default, "Logins per hour", ge=0)


def _requests(default: int) -> Any:
    return _key(default, "Requests per hour", ge=0)


def _failed_logins(default: int) -> Any:
    return _key(default, "Failed logins before stopping; 0 means no login", ge=0)


def _timeout(default: int) -> Any:
    return _key(default, "Time limit of one operation in seconds", ge=1)


def _threshold(default: int) -> Any:
    return _key(default, "Failures that open the circuit breaker", ge=1)


def _open(default: int) -> Any:
    return _key(default, "Time the circuit breaker stays open in seconds", ge=1)


def _backoff_base(default: int) -> Any:
    return _key(default, "First backoff delay in seconds", ge=1)


def _backoff_max(default: int) -> Any:
    return _key(default, "Longest backoff delay in seconds", ge=1)


class RouterSettings(_AdapterSettings):
    enabled: bool = _enabled(True)
    login_budget_per_hour: int = _logins(30)
    request_budget_per_hour: int = _requests(1200)
    max_failed_logins: int = _failed_logins(2)
    timeout_s: int = _timeout(8)
    breaker_failure_threshold: int = _threshold(5)
    breaker_open_s: int = _open(300)
    backoff_base_s: int = _backoff_base(5)
    backoff_max_s: int = _backoff_max(900)

    host: (
        Annotated[str, _check(lambda v: _ipv4(v) is not None, "must be an IPv4 address")] | None
    ) = _key(None, "Gateway address (required to serve)", FILE)
    ssh_port: int = _key(22, "SSH port", FILE, ge=1, le=65535)
    ssh_username: Name = _key("root", "SSH user", FILE)
    ssh_key_path: PathText = _key(
        "~/.ssh/homesentinel_chester", "SSH private key file", FILE, local_path=True
    )
    known_hosts_path: PathText = _key(
        "~/.ssh/homesentinel_known_hosts", "Pinned host keys", FILE, local_path=True
    )
    authorized_keys_path: PathText = _key(
        "/etc/dropbear/authorized_keys", "Authorized keys file on the router", FILE
    )
    http_scheme: Literal["http", "https"] = _key("http", "Scheme of the router API", FILE)
    http_port: int = _key(80, "Port of the router API", FILE, ge=1, le=65535)
    https_cert_sha256: Annotated[
        str,
        _matches(
            r"(?:[0-9A-Fa-f]{64}|[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){31})?",
            "must be a SHA-256 fingerprint in hex or empty",
        ),
    ] = _key("", "Pinned certificate fingerprint; required for https", FILE)
    radio_poll_interval_s: int = _key(300, "Radio poll interval", ge=60, le=3600)
    dhcp_sync_interval_s: int = _key(900, "DHCP sync interval", ge=300, le=86400)
    reservation_stale_days: int = _key(90, "Days before a reservation is stale", ge=7, le=3650)
    jsonrpc_login_budget_per_hour: int = _key(6, "JSON-RPC logins per hour", ge=0, le=10)


class ArpSettings(_AdapterSettings):
    enabled: bool = _enabled(True)
    login_budget_per_hour: int = _logins(0)
    request_budget_per_hour: int = _requests(120)
    max_failed_logins: int = _failed_logins(0)
    timeout_s: int = _timeout(10)
    breaker_failure_threshold: int = _threshold(5)
    breaker_open_s: int = _open(300)
    backoff_base_s: int = _backoff_base(5)
    backoff_max_s: int = _backoff_max(900)

    sweep_enabled: bool = _key(True, "Ping sweep before reading the table")
    sweep_concurrency: int = _key(32, "Parallel pings", FILE, ge=1, le=128)
    sweep_timeout_s: int = _key(8, "Time limit of a sweep", FILE, ge=2, le=30)


class OuiSettings(_Section):
    enabled: bool = _enabled(True)


class DecoSettings(_AdapterSettings):
    enabled: bool = _enabled(False, COMMAND)
    login_budget_per_hour: int = _key(3, "Logins per hour (mesh NFR-5.23)", ge=1, le=10)
    request_budget_per_hour: int = _requests(240)
    max_failed_logins: int = _failed_logins(2)
    timeout_s: int = _timeout(20)
    breaker_failure_threshold: int = _threshold(5)
    breaker_open_s: int = _open(900)
    backoff_base_s: int = _backoff_base(30)
    backoff_max_s: int = _backoff_max(1800)

    local_endpoint: Annotated[str, _check(_is_deco_endpoint, "must be http://<ip> or empty")] = (
        _key("", "Deco address, or empty for discovery", COMMAND)
    )
    poll_interval_s: int = _key(120, "Poll interval", ge=60, le=3600)
    cloud_login_budget_per_hour: int = _key(1, "Cloud logins per hour", ge=0, le=10)
    cloud_login_budget_per_day: int = _key(4, "Cloud logins per day", ge=0, le=24)
    min_login_gap_s: int = _key(300, "Shortest time between logins", ge=60, le=3600)
    cloud_fallback_enabled: bool = _key(False, "Use the cloud when local access fails", FILE)
    wifi_write_enabled: bool = _key(False, "Allow Wi-Fi changes", FILE)
    client_name_write_enabled: bool = _key(False, "Allow client renames", FILE)


class SpeedtestSettings(_AdapterSettings):
    enabled: bool = _enabled(True)
    login_budget_per_hour: int = _logins(0)
    request_budget_per_hour: int = _requests(6)
    max_failed_logins: int = _failed_logins(0)
    timeout_s: int = _key(120, "Time limit of a speed test", FILE, ge=60, le=300)
    breaker_failure_threshold: int = _threshold(3)
    breaker_open_s: int = _open(1800)
    backoff_base_s: int = _backoff_base(60)
    backoff_max_s: int = _backoff_max(3600)

    interval_s: int = _key(
        1800, "Time between speed tests", ge=900, le=86400, note="the minimum is 15 minutes"
    )
    quiet_hours: list[TimeRange] = _key([], "Local times without speed tests")
    agent_requests_per_hour: int = _key(4, "Agent requests per hour", ge=0, le=12)
    server_id: Annotated[str, _matches(r"[0-9]*", "must be an Ookla server id or empty")] = _key(
        "", "Fixed Ookla server, or empty"
    )
    run_in_shadow: bool = _key(False, "Run speed tests in shadow mode")


class HiboostSettings(_AdapterSettings):
    enabled: bool = _enabled(False)
    login_budget_per_hour: int = _logins(4)
    request_budget_per_hour: int = _requests(120)
    max_failed_logins: int = _failed_logins(2)
    timeout_s: int = _timeout(20)
    breaker_failure_threshold: int = _threshold(5)
    breaker_open_s: int = _open(900)
    backoff_base_s: int = _backoff_base(30)
    backoff_max_s: int = _backoff_max(1800)

    base_url: Annotated[
        str,
        _check(
            lambda v: _split_url(v, "https") is not None,
            "must be an https URL without credentials",
        ),
    ] = _key("https://www.signalsupervisor.com/iot-service", "Service URL", FILE)
    poll_interval_s: int = _key(300, "Poll interval", ge=300, le=86400)
    history_days: int = _key(365, "Days of history kept", ge=1, le=3650)


class IntegrationsSettings(_Section):
    hiboost: HiboostSettings = Field(default_factory=HiboostSettings)


class SyncSettings(_Section):
    drift_check_at: TimeOfDay = _key("06:45", "Daily drift check time")
    alert_on_new_drift: bool = _key(True, "Raise an alert for new drift")
    auto_apply_targets: list[Literal["homesentinel", "deco"]] = _key(
        [], "Targets that are changed without asking"
    )
    max_applies_per_run: int = _key(10, "Changes per run", ge=0, le=100)


class OllamaSettings(_AdapterSettings):
    enabled: bool = _enabled(False)
    login_budget_per_hour: int = _logins(0)
    request_budget_per_hour: int = _requests(60)
    max_failed_logins: int = _failed_logins(0)
    timeout_s: int = _key(60, "Time limit of one explanation", ge=10, le=600)
    breaker_failure_threshold: int = _threshold(3)
    breaker_open_s: int = _open(300)
    backoff_base_s: int = _backoff_base(5)
    backoff_max_s: int = _backoff_max(900)

    base_url: Annotated[
        str,
        _check(
            lambda v: _split_url(v, "http", "https") is not None,
            "must be an http or https URL without credentials",
        ),
    ] = _key("http://127.0.0.1:11434", "Local model server", FILE)
    model: Name = _key("gemma3:27b", "Model tag")
    weekly_timeout_s: int = _key(300, "Time limit of the weekly summary", ge=30, le=1800)
    max_input_chars: int = _key(12000, "Longest model input", ge=1000, le=100000)


class InsightsSettings(_Section):
    detector_interval_s: int = _key(300, "Time between sweeps", ge=60, le=3600)
    finding_cooldown_s: int = _key(3600, "Quiet time after a finding", ge=0, le=86400)
    speed_regression_drop_pct: int = _key(30, "Speed drop in percent", ge=5, le=90)
    speed_regression_baseline_days: int = _key(14, "Speed baseline days", ge=3, le=60)
    speed_regression_bucket_hours: int = _key(3, "Speed bucket hours", ge=1, le=24)
    signal_degradation_db: int = _key(6, "RSRP drop in dB", ge=1, le=30)
    signal_degradation_sinr_db: int = _key(5, "SINR drop in dB", ge=1, le=30)
    new_device_burst_count: int = _key(3, "New devices in a burst", ge=2, le=50)
    new_device_burst_window_s: int = _key(1800, "Burst window", ge=60, le=86400)
    new_device_burst_daily_count: int = _key(8, "New devices in 24 hours", ge=2, le=500)
    flapping_transitions_per_hour: int = _key(6, "Changes that mean flapping", ge=2, le=60)
    integration_error_spike_count: int = _key(5, "Errors in a spike", ge=2, le=1000)
    integration_error_spike_window_s: int = _key(900, "Error spike window", ge=60, le=3600)
    integration_error_spike_baseline_factor: int = _key(3, "Times the 7-day average", ge=1, le=100)
    unusual_absence_min_s: int = _key(1800, "Shortest unusual absence", ge=300, le=86400)
    always_on_presence_pct: int = _key(98, "Presence that means always on", ge=50, le=100)
    weekly_summary_day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = _key(
        "sun", "Day of the weekly summary"
    )
    weekly_summary_at: TimeOfDay = _key("18:00", "Time of the weekly summary")


class DigestSettings(_Section):
    run_at: TimeOfDay = _key("07:00", "Time of the daily digest")
    speed_baseline_mbps: int = _key(100, "Expected download speed", ge=1, le=10000)


class NotificationsSettings(_Section):
    macos_enabled: bool = _key(True, "Show macOS notifications")
    types: list[AlertType] = _key(
        ["new_device", "integration_failure", "integration_auth_locked", "host_key_mismatch"],
        "Alert types that notify",
    )
    max_per_hour: int = _key(6, "Notifications per hour", ge=1, le=60)


class AlertsSettings(_Section):
    reopen_window_s: int = _key(3600, "Time in which an alert reopens", ge=0, le=86400)


class McpSettings(_Section):
    calls_per_min: int = _key(60, "MCP calls per minute", FILE, ge=1, le=600)


class RetentionSettings(_Section):
    run_at: TimeOfDay = _key("02:00", "Time of the daily retention run")
    dry_run_pending: bool = _key(False, "Deletes wait for a confirmation", COMMAND)
    presence_observations_days: int = _key(30, "Days of presence observations", ge=1)
    presence_cycles_days: int = _key(30, "Days of presence cycles", ge=1)
    unmatched_days: int = _key(30, "Days of unmatched observations", ge=1)
    events_days: int = _key(730, "Days of events", ge=1)
    data_events_days: int = _key(7, "Days of data events", ge=1)
    event_type_days: dict[str, Days] = _key({}, "Days to keep, by event type")
    closed_alerts_days: int = _key(730, "Days of closed alerts", ge=1)
    presence_rollup_days: int = _key(730, "Days of presence rollups", ge=1)
    radio_raw_days: int = _key(30, "Days of radio samples", ge=1)
    radio_rollup_days: int = _key(730, "Days of hourly radio rollups", ge=1)
    speed_tests_days: int = _key(730, "Days of speed tests", ge=1)
    mesh_samples_days: int = _key(30, "Days of mesh samples", ge=1)
    mesh_rollup_days: int = _key(365, "Days of mesh rollups", ge=1)
    findings_days: int = _key(730, "Days of findings", ge=1)
    summaries_days: int = _key(365, "Days of model summaries", ge=1)
    health_scores_days: int = _key(400, "Days of health scores", ge=1)
    digests_days: int = _key(400, "Days of daily digests", ge=1)
    notification_log_days: int = _key(30, "Days of the notification log", ge=1)
    health_log_days: int = _key(90, "Days of the integration health log", ge=1)
    login_attempts_days: int = _key(30, "Days of the login ledger", ge=1)
    job_runs_days: int = _key(90, "Days of job runs", ge=1)
    sync_closed_days: int = _key(30, "Days of closed sync items", ge=1)
    deco_names_days: int = _key(365, "Days of Deco client names", ge=1)


class BackupSettings(_Section):
    dir: PathText = _key("$HS_HOME/backups", "Backup folder", FILE, local_path=True)
    run_at: TimeOfDay = _key("03:15", "Time of the daily backup")
    keep_daily: int = _key(7, "Daily backups kept", ge=1, le=365)
    keep_weekly: int = _key(4, "Weekly backups kept", ge=0, le=104)
    keep_monthly: int = _key(6, "Monthly backups kept", ge=0, le=120)
    restore_drill_at: DrillTime = _key("1 04:30", "Day of month and time of the restore drill")


class Settings(_Section):
    """The whole configuration. ``site.subnet`` and ``router.host`` may be unset here."""

    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)
    site: SiteSettings = Field(default_factory=SiteSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    presence: PresenceSettings = Field(default_factory=PresenceSettings)
    router: RouterSettings = Field(default_factory=RouterSettings)
    arp: ArpSettings = Field(default_factory=ArpSettings)
    oui: OuiSettings = Field(default_factory=OuiSettings)
    deco: DecoSettings = Field(default_factory=DecoSettings)
    speedtest: SpeedtestSettings = Field(default_factory=SpeedtestSettings)
    integrations: IntegrationsSettings = Field(default_factory=IntegrationsSettings)
    sync: SyncSettings = Field(default_factory=SyncSettings)
    ollama: OllamaSettings = Field(default_factory=OllamaSettings)
    insights: InsightsSettings = Field(default_factory=InsightsSettings)
    digest: DigestSettings = Field(default_factory=DigestSettings)
    notifications: NotificationsSettings = Field(default_factory=NotificationsSettings)
    alerts: AlertsSettings = Field(default_factory=AlertsSettings)
    mcp: McpSettings = Field(default_factory=McpSettings)
    retention: RetentionSettings = Field(default_factory=RetentionSettings)
    backup: BackupSettings = Field(default_factory=BackupSettings)

    @model_validator(mode="after")
    def _cross_field_rules(self) -> "Settings":
        """The rules of spec 9.1 that involve more than one key, or a lookup."""
        problems = []
        subnet = None if self.site.subnet is None else ipaddress.IPv4Network(self.site.subnet)
        if self.router.host is not None:
            host = ipaddress.IPv4Address(self.router.host)
            if host.is_global:
                problems.append("router.host must be a LAN address, not a public one")
            elif subnet is not None and not _is_host_in(host, subnet):
                problems.append("router.host must be a host address inside site.subnet")
        endpoint = self.deco.local_endpoint.removeprefix("http://")
        if endpoint and subnet and not _is_host_in(ipaddress.IPv4Address(endpoint), subnet):
            problems.append("deco.local_endpoint must be a host address inside site.subnet")
        if not _resolves_to_loopback(urlsplit(self.ollama.base_url).hostname or ""):
            problems.append("ollama.base_url must resolve to loopback")
        for name in ("absent_after_s", "unknown_after_s"):
            if getattr(self.presence, name) < 2 * self.presence.interval_s:
                problems.append(f"presence.{name} must be at least 2 x presence.interval_s")
        if self.server.proxy_port == self.server.port:
            problems.append("server.proxy_port must be different from server.port")
        if self.router.http_scheme == "https" and not self.router.https_cert_sha256:
            problems.append("router.https_cert_sha256 is required when router.http_scheme is https")
        if self.deco.cloud_login_budget_per_hour > self.deco.login_budget_per_hour:
            problems.append(
                "deco.cloud_login_budget_per_hour must not exceed deco.login_budget_per_hour"
            )
        if not set(DEFAULT_DEVICE_TYPES) <= set(self.presence.device_types):
            problems.append("presence.device_types may extend the default list, not shorten it")
        if problems:
            raise ValueError("\n".join(problems))
        return self


@dataclass(frozen=True)
class KeyInfo:
    """What the schema says about one dotted key."""

    field: FieldInfo
    mutability: Mutability
    note: str
    local_path: bool


def _collect(model: type[BaseModel], prefix: str = "") -> dict[str, KeyInfo]:
    keys: dict[str, KeyInfo] = {}
    for name, field in model.model_fields.items():
        kind = field.annotation
        if isinstance(kind, type) and issubclass(kind, BaseModel):
            keys.update(_collect(kind, f"{prefix}{name}."))
            continue
        extra = field.json_schema_extra
        assert isinstance(extra, dict)  # noqa: S101 - every field is declared with _key
        keys[prefix + name] = KeyInfo(
            field=field,
            mutability=Mutability(str(extra["mutability"])),
            note=str(extra["note"]),
            local_path=bool(extra["local_path"]),
        )
    return keys


KEYS: dict[str, KeyInfo] = _collect(Settings)
