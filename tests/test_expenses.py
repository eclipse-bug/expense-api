from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_get_delete_expense():
    created = client.post(
        "/expenses", json={"description": "Coffee", "amount": "3.50", "category": "food"}
    )
    assert created.status_code == 201
    expense = created.json()
    assert expense["description"] == "Coffee"

    fetched = client.get(f"/expenses/{expense['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == expense

    assert client.delete(f"/expenses/{expense['id']}").status_code == 204
    assert client.get(f"/expenses/{expense['id']}").status_code == 404


def test_rejects_non_positive_amount():
    response = client.post("/expenses", json={"description": "Bad", "amount": "0"})
    assert response.status_code == 422
