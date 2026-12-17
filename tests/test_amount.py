"""Amount validation (docs/API.md §4): strict JSON numbers, 0 < amount <= 10000.00,
at most two decimals, stored as integer cents and rendered with two decimals."""

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Expense
from app.schemas import amount_to_cents
from tests.conftest import assert_error, create_expense, expense_body, headers


def _stored_cents(session_factory, expense_id: str) -> int:
    with session_factory() as session:
        return session.scalar(select(Expense.amount_cents).where(Expense.id == uuid.UUID(expense_id)))


def _expense_count(session_factory) -> int:
    with session_factory() as session:
        return len(session.scalars(select(Expense.id)).all())


def _post_with_raw_amount(client, raw_amount: str):
    """Send `raw_amount` as a literal JSON token, so 19.99 vs "19.99" or NaN reach the server as typed."""
    body = expense_body()
    del body["amount"]
    payload = json.dumps(body)[:-1] + f', "amount": {raw_amount}}}'
    return client.post("/expenses", content=payload, headers=headers(**{"Content-Type": "application/json"}))


# --- Boundaries ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_amount", "cents", "rendered"),
    [
        ("0.01", 1, "0.01"),  # smallest valid amount
        ("10000", 1_000_000, "10000.00"),  # largest valid amount, as an integer
        ("10000.00", 1_000_000, "10000.00"),  # largest valid amount, two decimals
        ("19.99", 1999, "19.99"),
        ("42", 4200, "42.00"),
        ("42.5", 4250, "42.50"),
        ("0.1", 10, "0.10"),
    ],
)
def test_valid_amounts(client, session_factory, raw_amount, cents, rendered):
    response = _post_with_raw_amount(client, raw_amount)
    assert response.status_code == 201, response.text
    assert f'"amount":{rendered},' in response.text  # a JSON number with exactly two decimals
    assert response.json()["amount"] == float(rendered)
    assert _stored_cents(session_factory, response.json()["id"]) == cents


@pytest.mark.parametrize(
    ("raw_amount", "issue_fragment"),
    [
        ("0", "greater than 0"),
        ("-5", "greater than 0"),
        ("-0.01", "greater than 0"),
        ("10000.01", "less than or equal to 10000"),
        ("12.345", "2 decimal places"),
        ("0.001", "2 decimal places"),
        ("1e-7", "2 decimal places"),
        # Float artefact of 0.1 + 0.2: has 17 decimal places, so it is not silently rounded to 0.30.
        ("0.30000000000000004", "2 decimal places"),
        ('"100"', "JSON number"),
        ('"42.50"', "JSON number"),
        ("true", "JSON number"),
        ("false", "JSON number"),
        ("null", "required"),
        ("NaN", "finite"),
        ("Infinity", "finite"),
        ("-Infinity", "finite"),
        ("1e400", "finite"),
        ("[]", "JSON number"),
        ("{}", "JSON number"),
    ],
)
def test_invalid_amounts(client, session_factory, raw_amount, issue_fragment):
    error = assert_error(_post_with_raw_amount(client, raw_amount), 400, "VALIDATION_ERROR")
    assert [d["field"] for d in error["details"]] == ["amount"]
    assert issue_fragment in error["details"][0]["issue"]
    assert _expense_count(session_factory) == 0


def test_missing_amount(client, session_factory):
    body = expense_body()
    del body["amount"]
    error = assert_error(client.post("/expenses", json=body, headers=headers()), 400, "VALIDATION_ERROR")
    assert error["details"] == [{"field": "amount", "issue": "Field required"}]
    assert _expense_count(session_factory) == 0


def test_19_99_is_stored_as_1999_cents_and_returned_as_19_99(client, session_factory):
    created = client.post("/expenses", json=expense_body(amount=19.99), headers=headers())
    assert created.status_code == 201
    assert _stored_cents(session_factory, created.json()["id"]) == 1999
    assert created.json()["amount"] == 19.99

    fetched = client.get(f"/expenses/{created.json()['id']}", headers=headers())
    assert fetched.json()["amount"] == 19.99
    assert '"amount":19.99,' in fetched.text


# --- Updates use the same rules -------------------------------------------------


def test_amount_rules_apply_to_updates(client, session_factory):
    expense = create_expense(client)
    for bad in ["12.345", '"5"', "0", "10000.01", "null", "true", "0.30000000000000004"]:
        response = client.patch(
            f"/expenses/{expense['id']}",
            content=f'{{"amount": {bad}}}',
            headers=headers(**{"Content-Type": "application/json"}),
        )
        error = assert_error(response, 400, "VALIDATION_ERROR")
        assert error["details"][0]["field"] == "amount"
    assert _stored_cents(session_factory, expense["id"]) == 4250

    response = client.patch(f"/expenses/{expense['id']}", json={"amount": 10000}, headers=headers())
    assert response.status_code == 200
    assert '"amount":10000.00' in response.text
    assert _stored_cents(session_factory, expense["id"]) == 1_000_000


# --- Exact cents conversion -------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "cents"),
    [(Decimal("0.01"), 1), (Decimal("42.5"), 4250), (Decimal("19.99"), 1999), (Decimal("10000.00"), 1_000_000)],
)
def test_amount_to_cents_is_exact(amount, cents):
    assert amount_to_cents(amount) == cents


@pytest.mark.parametrize(("raw", "cents"), [(4.35, 435), (1.15, 115), (8.95, 895), (0.29, 29), (9999.99, 999_999)])
def test_float_rounding_traps_are_avoided(client, session_factory, raw, cents):
    # In binary floating point 4.35 * 100 == 434.99999999999994; the stored value must still be 435.
    response = client.post("/expenses", json=expense_body(amount=raw), headers=headers())
    assert response.status_code == 201, response.text
    assert _stored_cents(session_factory, response.json()["id"]) == cents
