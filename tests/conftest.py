import os

# Must be set before app.main is imported: it builds a module-level app, and
# Settings() refuses to start without API_KEY.
os.environ["API_KEY"] = "test-api-key"

from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.config import Settings  # noqa: E402
from app.database import Base, create_db_engine, create_session_factory, get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas import ErrorResponse  # noqa: E402

API_KEY = "test-api-key"
OWNER = "alice"
APPROVER = "bob"


def make_settings(db_path: Path | None = None) -> Settings:
    url = f"sqlite:///{db_path}" if db_path else "sqlite://"
    return Settings(api_key=API_KEY, database_url=url, _env_file=None)


# --- In-memory database (default for every test) ---------------------------


@pytest.fixture
def engine() -> Iterator[Engine]:
    """A fresh in-memory database per test. StaticPool keeps one shared connection,
    so the TestClient's worker threads all see the same database."""
    engine = create_db_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture
def app(session_factory: sessionmaker[Session]) -> Iterator[FastAPI]:
    application = create_app(make_settings())

    def override_get_db() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_get_db
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def owner_headers() -> dict[str, str]:
    return headers(OWNER)


@pytest.fixture
def approver_headers() -> dict[str, str]:
    return headers(APPROVER)


# --- File database (restart and real-concurrency tests) ---------------------


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "test.db"


@pytest.fixture
def file_app(db_path: Path) -> FastAPI:
    """The real app wiring with a SQLite file: separate connections per thread."""
    return create_app(make_settings(db_path))


@pytest.fixture
def file_client(file_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(file_app) as test_client:
        yield test_client


# --- Helpers ------------------------------------------------------------------


def headers(user: str | None = OWNER, **extra: str) -> dict[str, str]:
    result = {"X-API-Key": API_KEY}
    if user is not None:
        result["X-User-Id"] = user
    result.update(extra)
    return result


def expense_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "description": "Taxi to client office",
        "amount": 42.5,
        "currency": "EUR",
        "expense_date": "2026-12-15",
    }
    body.update(overrides)
    return body


def create_expense(client: TestClient, user: str = OWNER, **overrides: Any) -> dict[str, Any]:
    response = client.post("/expenses", json=expense_body(**overrides), headers=headers(user))
    assert response.status_code == 201, response.text
    return response.json()


def move_to(client: TestClient, status: str, creator: str = OWNER, approver: str = APPROVER) -> dict[str, Any]:
    """Create an expense and walk it to `status` through the public API."""
    expense = create_expense(client, user=creator)
    steps = {
        "draft": [],
        "submitted": [("submit", creator)],
        "approved": [("submit", creator), ("approve", approver)],
        "paid": [("submit", creator), ("approve", approver), ("pay", approver)],
        "rejected": [("submit", creator), ("reject", approver)],
    }[status]
    for action, user in steps:
        kwargs: dict[str, Any] = {"json": {"reason": "Missing receipt"}} if action == "reject" else {}
        response = client.post(f"/expenses/{expense['id']}/{action}", headers=headers(user), **kwargs)
        assert response.status_code == 200, response.text
        expense = response.json()
    assert expense["status"] == status
    return expense


def assert_error(response: Any, status_code: int, code: str) -> dict[str, Any]:
    """Assert the status, the error code, and that the body is exactly an ErrorResponse."""
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    ErrorResponse.model_validate(body)
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    assert isinstance(body["error"]["details"], list)
    for detail in body["error"]["details"]:
        assert set(detail) == {"field", "issue"}
        assert isinstance(detail["field"], str) and isinstance(detail["issue"], str)
    return body["error"]
