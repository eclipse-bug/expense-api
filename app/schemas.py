import math
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    WithJsonSchema,
    field_serializer,
    model_validator,
)

from app.models import HistoryAction
from app.state_machine import ExpenseStatus

MAX_AMOUNT = 10000


# --- Field types -----------------------------------------------------------


def _strict_amount(value: Any) -> Any:
    """Accept only finite JSON numbers. Runs before Decimal validation.

    Floats are converted through their shortest repr (42.5 -> "42.5"), so the
    Decimal holds exactly the digits that were sent, never a binary
    approximation like 42.49999999...
    """
    if value is None:
        raise ValueError("is required")
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("must be a JSON number")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return Decimal(repr(value))
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError("must be a finite number")
    return value


def _date_string(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("must be a date string in YYYY-MM-DD format")
    return value


def _not_in_future(value: date) -> date:
    if value > datetime.now(UTC).date():
        raise ValueError("must not be in the future")
    return value


Amount = Annotated[
    Decimal,
    BeforeValidator(_strict_amount),
    Field(gt=0, le=MAX_AMOUNT, decimal_places=2),  # int bounds keep error messages readable
    WithJsonSchema(
        {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 10000,
            "multipleOf": 0.01,
            "description": "Amount in major units: greater than 0, at most 10000.00, "
            "at most 2 decimal places. Must be a JSON number (strings are rejected).",
            "examples": [42.5],
        }
    ),
]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
ExpenseDate = Annotated[
    date,
    BeforeValidator(_date_string),
    AfterValidator(_not_in_future),
    WithJsonSchema({"type": "string", "format": "date", "examples": ["2026-12-15"]}),
]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def amount_to_cents(amount: Decimal) -> int:
    """Exact conversion; `amount` has already been validated to <= 2 decimal places."""
    return int((amount * 100).to_integral_exact())


# --- Requests --------------------------------------------------------------


class ExpenseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Description
    amount: Amount
    currency: Currency
    expense_date: ExpenseDate


class ExpenseUpdate(BaseModel):
    """Partial update. Absent fields are left unchanged; explicit nulls are rejected
    because the field types don't accept None (defaults are not validated)."""

    model_config = ConfigDict(extra="forbid")

    description: Description = None  # type: ignore[assignment]
    amount: Amount = None  # type: ignore[assignment]
    currency: Currency = None  # type: ignore[assignment]
    expense_date: ExpenseDate = None  # type: ignore[assignment]

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "ExpenseUpdate":
        if not self.model_fields_set:
            raise ValueError("at least one field must be provided")
        return self


class RejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason


# --- Responses -------------------------------------------------------------


class ExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    description: str
    amount: Decimal = Field(description="Always rendered with exactly two decimals, e.g. 42.50")
    currency: str
    expense_date: date
    status: ExpenseStatus
    created_by: str
    rejection_reason: str | None
    created_at: datetime
    updated_at: datetime

    @field_serializer("amount")
    def _amount_as_number(self, value: Decimal) -> float:
        # Emitted as a JSON number; app.responses renders it with two decimals.
        return float(value)


class HistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    expense_id: UUID
    action: HistoryAction
    from_status: ExpenseStatus | None
    to_status: ExpenseStatus
    actor: str
    reason: str | None
    created_at: datetime


class HealthOut(BaseModel):
    status: str = "ok"


class ErrorDetail(BaseModel):
    field: str
    issue: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] = []


class ErrorResponse(BaseModel):
    error: ErrorBody
