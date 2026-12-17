import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Expense
from app.schemas import amount_to_cents
from tests.conftest import assert_error, create_expense, expense_body, headers


def _stored_cents(app, expense_id: str) -> int:
    with app.state.SessionLocal() as session:
        return session.scalar(select(Expense.amount_cents).where(Expense.id == uuid.UUID(expense_id)))


def _post_with_raw_amount(client, raw_amount: str):
    """Send `raw_amount` as a literal JSON token, so 42.50 vs 42.5 or NaN reach the server as typed."""
    body = expense_body()
    del body["amount"]
    payload = json.dumps(body)[:-1] + f', "amount": {raw_amount}}}'
    return client.post("/expenses", content=payload, headers=headers(**{"Content-Type": "application/json"}))


@pytest.mark.parametrize(
    ("raw_amount", "cents", "rendered"),
    [
        ("42", 4200, "42.00"),
        ("42.5", 4250, "42.50"),
        ("42.50", 4250, "42.50"),
        ("0.01", 1, "0.01"),
        ("0.1", 10, "0.10"),
        ("19.99", 1999, "19.99"),
        ("10000", 1_000_000, "10000.00"),
        ("10000.00", 1_000_000, "10000.00"),
    ],
)
def test_accepted_amounts(client, app, raw_amount, cents, rendered):
    response = _post_with_raw_amount(client, raw_amount)
    assert response.status_code == 201, response.text
    assert f'"amount":{rendered},' in response.text  # a number, exactly two decimals
    assert response.json()["amount"] == float(rendered)
    assert _stored_cents(app, response.json()["id"]) == cents


@pytest.mark.parametrize(
    ("raw_amount", "issue_fragment"),
    [
        ("0", "greater than 0"),
        ("-5", "greater than 0"),
        ("-0.01", "greater than 0"),
        ("10000.01", "less than or equal to 10000"),
        ("1e400", "finite"),
        ("12.345", "2 decimal places"),
        ("0.001", "2 decimal places"),
        ("1e-7", "2 decimal places"),
        ('"42.50"', "JSON number"),
        ('"abc"', "JSON number"),
        ("true", "JSON number"),
        ("false", "JSON number"),
        ("null", "required"),
        ("NaN", "finite"),
        ("Infinity", "finite"),
        ("-Infinity", "finite"),
        ("[]", "JSON number"),
        ("{}", "JSON number"),
    ],
)
def test_rejected_amounts(client, raw_amount, issue_fragment):
    error = assert_error(_post_with_raw_amount(client, raw_amount), 400, "VALIDATION_ERROR")
    assert [d["field"] for d in error["details"]] == ["amount"]
    assert issue_fragment in error["details"][0]["issue"]
    # Nothing was stored.
    assert client.get("/expenses", headers=headers()).json() == []


def test_missing_amount(client):
    body = expense_body()
    del body["amount"]
    error = assert_error(client.post("/expenses", json=body, headers=headers()), 400, "VALIDATION_ERROR")
    assert error["details"] == [{"field": "amount", "issue": "Field required"}]


def test_amount_rules_apply_to_updates(client):
    expense = create_expense(client)
    for bad in ["12.345", '"5"', "0", "10000.01", "null", "true"]:
        response = client.patch(
            f"/expenses/{expense['id']}",
            content=f'{{"amount": {bad}}}',
            headers=headers(**{"Content-Type": "application/json"}),
        )
        error = assert_error(response, 400, "VALIDATION_ERROR")
        assert error["details"][0]["field"] == "amount"

    response = client.patch(f"/expenses/{expense['id']}", json={"amount": 10000}, headers=headers())
    assert response.status_code == 200
    assert '"amount":10000.00' in response.text


@pytest.mark.parametrize(
    ("amount", "cents"),
    [(Decimal("0.01"), 1), (Decimal("42.5"), 4250), (Decimal("19.99"), 1999), (Decimal("10000.00"), 1_000_000)],
)
def test_amount_to_cents_is_exact(amount, cents):
    assert amount_to_cents(amount) == cents


def test_float_rounding_traps_are_avoided(client, app):
    # 0.1 + 0.2 style values: binary floats like 4.35 * 100 = 434.99999... must still be 435 cents.
    for raw, cents in [(4.35, 435), (1.15, 115), (8.95, 895), (0.29, 29), (9999.99, 999_999)]:
        response = client.post("/expenses", json=expense_body(amount=raw), headers=headers())
        assert response.status_code == 201, response.text
        assert _stored_cents(app, response.json()["id"]) == cents
