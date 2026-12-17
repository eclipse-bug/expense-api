# Implementation notes

## Approach

I wrote the contract first. [`docs/API.md`](docs/API.md) fixes every endpoint, field rule, error code, check order and the behaviour of repeated requests before any code existed. The implementation and the tests were then written against that document. When implementing exposed an open question, I updated the spec rather than letting the code silently decide. Two examples: whether the idempotency fingerprint includes the acting user, and adding the `reopen` transition.

The code is layered so each rule has exactly one home:

| Layer | Responsibility |
|---|---|
| `routers/` | HTTP only: parse the request, call the service, shape the response |
| `services/expense_service.py` | Business rules and transaction boundaries |
| `state_machine.py` | Which status changes exist (pure data) |
| `schemas.py` | Input and output contracts, including amount validation |
| `models.py` | Persistence |
| `errors.py` | One error format for every failure |

## Money: `Decimal` in, integer cents stored

Binary floating point can't represent most decimal amounts exactly: `4.35 * 100` is `434.99999999999994`. Rounding that silently is how money bugs happen. So:

- **Input** must be a JSON number. Strings, booleans, `null`, `NaN` and `Infinity` are rejected. A strict "before" validator converts a float through its shortest representation (`repr(42.5)` → `"42.5"`) into a `Decimal`. The `Decimal` therefore holds exactly the digits the client sent.
- **Rules** run on that `Decimal`: greater than 0, at most 10,000.00, at most two decimal places. `0.30000000000000004` is rejected rather than rounded to `0.30`.
- **Storage** is an integer column, `amount_cents`, with a database `CHECK` constraint on the same range. Integers are exact, sort and sum correctly, and behave the same in every database.
- **Output** is a JSON number with exactly two decimals (`42.50`). FastAPI converts responses to plain JSON types before rendering, so a small response class formats the money fields. A string would have been simpler to produce but less natural for clients.

## A pure state-machine module

`state_machine.py` is a dictionary, `action → (from_status, to_status)`, plus `can_transition()`. It has no database or web imports, and a test enforces that. This gives three things:

- **Reviewable.** The entire workflow fits on one screen, so it can be checked against the spec at a glance.
- **Testable exhaustively.** All 25 action × status pairs are tested, both directly and through the API. Every disallowed pair must return `409` and change nothing.
- **Closed by default.** A transition that isn't in the table is forbidden. Adding `reopen` was a one-line change to the table, plus a route.

Rules that need context stay in the service: the self-approval check needs the creator, and edits are only allowed on drafts. The service applies them in a documented order: 404, then 409, then 403.

## Idempotency

`POST /expenses` accepts an optional `Idempotency-Key`. The server stores the key, a SHA-256 fingerprint of the request and the exact response bytes.

- **Fingerprint.** It covers the validated body in canonical form (sorted keys, amount as integer cents) plus `X-User-Id`. Formatting, key order and `42` vs `42.00` don't matter. Including the user stops one user from replaying another user's response.
- **Same key, same request.** Returns the stored `201` response unchanged, with `Idempotent-Replayed: true`. Nothing new is written.
- **Same key, different request.** Returns `409 IDEMPOTENCY_KEY_REUSED`.
- **Requests that fail validation** store nothing, so a corrected retry with the same key works.
- **Races.** The key is the table's primary key and is inserted in the same transaction as the expense. When two requests race, the loser's insert fails, its transaction rolls back, and it then replays the winner's response or returns `409`.

Transitions don't need keys. Repeating one, for example a second approve, finds the expense already in the target status and returns `409 INVALID_TRANSITION` without changing anything. That behaviour is documented.

## Transactions and the audit log

Every write runs inside `session.begin()`. The status change and its history row commit together or not at all. `expense_history` is append-only and records the action, from/to status, actor, reason and timestamp, so the API has no `DELETE`.

Two safeguards keep transitions correct under concurrency:

- **Conditional update.** The status is changed with `UPDATE … WHERE id = ? AND status = <expected>`. If another request got there first, the update matches no row and the request gets `409`.
- **`BEGIN IMMEDIATE` for SQLite.** Without it, two transactions that both read and then write can deadlock, and one fails with "database is locked" (a `500`). With it, writes take turns.

Tests cover this two ways: eight threads approving at once, where exactly one succeeds, and staged step-by-step races that hit each fallback branch.

## Error handling

Every error has the same shape: `{"error": {"code", "message", "details": [{"field", "issue"}]}}`. Handlers cover four sources:

- **Business errors.** The service raises `AppError(code, status, message, details)`.
- **Validation errors.** FastAPI's default is `422` with its own body shape. A custom handler replaces it with `400 VALIDATION_ERROR` and maps each error's location to a readable field: `amount`, `header.X-User-Id`, `query.limit`, `path.id`, or `body` for malformed JSON. The raw input is never echoed back; an echoed `NaN` would even break the JSON encoder. The `422` entries are also removed from `/openapi.json`, so the docs match reality.
- **HTTP errors** such as unknown routes and wrong methods become `404 NOT_FOUND` and `405 METHOD_NOT_ALLOWED`.
- **Anything unexpected** becomes `500 INTERNAL_ERROR` with a generic message. The traceback goes to the server log, never to the client.

There is one subtlety: FastAPI parses JSON before it runs dependencies. A malformed body without an API key would therefore get `400` instead of the documented `401`. The validation handler checks the key first to keep that precedence.

## Configuration and secrets

`pydantic-settings` reads `API_KEY` and `DATABASE_URL` from the environment or a gitignored `.env` file. `API_KEY` has no default. The app refuses to start without it, and also refuses the `change-me` placeholder published in `.env.example`, exiting with a one-line message instead of a traceback. The key is held as a `SecretStr`, so it doesn't appear in logs or reprs, and it's compared with `secrets.compare_digest`. The repository contains only `.env.example`, with a placeholder.

## Tools used

- **Libraries:** FastAPI, Pydantic v2, SQLAlchemy 2.0, SQLite, pydantic-settings and uvicorn, with versions pinned in `requirements.txt`.
- **Testing:** pytest, FastAPI's TestClient and pytest-cov. There are 259 tests, with about 96% branch coverage of `app/`.
- **Code quality:** ruff for lint and formatting, mypy for types.
- **CI:** GitHub Actions runs lint, type checks, the tests with a 90% coverage floor, and the demo script against a live server on every push.
- **Manual checks:** curl and `scripts/demo.sh` against a running server.

## Limitations and next steps

- **Authentication.** A single shared API key is the only credential, and the acting user (`X-User-Id`) is trusted as sent. Next: JWT bearer tokens from an identity provider, with the user and roles (employee, approver, finance) taken from verified claims. That would enforce who may approve and who may pay, not just "not the creator".
- **Database.** SQLite allows one writer at a time, and tables are created with `create_all`, with no migrations. Next: PostgreSQL, with Alembic migrations, and row locks (`SELECT … FOR UPDATE`) or the existing conditional update in place of `BEGIN IMMEDIATE`. Even adding `reopen` changed a `CHECK` constraint, which an existing SQLite file won't pick up without a migration.
- **Pagination.** Listing uses `limit`/`offset` and returns no total count. Offsets get slow on large tables and can skip or repeat rows while data changes. Next: cursor pagination keyed on `(created_at, id)`, plus a total or a `next` link.
- **Multi-currency.** Currency is only validated as three uppercase letters and stored. The 10,000 limit ignores currency, and there's no conversion or reporting across currencies. Next: an ISO 4217 allowlist with each currency's minor units (JPY has none), per-currency limits, and exchange rates stored at approval time.
- **Hosting.** On Vercel the SQLite file lives in `/tmp`, which is temporary and per instance, so data doesn't survive cold starts. That's fine for a demo but not real persistence. Next: the PostgreSQL move above, with `DATABASE_URL` pointing at a hosted database.
- **Idempotency keys** never expire. Next: a TTL and a cleanup job.
- **Operations.** There's no rate limiting, structured logging, metrics or health check that covers the database.
