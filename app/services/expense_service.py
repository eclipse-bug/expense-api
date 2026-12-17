"""Business logic for expenses. Every write runs in one transaction (session.begin()),
so a change and its history row are saved together or not at all."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CursorResult, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Expense, ExpenseHistory, HistoryAction, IdempotencyKey
from app.responses import render_json
from app.schemas import ExpenseCreate, ExpenseOut, ExpenseUpdate, amount_to_cents
from app.state_machine import (
    CREATOR_FORBIDDEN_ACTIONS,
    Action,
    ExpenseStatus,
    can_transition,
    target_status,
)


@dataclass(frozen=True)
class CreateResult:
    status_code: int
    body: str  # rendered JSON, exactly as sent to the client
    replayed: bool


def _now() -> datetime:
    return datetime.now(UTC)


def _not_found() -> AppError:
    return AppError("EXPENSE_NOT_FOUND", 404, "Expense not found")


def _invalid_transition(action: Action, current: ExpenseStatus) -> AppError:
    return AppError(
        "INVALID_TRANSITION",
        409,
        f"Cannot {action.value} an expense in status '{current.value}'",
        [{"field": "status", "issue": f"cannot {action.value} from {current.value}"}],
    )


def _not_editable(current: ExpenseStatus) -> AppError:
    return AppError(
        "EXPENSE_NOT_EDITABLE",
        409,
        "Only draft expenses can be edited",
        [{"field": "status", "issue": f"cannot edit an expense in status {current.value}"}],
    )


def _history(
    expense_id: uuid.UUID,
    action: HistoryAction,
    from_status: ExpenseStatus | None,
    to_status: ExpenseStatus,
    actor: str,
    now: datetime,
    reason: str | None = None,
) -> ExpenseHistory:
    return ExpenseHistory(
        expense_id=expense_id,
        action=action,
        from_status=from_status,
        to_status=to_status,
        actor=actor,
        reason=reason,
        created_at=now,
    )


def _request_hash(payload: ExpenseCreate, user_id: str) -> str:
    """SHA-256 of the canonical, validated request: keys sorted, compact separators,
    amount as integer cents (so 42, 42.0 and 42.00 hash the same). The acting user
    is included, so another user can't replay someone else's response."""
    canonical: dict[str, object] = payload.model_dump(mode="json", exclude={"amount"})
    canonical["amount_cents"] = amount_to_cents(payload.amount)
    canonical["user_id"] = user_id
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _replay_or_conflict(record: IdempotencyKey, request_hash: str) -> CreateResult:
    if record.request_hash != request_hash:
        raise AppError(
            "IDEMPOTENCY_KEY_REUSED",
            409,
            "This Idempotency-Key was already used with a different request",
            [{"field": "header.Idempotency-Key", "issue": "already used with a different request"}],
        )
    return CreateResult(record.response_status, record.response_body, replayed=True)


# --- Commands --------------------------------------------------------------


def create_expense(db: Session, payload: ExpenseCreate, user_id: str, idempotency_key: str | None) -> CreateResult:
    request_hash = _request_hash(payload, user_id) if idempotency_key else ""
    try:
        with db.begin():
            if idempotency_key:
                existing = db.get(IdempotencyKey, idempotency_key)
                if existing is not None:
                    return _replay_or_conflict(existing, request_hash)

            now = _now()
            expense = Expense(
                id=uuid.uuid4(),
                description=payload.description,
                amount_cents=amount_to_cents(payload.amount),
                currency=payload.currency,
                expense_date=payload.expense_date,
                status=ExpenseStatus.DRAFT,
                created_by=user_id,
                rejection_reason=None,
                created_at=now,
                updated_at=now,
            )
            db.add(expense)
            db.flush()
            db.add(_history(expense.id, HistoryAction.CREATE, None, ExpenseStatus.DRAFT, user_id, now))

            body = render_json(ExpenseOut.model_validate(expense).model_dump(mode="json")).decode()
            if idempotency_key:
                db.add(
                    IdempotencyKey(
                        key=idempotency_key,
                        request_hash=request_hash,
                        response_status=201,
                        response_body=body,
                        expense_id=expense.id,
                        created_at=now,
                    )
                )
        return CreateResult(201, body, replayed=False)
    except IntegrityError:
        # Another request stored the same key first. Our transaction was rolled back.
        if not idempotency_key:
            raise
        with db.begin():
            existing = db.get(IdempotencyKey, idempotency_key)
            if existing is None:
                raise
            return _replay_or_conflict(existing, request_hash)


def update_expense(db: Session, expense_id: uuid.UUID, payload: ExpenseUpdate, user_id: str) -> Expense:
    changes = payload.model_dump(exclude_unset=True)
    if "amount" in changes:
        changes["amount_cents"] = amount_to_cents(changes.pop("amount"))

    with db.begin():
        expense = db.get(Expense, expense_id)
        if expense is None:
            raise _not_found()
        if expense.status != ExpenseStatus.DRAFT:
            raise _not_editable(expense.status)

        now = _now()
        result: CursorResult[Any] = db.execute(  # type: ignore[assignment]
            update(Expense)
            .where(Expense.id == expense_id, Expense.status == ExpenseStatus.DRAFT)
            .values(**changes, updated_at=now)
        )
        if result.rowcount != 1:
            db.refresh(expense)
            raise _not_editable(expense.status)

        db.add(_history(expense_id, HistoryAction.UPDATE, ExpenseStatus.DRAFT, ExpenseStatus.DRAFT, user_id, now))
        db.refresh(expense)
    return expense


def transition_expense(
    db: Session, expense_id: uuid.UUID, action: Action, user_id: str, reason: str | None = None
) -> Expense:
    """Apply a workflow action. Check order: 404 -> 409 -> 403 (see docs/API.md §5.3)."""
    with db.begin():
        expense = db.get(Expense, expense_id)
        if expense is None:
            raise _not_found()
        if not can_transition(action, expense.status):
            raise _invalid_transition(action, expense.status)
        if action in CREATOR_FORBIDDEN_ACTIONS and user_id == expense.created_by:
            raise AppError(
                "SELF_APPROVAL_FORBIDDEN",
                403,
                f"You cannot {action.value} your own expense",
                [{"field": "header.X-User-Id", "issue": "must not be the expense's creator"}],
            )

        from_status = expense.status
        to_status = target_status(action)
        now = _now()
        values: dict[str, object] = {"status": to_status, "updated_at": now}
        if action is Action.REJECT:
            values["rejection_reason"] = reason
        elif action is Action.REOPEN:
            values["rejection_reason"] = None

        # Conditional update: only applies if nobody changed the status meanwhile.
        result: CursorResult[Any] = db.execute(  # type: ignore[assignment]
            update(Expense).where(Expense.id == expense_id, Expense.status == from_status).values(**values)
        )
        if result.rowcount != 1:
            db.refresh(expense)
            raise _invalid_transition(action, expense.status)

        db.add(_history(expense_id, HistoryAction(action.value), from_status, to_status, user_id, now, reason))
        db.refresh(expense)
    return expense


# --- Queries ---------------------------------------------------------------


def get_expense(db: Session, expense_id: uuid.UUID) -> Expense:
    expense = db.get(Expense, expense_id)
    if expense is None:
        raise _not_found()
    return expense


def list_expenses(db: Session, status: ExpenseStatus | None, limit: int, offset: int) -> list[Expense]:
    query = select(Expense).order_by(Expense.created_at.desc(), Expense.id.desc())
    if status is not None:
        query = query.where(Expense.status == status)
    return list(db.scalars(query.limit(limit).offset(offset)))


def get_history(db: Session, expense_id: uuid.UUID) -> list[ExpenseHistory]:
    get_expense(db, expense_id)
    query = select(ExpenseHistory).where(ExpenseHistory.expense_id == expense_id).order_by(ExpenseHistory.id)
    return list(db.scalars(query))
