import pytest
from pydantic import ValidationError

from schemas import AttendanceFilterSchema, PayrollReportRequest


@pytest.mark.parametrize("schema", [AttendanceFilterSchema, PayrollReportRequest])
def test_attendance_date_range_accepts_31_inclusive_days(schema):
    result = schema(start_date="2026-01-01", end_date="2026-01-31")

    assert result.start_date == "2026-01-01"
    assert result.end_date == "2026-01-31"


@pytest.mark.parametrize("schema", [AttendanceFilterSchema, PayrollReportRequest])
def test_attendance_date_range_rejects_more_than_31_days(schema):
    with pytest.raises(ValidationError, match="cannot exceed 31 days"):
        schema(start_date="2026-01-01", end_date="2026-02-01")


@pytest.mark.parametrize("schema", [AttendanceFilterSchema, PayrollReportRequest])
def test_attendance_date_range_rejects_reversed_dates(schema):
    with pytest.raises(ValidationError, match="cannot be before"):
        schema(start_date="2026-01-31", end_date="2026-01-01")
