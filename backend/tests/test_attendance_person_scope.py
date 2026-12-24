import sqlite3


def test_authenticated_person_id_is_vendor_and_login_scoped():
    from routes.attendance_core import _authenticated_person_id

    conn = sqlite3.connect(":memory:")
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE system_users (
            username TEXT, vendor_id INTEGER, person_id INTEGER
        );
        CREATE TABLE faces (
            id INTEGER, vendor_id INTEGER, custom_data TEXT
        );
        INSERT INTO system_users VALUES ('student@example.com', 7, 11);
        INSERT INTO system_users VALUES ('student@example.com', 8, 22);
        """
    )

    assert _authenticated_person_id(cursor, conn, 7, "STUDENT@example.com") == 11
    assert _authenticated_person_id(cursor, conn, 8, "student@example.com") == 22
    assert _authenticated_person_id(cursor, conn, 7, "missing@example.com") is None
