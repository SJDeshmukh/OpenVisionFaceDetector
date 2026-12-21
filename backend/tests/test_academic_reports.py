import sys
from datetime import date
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.academic_report_service import academic_report_dates, lecture_matches_academic_class


def test_academic_report_dates_accepts_31_inclusive_days():
    start, end = academic_report_dates("2026-12-01", "2026-12-31")
    assert start == date(2026, 12, 1)
    assert end == date(2026, 12, 31)


def test_academic_report_dates_rejects_oversized_or_reversed_ranges():
    with pytest.raises(ValueError, match="maximum of 31 days"):
        academic_report_dates("2026-11-30", "2026-12-31")
    with pytest.raises(ValueError, match="after end date"):
        academic_report_dates("2026-12-22", "2026-12-21")


def test_lecture_class_matching_prefers_normalized_class_id():
    academic_class = {"id": 7, "class_year": "1", "division": "A", "branch": "CSE"}
    assert lecture_matches_academic_class({"class_id": 7, "class_year": "4", "division": "B", "branch": "IT"}, academic_class)
    assert not lecture_matches_academic_class({"class_id": 8, "class_year": "1", "division": "A", "branch": "CSE"}, academic_class)


def test_legacy_lecture_matches_complete_scope_case_insensitively():
    academic_class = {"id": 7, "class_year": "Year 1", "division": "A", "branch": "CSE"}
    assert lecture_matches_academic_class({"class_id": None, "class_year": "year 1", "division": "a", "branch": "cse"}, academic_class)
    assert not lecture_matches_academic_class({"class_id": None, "class_year": "year 1", "division": "B", "branch": "cse"}, academic_class)
