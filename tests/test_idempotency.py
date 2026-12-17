import json

import pytest

from tests.conftest import assert_error, expense_body, headers


def _post(client, body, key="key-1", raw: bytes | None = None):
    hdrs = headers(**({"Idempotency-Key": key} if key is not None else {}))
    if raw is not None:
        return client.post("/expenses", content=raw, headers={**hdrs, "Content-Type": "application/json"})
    return client.post("/expenses", json=body, headers=hdrs)


def _count(client):
    return len(client.get("/expenses", headers=headers()).json())


def test_same_key_same_body_replays(client):
    first = _post(client, expense_body())
    assert first.status_code == 201
    assert "Idempotent-Replayed" not in first.headers

    second = _post(client, expense_body())
    assert second.status_code == 201
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.content == first.content
    assert _count(client) == 1
    history = client.get(f"/expenses/{first.json()['id']}/history", headers=headers()).json()
    assert len(history) == 1


def test_same_key_different_body_conflicts(client):
    _post(client, expense_body())
    error = assert_error(_post(client, expense_body(amount=99)), 409, "IDEMPOTENCY_KEY_REUSED")
    assert error["details"] == [{"field": "header.Idempotency-Key", "issue": "already used with a different request"}]
    assert _count(client) == 1


def test_key_order_whitespace_and_number_form_do_not_matter(client):
    body = expense_body(amount=42)
    first = _post(client, body)
    reordered = json.dumps(dict(reversed(list(body.items()))), indent=2).replace('"amount": 42', '"amount": 42.00')
    second = _post(client, None, raw=reordered.encode())
    assert second.status_code == 201
    assert second.headers.get("Idempotent-Replayed") == "true"
    assert second.json()["id"] == first.json()["id"]


def test_failed_validation_stores_nothing_for_key(client):
    assert_error(_post(client, expense_body(amount=0)), 400, "VALIDATION_ERROR")
    retry = _post(client, expense_body())
    assert retry.status_code == 201
    assert "Idempotent-Replayed" not in retry.headers


def test_replay_returns_original_response_even_after_changes(client):
    first = _post(client, expense_body())
    expense_id = first.json()["id"]
    client.post(f"/expenses/{expense_id}/submit", headers=headers())

    replay = _post(client, expense_body())
    assert replay.json()["status"] == "draft"
    assert client.get(f"/expenses/{expense_id}", headers=headers()).json()["status"] == "submitted"


def test_without_key_each_post_creates(client):
    _post(client, expense_body(), key=None)
    _post(client, expense_body(), key=None)
    assert _count(client) == 2


def test_different_keys_create_separately(client):
    a = _post(client, expense_body(), key="a")
    b = _post(client, expense_body(), key="b")
    assert a.json()["id"] != b.json()["id"]
    assert _count(client) == 2


def test_same_key_from_another_user_conflicts(client):
    # The acting user is part of the request fingerprint: bob can't replay alice's response.
    _post(client, expense_body())
    hdrs = headers(user="bob", **{"Idempotency-Key": "key-1"})
    assert_error(client.post("/expenses", json=expense_body(), headers=hdrs), 409, "IDEMPOTENCY_KEY_REUSED")
    assert _count(client) == 1


@pytest.mark.parametrize("key", ["", "has space", "x" * 256, "tab\tkey"])
def test_invalid_key_header(client, key):
    error = assert_error(_post(client, expense_body(), key=key), 400, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "header.Idempotency-Key"
    assert _count(client) == 0


def test_max_length_key_accepted(client):
    assert _post(client, expense_body(), key="k" * 255).status_code == 201
