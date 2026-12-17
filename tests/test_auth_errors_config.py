import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app
from app.services import expense_service
from tests.conftest import API_KEY, assert_error, create_expense, expense_body, make_settings

PROTECTED = [
    ("POST", "/expenses"),
    ("GET", "/expenses"),
    ("GET", "/expenses/{id}"),
    ("PATCH", "/expenses/{id}"),
    ("POST", "/expenses/{id}/submit"),
    ("POST", "/expenses/{id}/approve"),
    ("POST", "/expenses/{id}/reject"),
    ("POST", "/expenses/{id}/pay"),
    ("GET", "/expenses/{id}/history"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize("key", [None, "", "wrong-key", API_KEY + "x", API_KEY.upper()])
def test_protected_routes_need_valid_key(client, method, path, key):
    expense = create_expense(client)
    hdrs = {"X-User-Id": "bob"}
    if key is not None:
        hdrs["X-API-Key"] = key
    response = client.request(method, path.format(id=expense["id"]), headers=hdrs, json=expense_body())
    assert_error(response, 401, "UNAUTHORIZED")


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("POST", "/expenses", {"content": b"{bad json"}),
        ("POST", "/expenses", {"json": {"amount": "nope"}}),
        ("GET", "/expenses/not-a-uuid", {}),
        ("GET", "/expenses", {"params": {"limit": 0}}),
        ("DELETE", f"/expenses/{uuid.uuid4()}", {}),
    ],
)
def test_401_takes_precedence(client, method, path, kwargs):
    response = client.request(method, path, headers={"Content-Type": "application/json"}, **kwargs)
    assert_error(response, 401, "UNAUTHORIZED")


@pytest.mark.parametrize("path", ["/health", "/docs", "/openapi.json"])
def test_public_paths(client, path):
    assert client.get(path).status_code == 200


def test_openapi_documents_400_not_422(client):
    schema = client.get("/openapi.json").json()
    assert "422" not in str(schema)
    create = schema["paths"]["/expenses"]["post"]
    assert {"201", "400", "401", "409"} <= set(create["responses"])
    assert create["responses"]["400"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
    assert "APIKeyHeader" in schema["components"]["securitySchemes"]
    assert {p["name"] for p in schema["paths"]["/expenses/{id}/approve"]["post"]["parameters"]} >= {"id", "X-User-Id"}
    amount = schema["components"]["schemas"]["ExpenseCreate"]["properties"]["amount"]
    assert amount["type"] == "number"


def test_unhandled_error_is_generic_500(app, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret internal detail: /var/db password=hunter2")

    monkeypatch.setattr(expense_service, "list_expenses", boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/expenses", headers={"X-API-Key": API_KEY})
    error = assert_error(response, 500, "INTERNAL_ERROR")
    assert error["details"] == []
    assert "secret" not in response.text and "Traceback" not in response.text and "RuntimeError" not in response.text


def test_validation_errors_never_echo_input(client):
    response = client.post(
        "/expenses",
        json=expense_body(description="x" * 600, currency="secret-value"),
        headers={"X-API-Key": API_KEY, "X-User-Id": "alice"},
    )
    assert_error(response, 400, "VALIDATION_ERROR")
    assert "secret-value" not in response.text and "xxxx" not in response.text


def test_app_refuses_to_start_without_api_key(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no .env file here
    with pytest.raises(ValidationError, match="api_key"):
        create_app()


def test_empty_api_key_is_rejected(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("API_KEY", "")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValidationError):
        Settings()


def test_settings_read_env_and_dotenv(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("API_KEY=from-dotenv\n")
    settings = Settings()
    assert settings.api_key.get_secret_value() == "from-dotenv"
    assert settings.database_url == "sqlite:///./data/expenses.db"
    assert "from-dotenv" not in repr(settings)  # SecretStr hides the value

    monkeypatch.setenv("API_KEY", "from-env")
    assert Settings().api_key.get_secret_value() == "from-env"


def test_database_directory_is_created(tmp_path: Path):
    db_path = tmp_path / "nested" / "dir" / "expenses.db"
    with TestClient(create_app(make_settings(db_path))) as client:
        assert client.get("/health").status_code == 200
    assert db_path.exists()
