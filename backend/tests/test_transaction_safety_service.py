import sys
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.transaction_safety_service import (  # noqa: E402
    is_retryable_transaction_error,
    transaction_sqlstate,
)


class SqlStateError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.pgcode = code


class WrappedDatabaseError(RuntimeError):
    def __init__(self, original):
        super().__init__("wrapped")
        self.orig = original


def test_recognizes_retryable_sqlstates_through_database_wrapper():
    error = WrappedDatabaseError(SqlStateError("40P01"))

    assert transaction_sqlstate(error) == "40P01"
    assert is_retryable_transaction_error(error) is True


def test_rejects_non_contention_database_errors():
    assert is_retryable_transaction_error(SqlStateError("23505")) is False
