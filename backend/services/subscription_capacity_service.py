"""Tenant capacity accounting for separately billed application resources."""


STAFF_ROLES = {"vendor_admin", "admin", "owner", "branch_admin", "year_admin", "faculty", "staff"}
RESOURCE_CONFIG = {
    "staff_users": ("max_staff_users", "staff login accounts"),
    "active_students": ("max_active_students", "active students"),
    "face_profiles": ("max_face_profiles", "face profiles"),
}


class SubscriptionCapacityError(RuntimeError):
    code = "CAPACITY_LIMIT_REACHED"
    status = 409

    def __init__(self, resource, limit, current):
        self.resource = resource
        self.limit = int(limit)
        self.current = int(current)
        label = RESOURCE_CONFIG[resource][1]
        super().__init__(
            f"The subscription limit of {self.limit} {label} has been reached. "
            "Archive an existing record, mark a program completion, or update the vendor plan."
        )


def table_columns(conn, table_name):
    """Read columns without relying on the process-wide schema cache."""
    if table_name not in {"subscriptions", "faces", "active_sessions", "system_users"}:
        raise ValueError("Unsupported capacity table")
    cursor = conn.cursor()
    is_pg = bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()
    if is_pg:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
            (table_name,),
        )
        return [str(row[0]) for row in (cursor.fetchall() or [])]
    cursor.execute(f"PRAGMA table_info({table_name})")
    return [str(row[1]) for row in (cursor.fetchall() or [])]


def normalize_optional_limit(value):
    """Return a positive limit or None, where None means unlimited."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Capacity limits must be positive whole numbers or left blank") from exc
    if parsed < 1:
        raise ValueError("Capacity limits must be at least 1 or left blank for unlimited")
    return parsed


def _scalar(cursor, query, params):
    cursor.execute(query, params)
    row = cursor.fetchone()
    return int((row[0] if row else 0) or 0)


def _limit_for(conn, vendor_id, resource):
    column = RESOURCE_CONFIG[resource][0]
    if column not in set(table_columns(conn, "subscriptions")):
        return None
    cursor = conn.cursor()
    cursor.execute(f"SELECT {column} FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
    row = cursor.fetchone()
    return normalize_optional_limit(row[0] if row else None)


def _usage_for(conn, vendor_id, resource):
    cursor = conn.cursor()
    if resource == "staff_users":
        role_marks = ",".join("?" for _ in STAFF_ROLES)
        return _scalar(
            cursor,
            f"SELECT COUNT(*) FROM system_users WHERE vendor_id = ? AND LOWER(role) IN ({role_marks})",
            (vendor_id, *sorted(STAFF_ROLES)),
        )
    if resource == "active_students":
        return _scalar(
            cursor,
            "SELECT COUNT(DISTINCT person_id) FROM student_enrollments WHERE vendor_id = ? AND status = 'ACTIVE'",
            (vendor_id,),
        )
    return _scalar(
        cursor,
        "SELECT COUNT(DISTINCT person_id) FROM person_embeddings WHERE vendor_id = ?",
        (vendor_id,),
    )


def capacity_snapshot(conn, vendor_id):
    """Return limits and live usage. Missing legacy columns remain unlimited."""
    return {
        resource: {
            "limit": _limit_for(conn, vendor_id, resource),
            "used": _usage_for(conn, vendor_id, resource),
        }
        for resource in RESOURCE_CONFIG
    }


def resource_capacity(conn, vendor_id, resource):
    if resource not in RESOURCE_CONFIG:
        raise ValueError("Unknown subscription capacity resource")
    return {
        "limit": _limit_for(conn, vendor_id, resource),
        "used": _usage_for(conn, vendor_id, resource),
    }


def assert_capacity(conn, vendor_id, resource, increment=1):
    if resource not in RESOURCE_CONFIG:
        raise ValueError("Unknown subscription capacity resource")
    snapshot = resource_capacity(conn, vendor_id, resource)
    limit = snapshot["limit"]
    if limit is not None and snapshot["used"] + int(increment) > limit:
        raise SubscriptionCapacityError(resource, limit, snapshot["used"])
    return snapshot


def assert_face_profile_capacity(conn, vendor_id, person_id):
    cursor = conn.cursor()
    cursor.execute(
        "SELECT 1 FROM person_embeddings WHERE vendor_id = ? AND person_id = ? LIMIT 1",
        (vendor_id, person_id),
    )
    if cursor.fetchone():
        return
    assert_capacity(conn, vendor_id, "face_profiles")
