"""The approval workflow: the pure state machine, and the same rules through the API."""

import ast
import inspect
import itertools

import pytest

from app import state_machine
from app.state_machine import (
    TRANSITIONS,
    Action,
    ExpenseStatus,
    can_transition,
    is_terminal,
    target_status,
)
from tests.conftest import APPROVER, assert_error, headers, move_to

# The complete set of allowed (action, from) -> to, as documented in docs/API.md §5.2.
ALLOWED = {
    (Action.SUBMIT, ExpenseStatus.DRAFT): ExpenseStatus.SUBMITTED,
    (Action.APPROVE, ExpenseStatus.SUBMITTED): ExpenseStatus.APPROVED,
    (Action.REJECT, ExpenseStatus.SUBMITTED): ExpenseStatus.REJECTED,
    (Action.PAY, ExpenseStatus.APPROVED): ExpenseStatus.PAID,
    (Action.REOPEN, ExpenseStatus.REJECTED): ExpenseStatus.DRAFT,
}
MATRIX = list(itertools.product(Action, ExpenseStatus))
DISALLOWED = [pair for pair in MATRIX if pair not in ALLOWED]


# --- Pure state machine -------------------------------------------------------


def test_transition_table_matches_spec():
    assert {(a, frm): to for a, (frm, to) in TRANSITIONS.items()} == ALLOWED


@pytest.mark.parametrize(("action", "status"), list(ALLOWED))
def test_allowed_transition(action, status):
    assert can_transition(action, status) is True
    assert target_status(action) == ALLOWED[(action, status)]


@pytest.mark.parametrize(("action", "status"), DISALLOWED)
def test_disallowed_transition(action, status):
    assert can_transition(action, status) is False


def test_matrix_is_complete():
    assert len(MATRIX) == len(Action) * len(ExpenseStatus) == 25
    assert len(DISALLOWED) == 20


def test_paid_is_the_only_terminal_status():
    assert is_terminal(ExpenseStatus.PAID)
    assert not any(can_transition(action, ExpenseStatus.PAID) for action in Action)
    assert {s for s in ExpenseStatus if is_terminal(s)} == {ExpenseStatus.PAID}


def test_module_has_no_db_or_web_imports():
    tree = ast.parse(inspect.getsource(state_machine))
    imported = {
        (alias.name if isinstance(node, ast.Import) else node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert imported <= {"enum"}


# --- Same matrix through the API ------------------------------------------------


def _act(client, expense_id, action):
    kwargs = {"json": {"reason": "Missing receipt"}} if action is Action.REJECT else {}
    return client.post(f"/expenses/{expense_id}/{action.value}", headers=headers(APPROVER), **kwargs)


@pytest.mark.parametrize(("action", "status"), list(ALLOWED))
def test_allowed_transition_via_api(client, action, status):
    expense = move_to(client, status.value)
    response = _act(client, expense["id"], action)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == ALLOWED[(action, status)].value


@pytest.mark.parametrize(("action", "status"), DISALLOWED)
def test_disallowed_transition_via_api(client, action, status):
    expense = move_to(client, status.value)
    history_before = client.get(f"/expenses/{expense['id']}/history", headers=headers()).json()

    error = assert_error(_act(client, expense["id"], action), 409, "INVALID_TRANSITION")
    assert error["details"] == [{"field": "status", "issue": f"cannot {action.value} from {status.value}"}]
    # Nothing changed: same expense, no new history row.
    assert client.get(f"/expenses/{expense['id']}", headers=headers()).json() == expense
    assert client.get(f"/expenses/{expense['id']}/history", headers=headers()).json() == history_before
