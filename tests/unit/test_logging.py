"""AT-PLAT-76 and the logging part of AT-PLAT-16 and AT-PLAT-55."""

import json
import logging
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from homesentinel.runtime.logging import (
    ERROR_SUMMARIES,
    MAX_BYTES,
    PrivateRotatingFileHandler,
    RedactionFilter,
    configure_logging,
    correlate,
    correlation_id,
    install_exception_hooks,
    log_adapter_error,
    set_level,
)
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import from_rfc3339

CANARY = "HSCANARY-5b1f"
REQUIRED = {"ts", "level", "logger", "component", "correlation_id", "msg"}

log = logging.getLogger("homesentinel.adapters.router")


@pytest.fixture
def redactor() -> Redactor:
    redactor = Redactor()
    store = MemorySecretStore({"router/password": CANARY}, on_read=redactor.register)
    store.get("router/password")
    return redactor


@pytest.fixture(autouse=True)
def _restore() -> Iterator[None]:
    root = logging.getLogger()
    loggers = [root, logging.getLogger("httpx"), logging.getLogger("httpcore")]
    levels = [logger.level for logger in loggers]
    hooks = sys.excepthook, threading.excepthook, sys.unraisablehook
    yield
    sys.excepthook, threading.excepthook, sys.unraisablehook = hooks
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)
    for handler in root.handlers[:]:
        if isinstance(handler, PrivateRotatingFileHandler):
            root.removeHandler(handler)
            handler.close()


@pytest.fixture
def path(tmp_path: Path, redactor: Redactor) -> Path:
    path = tmp_path / "logs" / "homesentinel.log"
    configure_logging(path, redactor)
    return path


def emit(message: str, *args: object) -> None:
    """Log through the JSON handler only, since pytest's own handler raises on a bad record."""
    (handler,) = (
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, PrivateRotatingFileHandler)
    )
    handler.handle(log.makeRecord(log.name, logging.INFO, __file__, 1, message, args, None))


def lines(path: Path) -> list[dict[str, Any]]:
    """Parse every line strictly, and check what every line must have."""

    def refuse(constant: str) -> None:
        raise ValueError(f"not JSON: {constant}")

    text = path.read_text()
    assert CANARY not in text
    assert text == "" or text.endswith("\n")
    parsed = [json.loads(line, parse_constant=refuse) for line in text.splitlines()]
    for line in parsed:
        assert line.keys() >= REQUIRED
        assert all(isinstance(line[name], str) and line[name] for name in REQUIRED)
        from_rfc3339(line["ts"])
    return parsed


@pytest.mark.at("AT-PLAT-76")
def test_at_plat_76_every_line_is_json_with_the_required_fields(path: Path) -> None:
    log.info("polled %d devices\nin %s", 3, "one go")
    log.warning("odd \u2028 \ud800 \x00 text")
    logging.getLogger("uvicorn.error").error("third party")
    logging.getLogger().critical("root")
    log.debug("hidden")
    first, second, third, fourth = lines(path)
    assert first["msg"] == "polled 3 devices\nin one go"
    assert (first["level"], first["logger"]) == ("info", "homesentinel.adapters.router")
    assert first["component"] == "adapters"
    assert first["correlation_id"] == correlation_id()
    assert second["level"] == "warning"
    assert (third["component"], third["level"]) == ("uvicorn", "error")
    assert (fourth["component"], fourth["level"]) == ("root", "critical")


@pytest.mark.at("AT-PLAT-76")
def test_at_plat_76_rotation_and_modes(tmp_path: Path, redactor: Redactor) -> None:
    path = tmp_path / "homesentinel.log"
    for old in (path, Path(f"{path}.1")):
        old.write_text("")
        old.chmod(0o644)
    handler = configure_logging(path, redactor)
    assert isinstance(handler, PrivateRotatingFileHandler)
    assert handler.maxBytes == MAX_BYTES == 10 * 1024 * 1024
    assert handler.backupCount == 9  # and the current file makes ten
    assert {stat.S_IMODE(file.stat().st_mode) for file in tmp_path.iterdir()} == {0o600}

    handler.maxBytes = 300
    for index in range(40):
        log.info("line %d", index)
    files = sorted(tmp_path.iterdir())
    assert len(files) == 10
    for file in files:
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert lines(file)


def test_the_folder_is_private(path: Path) -> None:
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_extra_fields(path: Path) -> None:
    extra = {
        "request_id": "req_1",
        "principal": "ui:me",
        "integration": "router",
        "job": "presence",
        "action_id": "act_1",
        "duration_ms": 1.5,
    }
    log.info("done", extra={**extra, "body": "never written", "error": "x", "traceback": "x"})
    log.info("odd", extra={"duration_ms": float("nan"), "principal": f"x {CANARY}", "job": None})
    first, second = lines(path)
    assert first.keys() == REQUIRED | extra.keys()
    assert {name: first[name] for name in extra} == extra
    assert second["duration_ms"] == "nan"
    assert second["principal"] == "x [REDACTED:router/password]"


def test_correlation_ids(path: Path) -> None:
    with correlate() as outer:
        log.info("a")
        with correlate("req_1"):
            log.info("b")
        log.info("c")
    log.info("d")
    ids = [line["correlation_id"] for line in lines(path)]
    assert ids == [outer, "req_1", outer, correlation_id()]
    assert correlation_id() != outer


@pytest.mark.at("AT-PLAT-55")
def test_at_plat_55_message_arguments_and_exception_text(path: Path) -> None:
    set_level("debug")
    log.info(f"plain {CANARY}")
    log.info("argument %s %r", CANARY, {"password": "HSother"})
    log.info("mapping %(password)s %(host)s", {"password": "HSother", "host": "h"})
    log.info("bytes %s", CANARY.encode())
    log.info(ValueError(CANARY))
    try:
        try:
            raise KeyError(CANARY)
        except KeyError as inner:
            inner.add_note(f"token={'HSother'}")
            raise RuntimeError(f"outer {CANARY}") from inner
    except RuntimeError:
        log.exception("failed", stack_info=True)
    parsed = lines(path)
    assert "HSother" not in path.read_text()
    assert parsed[2]["msg"] == "mapping [REDACTED] h"
    assert parsed[-1]["error_type"] == "RuntimeError"
    assert parsed[-1]["error"] == "outer [REDACTED:router/password]"
    assert "KeyError" in parsed[-1]["traceback"]
    assert "Stack (most recent call last)" in parsed[-1]["stack"]


def test_tracebacks_only_at_debug_level(path: Path) -> None:
    for level in ("info", "debug"):
        set_level(level)  # type: ignore[arg-type]
        try:
            raise ValueError(f"bad {CANARY}")
        except ValueError:
            log.exception("failed", stack_info=True)
    at_info, at_debug = lines(path)
    assert at_info["error"] == at_debug["error"] == "bad [REDACTED:router/password]"
    assert "Traceback" not in json.dumps(at_info)
    assert at_debug["traceback"].startswith("Traceback")


def test_exc_info_without_an_exception(path: Path) -> None:
    log.info("nothing", exc_info=True)
    assert "error" not in lines(path)[0]


def test_wrong_arguments_are_logged_and_redacted(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    emit("%d", CANARY)
    emit("one %s two %s", CANARY)
    assert all("wrong arguments" in line["msg"] for line in lines(path))
    assert capsys.readouterr().err == ""


def test_existing_handlers_are_detached(tmp_path: Path, redactor: Redactor) -> None:
    """They would get the records before redaction."""
    seen: list[logging.LogRecord] = []
    other = logging.Handler()
    other.emit = seen.append  # type: ignore[method-assign]
    closed = logging.getLogger("thirdparty.closed")
    closed.propagate = False
    for logger in (logging.getLogger(), closed):
        logger.addHandler(other)
    path = tmp_path / "homesentinel.log"
    configure_logging(path, redactor)
    log.info("a %s", CANARY)
    closed.warning("b %s", CANARY)
    assert seen == []
    assert [line["msg"][0] for line in lines(path)] == ["a", "b"]


def test_the_filter_leaves_the_original_record_alone(redactor: Redactor) -> None:
    record = log.makeRecord("a", logging.INFO, "f", 1, "%s", (CANARY,), None)
    clean = RedactionFilter(redactor).filter(record)
    assert (record.name, record.msg, record.args) == ("a", "%s", (CANARY,))
    assert (clean.msg, clean.args) == ("[REDACTED:router/password]", None)


EXISTING_HANDLERS = """
import logging, sys
from pathlib import Path
from homesentinel.runtime.logging import configure_logging, install_exception_hooks
from homesentinel.secrets.redact import Redactor

when, path, canary = sys.argv[1:]
closed = logging.getLogger("uvicorn")
closed.propagate = False
closed.addHandler(logging.StreamHandler())
logging.basicConfig()
redactor = Redactor()
redactor.register("router/password", canary)
configure_logging(Path(path), redactor)
install_exception_hooks(redactor)
if when == "after":
    logging.getLogger().addHandler(logging.StreamHandler())
else:
    logging.getLogger("x").error("failed: %s", canary)
    closed.error("failed: %s", canary)
raise RuntimeError(canary)
"""


@pytest.mark.at("AT-PLAT-55")
@pytest.mark.parametrize("when", ["before", "after"])
def test_an_existing_stderr_handler_prints_no_secret(tmp_path: Path, when: str) -> None:
    """A handler added after the configuration still gets no uncaught exception."""
    path = tmp_path / "homesentinel.log"
    done = subprocess.run(
        [sys.executable, "-c", EXISTING_HANDLERS, when, str(path), CANARY],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.stderr == (
        "homesentinel: uncaught RuntimeError in the main thread: [REDACTED:router/password]\n"
    )
    assert len(lines(path)) == (3 if when == "before" else 1)


@pytest.mark.at("AT-PLAT-55")
def test_confirmation_ids_are_never_written(
    path: Path, redactor: Redactor, capsys: pytest.CaptureFixture[str]
) -> None:
    set_level("debug")
    secret = "A" * 43
    log.info("confirmation_id=%s", f"cnf_{secret}")
    log.info("prepared cnf_%s", secret)
    log.info("%s", {"confirmation_id": secret}, extra={"principal": f"cnf_{secret}"})
    install_exception_hooks(redactor)
    error = RuntimeError(f"confirmation_id={secret} cnf_{secret}")
    sys.excepthook(RuntimeError, error, None)
    printed = capsys.readouterr().err
    assert "uncaught RuntimeError" in printed
    assert secret not in printed + path.read_text()
    assert len(lines(path)) == 4


@pytest.mark.at("AT-PLAT-55")
def test_names_of_loggers_levels_and_errors_are_redacted(
    path: Path, redactor: Redactor, capsys: pytest.CaptureFixture[str]
) -> None:
    redactor.register("deco/password", "HSCANARYname")
    kind = type("HSCANARYname", (Exception,), {})
    for name in ("homesentinel.HSCANARYname.client", "HSCANARYname"):
        logging.getLogger(name).warning("failed", exc_info=kind("x"))
    install_exception_hooks(redactor)
    sys.excepthook(kind, kind("x"), None)
    assert "HSCANARYname" not in path.read_text() + capsys.readouterr().err
    first, second, _ = lines(path)
    assert first["logger"] == "homesentinel.[REDACTED:deco/password].client"
    assert first["component"] == second["component"] == "[REDACTED:deco/password]"


@pytest.mark.at("AT-PLAT-76")
def test_at_plat_76_nested_numbers_that_json_does_not_have(path: Path) -> None:
    nan, infinity = float("nan"), float("inf")
    log.info("a", extra={"principal": {"metric": nan, "all": [1.5, (-infinity, {"x": infinity})]}})
    log.info("b", extra={"job": {nan: 1}, "duration_ms": infinity})
    first, second = lines(path)
    assert first["principal"] == {"metric": "nan", "all": [1.5, ["-inf", {"x": "inf"}]]}
    assert (second["job"], second["duration_ms"]) == ({"nan": 1}, "inf")


def test_a_failed_write_does_not_print_the_record(
    path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PrivateRotatingFileHandler, "format", lambda self, record: 1 / 0)
    emit("message %s", CANARY)
    assert capsys.readouterr().err == "homesentinel: cannot write the log: ZeroDivisionError\n"


def test_configuring_again_replaces_the_handler(
    path: Path, tmp_path: Path, redactor: Redactor
) -> None:
    second = tmp_path / "second.log"
    configure_logging(second, redactor, "warning")
    log.info("no")
    log.warning("yes")
    assert lines(path) == []
    assert [line["msg"] for line in lines(second)] == ["yes"]


def test_http_libraries_do_not_log_requests(path: Path) -> None:
    set_level("debug")
    logging.getLogger("httpx").info("HTTP Request: GET http://router.test/x")
    logging.getLogger("httpcore.http11").debug("headers")
    assert lines(path) == []


@pytest.mark.at("AT-PLAT-16")
def test_at_plat_16_an_adapter_error_is_logged_as_code_and_summary(
    path: Path, redactor: Redactor
) -> None:
    set_level("debug")
    for padding in (0, 150, 280, 290, 299):
        body = "x" * padding + f" {CANARY} password={CANARY} token=HSother " + "word " * 5000
        log_adapter_error(log, redactor, "protocol_error", body, integration="router")
    parsed = lines(path)
    assert len(parsed) == 5
    assert "HSother" not in path.read_text()
    for line in parsed:
        assert line.keys() == REQUIRED | {"code", "integration"}
        assert (line["code"], line["integration"]) == ("protocol_error", "router")
        assert line["level"] == "warning"
        assert len(line["msg"]) <= 300


BODY = json.dumps({"error": "denied", "account": "HSsentinel", "device": "HSsentinel", "x": CANARY})


@pytest.mark.at("AT-PLAT-16")
@pytest.mark.parametrize("body", [BODY, f"plain HSsentinel {CANARY}\n", BODY + "HSsentinel" * 5000])
def test_at_plat_16_no_part_of_an_error_body_is_logged(
    path: Path, redactor: Redactor, body: str
) -> None:
    def fail(body: object, code: Any = "denied", status: Any = None) -> None:
        log_adapter_error(log, redactor, code, body, integration="router", status=status)

    fail(body, status=403)
    fail(body.encode(), status=403)
    for form in (body.strip(), f"answer: {body}", repr(body), ValueError(body), [body]):
        fail(form)
    # Mistakes of the caller.
    fail(None, code=body)
    fail(None, status=body)
    assert "HSsentinel" not in path.read_text()
    parsed = lines(path)
    for line in parsed[:2]:
        assert line["msg"] == (
            f"adapter call failed (status 403); response body of {len(body)} bytes not logged"
        )
        assert line["code"] == "denied"
    assert len(parsed) == 9
    assert all(line["msg"].startswith("adapter call failed") for line in parsed)
    assert parsed[7]["code"] == "invalid_code"


@pytest.mark.at("AT-PLAT-16")
def test_at_plat_16_an_adapter_error_has_no_parameter_for_free_text(
    path: Path, redactor: Redactor
) -> None:
    body = "Access denied for account HSsentinel"
    log_adapter_error(log, redactor, "denied", body, integration="router")
    untyped: Any = log_adapter_error
    with pytest.raises(TypeError):
        untyped(log, redactor, "denied", body, integration="router", summary=body.strip())
    (line,) = lines(path)
    assert line["msg"] == "adapter call failed; response body of 36 bytes not logged"


@pytest.mark.at("AT-PLAT-16")
def test_at_plat_16_the_summary_belongs_to_the_code(path: Path, redactor: Redactor) -> None:
    for code in ERROR_SUMMARIES:
        log_adapter_error(log, redactor, code, integration="router")
    assert {line["code"]: line["msg"] for line in lines(path)} == ERROR_SUMMARIES


UNCAUGHT = """
import logging, sys, threading
from pathlib import Path
from homesentinel.runtime.logging import configure_logging, install_exception_hooks
from homesentinel.secrets.redact import Redactor

where, level, path, canary = sys.argv[1:]
redactor = Redactor()
redactor.register("router/password", canary)
if path:
    configure_logging(Path(path), redactor, level)
install_exception_hooks(redactor)

def fail():
    raise RuntimeError(f"login with {canary} failed, token=HSother")

class Finalized:
    def __del__(self):
        fail()

if where == "main":
    fail()
elif where == "thread":
    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()
else:
    Finalized()
"""


@pytest.mark.parametrize("where", ["main", "thread", "finalizer"])
@pytest.mark.parametrize("level", ["info", "debug", ""])
def test_an_uncaught_exception_is_redacted_before_stderr(
    tmp_path: Path, where: str, level: str
) -> None:
    path = tmp_path / "homesentinel.log"
    arguments = [where, level, str(path) if level else "", CANARY]
    done = subprocess.run(
        [sys.executable, "-c", UNCAUGHT, *arguments], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == (1 if where == "main" else 0)
    assert done.stdout == ""
    assert CANARY not in done.stderr
    assert "HSother" not in done.stderr
    assert "uncaught RuntimeError in " in done.stderr
    assert "login with [REDACTED:router/password] failed, token=[REDACTED]" in done.stderr
    assert ("Traceback" in done.stderr) == (level == "debug")
    if level:
        (line,) = lines(path)
        assert (line["level"], line["error_type"]) == ("critical", "RuntimeError")


def test_hooks_never_raise(
    path: Path,
    redactor: Redactor,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_exception_hooks(redactor)
    threading.excepthook(
        SimpleNamespace(exc_type=SystemExit, exc_value=None, exc_traceback=None, thread=None)
    )
    assert capsys.readouterr().err == ""
    threading.excepthook(
        SimpleNamespace(exc_type=ValueError, exc_value=None, exc_traceback=None, thread=None)
    )
    assert capsys.readouterr().err == "homesentinel: uncaught ValueError in a thread\n"

    def fail(value: object) -> str:
        raise RuntimeError(CANARY)

    monkeypatch.setattr(redactor, "error_message", fail)
    sys.excepthook(ValueError, ValueError(CANARY), None)
    error = capsys.readouterr().err
    assert "it cannot be shown" in error
    assert CANARY not in error

    monkeypatch.setattr(sys, "stderr", None)
    sys.excepthook(ValueError, ValueError(CANARY), None)
