from datetime import datetime, timezone

import pytest

from services.hostel_evening_window import evening_round_date


def instant(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def test_round_includes_start_but_excludes_end_in_hostel_timezone():
    assert str(evening_round_date(instant('2026-12-30T13:30:00'), '19:00', '21:00', 'Asia/Kolkata')) == '2026-12-30'
    assert evening_round_date(instant('2026-12-30T15:30:00'), '19:00', '21:00', 'Asia/Kolkata') is None
    assert evening_round_date(instant('2026-12-30T13:29:59'), '19:00', '21:00', 'Asia/Kolkata') is None


def test_overnight_round_uses_start_date():
    assert str(evening_round_date(instant('2026-12-30T19:00:00'), '22:00', '02:00', 'Asia/Kolkata')) == '2026-12-30'
    assert evening_round_date(instant('2026-12-30T20:30:00'), '22:00', '02:00', 'Asia/Kolkata') is None


@pytest.mark.parametrize('start,end,zone', [('19:00', '19:00', 'Asia/Kolkata'), ('9:00', '21:00', 'Asia/Kolkata'), ('19:00', '21:00', 'Invalid/Zone')])
def test_invalid_configuration_fails_closed(start, end, zone):
    with pytest.raises(ValueError):
        evening_round_date(instant('2026-12-30T14:00:00'), start, end, zone)


def test_naive_device_timestamp_is_not_assumed_to_be_server_time():
    with pytest.raises(ValueError):
        evening_round_date(datetime(2026, 12, 30, 19), '19:00', '21:00', 'Asia/Kolkata')
