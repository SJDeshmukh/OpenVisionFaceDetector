from business_policy import (
    BUSINESS_POLICIES,
    REGISTRATION_TEMPLATES,
    allowed_features_for,
    default_features_for,
    normalize_features_for_business,
    public_business_types,
    requires_kiosk_login,
)


def test_every_business_has_one_matching_template_or_explicitly_none():
    for vertical, policy in BUSINESS_POLICIES.items():
        template = policy["registration_template"]
        if template is None:
            assert vertical == "enterprise"
        else:
            assert template in REGISTRATION_TEMPLATES


def test_business_defaults_are_within_allowed_features():
    for vertical in BUSINESS_POLICIES:
        assert set(default_features_for(vertical)).issubset(allowed_features_for(vertical))


def test_tuition_defaults_do_not_inherit_unrelated_modules():
    defaults = set(default_features_for("tuition_bulk_attendance"))
    assert {"bulk_image_attendance", "classes", "lecture_wise_reports"}.issubset(defaults)
    assert defaults.isdisjoint({
        "shifts", "payroll", "hostel_allocation", "leave_management",
        "parent_login", "parent_alerts", "cameras", "live_attendance",
    })


def test_optional_parent_modules_are_compatible_but_not_automatic_for_academics():
    for vertical in ("school_college_bulk_attendance", "tuition_bulk_attendance", "school"):
        defaults = set(default_features_for(vertical))
        allowed = set(allowed_features_for(vertical))
        assert "parent_login" in allowed
        assert "parent_alerts" in allowed
        assert "parent_login" not in defaults
        assert "parent_alerts" not in defaults


def test_business_normalization_removes_incompatible_features_and_keeps_dependencies():
    normalized = normalize_features_for_business(
        "tuition_bulk_attendance",
        ["bulk_image_attendance", "shifts", "parent_alerts"],
    )
    assert "bulk_image_attendance" in normalized
    assert "shifts" not in normalized
    assert "parent_alerts" in normalized
    assert "parent_login" in normalized


def test_public_business_payload_exposes_only_matching_template():
    tuition = next(
        item for item in public_business_types("attendx")
        if item["value"] == "tuition_bulk_attendance"
    )
    assert tuition["registration_templates"] == ["tuition_bulk_attendance"]
    assert tuition["registration_template"] == "tuition_bulk_attendance"
    assert tuition["default_registration_config"] == REGISTRATION_TEMPLATES["tuition_bulk_attendance"]


def test_tuition_registration_collects_a_dedicated_parent_whatsapp_number():
    fields = {item["field"] for item in REGISTRATION_TEMPLATES["tuition_bulk_attendance"]}
    assert {"phone", "parent_name", "parent_phone"}.issubset(fields)


def test_attendx_bulk_businesses_do_not_provision_kiosk_logins():
    assert not requires_kiosk_login("school_college_bulk_attendance")
    assert not requires_kiosk_login("tuition_bulk_attendance")
    assert not requires_kiosk_login("enterprise", ["bulk_image_attendance"])
    assert requires_kiosk_login("hostel")
    assert requires_kiosk_login("daily_wages")
