import sys
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.student_lifecycle_service import (
    is_active_hostel_resident,
    is_active_student,
)


def test_graduated_suspended_and_disabled_students_are_not_active():
    assert is_active_student("graduated", 0) is False
    assert is_active_student("suspended", 0) is False
    assert is_active_student("left_college", 0) is False
    assert is_active_student("active", 0) is False


def test_left_hostel_student_can_remain_academically_active_but_not_a_resident():
    assert is_active_student("active", 1) is True
    assert is_active_hostel_resident("active", "left_hostel", 1) is False


def test_legacy_null_lifecycle_fields_keep_active_default():
    assert is_active_student(None, None) is True
    assert is_active_hostel_resident(None, None, None) is True

