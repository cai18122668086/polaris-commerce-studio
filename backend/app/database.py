from collections.abc import Callable, Iterator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection


class Base(DeclarativeBase):
    pass


def build_database(
    database_url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 10,
    pool_timeout: float = 5,
    pool_recycle: int = 1800,
) -> tuple[Engine, sessionmaker[Session]]:
    connect_args: dict[str, object]
    if database_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
        pool_options: dict[str, object] = {}
    else:
        # Fail promptly when the database is unavailable or the existing
        # bounded pool is occupied; increasing every process's pool would
        # move the overload to PostgreSQL instead of fixing connection use.
        connect_args = {"connect_timeout": 5}
        pool_options = {
            "pool_size": pool_size,
            "max_overflow": max_overflow,
            "pool_timeout": pool_timeout,
            "pool_recycle": pool_recycle,
        }
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        future=True,
        pool_pre_ping=True,
        **pool_options,
    )
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        expire_on_commit=False,
    )
    return engine, session_factory


def build_database_for(settings: Any) -> tuple[Engine, sessionmaker[Session]]:
    """Engine sized by the POLARIS_DATABASE_POOL_* settings of this process."""

    return build_database(
        settings.database_url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
        pool_recycle=settings.database_pool_recycle_seconds,
    )


def get_session(request: HTTPConnection) -> Iterator[Session]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session


def release_connection(session: Session) -> None:
    """Hand the request's pooled connection back before a long response body.

    A yield dependency closes only after the response has been sent, so a
    FileResponse streaming a video to a slow viewer held one pooled connection
    for the whole download, and a page of ~20 clips ran the pool dry (12-16
    ``database_pool_busy``). Loaded scalar fields stay readable; touching the
    session again simply checks a connection out anew.
    """
    session.expunge_all()
    session.rollback()


def read_snapshot[**P, R](
    session: Session,
    operation: Callable[P, R],
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    """Finish read-only ORM work and detach its results before external I/O.

    Call this in a worker thread. Returned records retain loaded scalar fields,
    while rollback returns their connection to the bounded pool.
    """
    try:
        return operation(*args, **kwargs)
    finally:
        session.expunge_all()
        session.rollback()


async def read_snapshot_async[**P, R](
    session: Session,
    operation: Callable[P, R],
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    def load() -> R:
        return read_snapshot(session, operation, *args, **kwargs)

    return await run_in_threadpool(load)
