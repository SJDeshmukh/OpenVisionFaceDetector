import sqlite3
import sys
from pathlib import Path

import pytest


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.subscription_capacity_service import (
    SubscriptionCapacityError,
    assert_capacity,
    assert_face_profile_capacity,
    capacity_snapshot,
    normalize_optional_limit,
)


@pytest.fixture()
def capacity_db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE subscriptions (
            vendor_id INTEGER PRIMARY KEY,
            max_staff_users INTEGER,
            max_active_students INTEGER,
            max_face_profiles INTEGER
        );
        CREATE TABLE system_users (username TEXT, vendor_id INTEGER, role TEXT);
        CREATE TABLE student_enrollments (vendor_id INTEGER, person_id INTEGER, status TEXT);
        CREATE TABLE person_embeddings (vendor_id INTEGER, person_id INTEGER, vec BLOB);
        INSERT INTO subscriptions VALUES (8, 2, 1, 1);
        INSERT INTO system_users VALUES
            ('admin@example.edu', 8, 'vendor_admin'),
            ('faculty@example.edu', 8, 'faculty'),
            ('student@example.edu', 8, 'student');
        INSERT INTO student_enrollments VALUES
            (8, 11, 'ACTIVE'), (8, 12, 'GRADUATED');
        INSERT INTO person_embeddings VALUES
            (8, 11, X'01'), (8, 11, X'02');
        """
    )
    yield conn
    conn.close()


def test_capacity_counts_distinct_resources(capacity_db):
    snapshot = capacity_snapshot(capacity_db, 8)
    assert snapshot == {
        "staff_users": {"limit": 2, "used": 2},
        "active_students": {"limit": 1, "used": 1},
        "face_profiles": {"limit": 1, "used": 1},
    }


@pytest.mark.parametrize("resource", ["staff_users", "active_students", "face_profiles"])
def test_capacity_rejects_only_the_exhausted_resource(capacity_db, resource):
    with pytest.raises(SubscriptionCapacityError) as error:
        assert_capacity(capacity_db, 8, resource)
    assert error.value.resource == resource
    assert error.value.code == "CAPACITY_LIMIT_REACHED"


def test_existing_person_can_receive_more_embeddings_at_profile_limit(capacity_db):
    assert_face_profile_capacity(capacity_db, 8, 11)
    with pytest.raises(SubscriptionCapacityError):
        assert_face_profile_capacity(capacity_db, 8, 99)


def test_blank_limit_means_unlimited_and_zero_is_not_accepted():
    assert normalize_optional_limit("") is None
    assert normalize_optional_limit(None) is None
    with pytest.raises(ValueError):
        normalize_optional_limit(0)
