"""JSON logging, and the handler for uncaught exceptions (spec 8.9).

Everything passes the redactor before it reaches the log file or stderr. Tracebacks are written
only while the log level is ``debug``.
"""

import copy
import json
import logging
import math
import os
import re
import sys
import threading
import traceback
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import MappingProxyType, TracebackType
from typing import Any, Literal

from homesentinel.ids import new_ulid
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import to_rfc3339

MAX_BYTES = 10 * 1024 * 1024
MAX_FILES = 10  # the current file and nine older ones
FILE_MODE = 0o600

type Level = Literal["debug", "info", "warning", "error"]

# What a caller may add with ``extra``. Any other attribute of a record is never written.
EXTRA_FIELDS = (
    "request_id",
    "principal",
    "integration",
    "job",
    "action_id",
    "duration_ms",
    "code",
)
_ERROR_FIELDS = ("error_type", "error", "traceback", "stack")
_PACKAGE = "homesentinel."
_QUIET_LOGGERS = ("httpcore", "httpx")  # they log raw URLs and headers below `warning`

# The text that is logged for an adapter error, by its code. The first eight are the reason codes of
# spec 4.4. An adapter with a new code adds its sentence here; until then the adapter runner
# reports `invalid_code`, because an unknown code could be a secret or upstream text.
ERROR_SUMMARIES: Mapping[str, str] = MappingProxyType(
    {
        "secret_missing": "a required Keychain item is missing",
        "construct_error": "the adapter could not be built",
        "host_key_mismatch": "the host key is not the pinned one",
        "key_rejected": "the SSH key was refused",
        "key_permissions": "the SSH key file can be read by others",
        "lockout_guard": "logins are stopped to avoid an account lockout",
        "response_changed": "the response has an unknown shape",
        "not_verified": "the capability is not proven on this firmware",
        "budget_exceeded": "the call budget is used up",
        "rate_limited": "the vendor asked for fewer calls",
        "auth_rejected": "the credentials were rejected",
        "session_expired": "the session is no longer valid",
        "timeout": "the call took too long",
        "connection_failed": "the connection failed",
        "secret_store_failed": "the Keychain could not be read",
        "internal_error": "the adapter has an unexpected error",
        "write_failed": "the write failed or its read-back contradicts it",
        "transient_error": "the vendor could not answer",
        "unsupported": "the capability is not supported",
        "integration_disabled": "the integration is disabled",
        "circuit_open": "calls are stopped after repeated failures",
        "backoff_active": "the next attempt is not due yet",
        "call_refused": "the call was not made",
        "login_not_allowed": "an adapter may log in only through ensure_login",
        "host_not_allowed": "the host is not in the settings, so the request was not sent",
        "adapter_error": "adapter call failed",
    }
)
_ERROR_CODE = re.compile("[a-z][a-z0-9_]{0,63}")

_PROCESS_ID = new_ulid()  # the correlation id of whatever belongs to no request or job
_correlation_id: ContextVar[str] = ContextVar("correlation_id", default=_PROCESS_ID)


def correlation_id() -> str:
    """Return the id that joins the log lines of one request, job run or process."""
    return _correlation_id.get()


@contextmanager
def correlate(value: str | None = None) -> Iterator[str]:
    """Give every line logged inside this block one correlation id, by default a new one."""
    value = value or new_ulid()
    token = _correlation_id.set(value)
    try:
        yield value
    finally:
        _correlation_id.reset(token)


def _debugging() -> bool:
    return logging.getLogger().level == logging.DEBUG


def _traceback(error: BaseException, trace: TracebackType | None) -> str:
    return "".join(traceback.format_exception(type(error), error, trace))


class RedactionFilter(logging.Filter):
    """Replaces a record by a copy whose message, extra fields and exception text are redacted.

    The copy has no arguments and no exception object, so that nothing after this filter can
    format the originals.
    """

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        clean = copy.copy(record)
        clean.name = self._text(record.name)
        clean.levelname = self._text(record.levelname)
        clean.msg = self._message(record)
        clean.args = None
        clean.exc_info = clean.exc_text = clean.stack_info = None
        for name in EXTRA_FIELDS:
            if hasattr(record, name):
                # As an item of a mapping, so that the name counts too.
                fields = self._redactor.log({name: getattr(record, name)})
                setattr(clean, name, next(iter(fields.values())))  # type: ignore[attr-defined]
        given = getattr(record, "correlation_id", None) or correlation_id()
        clean.correlation_id = self._text(given)
        for name in _ERROR_FIELDS:
            setattr(clean, name, None)
        error = record.exc_info[1] if record.exc_info else None
        if error is not None:
            clean.error_type = self._text(type(error).__name__)
            clean.error = self._redactor.error_message(error)
        if _debugging():
            if error is not None and record.exc_info:
                clean.traceback = self._text(_traceback(error, record.exc_info[2]))
            if record.stack_info:
                clean.stack = self._text(record.stack_info)
        return clean

    def _text(self, value: object) -> str:
        return str(self._redactor.log(str(value)))

    def _message(self, record: logging.LogRecord) -> str:
        arguments: Any = record.args
        try:
            # Containers first, while their keys are still known. "%(password)s" prints no key.
            if isinstance(arguments, Mapping):
                arguments = self._redactor.log(arguments)
            elif arguments:
                arguments = tuple(self._argument(item) for item in arguments)
            message = str(record.msg)
            return self._text(message % arguments if arguments else message)
        except Exception:  # a wrong format string, or an argument that cannot be printed
            shown = self._redactor.log([record.msg, arguments])
            return f"log message with wrong arguments: {shown}"

    def _argument(self, value: object) -> object:
        if isinstance(value, bytes | bytearray | Mapping | list | tuple | AbstractSet):
            return self._redactor.log(value)
        return value


class JsonFormatter(logging.Formatter):
    """Writes a record that passed ``RedactionFilter`` as one line of JSON."""

    def format(self, record: logging.LogRecord) -> str:
        name = record.name
        line: dict[str, object] = {
            "ts": to_rfc3339(int(record.created * 1000)),
            "level": record.levelname.lower(),
            "logger": name,
            "component": _component(name),
            "correlation_id": getattr(record, "correlation_id", None) or correlation_id(),
            "msg": record.msg,
        }
        for field in (*EXTRA_FIELDS, *_ERROR_FIELDS):
            value = getattr(record, field, None)
            if value is not None:
                line[field] = _finite(value)
        return json.dumps(line, separators=(",", ":"), default=str, allow_nan=False)


def _finite(value: object) -> object:
    """Replace NaN and infinity by text at any depth, because JSON has neither."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {_finite(key): _finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(item) for item in value]
    return value


def _component(logger: str) -> str:
    """Return the part of the program: ``adapters`` for ``homesentinel.adapters.router``."""
    return logger.removeprefix(_PACKAGE).partition(".")[0]


class PrivateRotatingFileHandler(RotatingFileHandler):
    """Rotates files that only their owner can read, and never prints a record to stderr."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for index in range(1, MAX_FILES):
            with suppress(FileNotFoundError):
                os.chmod(f"{path}.{index}", FILE_MODE)
        super().__init__(path, maxBytes=MAX_BYTES, backupCount=MAX_FILES - 1, encoding="utf-8")

    def _open(self) -> TextIOWrapper:
        descriptor = os.open(self.baseFilename, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
        os.fchmod(descriptor, FILE_MODE)  # the file may be older, and wider
        return TextIOWrapper(open(descriptor, "ab"), encoding=self.encoding, errors=self.errors)

    def handleError(self, record: logging.LogRecord) -> None:
        kind = sys.exc_info()[0]
        _print(f"homesentinel: cannot write the log: {kind.__name__ if kind else 'unknown'}")


def configure_logging(path: Path, redactor: Redactor, level: Level = "info") -> logging.Handler:
    """Send every logger of the process to one JSON file. A second call replaces the first.

    Handlers that exist already, on any logger, are detached, because they would get the records
    before redaction. Nothing may add an output handler later: uvicorn, for example, must run
    with ``log_config=None``.
    """
    handler = PrivateRotatingFileHandler(path)
    handler.addFilter(RedactionFilter(redactor))
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    others = [item for item in root.manager.loggerDict.values() if isinstance(item, logging.Logger)]
    for logger in (root, *others):
        for old in logger.handlers[:]:
            logger.removeHandler(old)
            if isinstance(old, PrivateRotatingFileHandler):
                old.close()  # any other one belongs to whoever made it
        logger.propagate = True
    root.addHandler(handler)
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    set_level(level)
    return handler


def set_level(level: Level) -> None:
    """Apply ``server.log_level``, which can change while the service runs."""
    logging.getLogger().setLevel(level.upper())


def _own_handlers() -> Sequence[logging.Handler]:
    handlers = logging.getLogger().handlers
    return [handler for handler in handlers if isinstance(handler, PrivateRotatingFileHandler)]


def log_adapter_error(
    logger: logging.Logger,
    redactor: Redactor,
    code: str,
    body: object = None,
    *,
    integration: str,
    status: int | None = None,
    level: int = logging.WARNING,
) -> None:
    """Log a failure of an adapter as its code and a redacted summary of at most 300 characters.

    There is no parameter for free text, because nothing can tell a sentence of the adapter from
    one of the vendor. The summary comes from ``ERROR_SUMMARIES``. ``status`` is the HTTP status.
    ``body`` is the upstream answer in any form, of which at most the size is logged. A ``code``
    that does not look like one is not logged either.
    """
    if not (isinstance(code, str) and _ERROR_CODE.fullmatch(code)):
        code = "invalid_code"
    summary = ERROR_SUMMARIES.get(code, "adapter call failed")
    if isinstance(status, int) and 100 <= status <= 599:
        summary += f" (status {int(status)})"
    if isinstance(body, str):
        body = body.encode(errors="replace")
    if isinstance(body, bytes | bytearray):
        summary += f"; response body of {len(body)} bytes not logged"
    elif body is not None:
        summary += "; response body not logged"
    logger.log(
        level,
        "%s",
        redactor.error_message(summary),
        extra={"code": code, "integration": integration},
    )


def _print(line: str) -> None:
    with suppress(Exception):  # stderr can be closed or missing
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


def install_exception_hooks(redactor: Redactor) -> None:
    """Redact uncaught exceptions of the main thread, other threads and finalizers.

    Each one goes to stderr, and to the log file if there is one. Python prints the original
    exception when a hook fails, so a hook here never raises.
    """

    def report(where: str, error: BaseException | None, kind: type[BaseException]) -> None:
        line = f"homesentinel: uncaught exception in {where}"
        try:
            line = f"homesentinel: uncaught {redactor.log(kind.__name__)} in {where}"
            if error is not None:
                line += f": {redactor.error_message(error)}"
                if _debugging():
                    trace = redactor.log(_traceback(error, error.__traceback__))
                    line += f"\n{trace}".rstrip()
        except Exception:
            line += " (it cannot be shown)"
        _print(line)
        if error is None:
            return
        # Straight to the log file, so that no other handler can print the original.
        with suppress(Exception):
            record = logging.getLogger(__name__).makeRecord(
                __name__,
                logging.CRITICAL,
                __file__,
                0,
                "uncaught exception in %s",
                (where,),
                (kind, error, error.__traceback__),
            )
            for handler in _own_handlers():
                handler.handle(record)

    def main_hook(
        kind: type[BaseException], error: BaseException, trace: TracebackType | None
    ) -> None:
        report("the main thread", error, kind)

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if not issubclass(args.exc_type, SystemExit):  # which ends a thread silently
            report("a thread", args.exc_value, args.exc_type)

    def finalizer_hook(args: "sys.UnraisableHookArgs") -> None:
        report("a finalizer", args.exc_value, args.exc_type)

    sys.excepthook = main_hook
    threading.excepthook = thread_hook
    sys.unraisablehook = finalizer_hook
