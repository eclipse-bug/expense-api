from fastapi import FastAPI

from app.routers import expenses

app = FastAPI(title="Expense API", version="0.1.0")

app.include_router(expenses.router)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}
