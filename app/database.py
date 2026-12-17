from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def create_db_engine(database_url: str, **engine_options: Any) -> Engine:
    """Create the engine. `engine_options` pass through to create_engine
    (tests use poolclass=StaticPool for a shared in-memory database)."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return create_engine(url, **engine_options)

    engine = create_engine(
        url, connect_args={"check_same_thread": False, "timeout": 10}, **engine_options
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record) -> None:
        # Let SQLAlchemy control transactions instead of the sqlite3 module,
        # and enforce foreign keys (off by default in SQLite).
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("PRAGMA foreign_keys = ON")

    @event.listens_for(engine, "begin")
    def _on_begin(connection) -> None:
        # Take the write lock at the start of every transaction. Without this,
        # two transactions that both read and then write can deadlock and fail
        # with "database is locked" instead of waiting their turn.
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def ensure_sqlite_directory(database_url: str) -> None:
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def get_db(request: Request) -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed."""
    session = request.app.state.SessionLocal()
    try:
        yield session
    finally:
        session.close()
