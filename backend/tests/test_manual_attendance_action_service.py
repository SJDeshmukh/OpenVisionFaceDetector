from datetime import datetime

import pytest

from schemas import ManualCheckoutSchema, ManualCheckoutUpdateSchema
from services.attendance_shift_service import ShiftPolicy
from services.manual_attendance_action_service import (
    normalize_manual_action,
    resolve_manual_checkout_datetime,
    should_use_manual_kiosk_mode,
    validate_manual_action,
)


def test_explicit_action_rules_allow_multiple_ordered_pairs_per_shift_day():
    now = datetime(2026, 11, 5, 10, 0)
    assert validate_manual_action("CHECK_IN", [], now, "Anant").accepted

    check_in = [("CHECK_IN", datetime(2026, 11, 5, 8, 0))]
    assert not validate_manual_action("CHECK_IN", check_in, now, "Anant").accepted
    assert validate_manual_action("CHECK_OUT", check_in, now, "Anant").accepted

    first_pair = check_in + [("CHECK_OUT", datetime(2026, 11, 5, 9, 0))]
    assert validate_manual_action("CHECK_IN", first_pair, now, "Anant").accepted

    second_check_in = first_pair + [("CHECK_IN", datetime(2026, 11, 5, 9, 30))]
    assert not validate_manual_action(
        "CHECK_IN", second_check_in, now, "Anant"
    ).accepted
    assert validate_manual_action(
        "CHECK_OUT", second_check_in, now, "Anant"
    ).accepted

    completed = second_check_in + [("CHECK_OUT", now)]
    decision = validate_manual_action(
        "CHECK_OUT", completed, datetime(2026, 11, 5, 10, 30), "Anant"
    )
    assert not decision.accepted
    assert decision.reason == "already_checked_out"


def test_backdated_offline_action_uses_state_at_its_original_time():
    events = [
        ("CHECK_IN", datetime(2026, 11, 5, 8, 0)),
        ("CHECK_OUT", datetime(2026, 11, 5, 9, 0)),
        ("CHECK_IN", datetime(2026, 11, 5, 11, 0)),
    ]

    decision = validate_manual_action(
        "CHECK_IN", events, datetime(2026, 11, 5, 10, 0), "Anant"
    )
    assert decision.accepted


def test_checkout_requires_an_earlier_checkin():
    now = datetime(2026, 11, 5, 8, 0)
    decision = validate_manual_action("CHECK_OUT", [], now, "Anant")
    assert not decision.accepted
    assert decision.reason == "not_checked_in"


def test_legacy_status_labels_cannot_bypass_manual_transition_rules():
    now = datetime(2026, 11, 5, 8, 30)
    assert normalize_manual_action("Check In") == "CHECK_IN"
    assert normalize_manual_action("check-out") == "CHECK_OUT"

    duplicate = validate_manual_action(
        "CHECK_IN", [("Check In", datetime(2026, 11, 5, 8, 0))], now, "Anant"
    )
    assert not duplicate.accepted
    assert duplicate.reason == "already_checked_in"

    invalid_checkout = validate_manual_action("Check Out", [], now, "Anant")
    assert not invalid_checkout.accepted
    assert invalid_checkout.reason == "not_checked_in"


def test_six_am_shift_groups_pre_six_am_checkout_with_previous_day():
    policy = ShiftPolicy(None, "Work", "06:00", "05:59")
    check_in_time = datetime(2026, 11, 4, 21, 0)
    checkout_time = datetime(2026, 11, 5, 5, 30)
    assert policy.attendance_date(check_in_time) == policy.attendance_date(checkout_time)

    events = [("CHECK_IN", check_in_time)]
    assert validate_manual_action("CHECK_OUT", events, checkout_time, "Anant").accepted


def test_manual_checkout_time_maps_overnight_hour_to_next_calendar_day():
    policy = ShiftPolicy(None, "Work", "06:00", "05:59")

    assert resolve_manual_checkout_datetime(
        "2026-11-19", "03:00", policy
    ) == datetime(2026, 11, 20, 3, 0)
    assert resolve_manual_checkout_datetime(
        "2026-11-19", "19:30", policy
    ) == datetime(2026, 11, 19, 19, 30)


def test_manual_checkout_time_stays_on_attendance_date_for_day_shift():
    policy = ShiftPolicy(None, "Day", "09:00", "17:00")

    assert resolve_manual_checkout_datetime(
        "2026-11-19", "16:45", policy
    ) == datetime(2026, 11, 19, 16, 45)


def test_manual_checkout_rejects_invalid_wall_clock_time():
    policy = ShiftPolicy(None, "Work", "06:00", "05:59")

    with pytest.raises(ValueError, match="checkout_time"):
        resolve_manual_checkout_datetime("2026-11-19", "25:00", policy)


def test_manual_checkout_request_normalizes_time_and_rejects_bad_person_id():
    request = ManualCheckoutSchema(
        person_id=7,
        attendance_date="2026-11-19",
        checkout_time="03:15",
        source_event_id="checkout-7-2026-11-19",
    )
    assert request.checkout_time == "03:15:00"

    with pytest.raises(ValueError, match="person_id"):
        ManualCheckoutSchema(
            person_id=0,
            attendance_date="2026-11-19",
            checkout_time="03:15",
        )

    update = ManualCheckoutUpdateSchema(checkout_time="02:45")
    assert update.checkout_time == "02:45:00"


def test_live_kiosk_uses_current_tenant_mode_only():
    assert should_use_manual_kiosk_mode("KIOSK", "CHECK_IN", False, "manual")
    assert not should_use_manual_kiosk_mode("KIOSK", "CHECK_IN", False, "automatic")
    assert should_use_manual_kiosk_mode("KIOSK_MANUAL", "CHECK_IN", False, "manual")
    assert not should_use_manual_kiosk_mode(
        "KIOSK_MANUAL", "CHECK_IN", False, "automatic"
    )


def test_offline_replay_preserves_capture_mode_across_configuration_changes():
    assert should_use_manual_kiosk_mode("KIOSK_MANUAL", "CHECK_OUT", True, "automatic")
    assert should_use_manual_kiosk_mode("KIOSK", "", True, "manual")
    assert should_use_manual_kiosk_mode("KIOSK_MANUAL", "", True, "automatic")
    assert not should_use_manual_kiosk_mode("KIOSK", "CHECK_IN", True, "automatic")
