"""The error envelope (spec 6.2)."""

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from homesentinel.db.writer import WriterBusy, WriterStopped
from homesentinel.secrets.redact import Redactor

# Every code of the API and its HTTP status.
STATUS: Mapping[str, int] = MappingProxyType(
    {
        "invalid_request": 400,
        "unauthenticated": 401,
        "forbidden": 403,
        "scope_denied": 403,
        "origin_rejected": 403,
        "csrf_required": 403,
        "pin_invalid": 403,
        "surface_not_allowed": 403,
        "not_found": 404,
        "conflict": 409,
        "shadow_mode": 409,
        "capability_unsupported": 409,
        "integration_disabled": 409,
        "integration_locked": 409,
        "confirmation_used": 409,
        "invalid_state": 409,
        "confirmation_expired": 410,
        "request_expired": 410,
        "pin_required": 412,
        "pin_not_set": 412,
        "validation_failed": 422,
        "pin_locked": 423,
        "rate_limited": 429,
        "budget_exceeded": 429,
        "internal": 500,
        "adapter_error": 502,
        "starting": 503,
        "stopping": 503,
        "writer_busy": 503,
        "adapter_timeout": 504,
    }
)

_log = logging.getLogger(__name__)


class ApiError(Exception):
    """An answer other than success. The middleware turns it into the envelope."""

    def __init__(self, code: str, message: str, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = STATUS[code]
        self.code = code
        self.message = message
        self.details = dict(details or {})


def _as_api_error(error: Exception) -> ApiError:
    if isinstance(error, ApiError):
        return error
    if isinstance(error, RequestValidationError):
        # Only where and why: the input of the client is not repeated.
        fields = [
            {"field": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
            for item in error.errors()
        ]
        return ApiError("validation_failed", "The request is not valid", {"fields": fields})
    if isinstance(error, HTTPException) and error.status_code in (404, 405):
        # The table has no code for a wrong method: that endpoint does not exist.
        return ApiError("not_found", "There is no such endpoint")
    if isinstance(error, HTTPException) and 400 <= error.status_code < 500:
        return ApiError("invalid_request", "The request cannot be read")
    if isinstance(error, WriterBusy):
        return ApiError("writer_busy", "The database is busy; try again")
    if isinstance(error, WriterStopped):
        return ApiError("stopping", "The service is stopping")
    _log.error("request_failed", exc_info=error)
    return ApiError("internal", "An internal error occurred")


def error_response(error: Exception, request_id: str, redactor: Redactor) -> JSONResponse:
    """Render any exception as the envelope, without a stack trace and redacted."""
    shown = _as_api_error(error)
    return JSONResponse(
        {
            "error": {
                "code": shown.code,
                "message": redactor.api_response(shown.message),
                "details": redactor.api_response(shown.details),
                "request_id": request_id,
            }
        },
        status_code=shown.status,
    )
