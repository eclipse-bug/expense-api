# expense-api

[![CI](https://github.com/eclipse-bug/expense-api/actions/workflows/ci.yml/badge.svg)](https://github.com/eclipse-bug/expense-api/actions/workflows/ci.yml)

An expense-tracking API with an approval workflow: employees create and submit expenses, approvers approve or reject them, and approved expenses are marked as paid.

It is a prototype for a fictional client. The environment is simulated: no real identity provider, payment system or other external integration.

- **Contract:** [`docs/API.md`](docs/API.md) defines every endpoint, field rule, error code and the behaviour of repeated requests.
- **Design notes:** [`IMPLEMENTATION_NOTES.md`](IMPLEMENTATION_NOTES.md) explains the main decisions and the limitations.

## Stack

| | |
|---|---|
| Language | Python 3.12 |
| Web framework | FastAPI, served by uvicorn |
| Validation and schemas | Pydantic v2 |
| Persistence | SQLAlchemy 2.0 with SQLite |
| Configuration | pydantic-settings (environment variables or `.env`) |
| Tests | pytest, FastAPI TestClient, pytest-cov |

## Setup

Requires **Python 3.12 or later**. On macOS the system `python3` is often 3.9, so check with `python3.12 --version` first. If it's missing, install it with `brew install python@3.12` or from python.org.

```bash
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste the output as API_KEY in .env
uvicorn app.main:app --reload
```

| Variable | Required | Default |
|---|---|---|
| `API_KEY` | yes | — |
| `DATABASE_URL` | no | `sqlite:///./data/expenses.db` (on Vercel: `sqlite:////tmp/expenses.db`) |

`API_KEY` has no default. The app refuses to start without it, and also refuses the `change-me` placeholder from `.env.example`. In either case it exits with a one-line message saying what to fix. `.env` is gitignored, so only `.env.example` is in the repository.

The database file and its `data/` directory are created on first start.

## Deploying to Vercel

Vercel detects the FastAPI app automatically. Before the first deploy, set the key in **Project → Settings → Environment Variables**:

| Name | Value |
|---|---|
| `API_KEY` | a secret (generate one with the command above) |

Without it, the function fails to start (`500 FUNCTION_INVOCATION_FAILED`). After adding or changing a variable, redeploy so the new value takes effect.

Vercel's code directory is read-only, so on Vercel the database defaults to `/tmp`. That storage is temporary and separate for each server instance: data can disappear after a period of inactivity and isn't shared between instances. That's fine for a demo. For real persistence, use a hosted database and set `DATABASE_URL`.

The deployed root URL redirects to the Swagger UI at `/docs`.

## API docs

With the server running, open **Swagger UI at [http://localhost:8000/docs](http://localhost:8000/docs)**. Click **Authorize** and enter the API key to try requests from the browser. The raw schema is at `/openapi.json`.

## Running tests

```bash
pytest
pytest --cov=app --cov-branch --cov-report=term-missing   # with coverage
```

Each test gets a fresh in-memory SQLite database. The restart and concurrency tests use a temporary SQLite file instead, so they exercise a real database file.

Lint and type checks:

```bash
ruff check app tests && ruff format --check app tests
mypy
```

[CI](.github/workflows/ci.yml) runs all of these on every push and pull request: lint, types, tests with a 90% coverage floor, and `scripts/demo.sh` against a live server.

## Approval workflow

```mermaid
stateDiagram-v2
    [*] --> draft: create
    draft --> draft: edit (PATCH)
    draft --> submitted: submit
    submitted --> approved: approve
    submitted --> rejected: reject (reason required)
    rejected --> draft: reopen
    approved --> paid: pay
    paid --> [*]
```

- Any transition not shown here returns `409 INVALID_TRANSITION`.
- The creator of an expense can't approve or reject it: `403 SELF_APPROVAL_FORBIDDEN`.
- Only drafts can be edited. Editing anything else returns `409 EXPENSE_NOT_EDITABLE`.
- `paid` is final.
- Every change is recorded in the expense's history.

## Endpoints

All routes except `/health`, `/docs` and `/openapi.json` require the `X-API-Key` header. `X-User-Id` identifies the acting user (simulated).

| Method | Path | Purpose | Success | `X-User-Id` |
|---|---|---|---|---|
| `GET` | `/health` | Liveness check (public) | `200` | — |
| `POST` | `/expenses` | Create a draft. Optional `Idempotency-Key` | `201` | required |
| `GET` | `/expenses` | List, newest first. `?status=`, `?limit=` (1–100), `?offset=` (0–10⁹) | `200` | — |
| `GET` | `/expenses/{id}` | Get one expense | `200` | — |
| `PATCH` | `/expenses/{id}` | Edit a draft | `200` | required |
| `POST` | `/expenses/{id}/submit` | draft → submitted | `200` | required |
| `POST` | `/expenses/{id}/approve` | submitted → approved | `200` | required, not the creator |
| `POST` | `/expenses/{id}/reject` | submitted → rejected. Body `{"reason": "..."}` | `200` | required, not the creator |
| `POST` | `/expenses/{id}/pay` | approved → paid | `200` | required |
| `POST` | `/expenses/{id}/reopen` | rejected → draft | `200` | required |
| `GET` | `/expenses/{id}/history` | Change history, oldest first | `200` | — |

Every error has the same shape:

```json
{"error": {"code": "INVALID_TRANSITION", "message": "...", "details": [{"field": "status", "issue": "..."}]}}
```

## Examples

The responses below are real output, with bodies shortened to the relevant fields. To run all of them in one go, start the server and run:

```bash
export API_KEY=...        # the value from your .env
./scripts/demo.sh
```

### Create an expense

```bash
curl -s -X POST http://localhost:8000/expenses \
  -H "X-API-Key: $API_KEY" -H "X-User-Id: alice" -H "Content-Type: application/json" \
  -d '{"description": "Taxi to client office", "amount": 42.50, "currency": "EUR", "expense_date": "2026-12-15"}'
```

`201 Created`:

```json
{"id": "8d15e5f3-5670-4c71-9d66-b2b755d42420", "description": "Taxi to client office", "amount": 42.50,
 "currency": "EUR", "expense_date": "2026-12-15", "status": "draft", "created_by": "alice", "rejection_reason": null,
 "created_at": "2026-12-17T18:11:25.173585Z", "updated_at": "2026-12-17T18:11:25.173585Z"}
```

### Submit it

```bash
ID=8d15e5f3-5670-4c71-9d66-b2b755d42420
curl -s -X POST http://localhost:8000/expenses/$ID/submit -H "X-API-Key: $API_KEY" -H "X-User-Id: alice"
```

`200 OK`, `"status": "submitted"`.

### Approve it (as someone other than the creator)

```bash
curl -s -X POST http://localhost:8000/expenses/$ID/approve -H "X-API-Key: $API_KEY" -H "X-User-Id: bob"
```

`200 OK`, `"status": "approved"`. The same call with `X-User-Id: alice` would return `403 SELF_APPROVAL_FORBIDDEN`.

### Validation error

Three decimal places, a lowercase currency and an unknown field:

```bash
curl -s -X POST http://localhost:8000/expenses \
  -H "X-API-Key: $API_KEY" -H "X-User-Id: alice" -H "Content-Type: application/json" \
  -d '{"description": "Lunch", "amount": 12.345, "currency": "eur", "expense_date": "2026-12-15", "tip": 2}'
```

`400 Bad Request`, with every problem listed:

```json
{"error": {"code": "VALIDATION_ERROR", "message": "Request validation failed", "details": [
  {"field": "amount", "issue": "Decimal input should have no more than 2 decimal places"},
  {"field": "currency", "issue": "String should match pattern '^[A-Z]{3}$'"},
  {"field": "tip", "issue": "Extra inputs are not permitted"}]}}
```

### Invalid transition

Approving the already approved expense again:

```bash
curl -s -X POST http://localhost:8000/expenses/$ID/approve -H "X-API-Key: $API_KEY" -H "X-User-Id: bob"
```

`409 Conflict`. Nothing changes:

```json
{"error": {"code": "INVALID_TRANSITION", "message": "Cannot approve an expense in status 'approved'",
  "details": [{"field": "status", "issue": "cannot approve from approved"}]}}
```

### Idempotent retry

Send the same create twice with one `Idempotency-Key`, as a client would after a timeout:

```bash
for attempt in 1 2; do
  curl -s -i -X POST http://localhost:8000/expenses \
    -H "X-API-Key: $API_KEY" -H "X-User-Id: alice" -H "Idempotency-Key: trip-2026-12-15-taxi" \
    -H "Content-Type: application/json" \
    -d '{"description": "Taxi to client office", "amount": 42.50, "currency": "EUR", "expense_date": "2026-12-15"}'
done
```

Both calls return `201` with the same `id`. The second has the header `Idempotent-Replayed: true` and creates nothing. Reusing the key with a different body returns `409 IDEMPOTENCY_KEY_REUSED`.

## Project layout

```
app/
  main.py               app factory, lifespan (creates tables), error handlers, OpenAPI tweaks
  config.py             Settings (pydantic-settings)
  database.py           engine, sessions, get_db
  models.py             Expense, ExpenseHistory, IdempotencyKey
  schemas.py            request/response models, amount validation
  state_machine.py      statuses, TRANSITIONS, can_transition (pure Python)
  services/
    expense_service.py  business rules and transactions
  routers/expenses.py   HTTP routes
  errors.py             AppError and the handlers for the error format
  dependencies.py       API key check, X-User-Id, Idempotency-Key
  responses.py          JSON rendering with two-decimal amounts
docs/API.md             the specification
scripts/demo.sh         runs the examples above against a local server
tests/                  pytest suite
pyproject.toml          Python version and tool settings (pytest, coverage, ruff, mypy)
.github/workflows/      CI
```
