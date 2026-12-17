"""Deterministic versions of the races the service guards against.

The thread tests in test_transitions_api.py show the end result under real
concurrency. Here each race is staged step by step, so the fallback branches
(the conditional UPDATE matching no row, and the idempotency-key insert
colliding) are exercised every time.
"""

import uuid

from sqlalchemy import func, select

from app.errors import AppError
from app.models import Expense, ExpenseHistory, IdempotencyKey
from app.schemas import ExpenseCreate, ExpenseUpdate
from app.services import expense_service
from app.state_machine import Action, ExpenseStatus
from tests.conftest import create_expense, expense_body, move_to


def _stale_session(session_factory, expense_id):
    """A session that has already loaded the expense and still holds that copy.

    The caller must keep the returned object alive: the identity map only holds
    weak references, and a collected object would simply be re-read fresh.
    """
    session = session_factory()
    expense = expense_service.get_expense(session, expense_id)
    session.commit()  # end the read transaction; expire_on_commit=False keeps the loaded values
    return session, expense


def _count(session_factory, model):
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_transition_on_stale_status_is_rejected(client, session_factory):
    expense_id = uuid.UUID(move_to(client, "submitted")["id"])
    stale, stale_copy = _stale_session(session_factory, expense_id)
    assert stale_copy.status == ExpenseStatus.SUBMITTED

    # Meanwhile another request approves it.
    with session_factory() as other:
        expense_service.transition_expense(other, expense_id, Action.APPROVE, "bob")
    history_rows = _count(session_factory, ExpenseHistory)

    # The stale session still sees "submitted", so its own checks pass,
    # but the conditional UPDATE matches no row.
    try:
        expense_service.transition_expense(stale, expense_id, Action.REJECT, "carol", reason="late")
        raise AssertionError("expected INVALID_TRANSITION")
    except AppError as exc:
        assert exc.code == "INVALID_TRANSITION"
        assert exc.details == [{"field": "status", "issue": "cannot reject from approved"}]
    finally:
        stale.close()

    with session_factory() as check:
        assert check.get(Expense, expense_id).status == ExpenseStatus.APPROVED
    assert _count(session_factory, ExpenseHistory) == history_rows


def test_update_on_stale_draft_is_rejected(client, session_factory):
    expense_id = uuid.UUID(create_expense(client)["id"])
    stale, stale_copy = _stale_session(session_factory, expense_id)
    assert stale_copy.status == ExpenseStatus.DRAFT

    with session_factory() as other:
        expense_service.transition_expense(other, expense_id, Action.SUBMIT, "alice")

    try:
        expense_service.update_expense(stale, expense_id, ExpenseUpdate(amount=1), "alice")
        raise AssertionError("expected EXPENSE_NOT_EDITABLE")
    except AppError as exc:
        assert exc.code == "EXPENSE_NOT_EDITABLE"
    finally:
        stale.close()

    with session_factory() as check:
        assert check.get(Expense, expense_id).amount_cents == 4250


def _lookup_misses_once(session, monkeypatch):
    """Make the first IdempotencyKey lookup miss, as if the competing request
    stored the key just after this one checked."""
    real_get = session.get
    missed = {"done": False}

    def get(model, ident, *args, **kwargs):
        if model is IdempotencyKey and not missed["done"]:
            missed["done"] = True
            return None
        return real_get(model, ident, *args, **kwargs)

    monkeypatch.setattr(session, "get", get)


def test_idempotency_insert_race_replays_winner(client, session_factory, monkeypatch):
    payload = ExpenseCreate.model_validate(expense_body())
    with session_factory() as first:
        winner = expense_service.create_expense(first, payload, "alice", "race-key")

    with session_factory() as loser:
        _lookup_misses_once(loser, monkeypatch)
        result = expense_service.create_expense(loser, payload, "alice", "race-key")

    assert result.replayed is True
    assert result.body == winner.body
    assert _count(session_factory, Expense) == 1


def test_idempotency_insert_race_with_different_body_conflicts(client, session_factory, monkeypatch):
    with session_factory() as first:
        expense_service.create_expense(first, ExpenseCreate.model_validate(expense_body()), "alice", "race-key")

    with session_factory() as loser:
        _lookup_misses_once(loser, monkeypatch)
        try:
            expense_service.create_expense(
                loser, ExpenseCreate.model_validate(expense_body(amount=7)), "alice", "race-key"
            )
            raise AssertionError("expected IDEMPOTENCY_KEY_REUSED")
        except AppError as exc:
            assert exc.code == "IDEMPOTENCY_KEY_REUSED"

    assert _count(session_factory, Expense) == 1
