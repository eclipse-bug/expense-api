from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.responses import RedirectResponse
from pydantic import ValidationError

from app import models  # noqa: F401  (registers the tables on Base.metadata)
from app.config import Settings
from app.database import Base, create_db_engine, create_session_factory, ensure_sqlite_directory
from app.errors import register_error_handlers
from app.responses import MoneyJSONResponse
from app.routers import expenses
from app.schemas import HealthOut


def create_app(settings: Settings | None = None) -> FastAPI:
    # Settings() raises if API_KEY is missing, so the app cannot start without it.
    settings = settings or Settings()  # type: ignore[call-arg]  # values come from the environment
    engine = create_db_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_sqlite_directory(settings.database_url)
        Base.metadata.create_all(engine)
        yield
        engine.dispose()

    app = FastAPI(
        title="Expense API",
        version="1.0.0",
        description="Expense tracking with an approval workflow. Contract: docs/API.md.",
        lifespan=lifespan,
        default_response_class=MoneyJSONResponse,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.SessionLocal = create_session_factory(engine)

    register_error_handlers(app)
    app.include_router(expenses.router)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        # The API has no home page; send visitors to the interactive docs.
        return RedirectResponse("/docs")

    @app.get("/health", response_model=HealthOut, status_code=200, tags=["health"])
    def health() -> HealthOut:
        return HealthOut()

    _use_documented_validation_status(app)
    return app


def _use_documented_validation_status(app: FastAPI) -> None:
    """FastAPI documents validation errors as 422 with its own schema. This API
    returns 400 with ErrorResponse instead, so drop the 422 entries from /openapi.json."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                operation.get("responses", {}).pop("422", None)
        components = schema.get("components", {}).get("schemas", {})
        components.pop("HTTPValidationError", None)
        components.pop("ValidationError", None)
        app.openapi_schema = schema
        return schema

    app.openapi = openapi  # type: ignore[method-assign]


def _create_app_from_environment() -> FastAPI:
    """Build the app for `uvicorn app.main:app`. A configuration problem exits with
    one readable line instead of a traceback."""
    try:
        return create_app()
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']).upper()} {error['msg'].removeprefix('Value error, ')}"
            for error in exc.errors()
        )
        raise SystemExit(
            f"Invalid configuration: {problems}. Set it in the environment or in .env (see .env.example)."
        ) from None


app = _create_app_from_environment()
