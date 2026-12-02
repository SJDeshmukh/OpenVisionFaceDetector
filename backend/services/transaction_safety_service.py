"""Shared helpers for recognizing retryable database contention."""


RETRYABLE_TRANSACTION_SQLSTATES = {
    "40001",  # serialization_failure
    "40P01",  # deadlock_detected
    "55P03",  # lock_not_available / lock timeout
}


def transaction_sqlstate(error):
    """Return a PostgreSQL SQLSTATE from a wrapped exception chain, if any."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = getattr(current, "pgcode", None) or getattr(current, "sqlstate", None)
        if code:
            return str(code)
        current = (
            getattr(current, "orig", None)
            or getattr(current, "__cause__", None)
            or getattr(current, "__context__", None)
        )
    return None


def is_retryable_transaction_error(error):
    """Return True for deadlocks, serialization failures, and lock timeouts."""
    return transaction_sqlstate(error) in RETRYABLE_TRANSACTION_SQLSTATES
