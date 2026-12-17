import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app
from app.services import expense_service
from tests.conftest import API_KEY, assert_error, create_expense, expense_body, make_settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent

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


def test_placeholder_api_key_is_rejected(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("API_KEY", "change-me")  # the value published in .env.example
    with pytest.raises(ValidationError, match="placeholder"):
        Settings()


def _import_app_main(tmp_path: Path, env_overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Import app.main the way `uvicorn app.main:app` does, in a clean process."""
    env = {k: v for k, v in os.environ.items() if k not in {"API_KEY", "DATABASE_URL"}}
    env.update(env_overrides)
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    return subprocess.run(  # noqa: S603  (fixed command, no shell)
        [sys.executable, "-c", "import app.main"],
        cwd=tmp_path,  # no .env here
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "API_KEY Field required"),
        ({"API_KEY": "change-me"}, "API_KEY is still the placeholder from .env.example"),
    ],
)
def test_startup_with_bad_config_exits_with_one_clear_line(tmp_path: Path, env, expected):
    result = _import_app_main(tmp_path, env)
    assert result.returncode == 1
    assert result.stderr.strip().startswith("Invalid configuration:")
    assert expected in result.stderr
    assert "Traceback" not in result.stderr


def test_startup_with_valid_config_succeeds(tmp_path: Path):
    result = _import_app_main(tmp_path, {"API_KEY": "a-real-secret", "DATABASE_URL": f"sqlite:///{tmp_path}/x.db"})
    assert result.returncode == 0, result.stderr


def test_in_memory_database_url_works(monkeypatch):
    # sqlite:// gives each connection its own empty database unless they share one.
    app = create_app(Settings(api_key=API_KEY, database_url="sqlite://", _env_file=None))
    with TestClient(app) as client:
        hdrs = {"X-API-Key": API_KEY, "X-User-Id": "alice"}
        created = client.post("/expenses", json=expense_body(), headers=hdrs)
        assert created.status_code == 201
        assert client.get(f"/expenses/{created.json()['id']}", headers=hdrs).status_code == 200


def test_root_redirects_to_docs(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/docs"
    assert "/" not in client.get("/openapi.json").json()["paths"]


def test_database_defaults(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("API_KEY", "a-real-secret")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    assert Settings().database_url == "sqlite:///./data/expenses.db"

    # On Vercel only /tmp is writable.
    monkeypatch.setenv("VERCEL", "1")
    assert Settings().database_url == "sqlite:////tmp/expenses.db"

    # An explicit DATABASE_URL always wins.
    monkeypatch.setenv("DATABASE_URL", "sqlite:////somewhere/else.db")
    assert Settings().database_url == "sqlite:////somewhere/else.db"
