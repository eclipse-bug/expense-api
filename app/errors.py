"""Application errors and the handlers that turn every failure into one JSON shape:

{"error": {"code": "...", "message": "...", "details": [{"field": "...", "issue": "..."}]}}
"""

import logging
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("app.errors")

# Canonical spelling of headers in error details (HTTP lowercases them).
_HEADER_NAMES = {
    "x-api-key": "X-API-Key",
    "x-user-id": "X-User-Id",
    "idempotency-key": "Idempotency-Key",
}


class AppError(Exception):
    def __init__(
        self,
        code: str,
        status_code: int,
        message: str,
        details: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message
        self.details = details or []


def unauthorized() -> AppError:
    return AppError("UNAUTHORIZED", 401, "Missing or invalid API key")


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details or []}}
    return JSONResponse(body, status_code=status_code, headers=headers)


def _field_name(loc: tuple[Any, ...], error_type: str) -> str:
    if not loc:
        return "body"
    source, *rest = loc
    if source == "body":
        # Malformed JSON reports a character offset, not a field.
        if error_type == "json_invalid" or not rest:
            return "body"
        return ".".join(str(part) for part in rest)
    if source == "header" and rest:
        name = str(rest[0])
        return f"header.{_HEADER_NAMES.get(name.lower(), name)}"
    if rest:
        return f"{source}.{'.'.join(str(part) for part in rest)}"
    return str(source)


def _issue(error: dict[str, Any]) -> str:
    if error.get("type") == "json_invalid":
        return "malformed JSON"
    message = str(error.get("msg", "invalid value"))
    return message.removeprefix("Value error, ")


def _api_key_failure(request: Request) -> JSONResponse | None:
    """401 if the route needs an API key and the request lacks a valid one.

    Request parsing (e.g. malformed JSON) can fail before route dependencies run,
    so the validation and 405 handlers check the key themselves to keep the
    documented precedence: 401 before 400.
    """
    from app.dependencies import api_key_is_valid, is_public_path

    if is_public_path(request.url.path):
        return None
    if api_key_is_valid(request.headers.get("X-API-Key"), request.app.state.settings):
        return None
    err = unauthorized()
    return error_response(err.status_code, err.code, err.message)


# Handlers take `Exception` because that is Starlette's handler signature; each is
# registered for one exception type, so the casts below are safe.


async def handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    exc = cast(AppError, exc)
    return error_response(exc.status_code, exc.code, exc.message, exc.details)


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    exc = cast(RequestValidationError, exc)
    if (denied := _api_key_failure(request)) is not None:
        return denied
    # Only field and issue are returned: the raw input is never echoed back.
    details = [
        {"field": _field_name(tuple(e.get("loc", ())), e.get("type", "")), "issue": _issue(e)} for e in exc.errors()
    ]
    return error_response(400, "VALIDATION_ERROR", "Request validation failed", details)


async def handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    exc = cast(StarletteHTTPException, exc)
    if exc.status_code == 404:
        return error_response(404, "NOT_FOUND", "Resource not found")
    if exc.status_code == 405:
        if (denied := _api_key_failure(request)) is not None:
            return denied
        return error_response(405, "METHOD_NOT_ALLOWED", "Method not allowed", headers=getattr(exc, "headers", None))
    message = exc.detail if isinstance(exc.detail, str) else "HTTP error"
    return error_response(exc.status_code, "HTTP_ERROR", message, headers=getattr(exc, "headers", None))


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred")


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(Exception, handle_unexpected_error)
