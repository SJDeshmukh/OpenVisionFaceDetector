"""Ordered cleanup of records that reference a person in ``faces``."""


def delete_person_dependencies(execute, person_id, vendor_id=None, name=None):
    """Delete direct person dependencies before the parent ``faces`` row.

    ``execute`` accepts ``(sql, parameters)`` and may provide savepoint-based
    compatibility handling for deployments upgraded from older schemas.
    """
    clean_name = str(name).strip().lower() if name else None

    if vendor_id is None:
        statements = [
            (
                "DELETE FROM advance_revisions WHERE person_id = ? OR advance_id IN (SELECT id FROM advances WHERE person_id = ?)",
                (person_id, person_id),
            ),
            ("DELETE FROM advances WHERE person_id = ?", (person_id,)),
            ("DELETE FROM attendance_events WHERE person_id = ? OR legacy_attendance_id IN (SELECT id FROM attendance WHERE person_id = ?)", (person_id, person_id)),
            ("DELETE FROM attendance WHERE person_id = ?", (person_id,)),
            ("DELETE FROM parent_tokens WHERE student_number IN (SELECT student_number FROM parent_users WHERE selected_person_id = ?)", (person_id,)),
            ("DELETE FROM parent_users WHERE selected_person_id = ? AND id NOT IN (SELECT parent_id FROM student_parents WHERE person_id != ?)", (person_id, person_id)),
            ("DELETE FROM student_parents WHERE person_id = ?", (person_id,)),
            ("UPDATE parent_users SET selected_person_id = NULL WHERE selected_person_id = ?", (person_id,)),
            ("DELETE FROM leave_requests WHERE student_id = ?", (person_id,)),
            ("DELETE FROM lecture_attendance WHERE person_id = ?", (person_id,)),
            ("DELETE FROM academic_exam_attendance WHERE person_id = ?", (person_id,)),
            ("DELETE FROM academic_exam_candidates WHERE person_id = ?", (person_id,)),
            ("DELETE FROM academic_practical_group_members WHERE person_id = ?", (person_id,)),
            ("DELETE FROM academic_promotion_items WHERE person_id = ?", (person_id,)),
            ("DELETE FROM student_enrollment_audit WHERE person_id = ?", (person_id,)),
            ("DELETE FROM lecture_whatsapp_deliveries WHERE person_id = ?", (person_id,)),
            ("DELETE FROM exam_whatsapp_deliveries WHERE person_id = ?", (person_id,)),
            ("DELETE FROM hostel_alert_deliveries WHERE person_id = ?", (person_id,)),
            ("DELETE FROM hostel_evening_verifications WHERE person_id = ?", (person_id,)),
            ("DELETE FROM report_delivery_jobs WHERE person_id = ?", (person_id,)),
            ("DELETE FROM person_embeddings WHERE person_id = ?", (person_id,)),
            ("DELETE FROM hostel_allocations WHERE person_id = ?", (person_id,)),
            ("UPDATE hostel_beds SET reserved_for_person_id = NULL WHERE reserved_for_person_id = ?", (person_id,)),
            ("DELETE FROM shift_assignments WHERE person_id = ?", (person_id,)),
            ("DELETE FROM person_organization_assignments WHERE person_id = ?", (person_id,)),
            ("DELETE FROM student_enrollments WHERE person_id = ?", (person_id,)),
            ("DELETE FROM employee_salary_versions WHERE person_id = ?", (person_id,)),
            ("DELETE FROM payroll_line_items WHERE person_id = ?", (person_id,)),
            ("DELETE FROM hostel_allocation_history WHERE person_id = ?", (person_id,)),
            (
                "DELETE FROM active_sessions WHERE username IN (SELECT username FROM system_users WHERE person_id = ?)",
                (person_id,),
            ),
            ("DELETE FROM system_users WHERE person_id = ?", (person_id,)),
        ]
        if clean_name:
            statements.append(("DELETE FROM attendance WHERE LOWER(TRIM(name)) = ?", (clean_name,)))
    else:
        statements = [
            (
                "DELETE FROM advance_revisions WHERE vendor_id = ? AND (person_id = ? OR advance_id IN (SELECT id FROM advances WHERE vendor_id = ? AND person_id = ?))",
                (vendor_id, person_id, vendor_id, person_id),
            ),
            ("DELETE FROM advances WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM attendance_events WHERE vendor_id = ? AND (person_id = ? OR legacy_attendance_id IN (SELECT id FROM attendance WHERE vendor_id = ? AND person_id = ?))", (vendor_id, person_id, vendor_id, person_id)),
            ("DELETE FROM attendance WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            (
                "DELETE FROM parent_tokens WHERE vendor_id = ? AND student_number IN (SELECT student_number FROM parent_users WHERE vendor_id = ? AND selected_person_id = ?)",
                (vendor_id, vendor_id, person_id),
            ),
            (
                "DELETE FROM parent_users WHERE vendor_id = ? AND selected_person_id = ? AND id NOT IN (SELECT parent_id FROM student_parents WHERE vendor_id = ? AND person_id != ?)",
                (vendor_id, person_id, vendor_id, person_id),
            ),
            ("DELETE FROM student_parents WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            (
                "UPDATE parent_users SET selected_person_id = NULL WHERE vendor_id = ? AND selected_person_id = ?",
                (vendor_id, person_id),
            ),
            ("DELETE FROM leave_requests WHERE vendor_id = ? AND student_id = ?", (vendor_id, person_id)),
            ("DELETE FROM lecture_attendance WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM academic_exam_attendance WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM academic_exam_candidates WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM academic_practical_group_members WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM academic_promotion_items WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM student_enrollment_audit WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM lecture_whatsapp_deliveries WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM exam_whatsapp_deliveries WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM hostel_alert_deliveries WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM hostel_evening_verifications WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM report_delivery_jobs WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM person_embeddings WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM hostel_allocations WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("UPDATE hostel_beds SET reserved_for_person_id = NULL WHERE vendor_id = ? AND reserved_for_person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM shift_assignments WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM person_organization_assignments WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM student_enrollments WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM employee_salary_versions WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM payroll_line_items WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            ("DELETE FROM hostel_allocation_history WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
            (
                "DELETE FROM active_sessions WHERE vendor_id = ? AND username IN (SELECT username FROM system_users WHERE vendor_id = ? AND person_id = ?)",
                (vendor_id, vendor_id, person_id),
            ),
            ("DELETE FROM system_users WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id)),
        ]
        if clean_name:
            statements.append(("DELETE FROM attendance WHERE vendor_id = ? AND LOWER(TRIM(name)) = ?", (vendor_id, clean_name)))

    for sql, parameters in statements:
        try:
            execute(sql, parameters)
        except Exception as exc:
            # Lightweight SQLite deployments may predate optional modules. The
            # production caller uses savepoints for the equivalent PostgreSQL
            # compatibility path, where a failed statement would otherwise
            # abort the transaction.
            if exc.__class__.__module__.startswith("sqlite3"):
                message = str(exc).lower()
                if "no such table" in message or "no such column" in message:
                    continue
            raise
