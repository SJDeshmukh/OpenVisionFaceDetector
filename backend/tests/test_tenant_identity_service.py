import sqlite3

from services.tenant_identity_service import (
    find_tenant_account_key,
    tenant_email_exists,
    tenant_username,
)


def test_same_email_can_have_one_account_per_vendor():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """CREATE TABLE system_users (
            username TEXT PRIMARY KEY,
            login_email TEXT,
            role TEXT,
            vendor_id INTEGER
        )"""
    )
    conn.execute(
        "CREATE UNIQUE INDEX scoped_email ON system_users(vendor_id, LOWER(login_email)) WHERE login_email IS NOT NULL"
    )
    email = "faculty@example.edu"
    first_key = tenant_username(conn, 10, email)
    conn.execute(
        "INSERT INTO system_users(username, login_email, role, vendor_id) VALUES (?, ?, 'faculty', 10)",
        (first_key, email),
    )
    second_key = tenant_username(conn, 20, email)
    conn.execute(
        "INSERT INTO system_users(username, login_email, role, vendor_id) VALUES (?, ?, 'faculty', 20)",
        (second_key, email),
    )

    assert first_key == email
    assert second_key != first_key
    assert tenant_email_exists(conn, 10, email)
    assert tenant_email_exists(conn, 20, email)
    assert find_tenant_account_key(conn, 10, email, "faculty") == first_key
    assert find_tenant_account_key(conn, 20, email, "faculty") == second_key


def test_email_remains_unique_inside_one_vendor():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE system_users (username TEXT PRIMARY KEY, login_email TEXT, role TEXT, vendor_id INTEGER)"
    )
    conn.execute(
        "INSERT INTO system_users VALUES ('account-key', 'same@example.edu', 'faculty', 7)"
    )

    assert tenant_email_exists(conn, 7, "SAME@example.edu")
    assert not tenant_email_exists(conn, 8, "same@example.edu")
