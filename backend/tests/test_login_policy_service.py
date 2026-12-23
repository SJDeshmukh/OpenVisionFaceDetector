import pytest

from services.login_policy_service import can_use_password_login, uses_passwordless_web_login


@pytest.mark.parametrize("role", ["super_admin", "vendor_admin", "admin", "owner"])
def test_admin_roles_can_use_web_password_login(role):
    assert can_use_password_login(role, "web") is True


@pytest.mark.parametrize("role", ["resident", "staff", "user", "leave_staff", "year_admin", "branch_admin", "faculty", "student"])
def test_non_admin_roles_cannot_use_web_password_login(role):
    assert can_use_password_login(role, "web") is False


@pytest.mark.parametrize("role", ["year_admin", "branch_admin", "faculty", "student"])
def test_academic_roles_use_passwordless_web_login(role):
    assert uses_passwordless_web_login(role, "web") is True
    assert uses_passwordless_web_login(role, "mobile") is False


@pytest.mark.parametrize("platform", ["mobile", "kiosk"])
def test_non_admin_password_login_remains_available_outside_web(platform):
    assert can_use_password_login("user", platform) is True
