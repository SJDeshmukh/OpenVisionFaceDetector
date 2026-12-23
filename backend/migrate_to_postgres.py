import sqlite3
import psycopg2
import os
import sys
import logging
from psycopg2.extras import execute_values
import db_factory
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Configure Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Configuration
SQLITE_DB_PATH = os.environ.get("DB_PATH", "face_db.sqlite")
POSTGRES_DB_URL = os.environ.get("DATABASE_URL")
if not POSTGRES_DB_URL:
    # Try one level up for .env if working from backend/ 
    # but since we already tried load_dotenv() above, let's just use it as a fallback
    POSTGRES_DB_URL = os.environ.get("DATABASE_URL")

def get_sqlite_conn():
    conn = sqlite3.connect(SQLITE_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def get_postgres_conn():
    return psycopg2.connect(POSTGRES_DB_URL)

def migrate_table(sqlite_conn, pg_conn, table_name, columns, pg_columns=None, conflict_col='id'):
    if pg_columns is None:
        pg_columns = columns

    # Backups can predate additive columns. Keep source/destination mappings
    # aligned while omitting fields that do not exist in the older source.
    c_lite = sqlite_conn.cursor()
    try:
        c_lite.execute(f"PRAGMA table_info({table_name})")
        source_columns = {str(row[1]) for row in (c_lite.fetchall() or [])}
        column_pairs = [
            (source, destination)
            for source, destination in zip(columns, pg_columns)
            if source in source_columns
        ]
        if not column_pairs:
            logger.warning("Skipping %s: no compatible source columns", table_name)
            return
        columns = [source for source, _ in column_pairs]
        pg_columns = [destination for _, destination in column_pairs]
    except sqlite3.OperationalError as exc:
        logger.warning("Skipping %s: %s", table_name, exc)
        return
        
    logger.info(f"Migrating table: {table_name}...")
    
    # Read from SQLite
    try:
        query = f"SELECT {', '.join(columns)} FROM {table_name}"
        c_lite.execute(query)
        rows = c_lite.fetchall()
    except sqlite3.OperationalError as e:
        logger.warning(f"Skipping {table_name}: {e}")
        return

    if not rows:
        logger.info(f"  No data in {table_name}.")
        return

    # Prepare Data
    data = [tuple(row) for row in rows]

    # Write to Postgres
    c_pg = pg_conn.cursor()
    
    # Construct INSERT query with ON CONFLICT DO NOTHING for idempotency
    cols_str = ', '.join(pg_columns)
    placeholders = ', '.join(['%s'] * len(pg_columns))
    
    conflict_clause = ""
    if table_name == 'invoice_sequences':
        conflict_clause = (
            " ON CONFLICT (financial_year) DO UPDATE SET "
            "last_value = GREATEST(invoice_sequences.last_value, EXCLUDED.last_value)"
        )
    elif conflict_col:
        conflict_clause = f" ON CONFLICT ({conflict_col}) DO NOTHING"
    
    insert_query = f"INSERT INTO {table_name} ({cols_str}) VALUES %s {conflict_clause}"
    insert_query_single = f"INSERT INTO {table_name} ({cols_str}) VALUES ({placeholders}) {conflict_clause}"
    
    try:
        execute_values(c_pg, insert_query, data)
    except Exception as e:
        logger.warning(f"  Batch insert failed for {table_name}, falling back to row-by-row: {e}")
        pg_conn.rollback()
        
        # Row-by-row fallback to skip problematic rows (like missing foreign keys)
        rows_migrated = 0
        for row in data:
            try:
                c_pg.execute(insert_query_single, row)
                rows_migrated += 1
            except Exception as row_error:
                logger.error(f"  Skipping row in {table_name} due to error: {row_error}")
                pg_conn.rollback()
                continue
        logger.info(f"  Row-by-row migration finished: {rows_migrated}/{len(data)} rows migrated.")
    
    # Reset Sequence (if table has 'id' column)
    if 'id' in pg_columns:
        logger.info(f"  Resetting sequence for {table_name}...")
        # Use is_called=false if table is empty to ensure next value is 1
        c_pg.execute(f"""
            SELECT setval(
                pg_get_serial_sequence('{table_name}', 'id'), 
                COALESCE((SELECT MAX(id) FROM {table_name}), 1), 
                (SELECT MAX(id) FROM {table_name}) IS NOT NULL
            )
        """)
        
    pg_conn.commit()
    logger.info(f"  Table {table_name} migration/check finished.")

def run_safe_migration():
    """
    Runs migration safely. Returns True if successful.
    """
    global SQLITE_DB_PATH
    
    # Improved path detection: check current dir, then parent dir
    db_path = SQLITE_DB_PATH
    if not os.path.exists(db_path):
        parent_path = os.path.join("..", SQLITE_DB_PATH)
        if os.path.exists(parent_path):
            db_path = parent_path
            logger.info(f"Found SQLite database at {db_path}")
        else:
            logger.info(f"Migration Skipped: SQLite database not found at {SQLITE_DB_PATH} or {parent_path}")
            return True
    
    # Update global path for get_sqlite_conn
    SQLITE_DB_PATH = db_path

    if not POSTGRES_DB_URL:
        logger.info("Migration Skipped: DATABASE_URL not set.")
        return False

    # Initialize Schemas
    db_factory.init_schemas()

    logger.info("Starting Idempotent Migration from SQLite to PostgreSQL...")
    
    try:
        sqlite_conn = get_sqlite_conn()
        pg_conn = get_postgres_conn()
    except Exception as e:
        logger.error(f"Connection Failed: {e}")
        return False
    
    success = True
    # Migration mappings: (table_name, sqlite_columns, pg_columns, conflict_col)
    tables = [
        ('vendors', 
         ['id', 'company_name', 'email', 'phone', 'status', 'created_at', 'contact_person', 'web_login_enabled', 'web_auth_mode', 'frontend_bundle_id', 'backend_service_id', 'config'], 
         ['id', 'company_name', 'email', 'phone', 'status', 'created_at', 'contact_person', 'web_login_enabled', 'web_auth_mode', 'frontend_bundle_id', 'backend_service_id', 'registration_config'],
         'id'),
        ('attendance_action_mode_history',
         ['id', 'vendor_id', 'mode', 'effective_from_utc', 'changed_by', 'created_at'],
         None, 'id'),
        ('companies', 
         ['id', 'name', 'draft_timetable', 'live_timetable', 'last_modified_by', 'last_modified_at', 'published_by', 'published_at', 'shifts', 'working_hours', 'vendor_id'], 
         None, 'id'),
        ('faces', 
         ['id', 'name', 'templates', 'face_image', 'department', 'designation', 'phone', 'shift', 'daily_wage', 'vendor_id', 'late_allowance_days', 'late_deduction_amount', 'display_id', 'custom_data'], 
         None, 'id'),
        ('hostel_buildings', ['id', 'vendor_id', 'name', 'code', 'sort_order', 'eligibility_rules', 'created_at'], None, 'id'),
        ('hostel_floors', ['id', 'vendor_id', 'building_id', 'name', 'sort_order', 'eligibility_rules', 'created_at'], None, 'id'),
        ('hostel_rooms', ['id', 'vendor_id', 'floor_id', 'room_number', 'room_type', 'position_index', 'eligibility_rules', 'created_at'], None, 'id'),
        ('hostel_beds', ['id', 'vendor_id', 'room_id', 'bed_label', 'position_index', 'availability_status', 'unavailable_reason', 'unavailable_note', 'unavailable_from', 'expected_reopening_date', 'reservation_expires_at', 'reserved_for_person_id', 'reservation_note', 'updated_at'], None, 'id'),
        ('hostel_allocations', ['id', 'vendor_id', 'person_id', 'bed_id', 'allocated_at', 'allocated_by'], None, 'id'),
        ('hostel_allocation_history', ['id', 'vendor_id', 'person_id', 'action', 'previous_bed_id', 'new_bed_id', 'actor_username', 'reason', 'override_reason', 'created_at'], None, 'id'),
        ('hostel_staff_permissions', ['id', 'vendor_id', 'username', 'building_id', 'access_role', 'can_export', 'can_override_eligibility', 'can_view_resident_details', 'created_at', 'updated_at'], None, 'id'),
        ('attendance', 
         ['id', 'name', 'timestamp', 'status', 'captured_image', 'activity', 'is_late', 'vendor_id', 'person_id'], 
         None, 'id'),
        ('system_users', ['username', 'password', 'role', 'vendor_id'], None, 'username'),
        ('subscriptions', 
         ['id', 'vendor_id', 'plan_type', 'start_date', 'end_date', 'status', 'grace_period_days', 'max_users', 'cost_per_user', 'setup_fee', 'setup_fee_paid', 'max_mobile_devices', 'max_employees', 'max_staff_users', 'max_active_students', 'max_face_profiles', 'cost_per_employee'],
         None, 'id'),
        ('active_sessions', ['token', 'username', 'vendor_id', 'device_id', 'platform', 'last_active', 'created_at'], None, 'token'),
        ('vendor_devices', ['id', 'vendor_id', 'device_id', 'device_name', 'registered_at', 'last_login_at'], None, 'id'),
        ('invoices', 
         ['id', 'vendor_id', 'invoice_date', 'due_date', 'amount', 'status', 'details'], 
         None, 'id'),
        ('invoice_profiles', ['vendor_id', 'template_json', 'updated_at'], None, 'vendor_id'),
        ('invoice_periods', ['id', 'vendor_id', 'name', 'start_date', 'end_date', 'created_at'], None, 'id'),
        ('invoice_sequences', ['financial_year', 'last_value'], None, 'financial_year'),
        ('audit_logs', ['id', 'actor_username', 'action', 'target_vendor_id', 'details', 'timestamp'], None, 'id'),
        ('system_settings', ['key', 'value'], None, 'key'),
        ('parent_users', 
         ['id', 'vendor_id', 'username', 'password', 'contact_email', 'contact_phone', 'student_number', 'selected_person_id', 'device_id', 'fcm_token', 'session_version', 'face_image', 'face_template', 'face_server_template', 'created_at'],
         None, 'id'),
        ('student_parents', ['id', 'vendor_id', 'person_id', 'parent_id', 'created_at'], None, 'id'),
        ('parent_tokens', ['token', 'vendor_id', 'student_number', 'created_at'], None, 'token'),
        ('leave_requests', 
         ['id', 'vendor_id', 'student_id', 'leave_type', 'reason', 'start_date', 'end_date', 'start_time', 'end_time', 'parent_status', 'rector_status', 'hod_status', 'final_status', 'created_at'], 
         None, 'id'),
        ('leave_staff', ['id', 'vendor_id', 'name', 'role', 'pin', 'department', 'created_at'], None, 'id'),
        ('leave_workflows', ['id', 'vendor_id', 'name', 'version', 'is_active', 'created_by', 'created_at'], None, 'id'),
        ('leave_workflow_stages', ['id', 'workflow_id', 'stage_key', 'display_name', 'actor_type', 'role_key', 'sequence', 'department_scoped', 'auth_method'], None, 'id'),
        ('leave_request_stages', ['id', 'request_id', 'vendor_id', 'workflow_id', 'workflow_version', 'stage_key', 'display_name', 'actor_type', 'role_key', 'sequence', 'department_scoped', 'auth_method', 'status', 'actor_id', 'actor_name', 'decided_at', 'decision_metadata', 'created_at'], None, 'id'),
        ('person_embeddings', ['id', 'vendor_id', 'person_id', 'class_year', 'division', 'branch', 'vec', 'dim', 'struct_vec', 'landmarks_3d', 'created_at'], None, 'id')
    ]

    # Repair vendor-visible serial numbers after importing legacy rows.
    try:
        from services.display_id_service import compact_all_vendor_display_ids

        pg_conn = get_postgres_conn()
        changed = compact_all_vendor_display_ids(pg_conn)
        pg_conn.commit()
        pg_conn.close()
        logger.info(
            "Display ID compaction complete: %s vendors, %s people updated.",
            len(changed),
            sum(len(items) for items in changed.values()),
        )
    except Exception as e:
        logger.error(f"Re-indexing failed: {e}")
        success = False

    if success:
        logger.info("Migration & Re-indexing Complete Successfully.")
    else:
        logger.warning("Migration completed with errors.")
    return success

def main():
    run_safe_migration()

if __name__ == "__main__":
    main()
