"""is_connection_error: which database failures the consumer holds a record for and retries."""

import pytest
from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeout

from ai_service.db.engine import is_connection_error

STATEMENT = "INSERT INTO ai.lesson_assets VALUES ($1)"


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionRefusedError(61, "Connection refused"),
        TimeoutError(),
        OSError(51, "Network is unreachable"),
        OperationalError(STATEMENT, {}, Exception("the database system is starting up")),
        InterfaceError(STATEMENT, {}, Exception("connection is closed")),
        DisconnectionError("the connection was invalidated"),
        PoolTimeout("QueuePool limit of size 5 overflow 5 reached"),
        DBAPIError(STATEMENT, {}, Exception("connection lost"), connection_invalidated=True),
    ],
    ids=repr,
)
def test_a_database_that_cannot_be_reached_is_a_connection_error(exc: BaseException) -> None:
    assert is_connection_error(exc)


@pytest.mark.parametrize(
    "exc",
    [
        DataError(STATEMENT, {}, Exception("integer out of range")),
        IntegrityError(STATEMENT, {}, Exception("duplicate key value")),
        ProgrammingError(STATEMENT, {}, Exception("relation does not exist")),
        DBAPIError(STATEMENT, {}, Exception("something else")),
        ValueError("not a database error"),
    ],
    ids=repr,
)
def test_a_write_that_fails_the_same_way_every_time_is_not(exc: BaseException) -> None:
    assert not is_connection_error(exc)
