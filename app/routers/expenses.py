"""HTTP layer only: parse the request, call the service, shape the response."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import IdempotencyKeyHeader, get_user_id, verify_api_key
from app.schemas import (
    ErrorResponse,
    ExpenseCreate,
    ExpenseOut,
    ExpenseUpdate,
    HistoryOut,
    RejectRequest,
)
from app.services import expense_service
from app.state_machine import Action, ExpenseStatus

router = APIRouter(prefix="/expenses", tags=["expenses"], dependencies=[Depends(verify_api_key)])

DB = Annotated[Session, Depends(get_db)]
UserId = Annotated[str, Depends(get_user_id)]
MAX_OFFSET = 1_000_000_000
ExpenseId = Annotated[UUID, Path(alias="id", description="Expense id (UUID)")]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    descriptions = {
        400: "Validation error (VALIDATION_ERROR)",
        401: "Missing or invalid API key (UNAUTHORIZED)",
        403: "Creator cannot approve or reject their own expense (SELF_APPROVAL_FORBIDDEN)",
        404: "Expense not found (EXPENSE_NOT_FOUND)",
        409: "Conflict with the expense's current state",
    }
    return {code: {"model": ErrorResponse, "description": descriptions[code]} for code in codes}


@router.post(
    "",
    response_model=ExpenseOut,
    status_code=201,
    summary="Create an expense (draft)",
    responses={
        201: {
            "description": "Created, or replayed from an earlier request with the same "
            "Idempotency-Key (then the Idempotent-Replayed: true header is set)",
        },
        **_errors(400, 401),
        409: {
            "model": ErrorResponse,
            "description": "Idempotency-Key reused with a different body (IDEMPOTENCY_KEY_REUSED)",
        },
    },
)
def create_expense(
    payload: ExpenseCreate, db: DB, user_id: UserId, idempotency_key: IdempotencyKeyHeader = None
) -> Response:
    result = expense_service.create_expense(db, payload, user_id, idempotency_key)
    headers = {"Idempotent-Replayed": "true"} if result.replayed else None
    return Response(result.body, status_code=result.status_code, media_type="application/json", headers=headers)


@router.get(
    "",
    response_model=list[ExpenseOut],
    status_code=200,
    summary="List expenses, newest first",
    responses=_errors(400, 401),
)
def list_expenses(
    db: DB,
    status: Annotated[ExpenseStatus | None, Query(description="Filter by status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    # Upper bound keeps the value inside SQLite's 64-bit integers (larger offsets would be a 500).
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> list[ExpenseOut]:
    expenses = expense_service.list_expenses(db, status, limit, offset)
    return [ExpenseOut.model_validate(e) for e in expenses]


@router.get(
    "/{id}",
    response_model=ExpenseOut,
    status_code=200,
    summary="Get an expense",
    responses=_errors(400, 401, 404),
)
def get_expense(expense_id: ExpenseId, db: DB) -> ExpenseOut:
    return ExpenseOut.model_validate(expense_service.get_expense(db, expense_id))


@router.patch(
    "/{id}",
    response_model=ExpenseOut,
    status_code=200,
    summary="Edit a draft expense",
    responses={
        **_errors(400, 401, 404),
        409: {"model": ErrorResponse, "description": "Expense is not a draft (EXPENSE_NOT_EDITABLE)"},
    },
)
def update_expense(expense_id: ExpenseId, payload: ExpenseUpdate, db: DB, user_id: UserId) -> ExpenseOut:
    return ExpenseOut.model_validate(expense_service.update_expense(db, expense_id, payload, user_id))


_TRANSITION_ERRORS = {
    **_errors(400, 401, 404),
    409: {"model": ErrorResponse, "description": "Not allowed from the current status (INVALID_TRANSITION)"},
}


@router.post(
    "/{id}/submit",
    response_model=ExpenseOut,
    status_code=200,
    summary="Submit a draft for approval (draft → submitted)",
    responses=_TRANSITION_ERRORS,
)
def submit_expense(expense_id: ExpenseId, db: DB, user_id: UserId) -> ExpenseOut:
    return ExpenseOut.model_validate(expense_service.transition_expense(db, expense_id, Action.SUBMIT, user_id))


@router.post(
    "/{id}/approve",
    response_model=ExpenseOut,
    status_code=200,
    summary="Approve a submitted expense (submitted → approved)",
    responses={**_TRANSITION_ERRORS, **_errors(403)},
)
def approve_expense(expense_id: ExpenseId, db: DB, user_id: UserId) -> ExpenseOut:
    return ExpenseOut.model_validate(expense_service.transition_expense(db, expense_id, Action.APPROVE, user_id))


@router.post(
    "/{id}/reject",
    response_model=ExpenseOut,
    status_code=200,
    summary="Reject a submitted expense with a reason (submitted → rejected)",
    responses={**_TRANSITION_ERRORS, **_errors(403)},
)
def reject_expense(expense_id: ExpenseId, payload: RejectRequest, db: DB, user_id: UserId) -> ExpenseOut:
    expense = expense_service.transition_expense(db, expense_id, Action.REJECT, user_id, payload.reason)
    return ExpenseOut.model_validate(expense)


@router.post(
    "/{id}/pay",
    response_model=ExpenseOut,
    status_code=200,
    summary="Mark an approved expense as paid (approved → paid)",
    responses=_TRANSITION_ERRORS,
)
def pay_expense(expense_id: ExpenseId, db: DB, user_id: UserId) -> ExpenseOut:
    return ExpenseOut.model_validate(expense_service.transition_expense(db, expense_id, Action.PAY, user_id))


@router.post(
    "/{id}/reopen",
    response_model=ExpenseOut,
    status_code=200,
    summary="Reopen a rejected expense for editing (rejected → draft)",
    responses=_TRANSITION_ERRORS,
)
def reopen_expense(expense_id: ExpenseId, db: DB, user_id: UserId) -> ExpenseOut:
    return ExpenseOut.model_validate(expense_service.transition_expense(db, expense_id, Action.REOPEN, user_id))


@router.get(
    "/{id}/history",
    response_model=list[HistoryOut],
    status_code=200,
    summary="Change history, oldest first",
    responses=_errors(400, 401, 404),
)
def get_history(expense_id: ExpenseId, db: DB) -> list[HistoryOut]:
    return [HistoryOut.model_validate(h) for h in expense_service.get_history(db, expense_id)]
