from __future__ import annotations

from collections.abc import Callable
from types import TracebackType

from motor.motor_asyncio import AsyncIOMotorClientSession
from pymongo.errors import PyMongoError

from casino.db.mongo import MongoDatabase
from casino.logging.logger import get_logger

_AFTER_COMMIT_ATTR = "_casino_after_commit"


def is_transient_transaction_error(exc: BaseException) -> bool:
    return isinstance(exc, PyMongoError) and bool(exc.has_error_label("TransientTransactionError"))


def enqueue_after_commit(session: object | None, callback: Callable[[], None]) -> None:
    """Run `callback` after the current Mongo transaction commits. No session means run now."""
    if session is None:
        callback()
        return
    pending = getattr(session, _AFTER_COMMIT_ATTR, None)
    if pending is None:
        pending = []
        setattr(session, _AFTER_COMMIT_ATTR, pending)
    pending.append(callback)


def flush_after_commit(session: object | None) -> None:
    if session is None:
        return
    pending = list(getattr(session, _AFTER_COMMIT_ATTR, []) or [])
    setattr(session, _AFTER_COMMIT_ATTR, [])
    for callback in pending:
        callback()


def discard_after_commit(session: object | None) -> None:
    if session is None:
        return
    setattr(session, _AFTER_COMMIT_ATTR, [])


class MongoUnitOfWork:
    """MongoDB session wrapper. Uses a multi-document transaction when the cluster supports it."""

    def __init__(self, mongo: MongoDatabase) -> None:
        self._mongo = mongo
        self.session: AsyncIOMotorClientSession | None = None
        self._in_transaction = False
        self._logger = get_logger("casino.db.uow")

    async def __aenter__(self) -> MongoUnitOfWork:
        self.session = await self._mongo.client.start_session()
        if self._mongo.supports_transactions:
            self.session.start_transaction()
            self._in_transaction = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        assert self.session is not None
        session = self.session
        committed = False
        try:
            if self._in_transaction:
                if exc_type is None:
                    await session.commit_transaction()
                    committed = True
                else:
                    await session.abort_transaction()
                    self._logger.warning("transaction_aborted", error=str(exc))
            else:
                committed = exc_type is None
        finally:
            if committed:
                flush_after_commit(session)
            else:
                discard_after_commit(session)
            await session.end_session()
            self.session = None
            self._in_transaction = False


class UnitOfWorkFactory:
    def __init__(self, mongo: MongoDatabase) -> None:
        self._mongo = mongo

    def begin(self) -> MongoUnitOfWork:
        return MongoUnitOfWork(self._mongo)
