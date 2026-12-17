import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import create_app
from app.models import Expense
from tests.conftest import assert_error, create_expense, expense_body, headers, make_settings, move_to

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
        "id",
        "description",
        "amount",
        "currency",
        "expense_date",
        "status",
        "created_by",
        "rejection_reason",
        "created_at",
        "updated_at",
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
        assert {"field": "path.id"}.items() <= error["details"][0].items()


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
        ({"offset": 1_000_000_001}, "query.offset"),
        ({"offset": 2**63}, "query.offset"),  # would overflow SQLite's integers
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
    assert_error(
        client.patch(f"/expenses/{uuid.uuid4()}", json={"amount": 1}, headers=headers()), 404, "EXPENSE_NOT_FOUND"
    )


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


# --- Scenarios from the assignment brief ---------------------------------------
# Each test reads as one line of the brief's checklist.


def _post_action(client, expense_id, action, hdrs, **kwargs):
    return client.post(f"/expenses/{expense_id}/{action}", headers=hdrs, **kwargs)


def _expense_rows(session_factory):
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(Expense))


def test_happy_path_create_submit_approve_pay(client, owner_headers, approver_headers):
    created = client.post("/expenses", json=expense_body(), headers=owner_headers)
    assert created.status_code == 201
    expense_id = created.json()["id"]
    assert created.json()["status"] == "draft"

    assert _post_action(client, expense_id, "submit", owner_headers).json()["status"] == "submitted"
    assert _post_action(client, expense_id, "approve", approver_headers).json()["status"] == "approved"
    paid = _post_action(client, expense_id, "pay", approver_headers)
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"

    history = client.get(f"/expenses/{expense_id}/history", headers=owner_headers).json()
    # The create row comes first; then the 3 transitions, in order.
    assert history[0]["action"] == "create"
    transitions = [(h["action"], h["from_status"], h["to_status"]) for h in history[1:]]
    assert transitions == [
        ("submit", "draft", "submitted"),
        ("approve", "submitted", "approved"),
        ("pay", "approved", "paid"),
    ]
    assert [h["id"] for h in history] == sorted(h["id"] for h in history)


def test_reject_needs_reason_then_reopen_and_edit_again(client, owner_headers, approver_headers):
    expense = create_expense(client)
    _post_action(client, expense["id"], "submit", owner_headers)

    assert_error(_post_action(client, expense["id"], "reject", approver_headers), 400, "VALIDATION_ERROR")
    assert_error(_post_action(client, expense["id"], "reject", approver_headers, json={}), 400, "VALIDATION_ERROR")

    rejected = _post_action(client, expense["id"], "reject", approver_headers, json={"reason": "No receipt"})
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["rejection_reason"] == "No receipt"

    # Rejected expenses can't be edited until reopened.
    assert_error(
        client.patch(f"/expenses/{expense['id']}", json={"amount": 30}, headers=owner_headers),
        409,
        "EXPENSE_NOT_EDITABLE",
    )

    reopened = _post_action(client, expense["id"], "reopen", owner_headers)
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "draft"
    assert reopened.json()["rejection_reason"] is None

    patched = client.patch(
        f"/expenses/{expense['id']}", json={"amount": 30, "description": "With receipt"}, headers=owner_headers
    )
    assert patched.status_code == 200
    assert (patched.json()["amount"], patched.json()["description"]) == (30, "With receipt")

    # The revised expense goes through the workflow again.
    assert _post_action(client, expense["id"], "submit", owner_headers).json()["status"] == "submitted"
    history = client.get(f"/expenses/{expense['id']}/history", headers=owner_headers).json()
    assert [h["action"] for h in history] == ["create", "submit", "reject", "reopen", "update", "submit"]
    assert history[2]["reason"] == "No receipt"


def test_patch_on_submitted_is_not_editable(client, owner_headers):
    expense = move_to(client, "submitted")
    error = assert_error(
        client.patch(f"/expenses/{expense['id']}", json={"amount": 1}, headers=owner_headers),
        409,
        "EXPENSE_NOT_EDITABLE",
    )
    assert error["details"] == [{"field": "status", "issue": "cannot edit an expense in status submitted"}]


def test_approve_own_expense_is_forbidden(client, owner_headers):
    expense = move_to(client, "submitted")
    assert_error(_post_action(client, expense["id"], "approve", owner_headers), 403, "SELF_APPROVAL_FORBIDDEN")
    assert client.get(f"/expenses/{expense['id']}", headers=owner_headers).json()["status"] == "submitted"


def test_approve_twice_second_is_invalid_transition(client, approver_headers):
    expense = move_to(client, "submitted")
    assert _post_action(client, expense["id"], "approve", approver_headers).status_code == 200
    assert_error(_post_action(client, expense["id"], "approve", approver_headers), 409, "INVALID_TRANSITION")


def test_pay_submitted_expense_is_invalid_transition(client, approver_headers):
    expense = move_to(client, "submitted")
    error = assert_error(_post_action(client, expense["id"], "pay", approver_headers), 409, "INVALID_TRANSITION")
    assert error["details"] == [{"field": "status", "issue": "cannot pay from submitted"}]


def test_unknown_id_404_and_malformed_uuid_400(client, owner_headers):
    assert_error(client.get(f"/expenses/{uuid.uuid4()}", headers=owner_headers), 404, "EXPENSE_NOT_FOUND")
    error = assert_error(client.get("/expenses/not-a-uuid", headers=owner_headers), 400, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "path.id"


@pytest.mark.parametrize("api_key", [None, "wrong-key"])
def test_missing_or_wrong_api_key_401(client, owner_headers, api_key):
    hdrs = {k: v for k, v in owner_headers.items() if k != "X-API-Key"}
    if api_key is not None:
        hdrs["X-API-Key"] = api_key
    assert_error(client.get("/expenses", headers=hdrs), 401, "UNAUTHORIZED")
    assert_error(client.post("/expenses", json=expense_body(), headers=hdrs), 401, "UNAUTHORIZED")


def test_missing_user_id_on_transition_400(client, owner_headers):
    expense = create_expense(client)
    no_user = {"X-API-Key": owner_headers["X-API-Key"]}
    error = assert_error(_post_action(client, expense["id"], "submit", no_user), 400, "VALIDATION_ERROR")
    assert error["details"] == [{"field": "header.X-User-Id", "issue": "Field required"}]


def test_unknown_extra_field_400(client, owner_headers):
    error = assert_error(
        client.post("/expenses", json=expense_body(priority="high"), headers=owner_headers), 400, "VALIDATION_ERROR"
    )
    assert error["details"] == [{"field": "priority", "issue": "Extra inputs are not permitted"}]


def test_idempotency_same_key_same_body_one_row(client, session_factory, owner_headers):
    hdrs = {**owner_headers, "Idempotency-Key": "brief-1"}
    first = client.post("/expenses", json=expense_body(), headers=hdrs)
    second = client.post("/expenses", json=expense_body(), headers=hdrs)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert _expense_rows(session_factory) == 1


def test_idempotency_same_key_different_body_409(client, session_factory, owner_headers):
    hdrs = {**owner_headers, "Idempotency-Key": "brief-2"}
    client.post("/expenses", json=expense_body(), headers=hdrs)
    assert_error(client.post("/expenses", json=expense_body(amount=1), headers=hdrs), 409, "IDEMPOTENCY_KEY_REUSED")
    assert _expense_rows(session_factory) == 1


def test_every_error_kind_matches_error_response_shape(client, app, owner_headers, approver_headers):
    """One request for each error code the API can return; assert_error checks the shape."""
    draft = create_expense(client)
    submitted = move_to(client, "submitted")
    idem = {**owner_headers, "Idempotency-Key": "shape"}
    client.post("/expenses", json=expense_body(), headers=idem)

    cases = [
        (client.post("/expenses", json={}, headers=owner_headers), 400, "VALIDATION_ERROR"),
        (
            client.post("/expenses", content=b"{", headers={**owner_headers, "Content-Type": "application/json"}),
            400,
            "VALIDATION_ERROR",
        ),
        (client.get("/expenses"), 401, "UNAUTHORIZED"),
        (_post_action(client, submitted["id"], "approve", owner_headers), 403, "SELF_APPROVAL_FORBIDDEN"),
        (client.get(f"/expenses/{uuid.uuid4()}", headers=owner_headers), 404, "EXPENSE_NOT_FOUND"),
        (client.get("/no-such-route", headers=owner_headers), 404, "NOT_FOUND"),
        (client.delete(f"/expenses/{draft['id']}", headers=owner_headers), 405, "METHOD_NOT_ALLOWED"),
        (_post_action(client, draft["id"], "pay", approver_headers), 409, "INVALID_TRANSITION"),
        (
            client.patch(f"/expenses/{submitted['id']}", json={"amount": 1}, headers=owner_headers),
            409,
            "EXPENSE_NOT_EDITABLE",
        ),
        (client.post("/expenses", json=expense_body(amount=2), headers=idem), 409, "IDEMPOTENCY_KEY_REUSED"),
    ]
    for response, status_code, code in cases:
        assert_error(response, status_code, code)
