"""The loader: precedence, sources, required keys, refusals and exit code 78."""

import re
from collections.abc import Mapping
from pathlib import Path

import pytest

from homesentinel.config import (
    EXIT_CONFIG,
    KEYS,
    ConfigError,
    LoadedSettings,
    Source,
    check_fake_adapters_home,
    load_settings,
)

SITE = '[site]\nsubnet = "10.77.0.0/24"\n[router]\nhost = "10.77.0.1"\n'
CANARY = "HSCANARY-value"


def load(
    tmp_path: Path,
    text: str | None = SITE,
    env: Mapping[str, str] | None = None,
    database: Mapping[str, object] | None = None,
    for_serve: bool = False,
) -> LoadedSettings:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    if text is not None:
        (home / "settings.toml").write_text(text)
    environ = {"HOME": str(tmp_path), "HS_HOME": str(home), **(env or {})}
    return load_settings(environ=environ, database=database, for_serve=for_serve)


def refused(tmp_path: Path, text: str | None = SITE, **options: object) -> str:
    with pytest.raises(ConfigError) as caught:
        load(tmp_path, text, **options)  # type: ignore[arg-type]
    assert caught.value.exit_code == EXIT_CONFIG == 78
    return str(caught.value)


@pytest.mark.at("AT-PLAT-74")
def test_at_plat_74_precedence_value_and_source(tmp_path: Path) -> None:
    text = SITE + "[presence]\ninterval_s = 40\nweak_confirmations = 3\nprobe_stale = false\n"
    loaded = load(
        tmp_path,
        text,
        env={"HS__PRESENCE__INTERVAL_S": "30", "HS__INTEGRATIONS__HIBOOST__ENABLED": "true"},
        database={"presence.interval_s": 50, "presence.weak_confirmations": 4},
    )
    assert set(loaded.sources) == set(KEYS)
    for key, value, source in [
        ("presence.interval_s", 30, Source.ENVIRONMENT),
        ("presence.weak_confirmations", 4, Source.DATABASE),
        ("presence.probe_stale", False, Source.FILE),
        ("presence.absent_after_s", 300, Source.DEFAULT),
        ("integrations.hiboost.enabled", True, Source.ENVIRONMENT),
        ("site.subnet", "10.77.0.0/24", Source.FILE),
    ]:
        assert (loaded.value(key), loaded.sources[key]) == (value, source), key
    assert loaded.path == tmp_path / "home" / "settings.toml"
    with pytest.raises(KeyError):
        loaded.value("presence")


def test_no_file_gives_defaults_and_expanded_paths(tmp_path: Path) -> None:
    loaded = load(tmp_path, None)
    home = tmp_path / "home"
    assert loaded.value("server.proxy_socket") == f"{home}/run/proxy.sock"
    assert loaded.value("backup.dir") == f"{home}/backups"
    assert loaded.value("router.ssh_key_path") == f"{tmp_path}/.ssh/homesentinel_chester"
    assert loaded.value("router.authorized_keys_path") == "/etc/dropbear/authorized_keys"
    assert loaded.sources["backup.dir"] is Source.DEFAULT


def test_default_home_and_hs_settings(tmp_path: Path) -> None:
    home = tmp_path / "Library/Application Support/HomeSentinel-v2"
    assert load_settings(environ={"HOME": str(tmp_path)}).path == home / "settings.toml"
    other = tmp_path / "other.toml"
    other.write_text("[server]\nport = 9000\n")
    loaded = load_settings(environ={"HOME": str(tmp_path), "HS_SETTINGS": str(other)})
    assert loaded.value("server.port") == 9000


def test_a_named_file_must_exist(tmp_path: Path) -> None:
    missing = tmp_path / "nothing.toml"
    with pytest.raises(ConfigError, match="not found"):
        load_settings(environ={"HS_SETTINGS": str(missing)})
    with pytest.raises(ConfigError, match="not found"):
        load_settings(environ={}, path=missing)


@pytest.mark.at("AT-PLAT-86")
@pytest.mark.parametrize(
    ("text", "missing"),
    [
        ('[site]\nsubnet = "10.77.0.0/24"\n', ["router.host"]),
        ('[router]\nhost = "10.77.0.1"\n', ["site.subnet"]),
        ("", ["site.subnet", "router.host"]),
    ],
)
def test_at_plat_86_serve_names_each_missing_key(
    tmp_path: Path, text: str, missing: list[str]
) -> None:
    path = tmp_path / "home" / "settings.toml"
    message = refused(tmp_path, text, for_serve=True)
    assert message.splitlines() == [f"{key} is not set; add it to {path}" for key in missing]
    loaded = load(tmp_path, text)
    with pytest.raises(ConfigError) as caught:
        loaded.require("site.subnet", "router.host")
    assert str(caught.value) == message


def test_required_keys_may_come_from_the_environment(tmp_path: Path) -> None:
    env = {"HS__SITE__SUBNET": '"10.77.0.0/24"', "HS__ROUTER__HOST": '"10.77.0.1"'}
    loaded = load(tmp_path, "", env=env, for_serve=True)
    loaded.require("site.subnet", "router.host")


@pytest.mark.at("AT-PLAT-27")
@pytest.mark.parametrize(
    ("extra", "name"),
    [
        ("[presence]\ninterval_s = 5\n", "presence.interval_s"),
        ("[presence]\ncolour = 1\n", "presence.colour"),
        ("[nothing]\nhere = 1\n", "nothing.here"),
        ("[oui]\ntimeout_s = 1\n", "oui.timeout_s"),
        ('[speedtest]\nquiet_hours = ["bad"]\n', "speedtest.quiet_hours[0]"),
    ],
)
def test_at_plat_27_invalid_or_unknown_field_is_named(
    tmp_path: Path, extra: str, name: str
) -> None:
    assert name in refused(tmp_path, SITE.replace("[router]", "[deco]\n[router]") + extra)


@pytest.mark.at("AT-PLAT-27")
@pytest.mark.parametrize(
    ("text", "name"),
    [
        (f'password = "{CANARY}"\n', "password"),
        (f'{SITE}ssh_password = "{CANARY}"\n', "router.ssh_password"),
        (f'[deco]\ntoken = "{CANARY}"\n', "deco.token"),
        (f'[cloud]\napi_key = "{CANARY}"\n', "cloud.api_key"),
        (f'[auth]\npin = "{CANARY}"\n', "auth.pin"),
    ],
)
def test_at_plat_27_secret_like_field_is_named_and_not_echoed(
    tmp_path: Path, text: str, name: str
) -> None:
    message = refused(tmp_path, text)
    assert f"{name} looks like a secret" in message
    assert CANARY not in message


@pytest.mark.parametrize(
    "text",
    [
        f'[server]\nlog_level = "{CANARY}"\n',
        f'[server]\nport = "{CANARY}"\n',
        f'[integrations.hiboost]\nbase_url = "https://a:{CANARY}@example.invalid"\n',
        f"[server]\nport = {CANARY}\n",
        f'[x]\n"{CANARY}\n',
    ],
)
def test_no_value_is_echoed(tmp_path: Path, text: str) -> None:
    assert CANARY not in refused(tmp_path, text)


@pytest.mark.parametrize("text", ["site = 1\n", '"presence.interval_s" = 30\n'])
def test_wrong_shape_is_refused(tmp_path: Path, text: str) -> None:
    refused(tmp_path, text)


def test_a_file_that_is_not_utf_8_or_readable_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_bytes(b"\xff")
    with pytest.raises(ConfigError, match="UTF-8"):
        load_settings(environ={}, path=path)
    with pytest.raises(ConfigError, match="cannot read"):
        load_settings(environ={}, path=tmp_path)


@pytest.mark.at("AT-PLAT-73")
@pytest.mark.parametrize(
    ("variable", "key"),
    [
        ("HS__AUTH__PIN_MAX_ATTEMPTS", "auth.pin_max_attempts"),
        ("HS__AUTH__OVERLAY_ALLOWED_LOGINS", "auth.overlay_allowed_logins"),
        ("HS__AUTH__ANYTHING", "auth.anything"),
        ("HS__AUTH", "auth"),
        ("HS__RUNTIME__MODE", "runtime.mode"),
        ("HS__RUNTIME", "runtime"),
    ],
)
def test_at_plat_73_access_and_mode_never_come_from_the_environment(
    tmp_path: Path, variable: str, key: str
) -> None:
    message = refused(tmp_path, env={variable: f'"{CANARY}"'})
    assert f"{key} can never come from the environment" in message
    assert CANARY not in message


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("HS__PRESENCE__NOPE", "1"),
        ("HS__presence__interval_s", "30"),
        ("HS__DECO__PASSWORD", f'"{CANARY}"'),
        ("HS__SERVER__LOG_LEVEL", CANARY),
        ("HS__SERVER__PORT", f"9000\nother = '{CANARY}'"),
    ],
)
def test_bad_environment_overrides_are_refused(tmp_path: Path, variable: str, value: str) -> None:
    message = refused(tmp_path, env={variable: value})
    assert variable in message
    assert CANARY not in message


@pytest.mark.parametrize(
    "key", ["server.port", "auth.overlay_allowed_logins", "site.subnet", "nope.key"]
)
def test_database_override_of_a_file_or_unknown_key_is_refused(tmp_path: Path, key: str) -> None:
    assert key in refused(tmp_path, database={key: CANARY})


def test_database_may_hold_command_keys(tmp_path: Path) -> None:
    loaded = load(tmp_path, database={"runtime.mode": "primary", "deco.enabled": True})
    assert loaded.settings.runtime.mode == "primary"
    assert loaded.settings.deco.enabled


@pytest.mark.at("AT-MESH-45")
@pytest.mark.parametrize("budget", [0, 11, 50])
def test_at_mesh_45_message_names_the_range(tmp_path: Path, budget: int) -> None:
    message = refused(tmp_path, f"{SITE}[deco]\nlogin_budget_per_hour = {budget}\n")
    assert message == "deco.login_budget_per_hour: must be between 1 and 10"


@pytest.mark.at("AT-CELL-16")
def test_at_cell_16_message_names_the_minimum(tmp_path: Path) -> None:
    message = refused(tmp_path, SITE + "[speedtest]\ninterval_s = 600\n")
    assert "speedtest.interval_s" in message
    assert "15 minutes" in message


@pytest.mark.at("AT-CELL-34")
@pytest.mark.parametrize("host", ["8.8.8.8", f"10.{78}.0.1"])
def test_at_cell_34_message_names_router_host(tmp_path: Path, host: str) -> None:
    assert "router.host" in refused(tmp_path, SITE.replace("10.77.0.1", host))


def test_fake_adapters_refuse_the_default_home(tmp_path: Path) -> None:
    default = tmp_path / "Library/Application Support/HomeSentinel-v2"
    default.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(default)
    base = {"HOME": str(tmp_path)}
    for extra in (
        {},
        {"HS_HOME": ""},
        {"HS_HOME": str(default)},
        {"HS_HOME": f"{default}/"},
        {"HS_HOME": str(default).lower()},
        {"HS_HOME": "~/Library/Application Support/HomeSentinel-v2"},
        {"HS_HOME": str(link)},
    ):
        with pytest.raises(ConfigError, match="HS_HOME") as caught:
            check_fake_adapters_home("fake", base | extra)
        assert caught.value.exit_code == 78
        check_fake_adapters_home("real", base | extra)
    check_fake_adapters_home("fake", base | {"HS_HOME": str(tmp_path / "dev")})


ROUTER_HOST = {"HS__ROUTER__HOST": '"10.77.0.1"'}
EVENT_DAYS = {"HS__RETENTION__EVENT_TYPE_DAYS": "{}"}
QUIET_HOURS = {"HS__SPEEDTEST__QUIET_HOURS": "[]"}


@pytest.mark.at("AT-PLAT-27")
@pytest.mark.parametrize("overridden", [False, True])
@pytest.mark.parametrize(
    ("text", "name", "override"),
    [
        (f'[router.host]\npassword = "{CANARY}"\n', "router.host.password", ROUTER_HOST),
        (f'[router.host.a]\ntoken = "{CANARY}"\n', "router.host.a.token", ROUTER_HOST),
        (f'[[router.host]]\npassword = "{CANARY}"\n', "router.host[0].password", ROUTER_HOST),
        (
            f'[speedtest]\nquiet_hours = [{{ token = "{CANARY}" }}]\n',
            "speedtest.quiet_hours[0].token",
            QUIET_HOURS,
        ),
        (
            f'[retention.event_type_days]\npassword = "{CANARY}"\n',
            "retention.event_type_days.password",
            EVENT_DAYS,
        ),
        (
            f'[retention.event_type_days.x]\npassword = "{CANARY}"\n',
            "retention.event_type_days.x.password",
            EVENT_DAYS,
        ),
        (f'[[cloud]]\npassword = "{CANARY}"\n', "cloud[0].password", ROUTER_HOST),
    ],
)
def test_at_plat_27_a_secret_inside_a_setting_is_named_even_when_overridden(
    tmp_path: Path, text: str, name: str, override: dict[str, str], overridden: bool
) -> None:
    message = refused(tmp_path, text, env=override if overridden else {})
    assert f"{name} looks like a secret" in message
    assert CANARY not in message


@pytest.mark.parametrize("text", ["[router.host]\ncolour = 1\n", "[router.host]\n"])
def test_a_table_in_place_of_a_value_is_refused_when_overridden(tmp_path: Path, text: str) -> None:
    assert "router.host" in refused(tmp_path, text, env=ROUTER_HOST)


def test_a_table_in_a_database_override_is_refused_when_overridden(tmp_path: Path) -> None:
    message = refused(
        tmp_path,
        database={"presence.interval_s": {"password": CANARY}},
        env={"HS__PRESENCE__INTERVAL_S": "30"},
    )
    assert "presence.interval_s.password looks like a secret" in message
    assert CANARY not in message


def test_a_mapping_setting_keeps_its_entries(tmp_path: Path) -> None:
    # secret.changed is an event type of the catalog, not a secret.
    text = '[retention.event_type_days]\n"device.present" = 3\n"secret.changed" = 9\n'
    loaded = load(tmp_path, text)
    assert loaded.value("retention.event_type_days") == {"device.present": 3, "secret.changed": 9}


@pytest.mark.parametrize(
    "variable", ["HS__SERVER.PORT", "HS__INTEGRATIONS.HIBOOST__HISTORY_DAYS", "HS__Server__Port"]
)
def test_only_the_canonical_variable_name_is_accepted(tmp_path: Path, variable: str) -> None:
    canonical = variable.upper().replace(".", "__")
    load(tmp_path, env={canonical: "2000"})
    for env in ({variable: "2000"}, {variable: "2000", canonical: "2000"}):
        assert f"{variable} must be written {canonical}" in refused(tmp_path, env=env)


@pytest.mark.at("AT-PLAT-27")
@pytest.mark.parametrize("env", [{}, EVENT_DAYS])
@pytest.mark.parametrize("name", ["pin", "password", "router.password", "auth.pin"])
def test_at_plat_27_a_numeric_secret_in_a_mapping_is_named(
    tmp_path: Path, name: str, env: dict[str, str]
) -> None:
    message = refused(tmp_path, f'[retention.event_type_days]\n"{name}" = 918273\n', env=env)
    assert f"retention.event_type_days.{name} looks like a secret" in message
    assert "918273" not in message


def test_every_event_type_of_the_catalog_may_have_its_own_retention(tmp_path: Path) -> None:
    spec = (Path(__file__).parents[3] / "docs/spec/SPEC-v1.md").read_text()
    catalog = spec.split("### 7.2 Catalog")[1].split("## 8. ")[0]
    types = re.findall(r"^\| `([a-z_]+\.[a-z_]+)` \|", catalog, re.MULTILINE)
    assert {"secret.changed", "system.stopping"} < set(types)
    days = dict.fromkeys(types, 3)
    loaded = load(tmp_path, database={"retention.event_type_days": days})
    assert loaded.value("retention.event_type_days") == days


@pytest.mark.parametrize("env", [{}, EVENT_DAYS])
@pytest.mark.parametrize("name", [918273, None, ("a", "b")])
def test_a_database_mapping_with_a_name_that_is_not_text_is_refused(
    tmp_path: Path, name: object, env: dict[str, str]
) -> None:
    message = refused(tmp_path, database={"retention.event_type_days": {name: CANARY}}, env=env)
    assert message == "retention.event_type_days: every entry name must be text (database override)"


def test_a_database_key_that_is_not_text_is_refused(tmp_path: Path) -> None:
    message = refused(tmp_path, database={918273: CANARY})
    assert message == "every key must be text (database override)"
