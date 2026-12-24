"""Staged, reviewable student promotions with tenant and academic-scope checks."""

from __future__ import annotations

from datetime import date, timedelta
import json

from services.subscription_capacity_service import table_columns

from services.academic_access_service import (
    class_in_branch_admin_scope,
    class_in_year_admin_scope,
    ensure_academic_access_tables,
)
from services.academic_lifecycle_service import AcademicLifecycleError, enroll_student, list_academic_config


PROMOTION_ROLES = {"super_admin", "vendor_admin", "admin", "owner", "year_admin", "branch_admin"}
COLLEGE_ADMIN_ROLES = {"super_admin", "vendor_admin", "admin", "owner"}
OPEN_STATUSES = {"DRAFT", "YEAR_SUBMITTED", "SUBMITTED", "APPLYING"}


def _is_pg(conn):
    return bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()


def _dict(row, columns):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns, row))


def ensure_promotion_queue_tables(conn):
    ensure_academic_access_tables(conn)
    if _is_pg(conn):
        return
    cursor = conn.cursor()
    serial = "SERIAL PRIMARY KEY" if _is_pg(conn) else "INTEGER PRIMARY KEY AUTOINCREMENT"
    statements = [
        f"""CREATE TABLE IF NOT EXISTS academic_promotion_batches (
            id {serial}, vendor_id INTEGER NOT NULL, source_class_id INTEGER NOT NULL,
            source_session_id INTEGER NOT NULL, target_session_id INTEGER NOT NULL,
            program_id INTEGER NOT NULL, source_year_of_study INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL,
            submitted_by TEXT, reviewed_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, submitted_at TIMESTAMP,
            applied_at TIMESTAMP, cancelled_at TIMESTAMP)""",
        f"""CREATE TABLE IF NOT EXISTS academic_promotion_items (
            id {serial}, vendor_id INTEGER NOT NULL, batch_id INTEGER NOT NULL,
            person_id INTEGER NOT NULL, source_enrollment_id INTEGER NOT NULL,
            selected INTEGER NOT NULL DEFAULT 1, action TEXT NOT NULL,
            reason TEXT, target_division TEXT, target_roll_number TEXT,
            is_open INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(batch_id, person_id))""",
        "CREATE INDEX IF NOT EXISTS idx_promotion_batches_vendor_status ON academic_promotion_batches(vendor_id, status, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_promotion_items_batch ON academic_promotion_items(vendor_id, batch_id, selected)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_open_promotion_enrollment ON academic_promotion_items(vendor_id, source_enrollment_id) WHERE is_open = 1",
    ]
    for statement in statements:
        cursor.execute(statement)
    cursor.execute("PRAGMA table_info(academic_promotion_batches)")
    columns = {str(row[1]) for row in (cursor.fetchall() or [])}
    if "cancellation_reason" not in columns:
        cursor.execute("ALTER TABLE academic_promotion_batches ADD COLUMN cancellation_reason TEXT")
    conn.commit()


def _parse_iso(value):
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _class_scope(conn, vendor_id, class_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT c.id, c.label, c.class_year, c.division, c.branch,
                  c.academic_session_id, c.program_id, c.year_of_study,
                  s.code AS session_code, s.start_date AS session_start,
                  p.code AS program_code, p.name AS program_name, p.duration_years,
                  p.structure, p.semesters_per_year
           FROM classes c
           JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
           JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
           WHERE c.id = ? AND c.vendor_id = ?""",
        (class_id, vendor_id),
    )
    columns = ["id", "label", "class_year", "division", "branch", "academic_session_id", "program_id", "year_of_study", "session_code", "session_start", "program_code", "program_name", "duration_years", "structure", "semesters_per_year"]
    result = _dict(cursor.fetchone(), columns)
    if not result:
        raise AcademicLifecycleError("Source class was not found", "CLASS_NOT_FOUND", 404)
    return result


def _can_manage_class(conn, vendor_id, username, role, class_id):
    if role in COLLEGE_ADMIN_ROLES:
        return True
    if role == "year_admin":
        return class_in_year_admin_scope(conn, vendor_id, username, class_id)
    if role == "branch_admin":
        return class_in_branch_admin_scope(conn, vendor_id, username, class_id)
    return False


def promotion_options(conn, vendor_id, username, role):
    ensure_promotion_queue_tables(conn)
    config = list_academic_config(conn, vendor_id)
    cursor = conn.cursor()
    if role in COLLEGE_ADMIN_ROLES:
        cursor.execute(
            """SELECT c.id, c.label, c.class_year, c.division, c.branch, c.academic_session_id,
                      c.program_id, c.year_of_study, s.code AS session_code,
                      s.start_date AS session_start,
                      p.code AS program_code, p.name AS program_name, p.duration_years
               FROM classes c JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
               JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
               WHERE c.vendor_id = ?
                 AND EXISTS (SELECT 1 FROM student_enrollments e
                             WHERE e.vendor_id = c.vendor_id AND e.class_id = c.id AND e.status = 'ACTIVE')
               ORDER BY s.start_date DESC, p.name, c.year_of_study, c.division""",
            (vendor_id,),
        )
    elif role == "year_admin":
        cursor.execute(
            """SELECT DISTINCT c.id, c.label, c.class_year, c.division, c.branch, c.academic_session_id,
                      c.program_id, c.year_of_study, s.code AS session_code,
                      s.start_date AS session_start,
                      p.code AS program_code, p.name AS program_name, p.duration_years
               FROM classes c JOIN academic_admin_scopes aas
                 ON aas.vendor_id = c.vendor_id AND aas.academic_session_id = c.academic_session_id
                AND aas.year_of_study = c.year_of_study AND aas.program_id = c.program_id
               JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
               JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
               WHERE c.vendor_id = ? AND LOWER(aas.username) = LOWER(?) AND aas.is_active = 1
                 AND EXISTS (SELECT 1 FROM student_enrollments e
                             WHERE e.vendor_id = c.vendor_id AND e.class_id = c.id AND e.status = 'ACTIVE')
               ORDER BY s.code DESC, p.name, c.year_of_study, c.division""",
            (vendor_id, username),
        )
    elif role == "branch_admin":
        cursor.execute(
            """SELECT DISTINCT c.id, c.label, c.class_year, c.division, c.branch, c.academic_session_id,
                      c.program_id, c.year_of_study, s.code AS session_code,
                      s.start_date AS session_start, p.code AS program_code, p.name AS program_name,
                      p.duration_years
               FROM classes c JOIN academic_branch_admin_scopes bas
                 ON bas.vendor_id = c.vendor_id AND bas.academic_session_id = c.academic_session_id
                AND bas.program_id = c.program_id
               JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
               JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
               WHERE c.vendor_id = ? AND LOWER(bas.username) = LOWER(?) AND bas.is_active = 1
                 AND EXISTS (SELECT 1 FROM student_enrollments e
                             WHERE e.vendor_id = c.vendor_id AND e.class_id = c.id AND e.status = 'ACTIVE')
               ORDER BY s.code DESC, p.name, c.year_of_study, c.division""",
            (vendor_id, username),
        )
    else:
        cursor.execute(
            """SELECT DISTINCT c.id, c.label, c.class_year, c.division, c.branch, c.academic_session_id,
                      c.program_id, c.year_of_study, s.code AS session_code,
                      s.start_date AS session_start,
                      p.code AS program_code, p.name AS program_name, p.duration_years
               FROM classes c JOIN faculty_academic_assignments faa
                 ON faa.vendor_id = c.vendor_id AND faa.class_id = c.id
               JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
               JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
               WHERE c.vendor_id = ? AND LOWER(faa.faculty_username) = LOWER(?)
                 AND EXISTS (SELECT 1 FROM student_enrollments e
                             WHERE e.vendor_id = c.vendor_id AND e.class_id = c.id AND e.status = 'ACTIVE')
               ORDER BY s.code DESC, p.name, c.year_of_study, c.division""",
            (vendor_id, username),
        )
    columns = ["id", "label", "class_year", "division", "branch", "academic_session_id", "program_id", "year_of_study", "session_code", "session_start", "program_code", "program_name", "duration_years"]
    classes = [_dict(row, columns) for row in (cursor.fetchall() or [])]
    if classes:
        class_ids = [int(item["id"]) for item in classes]
        marks = ",".join("?" for _ in class_ids)
        cursor.execute(
            f"""SELECT class_id, COUNT(*) FROM student_enrollments
                WHERE vendor_id = ? AND status = 'ACTIVE' AND class_id IN ({marks})
                GROUP BY class_id""",
            (vendor_id, *class_ids),
        )
        student_counts = {int(row[0]): int(row[1]) for row in (cursor.fetchall() or [])}
        cursor.execute(
            f"""SELECT source_class_id, COUNT(*) FROM academic_promotion_batches
                WHERE vendor_id = ? AND status IN ('DRAFT', 'YEAR_SUBMITTED', 'SUBMITTED', 'APPLYING')
                  AND source_class_id IN ({marks}) GROUP BY source_class_id""",
            (vendor_id, *class_ids),
        )
        open_queues = {int(row[0]): int(row[1]) for row in (cursor.fetchall() or [])}
        for item in classes:
            item["active_student_count"] = student_counts.get(int(item["id"]), 0)
            item["has_open_queue"] = open_queues.get(int(item["id"]), 0) > 0
    return {"sessions": config["sessions"], "programs": config["programs"], "classes": classes}


def create_promotion_batch(conn, vendor_id, username, role, payload):
    ensure_promotion_queue_tables(conn)
    if role != "year_admin":
        raise AcademicLifecycleError(
            "Only the assigned Year Admin can prepare a promotion queue",
            "YEAR_ADMIN_REQUIRED",
            403,
        )
    try:
        class_id = int(payload.get("source_class_id"))
        target_session_id = int(payload.get("target_session_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Source class and target academic session are required") from exc
    source = _class_scope(conn, vendor_id, class_id)
    if not _can_manage_class(conn, vendor_id, username, role, class_id):
        raise AcademicLifecycleError("You cannot manage promotions for this class", "FORBIDDEN", 403)

    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, code, start_date FROM academic_sessions WHERE id = ? AND vendor_id = ?",
        (target_session_id, vendor_id),
    )
    target_row = cursor.fetchone()
    if not target_row:
        raise AcademicLifecycleError("Target academic session was not found", "SESSION_NOT_FOUND", 404)
    target = _dict(target_row, ["id", "code", "start_date"])
    if int(target["id"]) == int(source["academic_session_id"]) or _parse_iso(target["start_date"]) <= _parse_iso(source["session_start"]):
        raise AcademicLifecycleError("Target session must start after the source session", "SESSION_ORDER_INVALID")

    cursor.execute(
        """SELECT e.id, e.person_id, f.name, e.division, e.roll_number
           FROM student_enrollments e JOIN faces f ON f.id = e.person_id AND f.vendor_id = e.vendor_id
           WHERE e.vendor_id = ? AND e.class_id = ? AND e.academic_session_id = ?
             AND e.program_id = ? AND e.year_of_study = ? AND e.status = 'ACTIVE'
           ORDER BY COALESCE(e.roll_number, ''), f.name""",
        (vendor_id, class_id, source["academic_session_id"], source["program_id"], source["year_of_study"]),
    )
    students = cursor.fetchall() or []
    if not students:
        raise AcademicLifecycleError("No active students were found in this class", "EMPTY_CLASS", 409)
    enrollment_ids = [int(row[0]) for row in students]
    marks = ",".join("?" for _ in enrollment_ids)
    cursor.execute(
        f"SELECT source_enrollment_id FROM academic_promotion_items WHERE vendor_id = ? AND is_open = 1 AND source_enrollment_id IN ({marks}) LIMIT 1",
        (vendor_id, *enrollment_ids),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("One or more students are already in an open promotion queue", "PROMOTION_ALREADY_QUEUED", 409)

    cursor.execute(
        """INSERT INTO academic_promotion_batches
           (vendor_id, source_class_id, source_session_id, target_session_id, program_id,
            source_year_of_study, status, created_by)
           VALUES (?, ?, ?, ?, ?, ?, 'DRAFT', ?)""",
        (vendor_id, class_id, source["academic_session_id"], target_session_id,
         source["program_id"], source["year_of_study"], username),
    )
    batch_id = cursor.lastrowid
    action = "GRADUATE" if int(source["year_of_study"]) >= int(source["duration_years"]) else "PROMOTE"
    for row in students:
        try:
            cursor.execute(
                """INSERT INTO academic_promotion_items
                   (vendor_id, batch_id, person_id, source_enrollment_id, selected, action,
                    target_division, target_roll_number, is_open)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?, 1)""",
                (vendor_id, batch_id, row[1], row[0], action, row[3], row[4]),
            )
        except Exception as exc:
            message = str(exc).lower()
            if "unique" in message or "duplicate" in message:
                raise AcademicLifecycleError(
                    "A student was added to another promotion queue. Reload and try again.",
                    "PROMOTION_ALREADY_QUEUED", 409,
                ) from exc
            raise
    conn.commit()
    return batch_id


def _batch_access_clause(role):
    if role in COLLEGE_ADMIN_ROLES:
        return "", []
    if role == "year_admin":
        return (
            " AND EXISTS (SELECT 1 FROM academic_admin_scopes aas WHERE aas.vendor_id = b.vendor_id "
            "AND LOWER(aas.username) = LOWER(?) AND aas.academic_session_id = b.source_session_id "
            "AND aas.year_of_study = b.source_year_of_study "
            "AND aas.program_id = b.program_id AND aas.is_active = 1)",
            None,
        )
    if role == "branch_admin":
        return (
            " AND EXISTS (SELECT 1 FROM academic_branch_admin_scopes bas WHERE bas.vendor_id = b.vendor_id "
            "AND LOWER(bas.username) = LOWER(?) AND bas.academic_session_id = b.source_session_id "
            "AND bas.program_id = b.program_id AND bas.is_active = 1)",
            None,
        )
    return " AND LOWER(b.created_by) = LOWER(?)", None


def list_promotion_batches(conn, vendor_id, username, role):
    ensure_promotion_queue_tables(conn)
    extra, fixed = _batch_access_clause(role)
    params = [vendor_id]
    if fixed is None:
        params.append(username)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT b.id, b.source_class_id, b.source_session_id, b.target_session_id,
                  b.program_id, b.source_year_of_study, b.status, b.created_by,
                  b.submitted_by, b.reviewed_by, b.created_at, b.submitted_at, b.applied_at,
                  c.label AS class_label, c.division, ss.code AS source_session_code,
                  ts.code AS target_session_code, p.code AS program_code, p.name AS program_name,
                  COUNT(i.id) AS student_count,
                  COALESCE(SUM(CASE WHEN i.selected = 1 THEN 1 ELSE 0 END), 0) AS selected_count
           FROM academic_promotion_batches b
           JOIN classes c ON c.id = b.source_class_id AND c.vendor_id = b.vendor_id
           JOIN academic_sessions ss ON ss.id = b.source_session_id AND ss.vendor_id = b.vendor_id
           JOIN academic_sessions ts ON ts.id = b.target_session_id AND ts.vendor_id = b.vendor_id
           JOIN academic_programs p ON p.id = b.program_id AND p.vendor_id = b.vendor_id
           LEFT JOIN academic_promotion_items i ON i.batch_id = b.id AND i.vendor_id = b.vendor_id
           WHERE b.vendor_id = ?""" + extra +
        """ GROUP BY b.id, b.source_class_id, b.source_session_id, b.target_session_id,
                    b.program_id, b.source_year_of_study, b.status, b.created_by,
                    b.submitted_by, b.reviewed_by, b.created_at, b.submitted_at, b.applied_at,
                    c.label, c.division, ss.code, ts.code, p.code, p.name
             ORDER BY b.created_at DESC, b.id DESC""",
        tuple(params),
    )
    columns = ["id", "source_class_id", "source_session_id", "target_session_id", "program_id", "source_year_of_study", "status", "created_by", "submitted_by", "reviewed_by", "created_at", "submitted_at", "applied_at", "class_label", "division", "source_session_code", "target_session_code", "program_code", "program_name", "student_count", "selected_count"]
    batches = [_dict(row, columns) for row in (cursor.fetchall() or [])]
    for batch in batches:
        cursor.execute(
            """SELECT i.id, i.person_id, i.source_enrollment_id, i.selected, i.action,
                      i.reason, i.target_division, i.target_roll_number, f.name,
                      e.roll_number, e.status AS source_status
               FROM academic_promotion_items i
               JOIN faces f ON f.id = i.person_id AND f.vendor_id = i.vendor_id
               JOIN student_enrollments e ON e.id = i.source_enrollment_id AND e.vendor_id = i.vendor_id
               WHERE i.vendor_id = ? AND i.batch_id = ? ORDER BY COALESCE(e.roll_number, ''), f.name""",
            (vendor_id, batch["id"]),
        )
        item_cols = ["id", "person_id", "source_enrollment_id", "selected", "action", "reason", "target_division", "target_roll_number", "student_name", "roll_number", "source_status"]
        batch["items"] = [_dict(row, item_cols) for row in (cursor.fetchall() or [])]
    return batches


def _load_batch_for_actor(conn, vendor_id, batch_id, username, role):
    batches = list_promotion_batches(conn, vendor_id, username, role)
    batch = next((item for item in batches if int(item["id"]) == int(batch_id)), None)
    if not batch:
        raise AcademicLifecycleError("Promotion queue was not found", "PROMOTION_NOT_FOUND", 404)
    return batch


def update_promotion_selection(conn, vendor_id, batch_id, username, role, payload):
    batch = _load_batch_for_actor(conn, vendor_id, batch_id, username, role)
    if role != "year_admin" or str(batch.get("created_by") or "").lower() != str(username or "").lower():
        raise AcademicLifecycleError("Only the preparing Year Admin can edit this draft", "FORBIDDEN", 403)
    if batch["status"] != "DRAFT":
        raise AcademicLifecycleError("Only a draft promotion queue can be edited", "PROMOTION_LOCKED", 409)
    rows = payload.get("items")
    if not isinstance(rows, list):
        raise AcademicLifecycleError("items must be a list")
    supplied = {}
    for item in rows:
        try:
            item_id = int(item.get("id"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Every promotion item must have a valid id") from exc
        if item_id in supplied:
            raise AcademicLifecycleError("Every promotion item must be supplied once")
        supplied[item_id] = item
    expected = {int(item["id"]) for item in batch["items"]}
    if set(supplied) != expected:
        raise AcademicLifecycleError("Submit a decision for every student in the queue", "INCOMPLETE_PROMOTION_DECISIONS", 409)
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE academic_promotion_batches SET status = 'EDITING', updated_at = CURRENT_TIMESTAMP
           WHERE id = ? AND vendor_id = ? AND status = 'DRAFT'""",
        (batch_id, vendor_id),
    )
    if cursor.rowcount != 1:
        raise AcademicLifecycleError("Promotion queue changed; reload and try again", "PROMOTION_CONFLICT", 409)
    for item_id, item in supplied.items():
        selected = 1 if bool(item.get("selected")) else 0
        reason = str(item.get("reason") or "").strip()[:255] or None
        division = str(item.get("target_division") or "").strip()[:50] or None
        roll_number = str(item.get("target_roll_number") or "").strip()[:80] or None
        cursor.execute(
            """UPDATE academic_promotion_items SET selected = ?, reason = ?,
                      target_division = ?, target_roll_number = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND batch_id = ? AND vendor_id = ?""",
            (selected, reason, division, roll_number, item_id, batch_id, vendor_id),
        )
    cursor.execute(
        """UPDATE academic_promotion_batches SET status = 'DRAFT', updated_at = CURRENT_TIMESTAMP
           WHERE id = ? AND vendor_id = ? AND status = 'EDITING'""",
        (batch_id, vendor_id),
    )
    conn.commit()


def submit_promotion_batch(conn, vendor_id, batch_id, username, role):
    batch = _load_batch_for_actor(conn, vendor_id, batch_id, username, role)
    current_status = batch["status"]
    if current_status == "DRAFT" and role == "year_admin":
        next_status = "YEAR_SUBMITTED"
    elif current_status == "YEAR_SUBMITTED" and role == "branch_admin":
        next_status = "SUBMITTED"
    else:
        raise AcademicLifecycleError("This promotion queue cannot be submitted at its current approval stage", "PROMOTION_LOCKED", 409)
    if current_status == "DRAFT" and not any(bool(item["selected"]) for item in batch["items"]):
        raise AcademicLifecycleError("Select at least one student before submitting")
    cursor = conn.cursor()
    if next_status == "YEAR_SUBMITTED":
        cursor.execute(
            """UPDATE academic_promotion_batches SET status = 'YEAR_SUBMITTED', submitted_by = ?,
                      submitted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ? AND status = 'DRAFT'""",
            (username, batch_id, vendor_id),
        )
    else:
        cursor.execute(
            """UPDATE academic_promotion_batches SET status = 'SUBMITTED',
                      submitted_by = COALESCE(submitted_by, ?), reviewed_by = ?,
                      submitted_at = COALESCE(submitted_at, CURRENT_TIMESTAMP), updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ? AND status = ?""",
            (username, username, batch_id, vendor_id, current_status),
        )
    if cursor.rowcount != 1:
        raise AcademicLifecycleError("Promotion queue changed; reload and try again", "PROMOTION_CONFLICT", 409)
    conn.commit()
    return next_status


def cancel_promotion_batch(conn, vendor_id, batch_id, username, role, reason=""):
    batch = _load_batch_for_actor(conn, vendor_id, batch_id, username, role)
    if batch["status"] not in {"DRAFT", "YEAR_SUBMITTED", "SUBMITTED"}:
        raise AcademicLifecycleError("This promotion queue can no longer be cancelled", "PROMOTION_LOCKED", 409)
    if batch["status"] == "SUBMITTED" and role not in COLLEGE_ADMIN_ROLES:
        raise AcademicLifecycleError("Only the College Admin can cancel a submitted queue", "FORBIDDEN", 403)
    if batch["status"] == "YEAR_SUBMITTED" and role != "branch_admin":
        raise AcademicLifecycleError("Only the Branch Admin can reject a queue submitted by a Year Admin", "FORBIDDEN", 403)
    if batch["status"] == "DRAFT" and (
        role != "year_admin" or str(batch.get("created_by") or "").lower() != str(username or "").lower()
    ):
        raise AcademicLifecycleError("Only the preparing Year Admin can cancel this draft", "FORBIDDEN", 403)
    normalized_reason = str(reason or "").strip()
    if batch["status"] in {"YEAR_SUBMITTED", "SUBMITTED"} and len(normalized_reason) < 5:
        raise AcademicLifecycleError("A rejection reason of at least 5 characters is required")
    previous_status = batch["status"]
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE academic_promotion_batches SET status = 'CANCELLED', cancellation_reason = ?, cancelled_at = CURRENT_TIMESTAMP,
                  updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ? AND status IN ('DRAFT', 'YEAR_SUBMITTED', 'SUBMITTED')""",
        (normalized_reason or None, batch_id, vendor_id),
    )
    if cursor.rowcount != 1:
        raise AcademicLifecycleError("Promotion queue changed; reload and try again", "PROMOTION_CONFLICT", 409)
    cursor.execute("UPDATE academic_promotion_items SET is_open = 0 WHERE batch_id = ? AND vendor_id = ?", (batch_id, vendor_id))
    conn.commit()
    return previous_status


def apply_promotion_batch(conn, vendor_id, batch_id, reviewer):
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE academic_promotion_batches SET status = 'APPLYING',
                  updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ? AND status = 'SUBMITTED'""",
        (batch_id, vendor_id),
    )
    if cursor.rowcount != 1:
        raise AcademicLifecycleError("Only a submitted queue can be applied, or it is already processing", "PROMOTION_CONFLICT", 409)
    cursor.execute(
        """SELECT b.source_session_id, b.target_session_id, b.program_id, b.source_year_of_study,
                  ts.start_date AS target_start_date, ts.status AS target_status,
                  p.duration_years, p.structure, p.semesters_per_year
           FROM academic_promotion_batches b
           JOIN academic_sessions ts ON ts.id = b.target_session_id AND ts.vendor_id = b.vendor_id
           JOIN academic_programs p ON p.id = b.program_id AND p.vendor_id = b.vendor_id
           WHERE b.id = ? AND b.vendor_id = ?""",
        (batch_id, vendor_id),
    )
    details = _dict(cursor.fetchone(), ["source_session_id", "target_session_id", "program_id", "source_year_of_study", "target_start_date", "target_status", "duration_years", "structure", "semesters_per_year"])
    if not details or details["target_status"] != "ACTIVE":
        raise AcademicLifecycleError("Activate the target academic session before applying promotions", "SESSION_NOT_ACTIVE", 409)
    cursor.execute(
        """SELECT i.person_id, i.source_enrollment_id, i.action, i.reason,
                  i.target_division, i.target_roll_number,
                  e.program_id, e.year_of_study, e.semester, e.division, e.roll_number,
                  e.status AS source_status
           FROM academic_promotion_items i
           JOIN student_enrollments e ON e.id = i.source_enrollment_id AND e.vendor_id = i.vendor_id
           WHERE i.vendor_id = ? AND i.batch_id = ? AND i.selected = 1 ORDER BY i.id""",
        (vendor_id, batch_id),
    )
    items = cursor.fetchall() or []
    if not items:
        raise AcademicLifecycleError("No students are selected for promotion")
    target_start = _parse_iso(details["target_start_date"])
    results = []
    for row in items:
        item = _dict(row, ["person_id", "source_enrollment_id", "action", "reason", "target_division", "target_roll_number", "program_id", "year_of_study", "semester", "division", "roll_number", "source_status"])
        if item["source_status"] != "ACTIVE" or int(item["program_id"]) != int(details["program_id"]) or int(item["year_of_study"]) != int(details["source_year_of_study"]):
            raise AcademicLifecycleError("A student enrollment changed after this queue was prepared. Cancel it and create a fresh queue.", "STALE_PROMOTION_QUEUE", 409)
        cursor.execute(
            """SELECT 1 FROM student_enrollments
               WHERE vendor_id = ? AND person_id = ? AND academic_session_id = ? AND status = 'ACTIVE'
               LIMIT 1""",
            (vendor_id, item["person_id"], details["target_session_id"]),
        )
        if cursor.fetchone():
            raise AcademicLifecycleError(
                "A selected student is already active in the target session. Existing target-year students are never overwritten.",
                "TARGET_ENROLLMENT_EXISTS", 409,
            )
        final_year = int(item["year_of_study"]) >= int(details["duration_years"])
        if final_year:
            end_date = target_start - timedelta(days=1)
            cursor.execute(
                """UPDATE student_enrollments SET status = 'GRADUATED', effective_to = ?,
                          change_reason = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND vendor_id = ? AND status = 'ACTIVE'""",
                (end_date.isoformat(), item["reason"] or "Program completed", item["source_enrollment_id"], vendor_id),
            )
            if cursor.rowcount != 1:
                raise AcademicLifecycleError("A student enrollment changed during promotion", "PROMOTION_CONFLICT", 409)
            cursor.execute(
                """INSERT INTO student_enrollment_audit
                   (vendor_id, person_id, enrollment_id, action, previous_data, new_data, actor_username)
                   VALUES (?, ?, ?, 'GRADUATED', ?, ?, ?)""",
                (vendor_id, item["person_id"], item["source_enrollment_id"],
                 json.dumps({"status": "ACTIVE"}), json.dumps({"status": "GRADUATED", "effective_to": end_date.isoformat()}), reviewer),
            )
            face_columns = set(table_columns(conn, "faces"))
            assignments = []
            params = []
            if "student_status" in face_columns:
                assignments.append("student_status = ?")
                params.append("graduated")
            if "login_enabled" in face_columns:
                assignments.append("login_enabled = 0")
            if "exit_date" in face_columns:
                assignments.append("exit_date = ?")
                params.append(end_date.isoformat())
            if "exit_reason" in face_columns:
                assignments.append("exit_reason = ?")
                params.append(item["reason"] or "Program completed")
            if "status_updated_at" in face_columns:
                assignments.append("status_updated_at = CURRENT_TIMESTAMP")
            if "status_updated_by" in face_columns:
                assignments.append("status_updated_by = ?")
                params.append(reviewer)
            if assignments:
                cursor.execute(
                    f"UPDATE faces SET {', '.join(assignments)} WHERE id = ? AND vendor_id = ?",
                    (*params, item["person_id"], vendor_id),
                )
            if {"active_sessions", "system_users"}.issubset({
                table for table in ("active_sessions", "system_users")
                if table_columns(conn, table)
            }):
                cursor.execute(
                    """DELETE FROM active_sessions WHERE vendor_id = ? AND LOWER(username) IN (
                           SELECT LOWER(username) FROM system_users
                           WHERE vendor_id = ? AND person_id = ?
                       )""",
                    (vendor_id, vendor_id, item["person_id"]),
                )
            results.append({"person_id": item["person_id"], "action": "graduate", "status": "GRADUATED"})
            continue
        next_year = int(item["year_of_study"]) + 1
        next_semester = (((next_year - 1) * int(details["semesters_per_year"])) + 1) if details["structure"] == "SEMESTER" else None
        enrollment, result = enroll_student(
            conn, vendor_id, int(item["person_id"]), {
                "academic_session_id": details["target_session_id"], "program_id": details["program_id"],
                "year_of_study": next_year, "semester": next_semester,
                "division": item["target_division"] or item["division"],
                "roll_number": item["target_roll_number"] or item["roll_number"],
                "effective_from": target_start.isoformat(), "change_reason": item["reason"] or "Promoted",
            }, reviewer, source="PROMOTION_QUEUE", ensure_schema=False, commit=False,
        )
        results.append({"person_id": item["person_id"], "action": "promote", "result": result, "enrollment_id": enrollment["id"]})
    cursor.execute(
        """UPDATE academic_promotion_batches SET status = 'APPLIED', applied_at = CURRENT_TIMESTAMP,
                  updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ? AND status = 'APPLYING'""",
        (batch_id, vendor_id),
    )
    cursor.execute("UPDATE academic_promotion_items SET is_open = 0 WHERE batch_id = ? AND vendor_id = ?", (batch_id, vendor_id))
    conn.commit()
    return results
