"""Shared student lifecycle eligibility rules for active operations."""


def _normalized(value, default=""):
    return str(value if value is not None else default).strip().lower()


def _login_enabled(value):
    if value is None:
        return True
    if isinstance(value, str):
        return _normalized(value) not in {"0", "false", "no", "off", "disabled"}
    return bool(value)


def is_active_student(student_status=None, login_enabled=1):
    """Return whether a student may participate in academic operations.

    Null lifecycle fields are treated as their migration defaults so older
    active records remain usable.
    """
    return (
        _normalized(student_status, "active") == "active"
        and _login_enabled(login_enabled)
    )


def is_active_hostel_resident(student_status=None, hostel_status=None, login_enabled=1):
    """Return whether a student may participate in current hostel operations."""
    return (
        is_active_student(student_status, login_enabled)
        and _normalized(hostel_status, "not_applicable") != "left_hostel"
    )

