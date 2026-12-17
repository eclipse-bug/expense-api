import secrets
from typing import Annotated

from fastapi import Header, Request, Security
from fastapi.security import APIKeyHeader

from app.config import Settings
from app.errors import unauthorized

PUBLIC_PATHS = frozenset({"/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
USER_ID_PATTERN = r"^[A-Za-z0-9_.\-]+$"
IDEMPOTENCY_KEY_PATTERN = r"^[\x21-\x7E]+$"  # visible ASCII, no spaces

# auto_error=False: a missing key is reported through our own 401 error format.
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS


def api_key_is_valid(provided: str | None, settings: Settings) -> bool:
    if not provided:
        return False
    expected = settings.api_key.get_secret_value()
    return secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def verify_api_key(
    request: Request, api_key: Annotated[str | None, Security(_api_key_header)]
) -> None:
    if not api_key_is_valid(api_key, request.app.state.settings):
        raise unauthorized()


def get_user_id(
    x_user_id: Annotated[
        str,
        Header(
            alias="X-User-Id",
            min_length=1,
            max_length=64,
            pattern=USER_ID_PATTERN,
            description="Simulated acting user. 1-64 characters: letters, digits, _ . -",
        ),
    ],
) -> str:
    return x_user_id


IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=IDEMPOTENCY_KEY_PATTERN,
        description="Optional. Repeating a request with the same key and body replays "
        "the original response instead of creating another expense.",
    ),
]
