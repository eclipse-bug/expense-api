import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import assert_error, create_expense, expense_body, headers, make_settings

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def test_health_is_public(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_returns_documented_shape(client):
    response = client.post("/expenses", json=expense_body(description="  Taxi  "), headers=headers())
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {
        "id", "description", "amount", "currency", "expense_date", "status",
        "created_by", "rejection_reason", "created_at", "updated_at",
    }
    assert uuid.UUID(body["id"]).version == 4
    assert body["description"] == "Taxi"  # trimmed
    assert body["amount"] == 42.5
    assert body["currency"] == "EUR"
    assert body["expense_date"] == "2026-12-15"
    assert body["status"] == "draft"
    assert body["created_by"] == "alice"
    assert body["rejection_reason"] is None
    assert TIMESTAMP.match(body["created_at"]) and body["created_at"] == body["updated_at"]


def test_get_expense(client):
    created = create_expense(client)
    response = client.get(f"/expenses/{created['id']}", headers=headers(user=None))
    assert response.status_code == 200
    assert response.json() == created


def test_get_unknown_expense(client):
    assert_error(client.get(f"/expenses/{uuid.uuid4()}", headers=headers()), 404, "EXPENSE_NOT_FOUND")


@pytest.mark.parametrize("bad_id", ["abc", "123", "6f1c2a4e-3b9d-4c1e-9a7f-2d5e8b0c1a2", "not-a-uuid-at-all"])
def test_malformed_id(client, bad_id):
    for method, path in [("GET", ""), ("PATCH", ""), ("POST", "/submit"), ("GET", "/history")]:
        response = client.request(method, f"/expenses/{bad_id}{path}", headers=headers(), json={"amount": 1})
        error = assert_error(response, 400, "VALIDATION_ERROR")
        assert {"field": "path.id"} .items() <= error["details"][0].items()


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"description": ""}, "description"),
        ({"description": "   "}, "description"),
        ({"description": "x" * 501}, "description"),
        ({"description": 5}, "description"),
        ({"currency": "eur"}, "currency"),
        ({"currency": "EURO"}, "currency"),
        ({"currency": "E1R"}, "currency"),
        ({"expense_date": "2026-13-01"}, "expense_date"),
        ({"expense_date": "15/12/2026"}, "expense_date"),
        ({"expense_date": 20261215}, "expense_date"),
        ({"expense_date": None}, "expense_date"),
        ({"unexpected": "field"}, "unexpected"),
        ({"status": "approved"}, "status"),
        ({"created_by": "mallory"}, "created_by"),
    ],
)
def test_create_validation(client, override, field):
    response = client.post("/expenses", json=expense_body(**override), headers=headers())
    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert field in [d["field"] for d in error["details"]]


def test_expense_date_cannot_be_in_future(client):
    tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
    error = assert_error(
        client.post("/expenses", json=expense_body(expense_date=tomorrow), headers=headers()), 400, "VALIDATION_ERROR"
    )
    assert error["details"] == [{"field": "expense_date", "issue": "must not be in the future"}]
    today = datetime.now(UTC).date().isoformat()
    assert client.post("/expenses", json=expense_body(expense_date=today), headers=headers()).status_code == 201


@pytest.mark.parametrize("body", [b"{bad json", b"", b"[]", b'"text"'])
def test_malformed_or_non_object_body(client, body):
    response = client.post("/expenses", content=body, headers=headers(**{"Content-Type": "application/json"}))
    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "body"


@pytest.mark.parametrize("user", [None, "", "a" * 65, "has space", "bad/char", "émile".encode()])
def test_user_id_header_required_and_validated(client, user):
    hdrs = {"X-API-Key": headers()["X-API-Key"]}
    if user is not None:
        hdrs["X-User-Id"] = user
    error = assert_error(client.post("/expenses", json=expense_body(), headers=hdrs), 400, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "header.X-User-Id"


def test_list_newest_first_with_filter_and_pagination(client):
    first = create_expense(client, description="first")
    second = create_expense(client, description="second")
    third = create_expense(client, description="third")
    client.post(f"/expenses/{second['id']}/submit", headers=headers())

    listed = client.get("/expenses", headers=headers()).json()
    assert [e["id"] for e in listed] == [third["id"], second["id"], first["id"]]

    drafts = client.get("/expenses", params={"status": "draft"}, headers=headers()).json()
    assert [e["id"] for e in drafts] == [third["id"], first["id"]]

    page = client.get("/expenses", params={"limit": 1, "offset": 1}, headers=headers()).json()
    assert [e["id"] for e in page] == [second["id"]]

    assert client.get("/expenses", params={"status": "paid"}, headers=headers()).json() == []


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"status": "archived"}, "query.status"),
        ({"limit": 0}, "query.limit"),
        ({"limit": 101}, "query.limit"),
        ({"limit": "ten"}, "query.limit"),
        ({"offset": -1}, "query.offset"),
    ],
)
def test_list_query_validation(client, params, field):
    error = assert_error(client.get("/expenses", params=params, headers=headers()), 400, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == field


def test_patch_draft(client):
    created = create_expense(client)
    response = client.patch(
        f"/expenses/{created['id']}", json={"amount": 10, "description": "Train"}, headers=headers("carol")
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["amount"], body["description"], body["currency"]) == (10, "Train", "EUR")
    assert body["updated_at"] > created["updated_at"]
    assert body["created_by"] == "alice"

    history = client.get(f"/expenses/{created['id']}/history", headers=headers()).json()
    assert [(h["action"], h["from_status"], h["to_status"], h["actor"]) for h in history] == [
        ("create", None, "draft", "alice"),
        ("update", "draft", "draft", "carol"),
    ]


@pytest.mark.parametrize("body", [{}, {"amount": None}, {"description": None}, {"status": "approved"}])
def test_patch_validation(client, body):
    created = create_expense(client)
    assert_error(client.patch(f"/expenses/{created['id']}", json=body, headers=headers()), 400, "VALIDATION_ERROR")
    assert client.get(f"/expenses/{created['id']}", headers=headers()).json() == created


def test_patch_unknown_expense(client):
    assert_error(client.patch(f"/expenses/{uuid.uuid4()}", json={"amount": 1}, headers=headers()), 404, "EXPENSE_NOT_FOUND")


def test_patch_with_same_body_applies_again(client):
    created = create_expense(client)
    for _ in range(2):
        assert client.patch(f"/expenses/{created['id']}", json={"amount": 7}, headers=headers()).status_code == 200
    actions = [h["action"] for h in client.get(f"/expenses/{created['id']}/history", headers=headers()).json()]
    assert actions == ["create", "update", "update"]


@pytest.mark.parametrize("method", ["DELETE", "PUT"])
def test_unsupported_methods(client, method):
    created = create_expense(client)
    response = client.request(method, f"/expenses/{created['id']}", headers=headers())
    assert_error(response, 405, "METHOD_NOT_ALLOWED")
    assert client.get(f"/expenses/{created['id']}", headers=headers()).status_code == 200


def test_unknown_route(client):
    assert_error(client.get("/nope", headers=headers()), 404, "NOT_FOUND")


def test_data_survives_restart(db_path):
    with TestClient(create_app(make_settings(db_path))) as first:
        created = create_expense(first)
        first.post(f"/expenses/{created['id']}/submit", headers=headers())

    with TestClient(create_app(make_settings(db_path))) as second:
        fetched = second.get(f"/expenses/{created['id']}", headers=headers()).json()
        assert fetched["status"] == "submitted"
        assert len(second.get(f"/expenses/{created['id']}/history", headers=headers()).json()) == 2
