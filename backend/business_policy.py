"""Canonical business presets for tenant provisioning.

Business presets define the smallest complete product for a vertical.  Optional
features are listed separately so the Super Admin UI can offer useful add-ons
without mixing unrelated hostel, payroll, or academic workflows.
"""

from feature_policy import ALL_FEATURES, normalize_features


REGISTRATION_TEMPLATES = {
    "school": [
        {"field": "student_id", "label": "Student ID", "enabled": True},
        {"field": "email", "label": "Student Email", "enabled": True, "required": True, "type": "email"},
        {"field": "phone", "label": "Student Mobile Number", "enabled": True},
        {"field": "class_id", "label": "Class / Section", "enabled": True, "required": True, "type": "class_select"},
    ],
    "hostel": [
        {"field": "student_id", "label": "Resident ID", "enabled": True},
        {"field": "email", "label": "Resident Email", "enabled": True, "required": True, "type": "email"},
        {"field": "phone", "label": "Resident Mobile Number", "enabled": True},
        {"field": "parent_name", "label": "Parent / Guardian Name", "enabled": True},
        {"field": "parent_phone", "label": "Parent / Guardian WhatsApp Number", "enabled": True},
        {"field": "class_id", "label": "Room / Block", "enabled": True, "required": False, "type": "class_select"},
    ],
    "daily_wages": [
        {"field": "employee_id", "label": "Employee ID", "enabled": True},
        {"field": "email", "label": "Employee Email", "enabled": True, "required": True, "type": "email"},
        {"field": "phone", "label": "Contact Mobile", "enabled": False},
        {"field": "department", "label": "Department", "enabled": False},
    ],
    "class_attendance": [
        {"field": "student_number", "label": "Student Number", "enabled": True},
        {"field": "email", "label": "Student Email", "enabled": True, "required": True, "type": "email"},
        {"field": "class_section", "label": "Class / Section", "enabled": True},
        {"field": "phone", "label": "Parent Mobile Number", "enabled": False},
    ],
    "factory": [
        {"field": "employee_id", "label": "Employee ID", "enabled": True},
        {"field": "email", "label": "Employee Email", "enabled": True, "required": True, "type": "email"},
        {"field": "department", "label": "Department", "enabled": True},
    ],
    "bulk_attendance_attendx": [
        {"field": "student_number", "label": "Student / Employee Number", "enabled": True},
        {"field": "email", "label": "Email", "enabled": True, "required": True, "type": "email"},
        {"field": "class_section", "label": "Class / Department", "enabled": True},
        {"field": "daily_wage", "label": "Daily Wage", "enabled": True},
        {"field": "phone", "label": "Parent / Contact Mobile", "enabled": True},
    ],
    "school_college_bulk_attendance": [
        {"field": "student_id", "label": "Admission Number", "enabled": True},
        {"field": "email", "label": "Student Email", "enabled": True, "required": True, "type": "email"},
        {"field": "phone", "label": "Student Mobile Number", "enabled": True},
        {"field": "class_id", "label": "Class / Division", "enabled": True, "required": True, "type": "class_select"},
    ],
    "tuition_bulk_attendance": [
        {"field": "student_id", "label": "Student ID", "enabled": True},
        {"field": "email", "label": "Student Email", "enabled": True, "required": True, "type": "email"},
        {"field": "phone", "label": "Student Mobile Number", "enabled": True},
        {"field": "parent_name", "label": "Parent / Guardian Name", "enabled": True},
        {"field": "parent_phone", "label": "Parent / Guardian WhatsApp Number", "enabled": True},
        {"field": "class_id", "label": "Batch", "enabled": True, "required": True, "type": "class_select"},
    ],
    "checkin_checkout_tapinx": [
        {"field": "student_id", "label": "Student ID", "enabled": True},
        {"field": "email", "label": "Email", "enabled": True, "required": True, "type": "email"},
        {"field": "phone", "label": "Parent Mobile Number", "enabled": True},
        {"field": "class_section", "label": "Class / Section", "enabled": True},
    ],
}


_COMMON_ADDONS = {
    "automated_email_reports", "email_notifications", "xchat_ai", "api_access",
    "white_labeling",
}
_CAPTURE_ADDONS = {"mobile_app", "live_attendance", "cameras", "geofencing"}
_PARENT_ADDONS = {"parent_login", "parent_alerts", "whatsapp_alerts"}


BUSINESS_POLICIES = {
    "school_college_bulk_attendance": {
        "label": "School / College Bulk Attendance",
        "app_type": "attendx",
        "frontend_bundle_id": "attendx_academic_bulk_ui",
        "registration_template": "school_college_bulk_attendance",
        "default_features": {
            "reports", "report_detailed", "enable_attendance", "bulk_image_attendance",
            "classes", "academic_management", "lecture_wise_reports",
        },
        "allowed_features": _COMMON_ADDONS | _CAPTURE_ADDONS | _PARENT_ADDONS | {
            "reports", "report_detailed", "enable_attendance", "bulk_image_attendance",
            "classes", "academic_management", "lecture_wise_reports", "leave_management",
            "checkin_checkout", "late_mark",
        },
    },
    "tuition_bulk_attendance": {
        "label": "Tuition / Coaching Bulk Attendance",
        "app_type": "attendx",
        "frontend_bundle_id": "attendx_tuition_bulk_ui",
        "registration_template": "tuition_bulk_attendance",
        "default_features": {
            "reports", "report_detailed", "enable_attendance", "bulk_image_attendance",
            "classes", "lecture_wise_reports",
        },
        "allowed_features": _COMMON_ADDONS | _CAPTURE_ADDONS | _PARENT_ADDONS | {
            "reports", "report_detailed", "enable_attendance", "bulk_image_attendance",
            "classes", "lecture_wise_reports", "checkin_checkout", "late_mark",
        },
    },
    "hostel": {
        "label": "Hostel",
        "app_type": "tapinx",
        "frontend_bundle_id": "tapinx_ui",
        "registration_template": "hostel",
        "default_features": {
            "reports", "report_detailed", "mobile_app", "live_attendance", "cameras",
            "enable_attendance", "checkin_checkout", "hostel_allocation",
        },
        "allowed_features": _COMMON_ADDONS | _CAPTURE_ADDONS | _PARENT_ADDONS | {
            "reports", "report_detailed", "enable_attendance", "checkin_checkout",
            "hostel_allocation", "hostel_attendance_alerts", "leave_management", "late_mark",
            "hostel_evening_attendance",
        },
    },
    "school": {
        "label": "School / College",
        "app_type": "tapinx",
        "frontend_bundle_id": "tapinx_ui",
        "registration_template": "school",
        "default_features": {
            "reports", "report_detailed", "mobile_app", "live_attendance", "cameras",
            "enable_attendance", "checkin_checkout",
        },
        "allowed_features": _COMMON_ADDONS | _CAPTURE_ADDONS | _PARENT_ADDONS | {
            "reports", "report_detailed", "enable_attendance", "checkin_checkout",
            "classes", "lecture_wise_reports", "leave_management", "late_mark",
        },
    },
    "daily_wages": {
        "label": "Daily Wages",
        "app_type": "tapinx",
        "frontend_bundle_id": "tapinx_ui",
        "registration_template": "daily_wages",
        "default_features": {
            "reports", "report_detailed", "report_payroll", "payroll", "shifts",
            "payable_hours", "mobile_app", "live_attendance", "cameras",
            "enable_attendance", "checkin_checkout",
        },
        "allowed_features": _COMMON_ADDONS | _CAPTURE_ADDONS | {
            "reports", "report_detailed", "report_payroll", "employee_reports", "payroll",
            "shifts", "add_shift", "payable_hours", "enable_attendance",
            "night_shift_logic", "whatsapp_alerts", "late_mark", "checkin_checkout",
        },
    },
    "enterprise": {
        "label": "Enterprise (Custom)",
        "app_type": "other",
        "frontend_bundle_id": "enterprise_custom_ui",
        "registration_template": None,
        "default_features": set(),
        "allowed_features": set(ALL_FEATURES),
    },
}


# Feature bundles are deployment/UI presets. Business-facing bundles intentionally
# contain only required defaults; optional modules remain independently selectable.
BUNDLE_FEATURES = {
    "attendx_academic_bulk_ui": BUSINESS_POLICIES["school_college_bulk_attendance"]["default_features"],
    "attendx_tuition_bulk_ui": BUSINESS_POLICIES["tuition_bulk_attendance"]["default_features"],
    "enterprise_custom_ui": BUSINESS_POLICIES["enterprise"]["default_features"],
    # Compatibility aliases for existing vendors. They are not offered as new
    # business presets, but their historic behaviour remains available.
    "attendance_ui": {"reports", "report_detailed", "mobile_app", "live_attendance", "cameras", "enable_attendance", "geofencing"},
    "attendance_payroll_ui": {"reports", "report_detailed", "report_payroll", "mobile_app", "payroll", "shifts", "live_attendance", "cameras", "add_shift", "payable_hours", "enable_attendance", "night_shift_logic", "geofencing", "whatsapp_alerts"},
    "default_attendance": {"reports", "report_detailed", "enable_attendance"},
    "class_attendance_ui": {"reports", "report_detailed", "bulk_image_attendance", "enable_attendance", "classes"},
    "attendx_bulk_ui": {"reports", "report_detailed", "bulk_image_attendance", "enable_attendance", "classes", "lecture_wise_reports"},
    "tapinx_ui": {"reports", "report_detailed", "mobile_app", "live_attendance", "cameras", "enable_attendance", "checkin_checkout"},
}


def business_policy(vertical):
    return BUSINESS_POLICIES.get(str(vertical or "").strip().lower())


def requires_kiosk_login(vertical, features=None):
    """Return whether this business preset needs a separate kiosk operator.

    AttendX bulk-attendance tenants capture attendance from authenticated web
    users, so their vendor administrator is the only account provisioned at
    tenant creation. TapInX presets retain the dedicated device login.
    """
    if "bulk_image_attendance" in set(normalize_features(features or [])):
        return False
    policy = business_policy(vertical)
    return not policy or policy.get("app_type") != "attendx"


def default_features_for(vertical):
    policy = business_policy(vertical)
    return normalize_features(policy["default_features"]) if policy else []


def allowed_features_for(vertical):
    policy = business_policy(vertical)
    return normalize_features(policy["allowed_features"]) if policy else list(ALL_FEATURES)


def normalize_features_for_business(vertical, raw_features=None, *, use_defaults=False):
    """Normalize a tenant selection and remove modules outside its business scope."""
    policy = business_policy(vertical)
    if not policy:
        return normalize_features(raw_features or [])
    source = policy["default_features"] if use_defaults and raw_features is None else (raw_features or [])
    selected = normalize_features(source)
    allowed = set(allowed_features_for(vertical))
    return [feature for feature in selected if feature in allowed]


def public_business_types(app_brand=""):
    brand = str(app_brand or "").strip().lower()
    result = []
    for value, policy in BUSINESS_POLICIES.items():
        if brand in {"attendx", "tapinx"} and policy["app_type"] != brand:
            continue
        template_key = policy["registration_template"]
        result.append({
            "value": value,
            "label": policy["label"],
            "app_type": policy["app_type"],
            "allow_parent_login": "parent_login" in policy["allowed_features"],
            "default_frontend_bundle_id": policy["frontend_bundle_id"],
            "allowed_frontend_bundle_ids": [policy["frontend_bundle_id"]],
            "registration_template": template_key,
            "registration_templates": [template_key] if template_key else [],
            "default_registration_config": REGISTRATION_TEMPLATES.get(template_key, []),
            "default_features": default_features_for(value),
            "allowed_features": allowed_features_for(value),
        })
    return result
