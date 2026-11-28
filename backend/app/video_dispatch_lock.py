"""Per-user dispatch lock shared by the talking and editing stages.

Both stages are advanced from a few places at once: the submit and retry
requests, a finished lipsync task starting the next one, and the API's sweeper
thread (one per API process). Without a lock two callers can both see free
slots and start more items than the per-user limit, or both create the same
next step. (Page polls no longer dispatch at all: they only read.)

On PostgreSQL this is a session-level advisory lock, because the dispatch code
commits (and rolls back) several times. The lock costs no extra connection
(the 11-28 ``database_pool_busy`` incident): ``acquire`` first ends the
caller's transaction, which hands the caller's connection back to the pool,
then takes one connection, locks on it and runs the whole dispatch in a
session bound to that one connection (``self.session``). A session bound to a
connection keeps using it across commits, so the lock and the work share it;
``release`` unlocks on it and returns it. One dispatch = one connection at a
time, the same as a plain request. On other databases (the SQLite route tests)
it always succeeds and the dispatch uses the caller's session.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


class DispatchLock:
    """``pg_try_advisory_lock`` on ``polaris:video-<stage>-dispatch:<user>``."""

    def __init__(self, session: Session, stage: str, user_id: str) -> None:
        self.outer = session
        self.bind = session.get_bind()
        self.key = f"polaris:video-{stage}-dispatch:{user_id}"
        self.connection: Any = None
        # Where the dispatch does its work while the lock is held.
        self.session: Session = session

    def acquire(self) -> bool:
        if self.bind.dialect.name != "postgresql":
            return True
        # End the caller's transaction first: its connection goes back to the
        # pool, so taking the lock connection below never needs a second one.
        self.outer.commit()
        connection = self.bind.connect()  # type: ignore[union-attr]
        try:
            got = bool(
                connection.execute(
                    text("SELECT pg_try_advisory_lock(hashtext(:key))"),
                    {"key": self.key},
                ).scalar()
            )
            # Session-level lock: end the transaction so the connection is not
            # left "idle in transaction" while the dispatch runs.
            connection.commit()
        except BaseException:
            connection.close()
            raise
        if not got:
            connection.close()
            return False
        self.connection = connection
        self.session = type(self.outer)(
            bind=connection, expire_on_commit=self.outer.expire_on_commit
        )
        return True

    def release(self) -> None:
        connection, self.connection = self.connection, None
        if connection is None:
            return
        work, self.session = self.session, self.outer
        try:
            work.close()  # ends its transaction; the connection stays open
            connection.execute(
                text("SELECT pg_advisory_unlock(hashtext(:key))"), {"key": self.key}
            )
            connection.commit()
        except BaseException:
            # A pooled connection keeps session locks: never hand this one back.
            connection.invalidate()
            raise
        finally:
            connection.close()
            # What the dispatch changed is read fresh by the caller's session.
            self.outer.expire_all()
