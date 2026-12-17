"""Expense approval workflow. Pure data and functions: no database or web imports."""

from enum import StrEnum


class ExpenseStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    PAID = "paid"


class Action(StrEnum):
    SUBMIT = "submit"
    APPROVE = "approve"
    REJECT = "reject"
    PAY = "pay"
    REOPEN = "reopen"


# Every allowed transition: action -> (from_status, to_status).
# Anything not listed here is forbidden.
TRANSITIONS: dict[Action, tuple[ExpenseStatus, ExpenseStatus]] = {
    Action.SUBMIT: (ExpenseStatus.DRAFT, ExpenseStatus.SUBMITTED),
    Action.APPROVE: (ExpenseStatus.SUBMITTED, ExpenseStatus.APPROVED),
    Action.REJECT: (ExpenseStatus.SUBMITTED, ExpenseStatus.REJECTED),
    Action.PAY: (ExpenseStatus.APPROVED, ExpenseStatus.PAID),
    Action.REOPEN: (ExpenseStatus.REJECTED, ExpenseStatus.DRAFT),
}

# Actions the expense's creator may not perform on their own expense.
CREATOR_FORBIDDEN_ACTIONS: frozenset[Action] = frozenset({Action.APPROVE, Action.REJECT})


def can_transition(action: Action, current: ExpenseStatus) -> bool:
    """True if `action` is allowed when the expense is in status `current`."""
    from_status, _ = TRANSITIONS[action]
    return current == from_status


def target_status(action: Action) -> ExpenseStatus:
    return TRANSITIONS[action][1]


def is_terminal(status: ExpenseStatus) -> bool:
    return all(from_status != status for from_status, _ in TRANSITIONS.values())
