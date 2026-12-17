import os

# app.main builds a module-level app at import time, which needs API_KEY.
# Each test still gets its own app and database from the fixtures below.
os.environ.setdefault("API_KEY", "test-api-key")

from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

API_KEY = "test-api-key"


def make_settings(db_path: Path) -> Settings:
    return Settings(api_key=API_KEY, database_url=f"sqlite:///{db_path}", _env_file=None)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "test.db"


@pytest.fixture
def app(db_path: Path) -> FastAPI:
    return create_app(make_settings(db_path))


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def headers(user: str | None = "alice", **extra: str) -> dict[str, str]:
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


def create_expense(client: TestClient, user: str = "alice", **overrides: Any) -> dict[str, Any]:
    response = client.post("/expenses", json=expense_body(**overrides), headers=headers(user))
    assert response.status_code == 201, response.text
    return response.json()


def move_to(client: TestClient, status: str, creator: str = "alice", approver: str = "bob") -> dict[str, Any]:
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
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    for detail in body["error"]["details"]:
        assert set(detail) == {"field", "issue"}
    return body["error"]
