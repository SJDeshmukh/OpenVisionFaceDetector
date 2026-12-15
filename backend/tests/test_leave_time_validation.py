from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from services.leave_time_validation import (
    SAME_DAY_TIME_ERROR,
    validate_leave_start_time,
)


IST = ZoneInfo("Asia/Kolkata")


def test_same_day_future_time_is_allowed():
    now = datetime(2026, 12, 15, 10, 30, 15, tzinfo=IST)
    requested = validate_leave_start_time("2026-12-15", "10:31", "Asia/Kolkata", now)
    assert requested.hour == 10
    assert requested.minute == 31


@pytest.mark.parametrize("start_time", ["10:30", "09:00"])
def test_same_day_current_or_past_time_is_rejected(start_time):
    now = datetime(2026, 12, 15, 10, 30, tzinfo=IST)
    with pytest.raises(ValueError, match=SAME_DAY_TIME_ERROR):
        validate_leave_start_time("2026-12-15", start_time, "Asia/Kolkata", now)


def test_future_date_is_not_restricted_by_current_clock_time():
    now = datetime(2026, 12, 15, 23, 59, tzinfo=IST)
    validate_leave_start_time("2026-12-16", "00:01", "Asia/Kolkata", now)


def test_comparison_uses_configured_timezone():
    utc_now = datetime(2026, 12, 15, 5, 0, tzinfo=ZoneInfo("UTC"))
    with pytest.raises(ValueError, match=SAME_DAY_TIME_ERROR):
        validate_leave_start_time("2026-12-15", "10:30", "Asia/Kolkata", utc_now)
