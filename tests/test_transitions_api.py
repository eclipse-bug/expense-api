import threading
import uuid

import pytest

from app.errors import AppError
from app.services import expense_service
from app.state_machine import Action
from tests.conftest import assert_error, create_expense, headers, move_to

STATUSES = ["draft", "submitted", "approved", "rejected", "paid"]
ALLOWED = {("submit", "draft"), ("approve", "submitted"), ("reject", "submitted"), ("pay", "approved")}


def _act(client, expense_id, action, user="bob", reason="Missing receipt"):
    kwargs = {"json": {"reason": reason}} if action == "reject" else {}
    return client.post(f"/expenses/{expense_id}/{action}", headers=headers(user), **kwargs)


def _history(client, expense_id):
    return client.get(f"/expenses/{expense_id}/history", headers=headers()).json()


def test_full_happy_path_records_history(client):
    expense = create_expense(client, user="alice")
    assert _act(client, expense["id"], "submit", user="alice").json()["status"] == "submitted"
    assert _act(client, expense["id"], "approve", user="bob").json()["status"] == "approved"
    paid = _act(client, expense["id"], "pay", user="finance").json()
    assert paid["status"] == "paid"
    assert paid["rejection_reason"] is None

    history = _history(client, expense["id"])
    assert [(h["action"], h["from_status"], h["to_status"], h["actor"]) for h in history] == [
        ("create", None, "draft", "alice"),
        ("submit", "draft", "submitted", "alice"),
        ("approve", "submitted", "approved", "bob"),
        ("pay", "approved", "paid", "finance"),
    ]
    assert [h["id"] for h in history] == sorted(h["id"] for h in history)
    assert history[-1]["created_at"] == paid["updated_at"]


def test_reject_sets_reason(client):
    expense = move_to(client, "submitted")
    response = _act(client, expense["id"], "reject", reason="  No receipt attached  ")
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["rejection_reason"] == "No receipt attached"
    assert _history(client, expense["id"])[-1]["reason"] == "No receipt attached"


@pytest.mark.parametrize("body", [None, {}, {"reason": ""}, {"reason": "  "}, {"reason": "x" * 501}, {"reason": 1}, {"reason": "ok", "extra": 1}])
def test_reject_requires_valid_reason(client, body):
    expense = move_to(client, "submitted")
    kwargs = {} if body is None else {"json": body}
    response = client.post(f"/expenses/{expense['id']}/reject", headers=headers("bob"), **kwargs)
    assert_error(response, 400, "VALIDATION_ERROR")
    assert client.get(f"/expenses/{expense['id']}", headers=headers()).json()["status"] == "submitted"


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("action", ["submit", "approve", "reject", "pay"])
def test_every_action_from_every_status(client, action, status):
    expense = move_to(client, status)
    before = _history(client, expense["id"])
    response = _act(client, expense["id"], action, user="bob")

    if (action, status) in ALLOWED:
        assert response.status_code == 200, response.text
    else:
        error = assert_error(response, 409, "INVALID_TRANSITION")
        assert error["details"] == [{"field": "status", "issue": f"cannot {action} from {status}"}]
        # Nothing changed.
        assert client.get(f"/expenses/{expense['id']}", headers=headers()).json() == expense
        assert _history(client, expense["id"]) == before


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_creator_cannot_decide_own_expense(client, action):
    expense = move_to(client, "submitted", creator="alice")
    assert_error(_act(client, expense["id"], action, user="alice"), 403, "SELF_APPROVAL_FORBIDDEN")
    assert client.get(f"/expenses/{expense['id']}", headers=headers()).json()["status"] == "submitted"
    assert _act(client, expense["id"], action, user="bob").status_code == 200


def test_creator_may_submit_and_pay(client):
    expense = create_expense(client, user="alice")
    assert _act(client, expense["id"], "submit", user="alice").status_code == 200
    assert _act(client, expense["id"], "approve", user="bob").status_code == 200
    assert _act(client, expense["id"], "pay", user="alice").status_code == 200


def test_repeated_transition_is_rejected_and_changes_nothing(client):
    expense = move_to(client, "submitted")
    first = _act(client, expense["id"], "approve")
    assert first.status_code == 200
    history = _history(client, expense["id"])

    second = _act(client, expense["id"], "approve")
    assert_error(second, 409, "INVALID_TRANSITION")
    assert client.get(f"/expenses/{expense['id']}", headers=headers()).json() == first.json()
    assert _history(client, expense["id"]) == history


def test_check_order(client):
    # 404 before anything about the transition.
    assert_error(_act(client, uuid.uuid4(), "approve", user="alice"), 404, "EXPENSE_NOT_FOUND")
    # 409 (wrong status) before 403 (self-approval): the creator approving a draft.
    draft = create_expense(client, user="alice")
    assert_error(_act(client, draft["id"], "approve", user="alice"), 409, "INVALID_TRANSITION")
    # 400 before 404: missing X-User-Id on an unknown id.
    response = client.post(f"/expenses/{uuid.uuid4()}/submit", headers=headers(user=None))
    assert_error(response, 400, "VALIDATION_ERROR")


def test_transitions_require_user_id(client):
    expense = create_expense(client)
    for action in ["submit", "approve", "pay"]:
        response = client.post(f"/expenses/{expense['id']}/{action}", headers=headers(user=None))
        error = assert_error(response, 400, "VALIDATION_ERROR")
        assert error["details"][0]["field"] == "header.X-User-Id"


def test_body_on_bodiless_transition_is_ignored(client):
    expense = create_expense(client)
    response = client.post(f"/expenses/{expense['id']}/submit", json={"anything": 1}, headers=headers())
    assert response.status_code == 200


def test_patch_rejected_once_not_draft(client):
    for status in ["submitted", "approved", "rejected", "paid"]:
        expense = move_to(client, status)
        response = client.patch(f"/expenses/{expense['id']}", json={"amount": 1}, headers=headers())
        assert_error(response, 409, "EXPENSE_NOT_EDITABLE")
        assert client.get(f"/expenses/{expense['id']}", headers=headers()).json() == expense


def test_concurrent_approvals_exactly_one_wins(client, app):
    expense = move_to(client, "submitted")
    expense_id = uuid.UUID(expense["id"])
    outcomes: list[str] = []
    lock = threading.Lock()
    start = threading.Barrier(8)

    def approve(n: int) -> None:
        start.wait()
        with app.state.SessionLocal() as session:
            try:
                expense_service.transition_expense(session, expense_id, Action.APPROVE, f"approver{n}")
                result = "ok"
            except AppError as exc:
                result = exc.code
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=approve, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["INVALID_TRANSITION"] * 7 + ["ok"]
    actions = [h["action"] for h in _history(client, expense["id"])]
    assert actions == ["create", "submit", "approve"]


def test_concurrent_approve_and_reject_exactly_one_wins(client, app):
    expense = move_to(client, "submitted")
    expense_id = uuid.UUID(expense["id"])
    outcomes: dict[str, str] = {}
    start = threading.Barrier(2)

    def run(action: Action) -> None:
        start.wait()
        with app.state.SessionLocal() as session:
            try:
                expense_service.transition_expense(session, expense_id, action, "bob", reason="no")
                outcomes[action.value] = "ok"
            except AppError as exc:
                outcomes[action.value] = exc.code

    threads = [threading.Thread(target=run, args=(a,)) for a in (Action.APPROVE, Action.REJECT)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes.values()) == ["INVALID_TRANSITION", "ok"]
    final = client.get(f"/expenses/{expense['id']}", headers=headers()).json()["status"]
    winner = next(a for a, r in outcomes.items() if r == "ok")
    assert final == {"approve": "approved", "reject": "rejected"}[winner]
    assert len(_history(client, expense["id"])) == 3
