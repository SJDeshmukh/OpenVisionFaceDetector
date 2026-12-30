import os
import json
import logging
import re
import subprocess
import sys
from datetime import datetime, date
from pathlib import Path
from utils import get_db_connection, _run, ensure_audit_logs_table, logger
import db_factory


def _safe_schema_failure_summary(stderr: str) -> str:
    """Return the final migration error without leaking connection credentials."""
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if not lines:
        return "schema controller exited without a diagnostic"
    summary = next(
        (
            line
            for line in reversed(lines)
            if "(Background on this error at:" not in line
            and re.search(r"(?i)(?:psycopg2\.errors\.|sqlalchemy\.exc\.|\b(?:Error|Exception):)", line)
        ),
        lines[-1],
    )
    summary = re.sub(
        r"(?i)(postgres(?:ql)?(?:\+[a-z0-9_]+)?://)[^\s/@]+@",
        r"\1[redacted]@",
        summary,
    )
    summary = re.sub(
        r"(?i)\b(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        summary,
    )
    return summary[:1200]


def ensure_versioned_postgres_schema():
    """Upgrade PostgreSQL to the checked-in Alembic head before serving traffic.

    This is intentionally a no-op for local SQLite. The schema controller owns
    locking, legacy adoption checks, migration execution, and final verification.
    """
    backend_dir = Path(__file__).resolve().parents[1]
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url.startswith(("postgresql://", "postgresql+psycopg2://")):
        return False

    script = backend_dir / "scripts" / "schema_control.py"
    try:
        result = subprocess.run(
            [sys.executable, str(script), "verify"],
            cwd=str(backend_dir),
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("PostgreSQL schema startup upgrade timed out") from exc
    if result.stdout:
        logger.info("Schema startup: %s", result.stdout.strip())
    if result.returncode != 0:
        # Keep the backend fail-closed, but report the actual migration failure
        # in journalctl. Only the final exception line is emitted, with common
        # credential forms redacted, because subprocess stderr is captured here.
        logger.error(
            "PostgreSQL schema startup upgrade failed: %s",
            _safe_schema_failure_summary(result.stderr),
        )
        raise RuntimeError("PostgreSQL schema is not ready for this application version")
    return True

def bootstrap_db():
    """Initializes the database, runs migrations, and seeds initial data."""
    # 1. Initialize schemas (PostgreSQL and SQLite fallback)
    db_factory.init_schemas()
    
    # 2. Check for recovery (if SQLite has data and PG is available)
    db_factory.check_and_recover()
    
    # 3. Data seeding and performance tweaks
    seed_superadmin()
    ensure_vendor_companies_and_subscription_features()
    migrate_legacy_usernames_to_email()
    add_performance_indexes()
    
    # 4. Run schema migrations/checks for all database types
    add_missing_columns()
    ensure_invoice_configuration_schema()
    assign_default_employee_shifts()
    repair_face_display_ids()
    ensure_audit_logs_table()
    
    # 5. Legacy migration helpers for SQLite
    from db_factory import is_fallback_mode, DATABASE_URL
    if not DATABASE_URL or is_fallback_mode():
        # These are mostly SQLite-specific migrations handled in app.py previously
        pass 

def seed_superadmin():
    """Seeds the default superadmin account if it doesn't exist."""
    from services.auth_service import hash_password
    conn = get_db_connection()
    try:
        username = "superadmin"
        default_password = hash_password("admin123")
        # Use _run for cross-DB placeholder handling
        # Postgres ON CONFLICT vs SQLite INSERT OR IGNORE
        if "postgresql" in (os.environ.get("DATABASE_URL") or "").lower():
            query = "INSERT INTO system_users (username, password, role, vendor_id) VALUES (?, ?, ?, ?) ON CONFLICT (username) DO NOTHING"
        else:
            query = "INSERT OR IGNORE INTO system_users (username, password, role, vendor_id) VALUES (?, ?, ?, ?)"
        
        _run(conn, query, (username, default_password, "super_admin", None))
        logger.info("Superadmin seeded or already exists.")
    except Exception as e:
        logger.error(f"Error seeding superadmin: {e}")
    finally:
        conn.close()

def ensure_vendor_companies_and_subscription_features():
    """Ensure required tenant rows exist without changing configured features."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT id, company_name FROM vendors")
        vendors = c.fetchall() or []
        today = date.today().isoformat()
        far_future = "2099-12-31"
        # Used only to recover a vendor that has no subscription row at all.
        # Existing feature lists are authoritative Super Admin configuration and
        # must never be merged with defaults during a deployment/restart.
        recovery_default_features = ["mobile_app", "shifts"]

        for v in vendors:
            try:
                vendor_id = int(v[0])
            except Exception: continue
            
            company_name = (v[1] or "").strip() or f"Vendor {vendor_id}"

            # Ensure Company
            try:
                c.execute("SELECT id FROM companies WHERE vendor_id = ? LIMIT 1", (vendor_id,))
                if not c.fetchone():
                    c.execute(
                        "INSERT INTO companies (name, shifts, draft_timetable, live_timetable, vendor_id) VALUES (?, ?, ?, ?, ?)",
                        (company_name, "[]", "[]", "[]", vendor_id),
                    )
            except Exception: pass

            # Ensure Subscription
            try:
                c.execute("SELECT features, start_date, end_date, grace_period_days FROM subscriptions WHERE vendor_id = ? LIMIT 1", (vendor_id,))
                sub = c.fetchone()
                if not sub:
                    c.execute(
                        "INSERT INTO subscriptions (vendor_id, plan_type, start_date, end_date, grace_period_days, features) VALUES (?, ?, ?, ?, ?, ?)",
                        (vendor_id, "basic", today, far_future, 7, json.dumps(recovery_default_features)),
                    )
            except Exception: pass

        conn.commit()
    except Exception as e:
        logger.error(f"Error in ensure_vendor_companies: {e}")
    finally:
        conn.close()


def migrate_legacy_usernames_to_email():
    """Safely migrate linked employee/student IDs to email login identities."""
    from services.login_identity_service import migrate_legacy_login_identities

    conn = get_db_connection()
    try:
        migrated = migrate_legacy_login_identities(conn)
        conn.commit()
        if migrated:
            logger.info("Migrated %s legacy login identities to email", migrated)
    except Exception as exc:
        conn.rollback()
        logger.error("Legacy email-login migration failed: %s", exc)
    finally:
        conn.close()


def assign_default_employee_shifts():
    """Backfill the first active company shift without replacing manual choices."""
    from services.attendance_shift_service import assign_default_shift_to_unassigned

    conn = get_db_connection()
    changed_by_vendor = {}
    try:
        c = conn.cursor()
        c.execute(
            "SELECT vendor_id, shifts FROM companies "
            "WHERE vendor_id IS NOT NULL ORDER BY vendor_id, id"
        )
        seen_vendors = set()
        for row in c.fetchall() or []:
            vendor_id = int(row[0])
            if vendor_id in seen_vendors:
                continue
            seen_vendors.add(vendor_id)
            person_ids = assign_default_shift_to_unassigned(c, vendor_id, row[1])
            if person_ids:
                changed_by_vendor[vendor_id] = person_ids
        conn.commit()
        if changed_by_vendor:
            logger.info(
                "Assigned default timetable shifts to %s existing people across %s vendors",
                sum(len(person_ids) for person_ids in changed_by_vendor.values()),
                len(changed_by_vendor),
            )
    except Exception as exc:
        conn.rollback()
        logger.error("Default employee shift backfill failed: %s", exc)
    finally:
        conn.close()

    for vendor_id in changed_by_vendor:
        try:
            from notifications import send_face_sync_fcm
            send_face_sync_fcm(vendor_id, "sync")
        except Exception:
            pass

def add_performance_indexes():
    """Adds missing indexes to improve query performance."""
    conn = get_db_connection()
    c = conn.cursor()
    indexes = [
        ("idx_system_users_vendor", "system_users(vendor_id)"),
        ("idx_subscriptions_vendor", "subscriptions(vendor_id)"),
        ("idx_vendors_status", "vendors(status)"),
        ("idx_invoices_vendor", "invoices(vendor_id)"),
        ("idx_faces_vendor", "faces(vendor_id)"),
        ("idx_attendance_vendor", "attendance(vendor_id)"),
        ("idx_attendance_timestamp", "attendance(timestamp)")
    ]
    for name, definition in indexes:
        try:
            c.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {definition}")
        except Exception: pass
    conn.commit()
    conn.close()


def ensure_invoice_configuration_schema():
    """Create editable invoice profile and named billing-period storage."""
    from services.invoice_service import ensure_invoice_configuration_tables

    conn = get_db_connection()
    try:
        ensure_invoice_configuration_tables(conn)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.error("Invoice configuration schema migration failed: %s", exc)
        raise
    finally:
        conn.close()


def repair_face_display_ids():
    """Repair legacy gaps once at startup so every client sees 1..N."""
    from services.display_id_service import compact_all_vendor_display_ids

    conn = get_db_connection()
    try:
        changed = compact_all_vendor_display_ids(conn)
        conn.commit()
        changed_count = sum(len(items) for items in changed.values())
        if changed_count:
            logger.info(
                "Compacted display IDs for %s vendors (%s people updated)",
                len(changed),
                changed_count,
            )
    except Exception as exc:
        conn.rollback()
        logger.error("Display ID repair failed: %s", exc)
    finally:
        conn.close()

def add_missing_columns():
    """Runs manual migrations to add missing columns to existing tables."""
    from db_factory import get_table_columns
    conn = get_db_connection()
    c = conn.cursor()
    try:
        # Attendance: is_late
        if 'is_late' not in get_table_columns(conn, "attendance"):
            try: c.execute("ALTER TABLE attendance ADD COLUMN is_late INTEGER DEFAULT 0")
            except Exception: pass
            
        # Faces: late deduction columns
        faces_cols = get_table_columns(conn, "faces")
        if 'late_allowance_days' not in faces_cols:
            try: c.execute("ALTER TABLE faces ADD COLUMN late_allowance_days INTEGER DEFAULT NULL")
            except Exception: pass
        if 'late_deduction_amount' not in faces_cols:
            try: c.execute("ALTER TABLE faces ADD COLUMN late_deduction_amount REAL DEFAULT NULL")
            except Exception: pass
            
        # Vendors: retention_days
        if 'retention_days' not in get_table_columns(conn, "vendors"):
            try: c.execute("ALTER TABLE vendors ADD COLUMN retention_days INTEGER DEFAULT 90")
            except Exception: pass
            
        conn.commit()
    finally:
        conn.close()
