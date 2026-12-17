# expense-api

Expense tracking API with an approval workflow. A prototype for a fictional client: simulated environment, no external integrations.

The contract is [`docs/API.md`](docs/API.md). It defines every endpoint, field rule, error code and the behaviour of repeated requests.

**Stack:** Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2.0 (SQLite) · pydantic-settings · pytest

## Setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # then set API_KEY to a real secret
```

`API_KEY` is required: the app refuses to start without it. Settings come from environment variables or `.env` (gitignored).

| Variable | Required | Default |
|---|---|---|
| `API_KEY` | yes | — |
| `DATABASE_URL` | no | `sqlite:///./data/expenses.db` |

## Run

```bash
uvicorn app.main:app --reload
```

Interactive docs: http://127.0.0.1:8000/docs (use **Authorize** to enter the API key).

```bash
curl -s -X POST localhost:8000/expenses \
  -H "X-API-Key: $API_KEY" -H "X-User-Id: alice" -H "Idempotency-Key: trip-42" \
  -H "Content-Type: application/json" \
  -d '{"description": "Taxi", "amount": 42.50, "currency": "EUR", "expense_date": "2026-12-15"}'
```

## Workflow

```
draft ──submit──▶ submitted ──approve──▶ approved ──pay──▶ paid
                      │
                      └──reject──▶ rejected ──reopen──▶ draft
```

Any other transition gets `409 INVALID_TRANSITION`. A creator can't approve or reject their own expense (`403`). Only drafts can be edited.

## Test

```bash
pytest
pytest --cov=app --cov-branch --cov-report=term-missing   # with coverage
```

Tests use an in-memory SQLite database (fresh tables per test). The restart and real-concurrency tests use a temporary SQLite file.

## Layout

```
app/
  main.py              app factory, lifespan (creates tables), OpenAPI tweaks
  config.py            Settings (pydantic-settings)
  database.py          engine, sessions, get_db
  models.py            Expense, ExpenseHistory, IdempotencyKey
  schemas.py           request/response models and amount validation
  state_machine.py     statuses, TRANSITIONS, can_transition (pure)
  services/
    expense_service.py business rules and transactions
  routers/expenses.py  HTTP routes
  errors.py            AppError and handlers for the error format
  dependencies.py      API key check, X-User-Id, Idempotency-Key
  responses.py         JSON rendering with two-decimal amounts
docs/API.md            the specification
tests/                 one file per concern
```
