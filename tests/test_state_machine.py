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

ALLOWED = {
    (Action.SUBMIT, ExpenseStatus.DRAFT): ExpenseStatus.SUBMITTED,
    (Action.APPROVE, ExpenseStatus.SUBMITTED): ExpenseStatus.APPROVED,
    (Action.REJECT, ExpenseStatus.SUBMITTED): ExpenseStatus.REJECTED,
    (Action.PAY, ExpenseStatus.APPROVED): ExpenseStatus.PAID,
}


def test_transition_table_matches_spec():
    assert {(a, frm): to for a, (frm, to) in TRANSITIONS.items()} == ALLOWED


@pytest.mark.parametrize(("action", "status"), list(itertools.product(Action, ExpenseStatus)))
def test_every_action_status_pair(action, status):
    assert can_transition(action, status) is ((action, status) in ALLOWED)


@pytest.mark.parametrize(("pair", "to_status"), ALLOWED.items())
def test_target_status(pair, to_status):
    assert target_status(pair[0]) == to_status


def test_terminal_statuses():
    assert {s for s in ExpenseStatus if is_terminal(s)} == {ExpenseStatus.REJECTED, ExpenseStatus.PAID}


def test_module_has_no_db_or_web_imports():
    tree = ast.parse(inspect.getsource(state_machine))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")])
    }
    assert imported <= {"enum"}
