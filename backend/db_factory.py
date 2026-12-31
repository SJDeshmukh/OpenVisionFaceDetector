import os
import sqlite3
try:
    import psycopg2
    import psycopg2.pool
    from psycopg2.extras import DictCursor
    from psycopg2 import extensions as ext
except ImportError:
    psycopg2 = None
    ext = None
import re
import logging
import threading
from datetime import datetime, timezone
import time
from database.models import db

def set_row_factory(conn):
    """Sets the appropriate row factory for SQLite or uses DictCursor for PG."""
    if getattr(conn, "_is_pg", False):
        # psycopg2 connections with DictCursor don't need row_factory
        # But we ensure it's using DictCursor if initialized via get_db_connection
        return conn
    else:
        # SQLite native connection
        try:
            conn.row_factory = sqlite3.Row
        except Exception:
            pass
    return conn

_TABLE_COLUMNS_CACHE = {}

def clear_table_columns_cache():
    global _TABLE_COLUMNS_CACHE
    _TABLE_COLUMNS_CACHE.clear()

def get_table_columns(conn, table_name, force_refresh=False):
    """Returns a list of column names for a given table, cached in memory."""
    is_pg = getattr(conn, "_is_pg", False)
    cache_key = (bool(is_pg), str(table_name).strip().lower())
    if not force_refresh and cache_key in _TABLE_COLUMNS_CACHE:
        return list(_TABLE_COLUMNS_CACHE[cache_key])

    c = conn.cursor()
    try:
        if is_pg:
            # Use SAVEPOINT to protect any active transaction from being aborted if this check fails
            c.execute("SAVEPOINT get_cols_sp")
            try:
                # PostgreSQL uses %s for parameters
                c.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table_name,))
                cols = [str(r[0]) for r in c.fetchall()]
                c.execute("RELEASE SAVEPOINT get_cols_sp")
                if cols:
                    _TABLE_COLUMNS_CACHE[cache_key] = cols
                return cols
            except Exception:
                # Rollback only the column check, keeping the main transaction alive
                try:
                    c.execute("ROLLBACK TO SAVEPOINT get_cols_sp")
                except Exception:
                    pass
                return []
        else:
            # SQLite PRAGMA doesn't support ? for table names
            # table_name is trusted here since it's used internally
            c.execute(f"PRAGMA table_info({table_name})")
            cols = [str(r[1]) for r in c.fetchall()]
            if cols:
                _TABLE_COLUMNS_CACHE[cache_key] = cols
            return cols
    except Exception:
        return []
    finally:
        c.close()

# Configure Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Configuration
DATABASE_URL = os.environ.get("DATABASE_URL", "")
# Default to face_db.sqlite in the same directory as this file
DEFAULT_DB_PATH = os.path.join(os.path.dirname(__file__), "face_db.sqlite")
DB_PATH = os.environ.get("DB_PATH", DEFAULT_DB_PATH)

# Global state to track if we are in fallback mode
DB_TYPE = 'postgres' if DATABASE_URL else 'sqlite'
_IS_FALLBACK_MODE = False
_LAST_PG_RETRY_TIME = 0
_PG_COOLDOWN_SECONDS = 30 # Don't flood logs if PG is down

# Backup Database Configuration
DB_BACKUP_PATH = os.environ.get("DB_BACKUP_PATH", os.path.join(os.path.dirname(__file__), "backup_faces.db"))

_PG_POOL = None
_PG_POOL_AVAILABLE = threading.Condition()


def _bounded_timeout_ms(name, default, minimum, maximum):
    """Read an internal timeout setting while keeping it within safe limits."""
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _postgres_timeout_settings():
    return {
        "statement_timeout": _bounded_timeout_ms("DB_STATEMENT_TIMEOUT_MS", 60000, 1000, 300000),
        "lock_timeout": _bounded_timeout_ms("DB_LOCK_TIMEOUT_MS", 5000, 500, 30000),
        "idle_in_transaction_session_timeout": _bounded_timeout_ms(
            "DB_IDLE_TRANSACTION_TIMEOUT_MS", 30000, 5000, 300000
        ),
    }


def _configure_postgres_session(conn):
    """Apply bounded session safeguards and return the connection idle."""
    conn.autocommit = False
    cursor = conn.cursor()
    try:
        for setting, timeout_ms in _postgres_timeout_settings().items():
            cursor.execute(
                "SELECT set_config(%s, %s, false)",
                (setting, f"{timeout_ms}ms"),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()


class PostgresPoolTimeoutError(TimeoutError):
    """Raised when PostgreSQL is healthy but every pooled connection is busy."""


class PostgresUnavailableError(ConnectionError):
    """Raised when the configured PostgreSQL primary cannot be reached."""


def _sqlite_failover_enabled():
    """
    SQLite failover is opt-in because an unmirrored local database can return
    stale identities or split attendance writes from the PostgreSQL primary.
    """
    return str(os.environ.get("ALLOW_SQLITE_FAILOVER", "false")).strip().lower() in {
        "1", "true", "yes", "on"
    }


def _is_pool_exhaustion_error(error):
    """psycopg2's ThreadedConnectionPool raises immediately when it is full."""
    return "connection pool exhausted" in str(error).strip().lower()


def _acquire_pg_connection(pool, wait_seconds=None):
    """
    Wait briefly for a busy PostgreSQL pool instead of treating saturation as
    a database outage. ThreadedConnectionPool.getconn() is non-blocking, so a
    request burst can otherwise trigger the SQLite failover path even while
    PostgreSQL is fully healthy.
    """
    if wait_seconds is None:
        try:
            wait_seconds = float(os.environ.get("DB_POOL_WAIT_SECONDS", "5"))
        except (TypeError, ValueError):
            wait_seconds = 5.0

    wait_seconds = max(0.0, float(wait_seconds))
    deadline = time.monotonic() + wait_seconds
    started = time.monotonic()

    while True:
        try:
            conn = pool.getconn()
            waited = time.monotonic() - started
            if waited >= 0.25:
                logger.info(
                    "PostgreSQL pool saturation resolved after %.0fms",
                    waited * 1000,
                )
            return conn
        except Exception as error:
            if not _is_pool_exhaustion_error(error):
                raise

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PostgresPoolTimeoutError(
                    f"PostgreSQL connection pool remained busy for {wait_seconds:.1f}s"
                ) from error

            # close() notifies this condition after returning a connection.
            # The short ceiling also protects against a missed notification.
            with _PG_POOL_AVAILABLE:
                _PG_POOL_AVAILABLE.wait(timeout=min(remaining, 0.25))

def get_pg_pool():
    global _PG_POOL
    if _PG_POOL is None and DATABASE_URL:
        try:
            # ThreadedConnectionPool for eventlet/threading compatibility
            minconn = int(os.environ.get("DB_MIN_CONN", "1"))
            maxconn = int(os.environ.get("DB_MAX_CONN", "50"))
            if psycopg2:
                _PG_POOL = psycopg2.pool.ThreadedConnectionPool(minconn, maxconn, DATABASE_URL)
                logger.info(f"PostgreSQL connection pool initialized (min={minconn}, max={maxconn})")
            else:
                logger.error("PostgreSQL requested but psycopg2 is not installed.")
        except Exception as e:
            logger.error(f"Failed to initialize PostgreSQL pool: {e}")
    return _PG_POOL

def init_db_sqlalchemy(app):
    """Initializes SQLAlchemy with the Flask app."""
    if DATABASE_URL:
        # Use PostgreSQL
        app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL
        # Connection pool settings for SQLAlchemy
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            "pool_size": int(os.environ.get("DB_MIN_CONN", "5")),
            "max_overflow": int(os.environ.get("DB_MAX_CONN", "50")) - int(os.environ.get("DB_MIN_CONN", "5")),
            "pool_recycle": 1800,
            "pool_pre_ping": True,
            "connect_args": {
                "options": " ".join(
                    f"-c {setting}={timeout_ms}ms"
                    for setting, timeout_ms in _postgres_timeout_settings().items()
                )
            },
        }
    else:
        # Fallback to SQLite
        # Ensure the path is absolute for SQLAlchemy
        abs_db_path = os.path.abspath(DB_PATH)
        app.config['SQLALCHEMY_DATABASE_URI'] = f"sqlite:///{abs_db_path}"
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            "connect_args": {"check_same_thread": False},
        }
    
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    db.init_app(app)
    logger.info(f"SQLAlchemy initialized with {DB_TYPE} backend.")

class PostgresCursorWrapper:
    def __init__(self, cursor):
        self.cursor = cursor
        self._lastrowid = None
        self._rowcount = -1

    def execute(self, sql, params=None):
        if params is None: params = []
        # 1. Handle SQLite PRAGMA (Ignore)
        if sql.strip().upper().startswith("PRAGMA"):
            return self

        # 2. Convert SQLite syntax/functions to Postgres
        sql_pg = sql.replace('?', '%s')
        
        # Clean up multi-line SQL for easier regex matching
        sql_up = sql_pg.upper().strip()
        
        # Handle "INSERT OR IGNORE" -> "INSERT ... ON CONFLICT DO NOTHING"
        if "INSERT OR IGNORE" in sql_up:
            sql_pg = re.sub(r'INSERT\s+OR\s+IGNORE\s+INTO', 'INSERT INTO', sql_pg, flags=re.IGNORECASE)
            # Find the core part to determine where to append ON CONFLICT
            target_table = None
            for table in [
                'system_users', 'parent_users', 'active_sessions', 'subscriptions', 
                'vendors', 'student_parents', 'vendor_devices', 'vendor_device_slots',
                'audit_logs', 'parent_tokens', 'system_settings', 'face_reset_requests'
            ]:
                if table in sql_pg.lower():
                    target_table = table
                    break
            
            if target_table:
                # Remove trailing semicolon if present to append ON CONFLICT safely
                sql_pg = sql_pg.rstrip().rstrip(';')
                if target_table == "system_users":
                    sql_pg += " ON CONFLICT (username) DO NOTHING"
                elif target_table == "parent_users":
                    sql_pg += " ON CONFLICT (username) DO NOTHING"
                elif target_table == "active_sessions":
                    sql_pg += " ON CONFLICT (token) DO NOTHING"
                elif target_table == "subscriptions":
                    sql_pg += " ON CONFLICT (vendor_id) DO NOTHING"
                elif target_table == "vendors" and "id" in sql_pg.lower():
                    sql_pg += " ON CONFLICT (id) DO NOTHING"
                elif target_table == "student_parents":
                    sql_pg += " ON CONFLICT (person_id, parent_id) DO NOTHING"
                elif target_table == "vendor_devices":
                    sql_pg += " ON CONFLICT (vendor_id, device_id) DO NOTHING"
                elif target_table == "vendor_device_slots":
                    sql_pg += " ON CONFLICT (vendor_id, slot_name) DO NOTHING"
                elif target_table == "system_settings":
                    sql_pg += " ON CONFLICT (key) DO NOTHING"

        # Handle "INSERT OR REPLACE" -> "INSERT ... ON CONFLICT (...) DO UPDATE SET ..."
        if "INSERT OR REPLACE" in sql_up:
            sql_pg = re.sub(r'INSERT\s+OR\s+REPLACE\s+INTO', 'INSERT INTO', sql_pg, flags=re.IGNORECASE)
            sql_pg = sql_pg.rstrip().rstrip(';')
            if "system_settings" in sql_pg.lower():
                sql_pg += " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"

        # Function translation
        sql_pg = re.sub(r'\bIFNULL\s*\(', 'COALESCE(', sql_pg, flags=re.IGNORECASE)
        sql_pg = re.sub(r"DATE\s*\(\s*'now'\s*\)", 'CURRENT_DATE', sql_pg, flags=re.IGNORECASE)
        sql_pg = re.sub(r"DATETIME\s*\(\s*'now'\s*\)", 'CURRENT_TIMESTAMP', sql_pg, flags=re.IGNORECASE)
        sql_pg = re.sub(r"DEFAULT\s+CURRENT_TIMESTAMP", "DEFAULT CURRENT_TIMESTAMP", sql_pg, flags=re.IGNORECASE)
        
        # SQLite to Postgres Type/Constraint translation
        if "CREATE TABLE" in sql_pg.upper():
            sql_pg = re.sub(r'\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b', 'SERIAL PRIMARY KEY', sql_pg, flags=re.IGNORECASE)
            sql_pg = re.sub(r'\bDATETIME\b', 'TIMESTAMP', sql_pg, flags=re.IGNORECASE)
            sql_pg = re.sub(r'\bBLOB\b', 'BYTEA', sql_pg, flags=re.IGNORECASE)
        
        # 3. Handle lastrowid for INSERTs
        is_insert = sql_pg.strip().upper().startswith("INSERT")
        auto_returning_added = False
        if is_insert and "RETURNING" not in sql_pg.upper() and "ON CONFLICT" not in sql_pg.upper():
             match = re.search(r"INSERT\s+INTO\s+([a-zA-Z0-9_]+)", sql_pg, re.IGNORECASE)
             if match:
                 table_name = match.group(1)
                 if table_name not in [
                     'system_users', 'active_sessions', 'system_settings',
                     'audit_logs', 'parent_tokens', 'salary_reauth_tokens',
                     # These tables are keyed by natural/composite keys or seq
                     # and deliberately have no synthetic integer id column.
                     'parent_face_challenges',
                     'parent_whatsapp_otp_challenges',
                     'parent_face_registration_requests',
                     'academic_promotion_notification_settings',
                     'face_sync_changes',
                     'notification_read_receipts',
                 ]:
                     sql_pg += " RETURNING id"
                     auto_returning_added = True
        
        try:
            self.cursor.execute(sql_pg, params)
            self._rowcount = self.cursor.rowcount
            
            # Consume only a RETURNING clause added by this compatibility
            # wrapper.  Callers that supplied RETURNING explicitly own that
            # result and must be able to read it with fetchone()/fetchall().
            if auto_returning_added:
                row = self.cursor.fetchone()
                if row:
                    self._lastrowid = row['id'] if isinstance(row, dict) else row[0]
            else:
                self._lastrowid = None
                
            return self
        except Exception as e:
            logger.error(f"SQL Error: {e} | Query: {sql_pg} | Params: {params}")
            raise e

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchmany(self, size=None):
        if size is None:
            return self.cursor.fetchmany()
        return self.cursor.fetchmany(size)

    def fetchall(self):
        return self.cursor.fetchall()

    @property
    def description(self):
        """Expose DB-API column metadata from the wrapped psycopg2 cursor.

        Several shared query paths use ``cursor.description`` to map tuple rows
        into dictionaries.  The wrapper previously hid that standard cursor
        attribute, causing PostgreSQL-only 500 responses after a successful
        attendance insert.
        """
        return self.cursor.description
        
    def close(self):
        self.cursor.close()
        
    @property
    def rowcount(self):
        return self._rowcount
        
    @property
    def lastrowid(self):
        return self._lastrowid

    def __iter__(self):
        return self.cursor.__iter__()

class SQLiteConnectionWrapper:
    def __init__(self, conn):
        self.conn = conn
        self._is_pg = False
        self._row_factory = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            try: self.conn.rollback()
            except: pass
        else:
            try: self.conn.commit()
            except: pass
        self.conn.close()

    @property
    def row_factory(self):
        return self.conn.row_factory

    @row_factory.setter
    def row_factory(self, val):
        self.conn.row_factory = val

    def cursor(self):
        return self.conn.cursor()

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()

    def rollback(self):
        self.conn.rollback()

    def execute(self, sql, params=None):
        if params is None: params = []
        return self.conn.execute(sql, params)

class PostgresConnectionWrapper:
    def __init__(self, conn):
        self.conn = conn
        self._row_factory = None
        self._is_pg = True
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            try: self.rollback()
            except: pass
        self.close()

    @property
    def row_factory(self):
        return self._row_factory

    @row_factory.setter
    def row_factory(self, val):
        self._row_factory = val

    def cursor(self):
        return PostgresCursorWrapper(self.conn.cursor(cursor_factory=DictCursor))

    def commit(self):
        self.conn.commit()

    def close(self):
        if self._closed:
            return
        self._closed = True
        # Always rollback any uncommitted/aborted transaction before returning to pool
        # to prevent poisoned connections from cascading to other requests.
        try:
            if ext:
                status = self.conn.get_transaction_status()
                if status != ext.TRANSACTION_STATUS_IDLE:
                    self.conn.rollback()
        except Exception:
            pass
        pool = get_pg_pool()
        if pool:
            try:
                pool.putconn(self.conn)
                with _PG_POOL_AVAILABLE:
                    _PG_POOL_AVAILABLE.notify()
            except Exception as e:
                logger.error(f"Error returning connection to pool: {e}")
                try: self.conn.close()
                except: pass
        else:
            try: self.conn.close()
            except: pass

    def __del__(self):
        try:
            self.close()
        except:
            pass

    def rollback(self):
        self.conn.rollback()

    def execute(self, sql, params=None):
        c = self.cursor()
        c.execute(sql, params)
        return c

def get_db_connection(timeout=30):
    global _IS_FALLBACK_MODE, _LAST_PG_RETRY_TIME
    
    current_time = time.time()
    
    # A PostgreSQL production deployment always retries its primary. The
    # cooldown applies only when legacy SQLite failover was explicitly enabled.
    allow_sqlite_failover = _sqlite_failover_enabled()
    should_try_pg = DATABASE_URL and (
        not allow_sqlite_failover
        or not _IS_FALLBACK_MODE
        or (current_time - _LAST_PG_RETRY_TIME) > _PG_COOLDOWN_SECONDS
    )
    
    if should_try_pg:
        try:
            pool = get_pg_pool()
            if pool:
                conn = _acquire_pg_connection(pool)
                # Ensure the connection is in a clean state.
                # If a previous request aborted a transaction but didn't rollback, we must fix it here.
                try:
                    if ext:
                        status = conn.get_transaction_status()
                        if status == ext.TRANSACTION_STATUS_INERROR:
                            logger.warning("Retrieved 'aborted' connection from pool. Performing recovery rollback.")
                            conn.rollback()
                        elif status != ext.TRANSACTION_STATUS_IDLE:
                            # Also rollback if it's IN_TRANS (unfinished transaction) to prevent cross-request leakage
                            conn.rollback()
                except Exception as ex:
                    logger.debug(f"Failed to check/reset connection status: {ex}")
            else:
                if psycopg2:
                    conn = psycopg2.connect(DATABASE_URL, connect_timeout=timeout)
                else:
                    raise Exception("PostgreSQL requested but psycopg2 is not installed.")
            
            try:
                _configure_postgres_session(conn)
            except Exception as settings_error:
                logger.error("Failed to apply PostgreSQL transaction safeguards: %s", settings_error)
                try:
                    if pool:
                        pool.putconn(conn, close=True)
                        with _PG_POOL_AVAILABLE:
                            _PG_POOL_AVAILABLE.notify()
                    else:
                        conn.close()
                except Exception as close_error:
                    logger.warning("Failed to discard an unconfigured PostgreSQL connection: %s", close_error)
                raise
            
            if _IS_FALLBACK_MODE:
                logger.info("PostgreSQL recovered! Switching back to primary.")
            
            _IS_FALLBACK_MODE = False
            return PostgresConnectionWrapper(conn)
        except PostgresPoolTimeoutError:
            # Pool saturation is not a PostgreSQL outage. Never switch this
            # request (or the whole process) to a potentially stale SQLite DB.
            logger.error(
                "PostgreSQL connection pool wait timed out; refusing SQLite fallback"
            )
            raise
        except Exception as e:
            if not allow_sqlite_failover:
                logger.error(
                    "PostgreSQL connection failed; refusing unsafe SQLite fallback: %s",
                    e,
                )
                raise PostgresUnavailableError(
                    "PostgreSQL is temporarily unavailable"
                ) from e

            # Only log the error once when it first fails or after cooldown
            if not _IS_FALLBACK_MODE:
                logger.error(f"PostgreSQL Connection failed, falling back to SQLite: {e}")
            else:
                # Optional: log a debug or low-level message
                pass
            
            _IS_FALLBACK_MODE = True
            _LAST_PG_RETRY_TIME = current_time
    
    # 2. SQLite (primary for local installs, or explicit legacy failover only)
    if DATABASE_URL and not allow_sqlite_failover:
        raise PostgresUnavailableError("PostgreSQL is temporarily unavailable")

    try:
        conn = sqlite3.connect(DB_PATH, timeout=timeout, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        return SQLiteConnectionWrapper(conn)
    except Exception as e:
        logger.error(f"SQLite Connection failed: {e}")
        raise e

def get_backup_db_connection(timeout=20):
    """Returns a connection to the backup SQLite database."""
    try:
        conn = sqlite3.connect(DB_BACKUP_PATH, timeout=timeout, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.row_factory = sqlite3.Row
        return SQLiteConnectionWrapper(conn)
    except Exception as e:
        logger.error(f"Backup SQLite Connection failed: {e}")
        raise e

def is_fallback_mode():
    return _IS_FALLBACK_MODE

def init_schemas():
    """Initializes schemas for both databases to ensure they are ready for failover."""
    logger.info("Initializing Database Schemas...")
    
    # Init primary if available
    if DATABASE_URL:
        try:
            if psycopg2:
                conn = psycopg2.connect(DATABASE_URL)
                lock_cursor = conn.cursor()
                try:
                    # Schema bootstrap can be reached by Gunicorn, Celery and
                    # deployment hooks at the same time. A session advisory lock
                    # prevents concurrent DDL from deadlocking across processes.
                    lock_cursor.execute("SELECT pg_advisory_lock(684203001)")
                    conn.commit()
                    _init_pg_schema_on_conn(conn)
                finally:
                    try:
                        conn.rollback()
                        lock_cursor.execute("SELECT pg_advisory_unlock(684203001)")
                        conn.commit()
                    finally:
                        lock_cursor.close()
                        conn.close()
                logger.info("PostgreSQL Schema initialized.")
            else:
                raise Exception("PostgreSQL requested but psycopg2 is not installed.")
        except Exception as e:
            logger.warning(f"Could not initialize PostgreSQL schema: {e}")

    # Init fallback
    try:
        conn = sqlite3.connect(DB_PATH)
        init_sqlite_schema(conn)
        conn.close()
        logger.info("SQLite Schema initialized.")
    except Exception as e:
        logger.error(f"Could not initialize SQLite schema: {e}")

    # Init backup
    try:
        conn = get_backup_db_connection()
        _init_backup_schema_on_conn(conn)
        conn.close()
        logger.info("Backup SQLite Schema initialized.")
    except Exception as e:
        logger.error(f"Could not initialize Backup SQLite schema: {e}")

def _init_pg_schema_on_conn(conn):
    cur = conn.cursor()
    # Using the existing DDL from init_postgres_schema
    queries = [
        "CREATE TABLE IF NOT EXISTS vendors (id SERIAL PRIMARY KEY, company_name TEXT NOT NULL, email TEXT, phone TEXT, address TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, status TEXT DEFAULT 'active', registration_config TEXT, contact_person TEXT, web_login_enabled INTEGER DEFAULT 1, web_auth_mode TEXT NOT NULL DEFAULT 'both', frontend_bundle_id TEXT, backend_service_id TEXT, vertical TEXT, attendance_type TEXT DEFAULT 'total_time', attendance_action_mode TEXT DEFAULT 'automatic', tuition_attendance_mode TEXT DEFAULT 'lecture_wise', retention_days INTEGER DEFAULT 90, num_rectors INTEGER DEFAULT 0, num_hods INTEGER DEFAULT 0, departments TEXT, max_faces_per_frame INTEGER DEFAULT 5)",
        "CREATE TABLE IF NOT EXISTS attendance_action_mode_history (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, mode TEXT NOT NULL, effective_from_utc TIMESTAMP NOT NULL, changed_by TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_evening_config_versions (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), enabled BOOLEAN NOT NULL, start_time VARCHAR(5) NOT NULL, end_time VARCHAR(5) NOT NULL, timezone TEXT NOT NULL, effective_from_utc TIMESTAMP NOT NULL, changed_by TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_evening_config_lookup ON hostel_evening_config_versions (vendor_id, effective_from_utc, id)",
        "CREATE TABLE IF NOT EXISTS hostel_evening_verifications (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL REFERENCES faces(id), config_id INTEGER NOT NULL REFERENCES hostel_evening_config_versions(id), round_date DATE NOT NULL, verified_at_utc TIMESTAMP NOT NULL, received_at_utc TIMESTAMP NOT NULL, device_id TEXT, source_event_id TEXT NOT NULL, CONSTRAINT uq_evening_person_round UNIQUE (vendor_id, person_id, round_date), CONSTRAINT uq_evening_source_event UNIQUE (vendor_id, source_event_id))",
        "CREATE INDEX IF NOT EXISTS idx_evening_round ON hostel_evening_verifications (vendor_id, round_date)",
        "CREATE TABLE IF NOT EXISTS companies (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), name TEXT, working_hours REAL, shifts TEXT, draft_timetable TEXT, live_timetable TEXT, last_modified_by TEXT, last_modified_at TIMESTAMP, published_by TEXT, published_at TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS faces (id SERIAL PRIMARY KEY, local_uid TEXT, name TEXT, templates TEXT, face_image TEXT, department TEXT, designation TEXT, phone TEXT, shift TEXT, daily_wage REAL DEFAULT 0, basic_salary REAL DEFAULT 0, hra REAL DEFAULT 0, conveyance REAL DEFAULT 0, special_allowance REAL DEFAULT 0, pf_enabled INTEGER DEFAULT 0, esi_enabled INTEGER DEFAULT 0, gratuity_enabled INTEGER DEFAULT 0, professional_tax REAL DEFAULT 0, late_allowance_days INTEGER, late_deduction_amount REAL DEFAULT 0, vendor_id INTEGER REFERENCES vendors(id), custom_data TEXT, display_id INTEGER, joining_date DATE, registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "ALTER TABLE faces ADD COLUMN IF NOT EXISTS local_uid TEXT",
        "CREATE TABLE IF NOT EXISTS employee_salary_versions (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, version_number INTEGER NOT NULL, effective_from DATE NOT NULL, effective_to DATE, daily_wage NUMERIC(12,2) NOT NULL DEFAULT 0, basic_salary NUMERIC(12,2) NOT NULL DEFAULT 0, hra NUMERIC(12,2) NOT NULL DEFAULT 0, conveyance NUMERIC(12,2) NOT NULL DEFAULT 0, special_allowance NUMERIC(12,2) NOT NULL DEFAULT 0, pf_enabled INTEGER NOT NULL DEFAULT 0, esi_enabled INTEGER NOT NULL DEFAULT 0, gratuity_enabled INTEGER NOT NULL DEFAULT 0, professional_tax NUMERIC(12,2) NOT NULL DEFAULT 0, late_allowance_days INTEGER, late_deduction_amount NUMERIC(12,2), changed_by TEXT NOT NULL, change_reason TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, person_id, version_number))",
        "CREATE TABLE IF NOT EXISTS salary_reauth_tokens (token_hash TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), username TEXT NOT NULL, purpose TEXT NOT NULL, expires_at TIMESTAMP NOT NULL, used_at TIMESTAMP, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS payroll_runs (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), period_start DATE NOT NULL, period_end DATE NOT NULL, status TEXT NOT NULL DEFAULT 'FINALIZED', finalized_by TEXT NOT NULL, finalized_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, settings_json TEXT NOT NULL DEFAULT '{}', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, period_start, period_end, status))",
        "CREATE TABLE IF NOT EXISTS payroll_line_items (id SERIAL PRIMARY KEY, payroll_run_id INTEGER NOT NULL REFERENCES payroll_runs(id) ON DELETE CASCADE, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL, salary_version_ids TEXT NOT NULL DEFAULT '[]', total_hours NUMERIC(12,2) NOT NULL DEFAULT 0, regular_hours NUMERIC(12,2) NOT NULL DEFAULT 0, overtime_hours NUMERIC(12,2) NOT NULL DEFAULT 0, gross_pay NUMERIC(14,2) NOT NULL DEFAULT 0, deductions NUMERIC(14,2) NOT NULL DEFAULT 0, net_payout NUMERIC(14,2) NOT NULL DEFAULT 0, calculation_json TEXT NOT NULL DEFAULT '{}', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(payroll_run_id, person_id))",
        "CREATE TABLE IF NOT EXISTS advances (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), person_id INTEGER REFERENCES faces(id), amount REAL, amount_cash REAL DEFAULT 0, amount_online REAL DEFAULT 0, date DATE, status TEXT DEFAULT 'pending', approved_by TEXT, approved_at TIMESTAMP, rejection_reason TEXT, deduction_month TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS advance_revisions (id SERIAL PRIMARY KEY, advance_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, old_amount REAL, new_amount REAL, old_amount_cash REAL, new_amount_cash REAL, old_amount_online REAL, new_amount_online REAL, old_date DATE, new_date DATE, old_deduction_month TEXT, new_deduction_month TEXT, edited_by TEXT, edited_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS attendance (id SERIAL PRIMARY KEY, name TEXT, timestamp TIMESTAMP, status TEXT, captured_image TEXT, activity TEXT, is_late INTEGER DEFAULT 0, device_id TEXT, vendor_id INTEGER REFERENCES vendors(id), person_id INTEGER REFERENCES faces(id), attendance_date DATE, class_year TEXT, division TEXT, branch TEXT, subject TEXT, lecture_id INTEGER)",
        "CREATE TABLE IF NOT EXISTS attendance_events (id TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL REFERENCES faces(id), legacy_attendance_id INTEGER REFERENCES attendance(id), event_type TEXT NOT NULL, event_time_utc TIMESTAMP NOT NULL, event_timezone TEXT NOT NULL, received_at_utc TIMESTAMP NOT NULL, source TEXT NOT NULL, source_event_id TEXT NOT NULL, device_id TEXT, location_id INTEGER, activity_code TEXT, verification_method TEXT, verification_score REAL, captured_image_reference TEXT, payload_metadata TEXT DEFAULT '{}', ingestion_status TEXT NOT NULL DEFAULT 'ACCEPTED', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, source, source_event_id))",
        "CREATE TABLE IF NOT EXISTS locations (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), code TEXT NOT NULL, name TEXT NOT NULL, location_type TEXT NOT NULL DEFAULT 'OFFICE', timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', address TEXT, geofence_lat REAL, geofence_lng REAL, geofence_radius_m REAL, is_active INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS organization_units (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), parent_id INTEGER REFERENCES organization_units(id), location_id INTEGER REFERENCES locations(id), code TEXT NOT NULL, name TEXT NOT NULL, unit_type TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS person_organization_assignments (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL REFERENCES faces(id), organization_unit_id INTEGER NOT NULL REFERENCES organization_units(id), effective_from DATE NOT NULL, effective_to DATE, is_primary INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS shifts (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), code TEXT NOT NULL, name TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS shift_versions (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), shift_id INTEGER NOT NULL REFERENCES shifts(id), version_number INTEGER NOT NULL, effective_from DATE NOT NULL, effective_to DATE, start_time TEXT NOT NULL, end_time TEXT NOT NULL, timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', operational_day_offset INTEGER NOT NULL DEFAULT 0, grace_minutes INTEGER NOT NULL DEFAULT 0, is_cross_midnight INTEGER NOT NULL DEFAULT 0, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(shift_id, version_number))",
        "CREATE TABLE IF NOT EXISTS shift_segments (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), shift_version_id INTEGER NOT NULL REFERENCES shift_versions(id), segment_type TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, is_paid INTEGER NOT NULL DEFAULT 1, sequence INTEGER NOT NULL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS shift_assignments (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), shift_id INTEGER NOT NULL REFERENCES shifts(id), scope_type TEXT NOT NULL, person_id INTEGER REFERENCES faces(id), organization_unit_id INTEGER REFERENCES organization_units(id), location_id INTEGER REFERENCES locations(id), group_key TEXT, effective_from DATE NOT NULL, effective_to DATE, priority INTEGER NOT NULL DEFAULT 0, assignment_source TEXT NOT NULL DEFAULT 'MANUAL', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS holiday_calendars (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), location_id INTEGER REFERENCES locations(id), name TEXT NOT NULL, timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', is_active INTEGER NOT NULL DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS holidays (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), calendar_id INTEGER NOT NULL REFERENCES holiday_calendars(id), holiday_date DATE NOT NULL, name TEXT NOT NULL, is_paid INTEGER NOT NULL DEFAULT 1, UNIQUE(calendar_id, holiday_date))",
        "CREATE TABLE IF NOT EXISTS weekly_off_patterns (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), name TEXT NOT NULL, weekdays TEXT NOT NULL DEFAULT '[]', effective_from DATE NOT NULL, effective_to DATE, location_id INTEGER REFERENCES locations(id), organization_unit_id INTEGER REFERENCES organization_units(id))",
        "CREATE TABLE IF NOT EXISTS system_users (username TEXT PRIMARY KEY, login_email TEXT, password TEXT, password_plain TEXT, role TEXT, vendor_id INTEGER REFERENCES vendors(id), person_id INTEGER REFERENCES faces(id), contact_phone TEXT, has_set_password INTEGER DEFAULT 0, force_password_change INTEGER DEFAULT 0, last_active_at TIMESTAMP)",
        "ALTER TABLE system_users ADD COLUMN IF NOT EXISTS login_email TEXT",
        "UPDATE system_users SET login_email = LOWER(TRIM(username)) WHERE login_email IS NULL AND username LIKE '%@%'",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_system_users_vendor_login_email ON system_users(vendor_id, LOWER(login_email)) WHERE login_email IS NOT NULL",
        "CREATE TABLE IF NOT EXISTS external_auth_identities (id SERIAL PRIMARY KEY, provider TEXT NOT NULL, provider_subject TEXT NOT NULL, username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE ON UPDATE CASCADE, vendor_id INTEGER REFERENCES vendors(id) ON DELETE CASCADE, email TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(provider, provider_subject), UNIQUE(provider, username))",
        "CREATE TABLE IF NOT EXISTS subscriptions (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) UNIQUE, plan_type TEXT, start_date TIMESTAMP, end_date TIMESTAMP, status TEXT DEFAULT 'active', max_users INTEGER, max_employees INTEGER, max_staff_users INTEGER, max_active_students INTEGER, max_face_profiles INTEGER, cost_per_user REAL, setup_fee REAL, setup_fee_paid INTEGER, features TEXT, max_mobile_devices INTEGER DEFAULT 1, cost_per_employee REAL DEFAULT 0, grace_period_days INTEGER DEFAULT 0, max_web_sessions INTEGER DEFAULT 1, xchat_billing_mode TEXT DEFAULT 'payg', xchat_token_limit BIGINT DEFAULT 0, xchat_tokens_used BIGINT DEFAULT 0, xchat_input_tokens BIGINT DEFAULT 0, xchat_output_tokens BIGINT DEFAULT 0, xchat_tokens_billed BIGINT DEFAULT 0, xchat_price_per_1k_tokens REAL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS vendor_devices (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), device_id TEXT, device_name TEXT, registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, last_login_at TIMESTAMP, last_active_at TIMESTAMP, battery_level REAL, geofence_lat REAL, geofence_lng REAL, geofence_radius REAL DEFAULT 0, last_lat REAL, last_lng REAL, UNIQUE(vendor_id, device_id))",
        "CREATE TABLE IF NOT EXISTS app_update_device_status (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), device_id TEXT NOT NULL, release_id INTEGER, target_version_code INTEGER NOT NULL, installed_version_code INTEGER, installed_version_name TEXT, status TEXT NOT NULL, progress INTEGER, error_code TEXT, error_message TEXT, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, device_id, target_version_code))",
        "CREATE TABLE IF NOT EXISTS vendor_device_slots (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), slot_name TEXT, assigned_device_id TEXT, assigned_at TIMESTAMP, UNIQUE(vendor_id, slot_name))",
        "CREATE TABLE IF NOT EXISTS active_sessions (token TEXT PRIMARY KEY, username TEXT, vendor_id INTEGER, device_id TEXT, platform TEXT, last_active TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS login_email_challenges (id TEXT PRIMARY KEY, username TEXT NOT NULL, vendor_id INTEGER, device_id TEXT NOT NULL, code_hash TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, expires_at TIMESTAMP NOT NULL, consumed_at TIMESTAMP, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_sync_changes (seq BIGSERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, operation TEXT NOT NULL, changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE INDEX IF NOT EXISTS idx_face_sync_changes_vendor_seq ON face_sync_changes(vendor_id, seq)",
        "CREATE INDEX IF NOT EXISTS idx_face_sync_changes_vendor_person_seq ON face_sync_changes(vendor_id, person_id, seq)",
        """CREATE OR REPLACE FUNCTION record_face_sync_change() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                INSERT INTO face_sync_changes(vendor_id, person_id, operation)
                VALUES (OLD.vendor_id, OLD.id, TG_OP);
            ELSE
                INSERT INTO face_sync_changes(vendor_id, person_id, operation)
                VALUES (NEW.vendor_id, NEW.id, TG_OP);
            END IF;
            RETURN NULL;
        END; $$ LANGUAGE plpgsql""",
        "DROP TRIGGER IF EXISTS trg_faces_sync_change ON faces",
        "CREATE TRIGGER trg_faces_sync_change AFTER INSERT OR UPDATE OR DELETE ON faces FOR EACH ROW EXECUTE FUNCTION record_face_sync_change()",
        "CREATE TABLE IF NOT EXISTS invoices (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), amount REAL, status TEXT DEFAULT 'generated', due_date DATE, generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, paid_at TIMESTAMP, invoice_date DATE, details TEXT)",
        "CREATE TABLE IF NOT EXISTS invoice_profiles (vendor_id INTEGER PRIMARY KEY REFERENCES vendors(id) ON DELETE CASCADE, template_json TEXT NOT NULL, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS invoice_periods (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, name TEXT NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, name, start_date, end_date))",
        "CREATE TABLE IF NOT EXISTS invoice_sequences (financial_year TEXT PRIMARY KEY, last_value INTEGER NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_invoice_periods_vendor ON invoice_periods(vendor_id)",
        "CREATE TABLE IF NOT EXISTS audit_logs (id SERIAL PRIMARY KEY, actor_username TEXT, actor_role TEXT, target_vendor_id INTEGER, action TEXT, module TEXT, status TEXT NOT NULL DEFAULT 'success', details TEXT, before_values TEXT, after_values TEXT, previous_hash TEXT, event_hash TEXT, ip TEXT, timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS notification_read_receipts (scope_vendor_id INTEGER NOT NULL DEFAULT 0, principal_key TEXT NOT NULL, notification_key TEXT NOT NULL, read_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(scope_vendor_id, principal_key, notification_key))",
        "CREATE INDEX IF NOT EXISTS idx_notification_receipts_principal ON notification_read_receipts(scope_vendor_id, principal_key, read_at)",
        "CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS parent_users (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), username TEXT UNIQUE, password TEXT, contact_email TEXT, contact_phone TEXT, student_number TEXT, selected_person_id INTEGER, preferred_language TEXT NOT NULL DEFAULT 'en', device_id TEXT, fcm_token TEXT, session_version INTEGER DEFAULT 1, face_image TEXT, face_template TEXT, face_server_template TEXT, face_server_model_version TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_face_challenges (challenge_hash TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), parent_id INTEGER NOT NULL REFERENCES parent_users(id), purpose TEXT NOT NULL, leave_request_id INTEGER, action TEXT NOT NULL, expires_at TIMESTAMP NOT NULL, used_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_whatsapp_otp_challenges (id TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, person_id INTEGER NOT NULL, student_number TEXT NOT NULL, mobile_number TEXT NOT NULL, device_id TEXT NOT NULL, code_hash TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, expires_at TIMESTAMP NOT NULL, consumed_at TIMESTAMP, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_face_registration_requests (request_hash TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), parent_id INTEGER NOT NULL REFERENCES parent_users(id), challenge_hash TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', response_json TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_security_events (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), parent_id INTEGER NOT NULL REFERENCES parent_users(id), leave_request_id INTEGER, event_type TEXT NOT NULL, session_version INTEGER NOT NULL, client_ip TEXT, user_agent TEXT, similarity REAL, details TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS leave_requests (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), student_id INTEGER REFERENCES faces(id), leave_type TEXT, reason TEXT, start_date DATE, end_date DATE, start_time TEXT, end_time TEXT, parent_status TEXT DEFAULT 'pending', rector_status TEXT DEFAULT 'pending', hod_status TEXT DEFAULT 'pending', final_status TEXT DEFAULT 'pending', is_cancellation INTEGER DEFAULT 0, cancellation_reason TEXT, cancellation_status TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS student_parents (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), person_id INTEGER REFERENCES faces(id), parent_id INTEGER REFERENCES parent_users(id), created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(person_id, parent_id))",
        "CREATE TABLE IF NOT EXISTS parent_tokens (token TEXT PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), student_number TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS vendor_device_tokens (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), device_id TEXT, fcm_token TEXT NOT NULL, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, fcm_token))",
        "CREATE INDEX IF NOT EXISTS idx_vendor_device_tokens_vendor ON vendor_device_tokens(vendor_id)",
        "CREATE TABLE IF NOT EXISTS person_embeddings (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), person_id INTEGER REFERENCES faces(id), class_year TEXT, division TEXT, branch TEXT, vec BYTEA, dim INTEGER, struct_vec BYTEA, landmarks_3d TEXT, model_version TEXT DEFAULT 'adaface-ir101-webface12m-v1', quality_score REAL, source TEXT DEFAULT 'registration', status TEXT DEFAULT 'trusted', confirmed_by TEXT, confirmed_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_training_samples (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, embedding_id INTEGER UNIQUE REFERENCES person_embeddings(id) ON DELETE SET NULL, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, original_person_id INTEGER, source_group_id TEXT NOT NULL, source TEXT NOT NULL, image_reference TEXT, augmentation_manifest TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'trusted', correction_reason TEXT, created_by TEXT, confirmed_by TEXT, corrected_by TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_visualization_jobs (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, status TEXT NOT NULL DEFAULT 'queued', source_sha256 TEXT, artifact_manifest TEXT NOT NULL DEFAULT '{}', requested_by TEXT, task_id TEXT, error_message TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, completed_at TIMESTAMP, UNIQUE(vendor_id, person_id))",
        "CREATE TABLE IF NOT EXISTS class_batches (id TEXT PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), class_id INTEGER, exam_session_id INTEGER, lecture_id INTEGER, class_year TEXT, division TEXT, branch TEXT, status TEXT DEFAULT 'active', submitted_by TEXT, submitted_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS class_batch_items (id TEXT PRIMARY KEY, batch_id TEXT REFERENCES class_batches(id), seq INTEGER, image_b64 TEXT, annotated_b64 TEXT, faces_json TEXT, status TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS leave_staff (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), name TEXT, email TEXT, role TEXT, pin TEXT, department TEXT, navbar_items TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS leave_workflows (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), name TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, version))",
        "CREATE TABLE IF NOT EXISTS leave_workflow_stages (id SERIAL PRIMARY KEY, workflow_id INTEGER NOT NULL REFERENCES leave_workflows(id) ON DELETE CASCADE, stage_key TEXT NOT NULL, display_name TEXT NOT NULL, actor_type TEXT NOT NULL, role_key TEXT, sequence INTEGER NOT NULL, department_scoped INTEGER NOT NULL DEFAULT 0, auth_method TEXT NOT NULL DEFAULT 'staff_session', UNIQUE(workflow_id, sequence), UNIQUE(workflow_id, stage_key))",
        "CREATE TABLE IF NOT EXISTS leave_request_stages (id SERIAL PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES leave_requests(id) ON DELETE CASCADE, vendor_id INTEGER NOT NULL REFERENCES vendors(id), workflow_id INTEGER REFERENCES leave_workflows(id), workflow_version INTEGER NOT NULL, stage_key TEXT NOT NULL, display_name TEXT NOT NULL, actor_type TEXT NOT NULL, role_key TEXT, sequence INTEGER NOT NULL, department_scoped INTEGER NOT NULL DEFAULT 0, auth_method TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', actor_id TEXT, actor_name TEXT, decided_at TIMESTAMP, decision_metadata TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(request_id, sequence))",
        "CREATE INDEX IF NOT EXISTS idx_leave_workflows_vendor_active ON leave_workflows(vendor_id, is_active, version)",
        "CREATE INDEX IF NOT EXISTS idx_leave_request_stages_queue ON leave_request_stages(vendor_id, status, actor_type, role_key, sequence)",
        "CREATE TABLE IF NOT EXISTS archive_objects (id SERIAL PRIMARY KEY, vendor_id INTEGER, table_name TEXT, row_json TEXT, archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, restored_at TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS bulk_attendance_config (id SERIAL PRIMARY KEY, vendor_id INTEGER UNIQUE REFERENCES vendors(id), fields TEXT DEFAULT '[]', updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS lectures (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), subject TEXT NOT NULL, class_year TEXT, division TEXT, branch TEXT, lecture_date DATE, start_time TEXT, teacher TEXT, practical_id INTEGER, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS lecture_attendance (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), lecture_id INTEGER REFERENCES lectures(id), person_id INTEGER REFERENCES faces(id), status TEXT DEFAULT 'present', marked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(lecture_id, person_id))",
        "CREATE TABLE IF NOT EXISTS classes (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), class_year TEXT, division TEXT, branch TEXT, label TEXT, mapped_subjects TEXT, academic_session_id INTEGER, program_id INTEGER, year_of_study INTEGER, semester INTEGER, status TEXT DEFAULT 'ACTIVE', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_sessions (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, code TEXT NOT NULL, name TEXT NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, status TEXT NOT NULL DEFAULT 'PLANNED', created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS academic_programs (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, code TEXT NOT NULL, name TEXT NOT NULL, department_code TEXT, duration_years INTEGER NOT NULL, structure TEXT NOT NULL DEFAULT 'SEMESTER', semesters_per_year INTEGER NOT NULL DEFAULT 2, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS academic_admin_scopes (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE, program_id INTEGER REFERENCES academic_programs(id) ON DELETE CASCADE, year_of_study INTEGER NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, username, academic_session_id, program_id, year_of_study))",
        "CREATE TABLE IF NOT EXISTS academic_branch_admin_scopes (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE, program_id INTEGER NOT NULL REFERENCES academic_programs(id) ON DELETE CASCADE, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, username, academic_session_id, program_id))",
        "CREATE TABLE IF NOT EXISTS faculty_academic_assignments (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, faculty_username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE, class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE, subject_name TEXT NOT NULL, assigned_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, faculty_username, class_id, subject_name))",
        "CREATE TABLE IF NOT EXISTS academic_faculty_scope_assignments (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, faculty_username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE, program_id INTEGER NOT NULL REFERENCES academic_programs(id) ON DELETE CASCADE, year_of_study INTEGER NOT NULL, semester INTEGER, subject_name TEXT NOT NULL, assigned_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_timetable_entries (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE, faculty_username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE, subject_name TEXT NOT NULL, practical_id INTEGER, weekday INTEGER NOT NULL, period_number INTEGER NOT NULL, start_time TEXT, end_time TEXT, room TEXT, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_id, weekday, period_number))",
        "CREATE TABLE IF NOT EXISTS academic_timetable_settings (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE, day_start_time TEXT NOT NULL DEFAULT '07:00', day_end_time TEXT NOT NULL DEFAULT '19:00', teaching_weekdays TEXT NOT NULL DEFAULT '[1,2,3,4,5,6,7]', created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_id))",
        "CREATE TABLE IF NOT EXISTS academic_event_types (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, program_id INTEGER NOT NULL REFERENCES academic_programs(id) ON DELETE CASCADE, name TEXT NOT NULL, category TEXT NOT NULL, attendance_mode TEXT NOT NULL, color TEXT, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, program_id, name))",
        "CREATE TABLE IF NOT EXISTS academic_calendar_events (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE, event_type_id INTEGER NOT NULL REFERENCES academic_event_types(id), event_date DATE NOT NULL, period_number INTEGER, start_time TEXT, end_time TEXT, subject_name TEXT, faculty_username TEXT REFERENCES system_users(username), title TEXT NOT NULL, room TEXT, notes TEXT, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_institution_holidays (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE, name TEXT NOT NULL, holiday_date DATE NOT NULL, notes TEXT, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, academic_session_id, holiday_date))",
        "CREATE TABLE IF NOT EXISTS academic_subjects (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE, program_id INTEGER NOT NULL REFERENCES academic_programs(id) ON DELETE CASCADE, year_of_study INTEGER NOT NULL, semester INTEGER, name TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, academic_session_id, program_id, year_of_study, name))",
        "CREATE TABLE IF NOT EXISTS academic_practicals (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE, name TEXT NOT NULL, subject_name TEXT NOT NULL, session_type TEXT NOT NULL, faculty_username TEXT, room TEXT, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_practical_groups (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, practical_id INTEGER NOT NULL REFERENCES academic_practicals(id) ON DELETE CASCADE, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, practical_id, name))",
        "CREATE TABLE IF NOT EXISTS academic_practical_group_members (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, practical_id INTEGER NOT NULL REFERENCES academic_practicals(id) ON DELETE CASCADE, group_id INTEGER NOT NULL REFERENCES academic_practical_groups(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, assigned_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, practical_id, person_id))",
        "CREATE TABLE IF NOT EXISTS academic_exam_sessions (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE, scope_type TEXT NOT NULL DEFAULT 'BRANCH', exam_name TEXT NOT NULL, paper_code TEXT, paper_name TEXT NOT NULL, exam_date DATE NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, room TEXT NOT NULL, invigilator_username TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_exam_invigilators (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE, faculty_username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE, is_primary INTEGER NOT NULL DEFAULT 0, assigned_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, faculty_username))",
        "INSERT INTO academic_exam_invigilators (vendor_id, exam_session_id, faculty_username, is_primary, assigned_by) SELECT vendor_id, id, invigilator_username, 1, created_by FROM academic_exam_sessions ON CONFLICT(vendor_id, exam_session_id, faculty_username) DO NOTHING",
        "CREATE TABLE IF NOT EXISTS academic_exam_session_classes (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE, class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE, added_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, class_id))",
        "CREATE TABLE IF NOT EXISTS academic_exam_candidates (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, enrollment_id INTEGER, class_id INTEGER REFERENCES classes(id), academic_session_id INTEGER, program_id INTEGER, year_of_study INTEGER, semester INTEGER, division TEXT, roll_number TEXT, source TEXT NOT NULL DEFAULT 'CLASS_ROSTER', is_active INTEGER NOT NULL DEFAULT 1, added_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, person_id))",
        "CREATE TABLE IF NOT EXISTS academic_exam_attendance (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, status TEXT NOT NULL DEFAULT 'absent', marked_at TIMESTAMP, marked_by TEXT, evidence_image TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, person_id))",
        "CREATE TABLE IF NOT EXISTS student_enrollments (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id), program_id INTEGER NOT NULL REFERENCES academic_programs(id), class_id INTEGER REFERENCES classes(id), year_of_study INTEGER NOT NULL, semester INTEGER, division TEXT NOT NULL, roll_number TEXT, status TEXT NOT NULL DEFAULT 'ACTIVE', effective_from DATE NOT NULL, effective_to DATE, source TEXT NOT NULL DEFAULT 'MANUAL', change_reason TEXT NOT NULL DEFAULT 'Initial enrollment', created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_promotion_batches (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, source_class_id INTEGER NOT NULL REFERENCES classes(id), source_session_id INTEGER NOT NULL REFERENCES academic_sessions(id), target_session_id INTEGER NOT NULL REFERENCES academic_sessions(id), program_id INTEGER NOT NULL REFERENCES academic_programs(id), source_year_of_study INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL, submitted_by TEXT, reviewed_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, submitted_at TIMESTAMP, applied_at TIMESTAMP, cancelled_at TIMESTAMP, cancellation_reason TEXT)",
        "CREATE TABLE IF NOT EXISTS academic_promotion_items (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, batch_id INTEGER NOT NULL REFERENCES academic_promotion_batches(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id), source_enrollment_id INTEGER NOT NULL REFERENCES student_enrollments(id), selected INTEGER NOT NULL DEFAULT 1, action TEXT NOT NULL, reason TEXT, target_division TEXT, target_roll_number TEXT, is_open INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(batch_id, person_id))",
        "CREATE TABLE IF NOT EXISTS academic_promotion_notification_settings (vendor_id INTEGER PRIMARY KEY REFERENCES vendors(id) ON DELETE CASCADE, email_enabled INTEGER NOT NULL DEFAULT 1, whatsapp_enabled INTEGER NOT NULL DEFAULT 0, year_submitted_template TEXT NOT NULL, branch_submitted_template TEXT NOT NULL, applied_template TEXT NOT NULL, rejected_template TEXT NOT NULL, updated_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_promotion_notification_deliveries (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, batch_id INTEGER NOT NULL REFERENCES academic_promotion_batches(id) ON DELETE CASCADE, event_type TEXT NOT NULL, recipient_username TEXT NOT NULL, channel TEXT NOT NULL, recipient_address TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, message_id TEXT, error TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, attempted_at TIMESTAMP, sent_at TIMESTAMP, UNIQUE(vendor_id, batch_id, event_type, recipient_username, channel))",
        "CREATE TABLE IF NOT EXISTS student_enrollment_audit (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, person_id INTEGER NOT NULL, enrollment_id INTEGER, action TEXT NOT NULL, previous_data TEXT, new_data TEXT, actor_username TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_reset_requests (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), parent_id INTEGER REFERENCES parent_users(id), reason TEXT, status TEXT DEFAULT 'pending', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS registration_batches (id TEXT PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), status TEXT DEFAULT 'active', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS registration_batch_items (id TEXT PRIMARY KEY, batch_id TEXT REFERENCES registration_batches(id), seq INTEGER, image_b64 TEXT, annotated_b64 TEXT, faces_json TEXT, status TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS subject_master (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), class_year TEXT, branch TEXT, subject_name TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_year, branch, subject_name))",
        "CREATE TABLE IF NOT EXISTS class_thresholds (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id), class_year TEXT, division TEXT, branch TEXT, threshold REAL, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_year, division, branch))",
        "CREATE TABLE IF NOT EXISTS automated_report_schedules (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) UNIQUE NOT NULL, enabled INTEGER DEFAULT 0, recipient_email TEXT, timezone TEXT DEFAULT 'Asia/Kolkata', send_time TEXT DEFAULT '08:00', operational_day_cutoff TEXT DEFAULT '07:00', grace_minutes INTEGER DEFAULT 30, frequencies TEXT DEFAULT '[]', daily_days TEXT DEFAULT '[]', weekly_days TEXT DEFAULT '[]', monthly_mode TEXT DEFAULT 'last_working_day', monthly_day INTEGER, report_types TEXT DEFAULT '[\"attendance_detail\", \"attendance_summary\"]', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS automated_report_deliveries (id SERIAL PRIMARY KEY, schedule_id INTEGER REFERENCES automated_report_schedules(id) NOT NULL, vendor_id INTEGER REFERENCES vendors(id) NOT NULL, frequency TEXT NOT NULL, period_start DATE NOT NULL, period_end DATE NOT NULL, status TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, recipient_email TEXT, message_id TEXT, error TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, sent_at TIMESTAMP, UNIQUE(schedule_id, frequency, period_start, period_end))",
        "CREATE TABLE IF NOT EXISTS report_delivery_jobs (id TEXT PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) NOT NULL, report_kind TEXT NOT NULL, reference_id TEXT, person_id INTEGER, idempotency_key TEXT NOT NULL UNIQUE, recipient_email TEXT NOT NULL, artifact_key TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, message_id TEXT, error TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, prepared_at TIMESTAMP, sent_at TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS xchat_conversations (id TEXT PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) NOT NULL, username TEXT NOT NULL, title TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS xchat_messages (id SERIAL PRIMARY KEY, conversation_id TEXT REFERENCES xchat_conversations(id) ON DELETE CASCADE, vendor_id INTEGER REFERENCES vendors(id) NOT NULL, username TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, tool_name TEXT, message_metadata TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS xchat_token_usage (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) NOT NULL, username TEXT NOT NULL, conversation_id TEXT, model TEXT, usage_type TEXT DEFAULT 'chat', input_tokens BIGINT DEFAULT 0, output_tokens BIGINT DEFAULT 0, total_tokens BIGINT DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS vendor_whatsapp_settings (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) UNIQUE NOT NULL, instance_name TEXT, phone_number TEXT, status TEXT DEFAULT 'disconnected', auto_punch_alerts INTEGER DEFAULT 1, auto_leave_alerts INTEGER DEFAULT 1, auto_advance_alerts INTEGER DEFAULT 1, auto_late_alerts INTEGER DEFAULT 0, lecture_parent_alerts INTEGER DEFAULT 0, lecture_parent_statuses TEXT DEFAULT '[\"present\", \"absent\"]', lecture_parent_template TEXT, last_connected_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS lecture_whatsapp_deliveries (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, lecture_id INTEGER NOT NULL REFERENCES lectures(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, attendance_status TEXT NOT NULL, recipient_phone TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, message_id TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, attempted_at TIMESTAMP, sent_at TIMESTAMP, UNIQUE(vendor_id, lecture_id, person_id, attendance_status))",
        "CREATE TABLE IF NOT EXISTS exam_whatsapp_deliveries (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE, person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE, attendance_status TEXT NOT NULL, recipient_phone TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, message_id TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, attempted_at TIMESTAMP, sent_at TIMESTAMP, UNIQUE(vendor_id, exam_session_id, person_id, attendance_status))",
        "CREATE TABLE IF NOT EXISTS hostel_alert_settings (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) UNIQUE NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, owner_phone TEXT, cutoff_time TEXT NOT NULL DEFAULT '19:00', escalation_minutes INTEGER NOT NULL DEFAULT 60, timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', student_template TEXT, parent_template TEXT, owner_summary_enabled INTEGER NOT NULL DEFAULT 1, schedule_revision INTEGER NOT NULL DEFAULT 1, leave_checkout_alert_enabled INTEGER NOT NULL DEFAULT 1, leave_checkout_gender_filter TEXT NOT NULL DEFAULT 'female_only', leave_checkout_template TEXT, leave_return_alert_enabled INTEGER NOT NULL DEFAULT 1, leave_return_template TEXT, leave_checkout_voice_enabled INTEGER NOT NULL DEFAULT 1, leave_checkout_voice_template TEXT NOT NULL DEFAULT 'Safe journey, {student_name}.', leave_return_voice_enabled INTEGER NOT NULL DEFAULT 1, leave_return_voice_template TEXT NOT NULL DEFAULT 'Welcome back, {student_name}.', parent_leave_request_template TEXT, parent_leave_cancellation_template TEXT, parent_leave_approved_template TEXT, leave_approved_recipient TEXT NOT NULL DEFAULT 'both', parent_face_reset_requested_template TEXT, parent_face_reset_approved_template TEXT, parent_face_reset_rejected_template TEXT, parent_face_registration_template TEXT, parent_message_enabled TEXT NOT NULL DEFAULT '{}', parent_message_templates_i18n TEXT NOT NULL DEFAULT '{}', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_alert_deliveries (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) NOT NULL, person_id INTEGER NOT NULL, alert_date DATE NOT NULL, alert_type TEXT NOT NULL, recipient_phone TEXT, status TEXT NOT NULL DEFAULT 'processing', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, attempted_at TIMESTAMP, sent_at TIMESTAMP, UNIQUE(vendor_id, person_id, alert_date, alert_type))",
        "CREATE TABLE IF NOT EXISTS hostel_buildings (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), name TEXT NOT NULL, code TEXT, sort_order INTEGER NOT NULL DEFAULT 0, eligibility_rules TEXT NOT NULL DEFAULT '{}', assigned_branches TEXT NOT NULL DEFAULT '[]', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, name))",
        "CREATE TABLE IF NOT EXISTS hostel_floors (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), building_id INTEGER NOT NULL REFERENCES hostel_buildings(id) ON DELETE CASCADE, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0, eligibility_rules TEXT NOT NULL DEFAULT '{}', assigned_branches TEXT NOT NULL DEFAULT '[]', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(building_id, name))",
        "CREATE TABLE IF NOT EXISTS hostel_rooms (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), floor_id INTEGER NOT NULL REFERENCES hostel_floors(id) ON DELETE CASCADE, room_number TEXT NOT NULL, room_type TEXT NOT NULL DEFAULT 'Standard', position_index INTEGER NOT NULL DEFAULT 0, eligibility_rules TEXT NOT NULL DEFAULT '{}', assigned_branches TEXT NOT NULL DEFAULT '[]', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(floor_id, room_number))",
        "CREATE TABLE IF NOT EXISTS hostel_beds (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), room_id INTEGER NOT NULL REFERENCES hostel_rooms(id) ON DELETE CASCADE, bed_label TEXT NOT NULL, position_index INTEGER NOT NULL DEFAULT 0, availability_status TEXT NOT NULL DEFAULT 'available', unavailable_reason TEXT, unavailable_note TEXT, unavailable_from DATE, expected_reopening_date DATE, reservation_expires_at TIMESTAMP, reserved_for_person_id INTEGER REFERENCES faces(id), reservation_note TEXT, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(room_id, bed_label))",
        "CREATE TABLE IF NOT EXISTS hostel_allocations (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL REFERENCES faces(id), bed_id INTEGER NOT NULL REFERENCES hostel_beds(id), academic_year TEXT, cycle_id INTEGER, allocation_source TEXT NOT NULL DEFAULT 'manual', allocated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, allocated_by TEXT, UNIQUE(vendor_id, person_id), UNIQUE(bed_id))",
        "CREATE TABLE IF NOT EXISTS hostel_allocation_history (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), person_id INTEGER NOT NULL, action TEXT NOT NULL, previous_bed_id INTEGER, new_bed_id INTEGER, actor_username TEXT, reason TEXT, override_reason TEXT, academic_year TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_staff_permissions (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id), username TEXT NOT NULL, building_id INTEGER REFERENCES hostel_buildings(id) ON DELETE CASCADE, access_role TEXT NOT NULL DEFAULT 'viewer', can_export INTEGER NOT NULL DEFAULT 0, can_override_eligibility INTEGER NOT NULL DEFAULT 0, can_view_resident_details INTEGER NOT NULL DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, username, building_id))",
        "CREATE TABLE IF NOT EXISTS hostel_occupancy_cycles (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, academic_year TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 0, selection_enabled INTEGER NOT NULL DEFAULT 0, opens_at TIMESTAMP, closes_at TIMESTAMP, hold_duration_seconds INTEGER NOT NULL DEFAULT 300, announcement_sent_at TIMESTAMP, status TEXT NOT NULL DEFAULT 'draft', created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, academic_year))",
        "CREATE TABLE IF NOT EXISTS hostel_allocation_archive (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, cycle_id INTEGER, academic_year TEXT NOT NULL, person_id INTEGER NOT NULL, student_name TEXT, student_id_code TEXT, branch TEXT, building_name TEXT, floor_name TEXT, room_number TEXT, bed_label TEXT, bed_id INTEGER, allocated_at TIMESTAMP, allocated_by TEXT, allocation_source TEXT, archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, archived_by TEXT, archive_reason TEXT)",
        "CREATE TABLE IF NOT EXISTS hostel_allocation_requests (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, cycle_id INTEGER, academic_year TEXT, person_id INTEGER NOT NULL, branch TEXT, bed_id INTEGER, status TEXT NOT NULL DEFAULT 'queued', queue_position INTEGER, failure_reason TEXT, request_source TEXT NOT NULL DEFAULT 'student_fcfs', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, processed_at TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_notification_logs (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, cycle_id INTEGER, person_id INTEGER, event_type TEXT NOT NULL, recipient_phone TEXT, message_body TEXT, status TEXT NOT NULL DEFAULT 'queued', error TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, sent_at TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_branches (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, name TEXT NOT NULL, code TEXT, duration_years INTEGER NOT NULL DEFAULT 4, is_active INTEGER NOT NULL DEFAULT 1, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, name))",
        "CREATE TABLE IF NOT EXISTS hostel_promotion_batches (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, academic_cycle TEXT NOT NULL, branch_filter TEXT NOT NULL DEFAULT 'ALL', promoted_count INTEGER NOT NULL DEFAULT 0, completed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'applied', promoted_by TEXT, promoted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, reverted_by TEXT, reverted_at TIMESTAMP, notes TEXT)",
        "CREATE TABLE IF NOT EXISTS hostel_promotion_items (id SERIAL PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES hostel_promotion_batches(id) ON DELETE CASCADE, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, person_id INTEGER NOT NULL, branch TEXT, previous_year INTEGER, new_year INTEGER, previous_status TEXT, new_status TEXT, previous_login_enabled INTEGER DEFAULT 1, action TEXT NOT NULL, previous_custom_data TEXT)",
        "CREATE TABLE IF NOT EXISTS tuition_promotion_batches (id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, academic_cycle TEXT NOT NULL, program_filter TEXT NOT NULL DEFAULT 'ALL', promoted_count INTEGER NOT NULL DEFAULT 0, completed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'applied', promoted_by TEXT, promoted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, reverted_by TEXT, reverted_at TIMESTAMP, notes TEXT)",
        "CREATE TABLE IF NOT EXISTS tuition_promotion_items (id SERIAL PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES tuition_promotion_batches(id) ON DELETE CASCADE, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE, person_id INTEGER NOT NULL, program_id INTEGER, program_name TEXT, previous_year INTEGER, new_year INTEGER, previous_status TEXT, new_status TEXT, previous_login_enabled INTEGER DEFAULT 1, action TEXT NOT NULL, previous_custom_data TEXT, enrollment_id INTEGER, previous_enrollment_status TEXT, previous_enrollment_year INTEGER, previous_enrollment_semester INTEGER)",
        "ALTER TABLE hostel_buildings ADD COLUMN IF NOT EXISTS assigned_branches TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE hostel_floors ADD COLUMN IF NOT EXISTS assigned_branches TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE hostel_rooms ADD COLUMN IF NOT EXISTS assigned_branches TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE hostel_allocations ADD COLUMN IF NOT EXISTS academic_year TEXT",
        "ALTER TABLE hostel_allocations ADD COLUMN IF NOT EXISTS cycle_id INTEGER",
        "ALTER TABLE hostel_allocations ADD COLUMN IF NOT EXISTS allocation_source TEXT NOT NULL DEFAULT 'manual'",
        "ALTER TABLE hostel_allocation_history ADD COLUMN IF NOT EXISTS academic_year TEXT",
        "CREATE INDEX IF NOT EXISTS idx_hostel_cycles_vendor ON hostel_occupancy_cycles(vendor_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_archive_vendor_year ON hostel_allocation_archive(vendor_id, academic_year)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_requests_vendor_cycle ON hostel_allocation_requests(vendor_id, cycle_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_notif_vendor_event ON hostel_notification_logs(vendor_id, event_type, created_at)",
        "CREATE TABLE IF NOT EXISTS vendor_email_logs (id SERIAL PRIMARY KEY, vendor_id INTEGER REFERENCES vendors(id) ON DELETE CASCADE, recipient TEXT NOT NULL, subject TEXT, email_type TEXT DEFAULT 'general', status TEXT DEFAULT 'sent', error_message TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        "CREATE INDEX IF NOT EXISTS idx_vendor_email_logs_vendor ON vendor_email_logs(vendor_id)",

        # --- Performance Indices ---
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_time ON attendance(vendor_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_day_time ON attendance(vendor_id, attendance_date, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_person ON attendance(person_id)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_person ON attendance(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_person_time ON attendance(vendor_id, person_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_events_person_time ON attendance_events(vendor_id, person_id, event_time_utc)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_events_device_received ON attendance_events(vendor_id, device_id, received_at_utc)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_action_mode_history_resolution ON attendance_action_mode_history(vendor_id, effective_from_utc, id)",
        "CREATE INDEX IF NOT EXISTS idx_shift_assignment_resolution ON shift_assignments(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_shift_version_resolution ON shift_versions(vendor_id, shift_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_person_org_resolution ON person_organization_assignments(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_faces_vendor ON faces(vendor_id)",
        "CREATE INDEX IF NOT EXISTS idx_faces_vendor_display ON faces(vendor_id, display_id)",
        "CREATE INDEX IF NOT EXISTS idx_salary_versions_resolution ON employee_salary_versions(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_salary_reauth_expiry ON salary_reauth_tokens(vendor_id, username, purpose, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_payroll_runs_vendor_period ON payroll_runs(vendor_id, period_start, period_end, finalized_at)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_payroll_runs_unique_status ON payroll_runs(vendor_id, period_start, period_end, status)",
        "CREATE INDEX IF NOT EXISTS idx_payroll_lines_run ON payroll_line_items(payroll_run_id, person_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_faces_vendor_local_uid ON faces(vendor_id, local_uid) WHERE local_uid IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_system_users_vendor ON system_users(vendor_id)",
        "CREATE INDEX IF NOT EXISTS idx_system_users_vendor_person_role ON system_users(vendor_id, person_id, role)",
        "CREATE INDEX IF NOT EXISTS idx_advances_vendor_month_status_person ON advances(vendor_id, deduction_month, status, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_advances_vendor_person ON advances(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_advance_revisions_vendor_person ON advance_revisions(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_advance_revisions_advance ON advance_revisions(advance_id)",
        "CREATE INDEX IF NOT EXISTS idx_parent_users_vendor_selected_person ON parent_users(vendor_id, selected_person_id)",
        "CREATE INDEX IF NOT EXISTS idx_parent_users_vendor_phone ON parent_users(vendor_id, contact_phone)",
        "CREATE INDEX IF NOT EXISTS idx_parent_users_vendor_student_number ON parent_users(vendor_id, student_number)",
        "CREATE INDEX IF NOT EXISTS idx_parent_face_challenges_lookup ON parent_face_challenges(vendor_id, parent_id, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_parent_registration_requests_lookup ON parent_face_registration_requests(vendor_id, parent_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_parent_security_events_lookup ON parent_security_events(vendor_id, parent_id, session_version, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_parent_tokens_vendor_student_number ON parent_tokens(vendor_id, student_number)",
        "CREATE INDEX IF NOT EXISTS idx_leave_requests_vendor_student ON leave_requests(vendor_id, student_id)",
        "CREATE INDEX IF NOT EXISTS idx_person_embeddings_vendor_person ON person_embeddings(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_face_training_person_status ON face_training_samples(vendor_id, person_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_face_training_source_group ON face_training_samples(vendor_id, source_group_id)",
        "CREATE INDEX IF NOT EXISTS idx_face_visualization_status ON face_visualization_jobs(vendor_id, status, updated_at)",
        "CREATE INDEX IF NOT EXISTS idx_system_users_username_lower ON system_users(LOWER(username))",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_vendor ON active_sessions(vendor_id)",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_user ON active_sessions(username)",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_user_platform_device ON active_sessions(username, platform, device_id)",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_platform_last_active ON active_sessions(platform, last_active)",
        "CREATE INDEX IF NOT EXISTS idx_vendor_devices_vendor_device ON vendor_devices(vendor_id, device_id)",
        "CREATE INDEX IF NOT EXISTS idx_app_update_status_target ON app_update_device_status(target_version_code, status)",
        "CREATE INDEX IF NOT EXISTS idx_lectures_vendor ON lectures(vendor_id, lecture_date)",
        "CREATE INDEX IF NOT EXISTS idx_lecture_attendance_lecture ON lecture_attendance(lecture_id)",
        "CREATE INDEX IF NOT EXISTS idx_lecture_attendance_person ON lecture_attendance(person_id, vendor_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_lecture_whatsapp_delivery_status ON lecture_whatsapp_deliveries(vendor_id, status, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_exam_whatsapp_delivery_status ON exam_whatsapp_deliveries(vendor_id, status, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_auto_report_due ON automated_report_schedules(enabled, vendor_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_auto_report_delivery_vendor ON automated_report_deliveries(vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_report_delivery_vendor ON report_delivery_jobs(vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_report_delivery_reference ON report_delivery_jobs(vendor_id, reference_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_xchat_conversation_owner ON xchat_conversations(vendor_id, username, updated_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_xchat_message_conversation ON xchat_messages(conversation_id, vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_xchat_token_usage_vendor ON xchat_token_usage(vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_sessions_vendor_status ON academic_sessions(vendor_id, status, start_date)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_programs_vendor_active ON academic_programs(vendor_id, is_active, code)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_admin_scope_lookup ON academic_admin_scopes(vendor_id, username, is_active, academic_session_id, year_of_study)"
        ,"CREATE INDEX IF NOT EXISTS idx_branch_admin_scope_lookup ON academic_branch_admin_scopes(vendor_id, username, is_active, academic_session_id, program_id)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_admin_scope ON academic_admin_scopes(vendor_id, username, academic_session_id, COALESCE(program_id, 0), year_of_study)"
        ,"CREATE INDEX IF NOT EXISTS idx_faculty_assignment_class ON faculty_academic_assignments(vendor_id, class_id, subject_name)"
        ,"CREATE INDEX IF NOT EXISTS idx_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, academic_session_id, program_id, year_of_study, semester)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, faculty_username, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), subject_name)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_timetable_class ON academic_timetable_entries(vendor_id, class_id, weekday, period_number)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_timetable_settings_class ON academic_timetable_settings(vendor_id, class_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_event_types_program ON academic_event_types(vendor_id, program_id, is_active)"
        ,"CREATE INDEX IF NOT EXISTS idx_practical_class ON academic_practicals(vendor_id, class_id, status)"
        ,"CREATE INDEX IF NOT EXISTS idx_practical_groups ON academic_practical_groups(vendor_id, practical_id, sort_order)"
        ,"CREATE INDEX IF NOT EXISTS idx_practical_members ON academic_practical_group_members(vendor_id, group_id, person_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_calendar_class_date ON academic_calendar_events(vendor_id, class_id, event_date, period_number)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_calendar_period ON academic_calendar_events(vendor_id, class_id, event_date, COALESCE(period_number, 0))"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_institution_holiday ON academic_institution_holidays(vendor_id, academic_session_id, holiday_date)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_subject_scope ON academic_subjects(vendor_id, academic_session_id, program_id, year_of_study, is_active)"
        ,"CREATE INDEX IF NOT EXISTS idx_promotion_batches_vendor_status ON academic_promotion_batches(vendor_id, status, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_promotion_items_batch ON academic_promotion_items(vendor_id, batch_id, selected)"
        ,"CREATE INDEX IF NOT EXISTS idx_promotion_notification_delivery ON academic_promotion_notification_deliveries(vendor_id, batch_id, created_at)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_open_promotion_enrollment ON academic_promotion_items(vendor_id, source_enrollment_id) WHERE is_open = 1"
        ,"CREATE INDEX IF NOT EXISTS idx_student_enrollment_resolution ON student_enrollments(vendor_id, person_id, effective_from, effective_to)"
        ,"CREATE INDEX IF NOT EXISTS idx_student_enrollment_roster ON student_enrollments(vendor_id, academic_session_id, program_id, year_of_study, division, status)"
        ,"DROP INDEX IF EXISTS uq_student_enrollment_scope_status"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_student_enrollment_active_scope ON student_enrollments(vendor_id, person_id, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), LOWER(TRIM(division))) WHERE status = 'ACTIVE'"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_student_single_active_enrollment ON student_enrollments(vendor_id, person_id) WHERE status = 'ACTIVE'"
    ]
    # Keep each DDL statement isolated. PostgreSQL marks the entire transaction
    # as aborted after one failed statement, so merely catching the exception
    # causes every later schema query to fail. Savepoints let us roll back only
    # the failing statement while retaining successful schema work.
    for query_index, q in enumerate(queries):
        savepoint = f"schema_query_{query_index}"
        try:
            cur.execute(f"SAVEPOINT {savepoint}")
            cur.execute(q)
            cur.execute(f"RELEASE SAVEPOINT {savepoint}")
        except Exception as e:
            logger.warning(f"Error executing schema query: {e}")
            try:
                cur.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                cur.execute(f"RELEASE SAVEPOINT {savepoint}")
            except Exception:
                # If the connection itself failed, reset the transaction so a
                # later migration is never executed in an aborted transaction.
                conn.rollback()
                cur = conn.cursor()
    
    # COMMIT early: Ensure tables are created before starting migrations
    conn.commit()
    cur = conn.cursor()
    
    # --- Migrations: Add columns and update data individually for robustness ---
    is_pg = "psycopg2" in str(type(conn)) or getattr(conn, "_is_pg", False)
    
    def run_migration(query, msg, params=None):
        try:
            if params is None:
                cur.execute(query)
            else:
                cur.execute(query, params)
            if is_pg: conn.commit() # Commit each migration independently
            else: conn.commit()
        except Exception as e:
            if is_pg: conn.rollback()
            # Suppress "already exists" errors for columns
            err_msg = str(e).lower()
            if "already exists" in err_msg or "duplicate column" in err_msg or "already a constraint" in err_msg:
                # logger.debug(f"Migration skip ({msg}): {e}")
                pass
            else:
                logger.error(f"Migration error ({msg}): {e}")

    # 1. Add missing columns
    cols = [
        ("vendor_devices", "last_active_at", "TIMESTAMP"),
        ("vendor_devices", "battery_level", "REAL"),
        ("vendor_devices", "geofence_lat", "REAL"),
        ("vendor_devices", "geofence_lng", "REAL"),
        ("vendor_devices", "geofence_radius", "REAL DEFAULT 0"),
        ("vendor_devices", "last_lat", "REAL"),
        ("vendor_devices", "last_lng", "REAL"),
        ("parent_users", "face_image", "TEXT"),
        ("parent_users", "face_template", "TEXT"),
        ("parent_users", "face_server_template", "TEXT"),
        ("parent_users", "face_server_model_version", "TEXT"),
        ("parent_users", "vendor_id", "INTEGER"),
        ("parent_users", "preferred_language", "TEXT NOT NULL DEFAULT 'en'"),
        ("vendors", "num_rectors", "INTEGER DEFAULT 0"),
        ("vendors", "num_hods", "INTEGER DEFAULT 0"),
        ("vendors", "departments", "TEXT"),
        ("vendors", "kiosk_pin", "TEXT DEFAULT '8888'"),
        ("vendors", "kiosk_username", "TEXT"),
        ("vendors", "threshold", "REAL DEFAULT 0.60"),
        ("vendors", "cooldown", "INTEGER DEFAULT 30"),
        ("vendors", "max_faces_per_frame", "INTEGER DEFAULT 5"),
        ("vendors", "attendance_action_mode", "TEXT DEFAULT 'automatic'"),
        ("vendors", "tuition_attendance_mode", "TEXT DEFAULT 'lecture_wise'"),
        ("vendors", "web_auth_mode", "TEXT NOT NULL DEFAULT 'both'"),
        ("system_users", "person_id", "INTEGER"),
        ("system_users", "password_plain", "TEXT"),
        ("system_users", "has_set_password", "INTEGER DEFAULT 0"),
        ("system_users", "force_password_change", "INTEGER DEFAULT 0"),
        ("system_users", "last_active_at", "TIMESTAMP"),
        ("system_users", "contact_phone", "TEXT"),
        ("system_users", "kiosk_pin", "TEXT DEFAULT '8888'"),
        ("system_users", "is_kiosk", "INTEGER DEFAULT 0"),
        ("subscriptions", "max_web_sessions", "INTEGER DEFAULT 1"),
        ("subscriptions", "max_staff_users", "INTEGER"),
        ("subscriptions", "max_active_students", "INTEGER"),
        ("subscriptions", "max_face_profiles", "INTEGER"),
        ("subscriptions", "grace_period_days", "INTEGER DEFAULT 0"),
        ("subscriptions", "cost_per_employee", "REAL DEFAULT 0"),
        ("subscriptions", "setup_fee", "REAL DEFAULT 0"),
        ("subscriptions", "setup_fee_paid", "INTEGER DEFAULT 0"),
        ("subscriptions", "xchat_billing_mode", "TEXT DEFAULT 'payg'"),
        ("subscriptions", "xchat_token_limit", "BIGINT DEFAULT 0"),
        ("subscriptions", "xchat_tokens_used", "BIGINT DEFAULT 0"),
        ("subscriptions", "xchat_input_tokens", "BIGINT DEFAULT 0"),
        ("subscriptions", "xchat_output_tokens", "BIGINT DEFAULT 0"),
        ("subscriptions", "xchat_tokens_billed", "BIGINT DEFAULT 0"),
        ("subscriptions", "xchat_price_per_1k_tokens", "REAL DEFAULT 0"),
        ("xchat_token_usage", "usage_type", "TEXT DEFAULT 'chat'"),
        ("hostel_alert_settings", "leave_return_alert_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("hostel_alert_settings", "leave_return_template", "TEXT"),
        ("hostel_alert_settings", "leave_checkout_voice_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("hostel_alert_settings", "leave_checkout_voice_template", "TEXT NOT NULL DEFAULT 'Safe journey, {student_name}.'"),
        ("hostel_alert_settings", "leave_return_voice_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("hostel_alert_settings", "leave_return_voice_template", "TEXT NOT NULL DEFAULT 'Welcome back, {student_name}.'"),
        ("hostel_alert_settings", "parent_leave_request_template", "TEXT"),
        ("hostel_alert_settings", "parent_leave_cancellation_template", "TEXT"),
        ("hostel_alert_settings", "parent_leave_approved_template", "TEXT"),
        ("hostel_alert_settings", "leave_approved_recipient", "TEXT NOT NULL DEFAULT 'both'"),
        ("hostel_alert_settings", "parent_face_reset_requested_template", "TEXT"),
        ("hostel_alert_settings", "parent_face_reset_approved_template", "TEXT"),
        ("hostel_alert_settings", "parent_face_reset_rejected_template", "TEXT"),
        ("hostel_alert_settings", "parent_face_registration_template", "TEXT"),
        ("hostel_alert_settings", "parent_message_enabled", "TEXT NOT NULL DEFAULT '{}'"),
        ("hostel_alert_settings", "parent_message_templates_i18n", "TEXT NOT NULL DEFAULT '{}'"),
        ("faces", "display_id", "INTEGER"),
        ("faces", "local_uid", "TEXT"),
        ("faces", "daily_wage", "REAL DEFAULT 0"),
        ("faces", "basic_salary", "REAL DEFAULT 0"),
        ("faces", "hra", "REAL DEFAULT 0"),
        ("faces", "conveyance", "REAL DEFAULT 0"),
        ("faces", "special_allowance", "REAL DEFAULT 0"),
        ("faces", "pf_enabled", "INTEGER DEFAULT 0"),
        ("faces", "esi_enabled", "INTEGER DEFAULT 0"),
        ("faces", "gratuity_enabled", "INTEGER DEFAULT 0"),
        ("faces", "professional_tax", "REAL DEFAULT 0"),
        ("faces", "late_allowance_days", "INTEGER"),
        ("faces", "late_deduction_amount", "REAL DEFAULT 0"),
        ("faces", "joining_date", "DATE"),
        ("faces", "registered_at", "TIMESTAMP"),
        ("faces", "student_status", "TEXT DEFAULT 'active'"),
        ("faces", "hostel_status", "TEXT DEFAULT 'not_applicable'"),
        ("faces", "login_enabled", "INTEGER DEFAULT 1"),
        ("faces", "exit_date", "DATE"),
        ("faces", "exit_reason", "TEXT"),
        ("faces", "status_updated_at", "TIMESTAMP"),
        ("faces", "status_updated_by", "TEXT"),
        ("advances", "amount_cash", "REAL DEFAULT 0"),
        ("advances", "amount_online", "REAL DEFAULT 0"),
        ("advances", "approved_by", "TEXT"),
        ("advances", "approved_at", "TIMESTAMP"),
        ("advances", "rejection_reason", "TEXT"),
        ("classes", "mapped_subjects", "TEXT"),
        ("classes", "academic_session_id", "INTEGER"),
        ("classes", "program_id", "INTEGER"),
        ("classes", "year_of_study", "INTEGER"),
        ("classes", "semester", "INTEGER"),
        ("classes", "status", "TEXT DEFAULT 'ACTIVE'"),
        ("attendance", "class_year", "TEXT"),
        ("attendance", "division", "TEXT"),
        ("attendance", "branch", "TEXT"),
        ("attendance", "subject", "TEXT"),
        ("attendance", "lecture_id", "INTEGER"),
        ("attendance", "attendance_date", "DATE"),
        ("attendance", "enrollment_id", "INTEGER"),
        ("attendance", "academic_session_id", "INTEGER"),
        ("attendance", "program_id", "INTEGER"),
        ("attendance", "year_of_study", "INTEGER"),
        ("attendance", "semester", "INTEGER"),
        ("lectures", "class_id", "INTEGER"),
        ("lectures", "academic_session_id", "INTEGER"),
        ("lectures", "program_id", "INTEGER"),
        ("lectures", "academic_calendar_event_id", "INTEGER"),
        ("lectures", "timetable_entry_id", "INTEGER"),
        ("class_batches", "class_id", "INTEGER"),
        ("class_batches", "exam_session_id", "INTEGER"),
        ("class_batches", "lecture_id", "INTEGER"),
        ("class_batches", "submitted_by", "TEXT"),
        ("class_batches", "submitted_at", "TIMESTAMP"),
        ("person_embeddings", "struct_vec", "BYTEA"),
        ("person_embeddings", "landmarks_3d", "TEXT"),
        ("person_embeddings", "model_version", "TEXT DEFAULT 'faceplugin-onnx-v1'"),
        ("person_embeddings", "quality_score", "REAL"),
        ("person_embeddings", "source", "TEXT DEFAULT 'registration'"),
        ("person_embeddings", "status", "TEXT DEFAULT 'trusted'"),
        ("person_embeddings", "confirmed_by", "TEXT"),
        ("person_embeddings", "confirmed_at", "TIMESTAMP"),
        ("leave_staff", "navbar_items", "TEXT"),
        ("leave_staff", "email", "TEXT"),
        ("leave_requests", "is_cancellation", "INTEGER DEFAULT 0"),
        ("leave_requests", "cancellation_reason", "TEXT"),
        ("leave_requests", "cancellation_status", "TEXT"),
        ("vendor_whatsapp_settings", "lecture_parent_alerts", "INTEGER DEFAULT 0"),
        ("vendor_whatsapp_settings", "lecture_parent_statuses", "TEXT DEFAULT '[\"present\", \"absent\"]'"),
        ("vendor_whatsapp_settings", "lecture_parent_template", "TEXT"),
        ("academic_promotion_batches", "cancellation_reason", "TEXT"),
        ("academic_timetable_entries", "practical_id", "INTEGER"),
    ]
    
    for table, col, col_type in cols:
        if is_pg:
            run_migration(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {col_type}", f"Add {col} to {table}")
        else:
            run_migration(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}", f"Add {col} to {table}")

    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_class_batches_class ON class_batches(vendor_id, class_id, status)",
        "Index exact academic class batches",
    )
    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_class_batches_exam ON class_batches(vendor_id, exam_session_id, status)",
        "Index examination-room batches",
    )
    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_exam_sessions_schedule ON academic_exam_sessions(vendor_id, exam_date, start_time, end_time, status)",
        "Index examination-room schedules",
    )
    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_exam_sessions_invigilator ON academic_exam_sessions(vendor_id, invigilator_username, exam_date, status)",
        "CREATE INDEX IF NOT EXISTS idx_exam_invigilators_faculty ON academic_exam_invigilators(vendor_id, faculty_username, exam_session_id)",
        "Index examination-room invigilators",
    )
    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_exam_candidates_room ON academic_exam_candidates(vendor_id, exam_session_id, is_active, person_id)",
        "Index examination-room candidates",
    )
    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_exam_candidates_conflict ON academic_exam_candidates(vendor_id, person_id, exam_session_id)",
        "Index examination candidate conflicts",
    )

    try:
        cur.execute("UPDATE faces SET student_status = 'active' WHERE student_status IS NULL")
        cur.execute("UPDATE faces SET login_enabled = 1 WHERE login_enabled IS NULL")
        cur.execute("UPDATE faces SET hostel_status = 'resident' WHERE hostel_status IS NULL AND vendor_id IN (SELECT id FROM vendors WHERE vertical = 'hostel')")
        cur.execute("UPDATE faces SET hostel_status = 'not_applicable' WHERE hostel_status IS NULL")
    except Exception:
        pass

    baseline_utc = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    run_migration(
        """INSERT INTO attendance_action_mode_history
           (vendor_id, mode, effective_from_utc, changed_by, created_at)
           SELECT v.id,
                  CASE WHEN LOWER(COALESCE(v.attendance_action_mode, 'automatic')) = 'manual'
                       THEN 'manual' ELSE 'automatic' END,
                  %s, 'schema_migration', %s
           FROM vendors v
           WHERE NOT EXISTS (
               SELECT 1 FROM attendance_action_mode_history h WHERE h.vendor_id = v.id
           )""",
        "Seed attendance action mode history",
        (baseline_utc, baseline_utc),
    )

    run_migration(
        "CREATE INDEX IF NOT EXISTS idx_person_embeddings_gallery "
        "ON person_embeddings(vendor_id, status, model_version, person_id)",
        "Index trusted embedding gallery",
    )

    # 1b. PostgreSQL specific unique constraints
    if is_pg:
        # First clean up duplicates to avoid migration failure
        run_migration("DELETE FROM student_parents a USING student_parents b WHERE a.id < b.id AND a.person_id = b.person_id AND a.parent_id = b.parent_id", "Cleanup student_parents duplicates")
        # Try to add unique constraint (will fail if already exists, but run_migration handles that)
        run_migration("ALTER TABLE student_parents ADD CONSTRAINT student_parents_unique_person_parent UNIQUE (person_id, parent_id)", "Add unique constraint to student_parents")

    # 2. Data Migrations
    if is_pg:
        # Link student logins
        run_migration("""
            UPDATE system_users 
            SET person_id = f.id
            FROM faces f
            WHERE system_users.role = 'user' 
              AND system_users.person_id IS NULL 
              AND (
                f.custom_data::jsonb->>'student_number' = system_users.username OR 
                f.custom_data::jsonb->>'admission_number' = system_users.username OR 
                f.custom_data::jsonb->>'roll_number' = system_users.username
              )
              AND f.vendor_id = system_users.vendor_id
        """, "Link student logins (PG)")
        
    else:
        # Link student logins (SQLite)
        run_migration("""
            UPDATE system_users 
            SET person_id = (
                SELECT f.id FROM faces f 
                WHERE f.vendor_id = system_users.vendor_id 
                  AND (
                    json_extract(f.custom_data, '$.student_number') = system_users.username OR 
                    json_extract(f.custom_data, '$.admission_number') = system_users.username OR 
                    json_extract(f.custom_data, '$.roll_number') = system_users.username
                  )
                LIMIT 1
            )
            WHERE role = 'user' AND person_id IS NULL
        """, "Link student logins (SQLite)")
        
    # 2b. Explicitly classify system_users into kiosk accounts vs employee accounts
    run_migration("UPDATE system_users SET is_kiosk = 0 WHERE person_id IS NOT NULL", "Mark employee users as non-kiosk")
    run_migration("UPDATE system_users SET is_kiosk = 1 WHERE role = 'user' AND (person_id IS NULL OR person_id = 0)", "Mark vendor kiosk users")
    run_migration("""
        UPDATE system_users
        SET login_email = LOWER(TRIM(username))
        WHERE role = 'user'
          AND (is_kiosk = 1 OR person_id IS NULL OR person_id = 0)
          AND username LIKE '%@%'
          AND (login_email IS NULL OR LOWER(TRIM(login_email)) <> LOWER(TRIM(username)))
          AND NOT EXISTS (
              SELECT 1 FROM system_users su2
              WHERE su2.vendor_id = system_users.vendor_id
                AND su2.username <> system_users.username
                AND LOWER(TRIM(su2.login_email)) = LOWER(TRIM(system_users.username))
          )
    """, "Sync login_email with username for kiosk users")

    # Backfill vendors.kiosk_username if empty
    if is_pg:
        run_migration("""
            UPDATE vendors v
            SET kiosk_username = (
                SELECT username FROM system_users 
                WHERE vendor_id = v.id AND role = 'user' AND (is_kiosk = 1 OR person_id IS NULL)
                ORDER BY CASE WHEN is_kiosk = 1 THEN 0 ELSE 1 END, username ASC
                LIMIT 1
            )
            WHERE (v.kiosk_username IS NULL OR v.kiosk_username = '')
        """, "Backfill vendors.kiosk_username (PG)")
    else:
        run_migration("""
            UPDATE vendors
            SET kiosk_username = (
                SELECT username FROM system_users 
                WHERE vendor_id = vendors.id AND role = 'user' AND (is_kiosk = 1 OR person_id IS NULL)
                ORDER BY CASE WHEN is_kiosk = 1 THEN 0 ELSE 1 END, username ASC
                LIMIT 1
            )
            WHERE (kiosk_username IS NULL OR kiosk_username = '')
        """, "Backfill vendors.kiosk_username (SQLite)")

    # 2c. Backfill vendors threshold and cooldown
    if is_pg:
        run_migration("""
            UPDATE vendors v
            SET threshold = COALESCE(
                NULLIF((SELECT value FROM system_settings WHERE key = 'threshold_vendor_' || v.id LIMIT 1), '')::numeric,
                0.60
            )
            WHERE v.threshold IS NULL
        """, "Backfill vendors.threshold (PG)")
        run_migration("""
            UPDATE vendors v
            SET cooldown = COALESCE(
                NULLIF((SELECT value FROM system_settings WHERE key = 'cooldown_vendor_' || v.id LIMIT 1), '')::integer,
                30
            )
            WHERE v.cooldown IS NULL
        """, "Backfill vendors.cooldown (PG)")
    else:
        run_migration("""
            UPDATE vendors
            SET threshold = COALESCE(
                CAST(NULLIF((SELECT value FROM system_settings WHERE key = 'threshold_vendor_' || vendors.id LIMIT 1), '') AS REAL),
                0.60
            )
            WHERE threshold IS NULL
        """, "Backfill vendors.threshold (SQLite)")
        run_migration("""
            UPDATE vendors
            SET cooldown = COALESCE(
                CAST(NULLIF((SELECT value FROM system_settings WHERE key = 'cooldown_vendor_' || vendors.id LIMIT 1), '') AS INTEGER),
                30
            )
            WHERE cooldown IS NULL
        """, "Backfill vendors.cooldown (SQLite)")

    # 3. Preserve the legacy default/custom marker, then scrub recoverable passwords.
    run_migration("""
        UPDATE system_users SET has_set_password = 1 
        WHERE role = 'user' AND password != password_plain AND password_plain IS NOT NULL
    """, "Initialize has_set_password")
    run_migration("UPDATE system_users SET password_plain = NULL WHERE password_plain IS NOT NULL", "Remove legacy plaintext passwords")

    # Recover the employee registration timestamp for records created before the
    # column existed. Face enrollment is the closest exact source; attendance is
    # the next reliable lower-bound, and the migration time is the final fallback.
    run_migration("""
        UPDATE faces f
           SET registered_at = COALESCE(
               (SELECT MIN(pe.created_at) FROM person_embeddings pe
                 WHERE pe.person_id = f.id AND pe.vendor_id = f.vendor_id),
               (SELECT MIN(a.timestamp) FROM attendance a
                 WHERE a.person_id = f.id AND a.vendor_id = f.vendor_id),
               CURRENT_TIMESTAMP
           )
         WHERE f.registered_at IS NULL
    """, "Backfill employee registration timestamps")
    run_migration("""
        UPDATE faces f
           SET registered_at = esv.effective_to::timestamp
          FROM employee_salary_versions esv
         WHERE esv.person_id = f.id AND esv.vendor_id = f.vendor_id
           AND esv.version_number = 1 AND esv.effective_to IS NOT NULL
           AND DATE(f.registered_at) > esv.effective_to
    """, "Bound recovered registration dates to first salary change")
    run_migration("ALTER TABLE faces ALTER COLUMN registered_at SET DEFAULT CURRENT_TIMESTAMP",
                  "Default employee registration timestamp")

    # Seed the immutable salary ledger from the employee registration date.
    run_migration("""
        INSERT INTO employee_salary_versions (
            vendor_id, person_id, version_number, effective_from, effective_to,
            daily_wage, basic_salary, hra, conveyance, special_allowance,
            pf_enabled, esi_enabled, gratuity_enabled, professional_tax,
            late_allowance_days, late_deduction_amount, changed_by, change_reason
        )
        SELECT
            f.vendor_id, f.id, 1, COALESCE(DATE(f.registered_at), CURRENT_DATE), NULL,
            COALESCE(f.daily_wage, 0), COALESCE(f.basic_salary, 0),
            COALESCE(f.hra, 0), COALESCE(f.conveyance, 0),
            COALESCE(f.special_allowance, 0), COALESCE(f.pf_enabled, 0),
            COALESCE(f.esi_enabled, 0), COALESCE(f.gratuity_enabled, 0),
            COALESCE(f.professional_tax, 0), f.late_allowance_days,
            f.late_deduction_amount, 'system-registration', 'Initial salary'
        FROM faces f
        WHERE f.vendor_id IS NOT NULL
        ON CONFLICT (vendor_id, person_id, version_number) DO NOTHING
    """, "Backfill employee salary versions")
    run_migration("""
        UPDATE employee_salary_versions esv
           SET effective_from = COALESCE(DATE(f.registered_at), CURRENT_DATE),
               change_reason = 'Initial salary'
          FROM faces f
         WHERE esv.person_id = f.id AND esv.vendor_id = f.vendor_id
           AND esv.version_number = 1
    """, "Correct initial salary effective dates")

    if is_pg:
        run_migration("""
            CREATE OR REPLACE FUNCTION create_initial_employee_salary_version()
            RETURNS TRIGGER AS $$
            BEGIN
                IF NEW.vendor_id IS NOT NULL THEN
                  INSERT INTO employee_salary_versions (
                    vendor_id, person_id, version_number, effective_from, effective_to,
                    daily_wage, basic_salary, hra, conveyance, special_allowance,
                    pf_enabled, esi_enabled, gratuity_enabled, professional_tax,
                    late_allowance_days, late_deduction_amount, changed_by, change_reason
                ) VALUES (
                    NEW.vendor_id, NEW.id, 1,
                    COALESCE(DATE(NEW.registered_at), CURRENT_DATE), NULL,
                    COALESCE(NEW.daily_wage, 0), COALESCE(NEW.basic_salary, 0),
                    COALESCE(NEW.hra, 0), COALESCE(NEW.conveyance, 0),
                    COALESCE(NEW.special_allowance, 0), COALESCE(NEW.pf_enabled, 0),
                    COALESCE(NEW.esi_enabled, 0), COALESCE(NEW.gratuity_enabled, 0),
                    COALESCE(NEW.professional_tax, 0), NEW.late_allowance_days,
                    NEW.late_deduction_amount, 'system-registration', 'Initial salary'
                  ) ON CONFLICT (vendor_id, person_id, version_number) DO NOTHING;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """, "Create initial salary trigger function")
        run_migration("DROP TRIGGER IF EXISTS trg_faces_initial_salary ON faces",
                      "Refresh initial salary trigger")
        run_migration("""
            CREATE TRIGGER trg_faces_initial_salary
            AFTER INSERT ON faces
            FOR EACH ROW EXECUTE FUNCTION create_initial_employee_salary_version()
        """, "Create initial salary trigger")

    # 4. Ensure ON DELETE CASCADE on foreign keys so vendor and batch deletions cascade cleanly
    if is_pg:
        try:
            cur.execute("""
                SELECT
                    tc.table_name,
                    kcu.column_name,
                    tc.constraint_name,
                    ccu.table_name AS foreign_table_name,
                    ccu.column_name AS foreign_column_name,
                    rc.delete_rule
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.key_column_usage AS kcu
                    ON tc.constraint_name = kcu.constraint_name
                    AND tc.table_schema = kcu.table_schema
                JOIN information_schema.constraint_column_usage AS ccu
                    ON ccu.constraint_name = tc.constraint_name
                    AND ccu.table_schema = tc.table_schema
                JOIN information_schema.referential_constraints AS rc
                    ON tc.constraint_name = rc.constraint_name
                    AND tc.table_schema = rc.constraint_schema
                WHERE tc.constraint_type = 'FOREIGN KEY'
                    AND tc.table_schema = 'public'
                    AND (
                        ccu.table_name = 'vendors'
                        OR ccu.table_name IN (
                            'class_batches', 'registration_batches', 'lectures',
                            'faces', 'parent_users', 'automated_report_schedules',
                            'xchat_conversations', 'advances'
                        )
                    )
                    AND rc.delete_rule != 'CASCADE';
            """)
            non_cascade_fks = cur.fetchall()
            for row in non_cascade_fks:
                tbl = row['table_name'] if isinstance(row, dict) else row[0]
                col = row['column_name'] if isinstance(row, dict) else row[1]
                cname = row['constraint_name'] if isinstance(row, dict) else row[2]
                ftbl = row['foreign_table_name'] if isinstance(row, dict) else row[3]
                fcol = row['foreign_column_name'] if isinstance(row, dict) else row[4]
                try:
                    cur.execute(f'ALTER TABLE "{tbl}" DROP CONSTRAINT IF EXISTS "{cname}"')
                    cur.execute(f'ALTER TABLE "{tbl}" ADD CONSTRAINT "{cname}" FOREIGN KEY ("{col}") REFERENCES "{ftbl}"("{fcol}") ON DELETE CASCADE')
                    conn.commit()
                    logger.info(f"Updated FK constraint {cname} on {tbl}({col}) -> {ftbl}({fcol}) to ON DELETE CASCADE")
                except Exception as fk_err:
                    conn.rollback()
                    logger.warning(f"Could not update FK {cname} on {tbl}: {fk_err}")
        except Exception as e:
            logger.warning(f"Error checking FK cascade rules: {e}")
            if getattr(conn, "_is_pg", False): conn.rollback()

    conn.commit()
    cur.close()
    try:
        from services.leave_workflow_service import backfill_legacy_requests
        migrated = backfill_legacy_requests(conn)
        if migrated:
            logger.info("Snapshotted %s legacy leave approval workflows", migrated)
    except Exception as exc:
        logger.warning("Could not backfill legacy leave workflows: %s", exc)

def init_sqlite_schema(conn):
    cur = conn.cursor()
    # Simplified SQLite versions (using INTEGER PRIMARY KEY AUTOINCREMENT)
    queries = [
        "CREATE TABLE IF NOT EXISTS vendors (id INTEGER PRIMARY KEY AUTOINCREMENT, company_name TEXT NOT NULL, email TEXT, phone TEXT, address TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, status TEXT DEFAULT 'active', registration_config TEXT, contact_person TEXT, web_login_enabled INTEGER DEFAULT 1, web_auth_mode TEXT NOT NULL DEFAULT 'both', frontend_bundle_id TEXT, backend_service_id TEXT, vertical TEXT, attendance_type TEXT DEFAULT 'total_time', attendance_action_mode TEXT DEFAULT 'automatic', tuition_attendance_mode TEXT DEFAULT 'lecture_wise', retention_days INTEGER DEFAULT 90, num_rectors INTEGER DEFAULT 0, num_hods INTEGER DEFAULT 0, departments TEXT, max_faces_per_frame INTEGER DEFAULT 5)",
        "CREATE TABLE IF NOT EXISTS attendance_action_mode_history (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, mode TEXT NOT NULL, effective_from_utc DATETIME NOT NULL, changed_by TEXT NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_evening_config_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, enabled INTEGER NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, timezone TEXT NOT NULL, effective_from_utc DATETIME NOT NULL, changed_by TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_evening_config_lookup ON hostel_evening_config_versions (vendor_id, effective_from_utc, id)",
        "CREATE TABLE IF NOT EXISTS hostel_evening_verifications (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, config_id INTEGER NOT NULL, round_date TEXT NOT NULL, verified_at_utc DATETIME NOT NULL, received_at_utc DATETIME NOT NULL, device_id TEXT, source_event_id TEXT NOT NULL, UNIQUE (vendor_id, person_id, round_date), UNIQUE (vendor_id, source_event_id))",
        "CREATE INDEX IF NOT EXISTS idx_evening_round ON hostel_evening_verifications (vendor_id, round_date)",
        "CREATE TABLE IF NOT EXISTS companies (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, name TEXT, working_hours REAL, shifts TEXT, draft_timetable TEXT, live_timetable TEXT, last_modified_by TEXT, last_modified_at DATETIME, published_by TEXT, published_at DATETIME)",
        "CREATE TABLE IF NOT EXISTS faces (id INTEGER PRIMARY KEY AUTOINCREMENT, local_uid TEXT, name TEXT, templates TEXT, face_image TEXT, department TEXT, designation TEXT, phone TEXT, shift TEXT, daily_wage REAL DEFAULT 0, basic_salary REAL DEFAULT 0, hra REAL DEFAULT 0, conveyance REAL DEFAULT 0, special_allowance REAL DEFAULT 0, pf_enabled INTEGER DEFAULT 0, esi_enabled INTEGER DEFAULT 0, gratuity_enabled INTEGER DEFAULT 0, professional_tax REAL DEFAULT 0, late_allowance_days INTEGER, late_deduction_amount REAL DEFAULT 0, vendor_id INTEGER, custom_data TEXT, display_id INTEGER, joining_date DATE, registered_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS employee_salary_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, version_number INTEGER NOT NULL, effective_from DATE NOT NULL, effective_to DATE, daily_wage NUMERIC NOT NULL DEFAULT 0, basic_salary NUMERIC NOT NULL DEFAULT 0, hra NUMERIC NOT NULL DEFAULT 0, conveyance NUMERIC NOT NULL DEFAULT 0, special_allowance NUMERIC NOT NULL DEFAULT 0, pf_enabled INTEGER NOT NULL DEFAULT 0, esi_enabled INTEGER NOT NULL DEFAULT 0, gratuity_enabled INTEGER NOT NULL DEFAULT 0, professional_tax NUMERIC NOT NULL DEFAULT 0, late_allowance_days INTEGER, late_deduction_amount NUMERIC, changed_by TEXT NOT NULL, change_reason TEXT NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, person_id, version_number))",
        "CREATE TABLE IF NOT EXISTS salary_reauth_tokens (token_hash TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, purpose TEXT NOT NULL, expires_at DATETIME NOT NULL, used_at DATETIME, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS payroll_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, period_start DATE NOT NULL, period_end DATE NOT NULL, status TEXT NOT NULL DEFAULT 'FINALIZED', finalized_by TEXT NOT NULL, finalized_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, settings_json TEXT NOT NULL DEFAULT '{}', created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, period_start, period_end, status))",
        "CREATE TABLE IF NOT EXISTS payroll_line_items (id INTEGER PRIMARY KEY AUTOINCREMENT, payroll_run_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, salary_version_ids TEXT NOT NULL DEFAULT '[]', total_hours NUMERIC NOT NULL DEFAULT 0, regular_hours NUMERIC NOT NULL DEFAULT 0, overtime_hours NUMERIC NOT NULL DEFAULT 0, gross_pay NUMERIC NOT NULL DEFAULT 0, deductions NUMERIC NOT NULL DEFAULT 0, net_payout NUMERIC NOT NULL DEFAULT 0, calculation_json TEXT NOT NULL DEFAULT '{}', created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(payroll_run_id, person_id))",
        "CREATE TABLE IF NOT EXISTS advances (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, person_id INTEGER, amount REAL, amount_cash REAL DEFAULT 0, amount_online REAL DEFAULT 0, date DATE, status TEXT DEFAULT 'pending', approved_by TEXT, approved_at DATETIME, rejection_reason TEXT, deduction_month TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS advance_revisions (id INTEGER PRIMARY KEY AUTOINCREMENT, advance_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, old_amount REAL, new_amount REAL, old_amount_cash REAL, new_amount_cash REAL, old_amount_online REAL, new_amount_online REAL, old_date DATE, new_date DATE, old_deduction_month TEXT, new_deduction_month TEXT, edited_by TEXT, edited_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, timestamp DATETIME, status TEXT, captured_image TEXT, activity TEXT, is_late INTEGER DEFAULT 0, device_id TEXT, vendor_id INTEGER, person_id INTEGER, attendance_date DATE, class_year TEXT, division TEXT, branch TEXT, subject TEXT, lecture_id INTEGER)",
        "CREATE TABLE IF NOT EXISTS attendance_events (id TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, legacy_attendance_id INTEGER, event_type TEXT NOT NULL, event_time_utc DATETIME NOT NULL, event_timezone TEXT NOT NULL, received_at_utc DATETIME NOT NULL, source TEXT NOT NULL, source_event_id TEXT NOT NULL, device_id TEXT, location_id INTEGER, activity_code TEXT, verification_method TEXT, verification_score REAL, captured_image_reference TEXT, payload_metadata TEXT DEFAULT '{}', ingestion_status TEXT NOT NULL DEFAULT 'ACCEPTED', created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, source, source_event_id))",
        "CREATE TABLE IF NOT EXISTS locations (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, location_type TEXT NOT NULL DEFAULT 'OFFICE', timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', address TEXT, geofence_lat REAL, geofence_lng REAL, geofence_radius_m REAL, is_active INTEGER NOT NULL DEFAULT 1, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS organization_units (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, parent_id INTEGER, location_id INTEGER, code TEXT NOT NULL, name TEXT NOT NULL, unit_type TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS person_organization_assignments (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, organization_unit_id INTEGER NOT NULL, effective_from DATE NOT NULL, effective_to DATE, is_primary INTEGER NOT NULL DEFAULT 1, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS shifts (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS shift_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, shift_id INTEGER NOT NULL, version_number INTEGER NOT NULL, effective_from DATE NOT NULL, effective_to DATE, start_time TEXT NOT NULL, end_time TEXT NOT NULL, timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', operational_day_offset INTEGER NOT NULL DEFAULT 0, grace_minutes INTEGER NOT NULL DEFAULT 0, is_cross_midnight INTEGER NOT NULL DEFAULT 0, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(shift_id, version_number))",
        "CREATE TABLE IF NOT EXISTS shift_segments (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, shift_version_id INTEGER NOT NULL, segment_type TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, is_paid INTEGER NOT NULL DEFAULT 1, sequence INTEGER NOT NULL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS shift_assignments (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, shift_id INTEGER NOT NULL, scope_type TEXT NOT NULL, person_id INTEGER, organization_unit_id INTEGER, location_id INTEGER, group_key TEXT, effective_from DATE NOT NULL, effective_to DATE, priority INTEGER NOT NULL DEFAULT 0, assignment_source TEXT NOT NULL DEFAULT 'MANUAL', created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS holiday_calendars (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, location_id INTEGER, name TEXT NOT NULL, timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', is_active INTEGER NOT NULL DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS holidays (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, calendar_id INTEGER NOT NULL, holiday_date DATE NOT NULL, name TEXT NOT NULL, is_paid INTEGER NOT NULL DEFAULT 1, UNIQUE(calendar_id, holiday_date))",
        "CREATE TABLE IF NOT EXISTS weekly_off_patterns (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, name TEXT NOT NULL, weekdays TEXT NOT NULL DEFAULT '[]', effective_from DATE NOT NULL, effective_to DATE, location_id INTEGER, organization_unit_id INTEGER)",
        "CREATE TABLE IF NOT EXISTS system_users (username TEXT PRIMARY KEY, login_email TEXT, password TEXT, password_plain TEXT, role TEXT, vendor_id INTEGER, person_id INTEGER, contact_phone TEXT, has_set_password INTEGER DEFAULT 0, force_password_change INTEGER DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS external_auth_identities (id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, provider_subject TEXT NOT NULL, username TEXT NOT NULL, vendor_id INTEGER, email TEXT NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(provider, provider_subject), UNIQUE(provider, username))",
        "CREATE TABLE IF NOT EXISTS subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER UNIQUE, plan_type TEXT, start_date DATETIME, end_date DATETIME, status TEXT DEFAULT 'active', max_users INTEGER, max_employees INTEGER, max_staff_users INTEGER, max_active_students INTEGER, max_face_profiles INTEGER, cost_per_user REAL, setup_fee REAL, setup_fee_paid INTEGER, features TEXT, max_mobile_devices INTEGER DEFAULT 1, cost_per_employee REAL DEFAULT 0, grace_period_days INTEGER DEFAULT 0, max_web_sessions INTEGER DEFAULT 1, xchat_billing_mode TEXT DEFAULT 'payg', xchat_token_limit INTEGER DEFAULT 0, xchat_tokens_used INTEGER DEFAULT 0, xchat_input_tokens INTEGER DEFAULT 0, xchat_output_tokens INTEGER DEFAULT 0, xchat_tokens_billed INTEGER DEFAULT 0, xchat_price_per_1k_tokens REAL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS vendor_devices (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, device_id TEXT, device_name TEXT, registered_at DATETIME DEFAULT CURRENT_TIMESTAMP, last_login_at DATETIME, last_active_at DATETIME, battery_level REAL, geofence_lat REAL, geofence_lng REAL, geofence_radius REAL DEFAULT 0, last_lat REAL, last_lng REAL, UNIQUE(vendor_id, device_id))",
        "CREATE TABLE IF NOT EXISTS app_update_device_status (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, device_id TEXT NOT NULL, release_id INTEGER, target_version_code INTEGER NOT NULL, installed_version_code INTEGER, installed_version_name TEXT, status TEXT NOT NULL, progress INTEGER, error_code TEXT, error_message TEXT, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, device_id, target_version_code))",
        "CREATE TABLE IF NOT EXISTS vendor_device_slots (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, slot_name TEXT, assigned_device_id TEXT, assigned_at DATETIME, UNIQUE(vendor_id, slot_name))",
        "CREATE TABLE IF NOT EXISTS active_sessions (token TEXT PRIMARY KEY, username TEXT, vendor_id INTEGER, device_id TEXT, platform TEXT, last_active DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS login_email_challenges (id TEXT PRIMARY KEY, username TEXT NOT NULL, vendor_id INTEGER, device_id TEXT NOT NULL, code_hash TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, expires_at DATETIME NOT NULL, consumed_at DATETIME, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_sync_changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, operation TEXT NOT NULL, changed_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE INDEX IF NOT EXISTS idx_face_sync_changes_vendor_seq ON face_sync_changes(vendor_id, seq)",
        "CREATE INDEX IF NOT EXISTS idx_face_sync_changes_vendor_person_seq ON face_sync_changes(vendor_id, person_id, seq)",
        "CREATE TRIGGER IF NOT EXISTS trg_faces_sync_insert AFTER INSERT ON faces BEGIN INSERT INTO face_sync_changes(vendor_id, person_id, operation) VALUES (NEW.vendor_id, NEW.id, 'INSERT'); END",
        "CREATE TRIGGER IF NOT EXISTS trg_faces_sync_update AFTER UPDATE ON faces BEGIN INSERT INTO face_sync_changes(vendor_id, person_id, operation) VALUES (NEW.vendor_id, NEW.id, 'UPDATE'); END",
        "CREATE TRIGGER IF NOT EXISTS trg_faces_sync_delete AFTER DELETE ON faces BEGIN INSERT INTO face_sync_changes(vendor_id, person_id, operation) VALUES (OLD.vendor_id, OLD.id, 'DELETE'); END",
        "CREATE TABLE IF NOT EXISTS invoices (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, amount REAL, status TEXT DEFAULT 'generated', due_date DATE, generated_at DATETIME DEFAULT CURRENT_TIMESTAMP, paid_at DATETIME, invoice_date DATE, details TEXT)",
        "CREATE TABLE IF NOT EXISTS invoice_profiles (vendor_id INTEGER PRIMARY KEY, template_json TEXT NOT NULL, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS invoice_periods (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, name TEXT NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, name, start_date, end_date))",
        "CREATE TABLE IF NOT EXISTS invoice_sequences (financial_year TEXT PRIMARY KEY, last_value INTEGER NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_invoice_periods_vendor ON invoice_periods(vendor_id)",
        "CREATE TABLE IF NOT EXISTS audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_username TEXT, actor_role TEXT, target_vendor_id INTEGER, action TEXT, module TEXT, status TEXT NOT NULL DEFAULT 'success', details TEXT, before_values TEXT, after_values TEXT, previous_hash TEXT, event_hash TEXT, ip TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS notification_read_receipts (scope_vendor_id INTEGER NOT NULL DEFAULT 0, principal_key TEXT NOT NULL, notification_key TEXT NOT NULL, read_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(scope_vendor_id, principal_key, notification_key))",
        "CREATE INDEX IF NOT EXISTS idx_notification_receipts_principal ON notification_read_receipts(scope_vendor_id, principal_key, read_at)",
        "CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS parent_users (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, username TEXT UNIQUE, password TEXT, contact_email TEXT, contact_phone TEXT, student_number TEXT, selected_person_id INTEGER, preferred_language TEXT NOT NULL DEFAULT 'en', device_id TEXT, fcm_token TEXT, session_version INTEGER DEFAULT 1, face_image TEXT, face_template TEXT, face_server_template TEXT, face_server_model_version TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_face_challenges (challenge_hash TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, parent_id INTEGER NOT NULL, purpose TEXT NOT NULL, leave_request_id INTEGER, action TEXT NOT NULL, expires_at DATETIME NOT NULL, used_at DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_whatsapp_otp_challenges (id TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, student_number TEXT NOT NULL, mobile_number TEXT NOT NULL, device_id TEXT NOT NULL, code_hash TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, expires_at DATETIME NOT NULL, consumed_at DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_face_registration_requests (request_hash TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, parent_id INTEGER NOT NULL, challenge_hash TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', response_json TEXT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS parent_security_events (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, parent_id INTEGER NOT NULL, leave_request_id INTEGER, event_type TEXT NOT NULL, session_version INTEGER NOT NULL, client_ip TEXT, user_agent TEXT, similarity REAL, details TEXT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS leave_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, student_id INTEGER, leave_type TEXT, reason TEXT, start_date DATE, end_date DATE, start_time TEXT, end_time TEXT, parent_status TEXT DEFAULT 'pending', rector_status TEXT DEFAULT 'pending', hod_status TEXT DEFAULT 'pending', final_status TEXT DEFAULT 'pending', is_cancellation INTEGER DEFAULT 0, cancellation_reason TEXT, cancellation_status TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS student_parents (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, person_id INTEGER, parent_id INTEGER, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(person_id, parent_id))",
        "CREATE TABLE IF NOT EXISTS parent_tokens (token TEXT PRIMARY KEY, vendor_id INTEGER, student_number TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS vendor_device_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, device_id TEXT, fcm_token TEXT NOT NULL, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, fcm_token))",
        "CREATE INDEX IF NOT EXISTS idx_vendor_device_tokens_vendor ON vendor_device_tokens(vendor_id)",
        "CREATE TABLE IF NOT EXISTS person_embeddings (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, person_id INTEGER, class_year TEXT, division TEXT, branch TEXT, vec BLOB, dim INTEGER, struct_vec BLOB, landmarks_3d TEXT, model_version TEXT DEFAULT 'adaface-ir101-webface12m-v1', quality_score REAL, source TEXT DEFAULT 'registration', status TEXT DEFAULT 'trusted', confirmed_by TEXT, confirmed_at DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_training_samples (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, embedding_id INTEGER UNIQUE, person_id INTEGER NOT NULL, original_person_id INTEGER, source_group_id TEXT NOT NULL, source TEXT NOT NULL, image_reference TEXT, augmentation_manifest TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'trusted', correction_reason TEXT, created_by TEXT, confirmed_by TEXT, corrected_by TEXT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS face_visualization_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'queued', source_sha256 TEXT, artifact_manifest TEXT NOT NULL DEFAULT '{}', requested_by TEXT, task_id TEXT, error_message TEXT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, completed_at DATETIME, UNIQUE(vendor_id, person_id))",
        "CREATE TABLE IF NOT EXISTS class_batches (id TEXT PRIMARY KEY, vendor_id INTEGER, class_id INTEGER, exam_session_id INTEGER, lecture_id INTEGER, class_year TEXT, division TEXT, branch TEXT, status TEXT DEFAULT 'active', submitted_by TEXT, submitted_at DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS class_batch_items (id TEXT PRIMARY KEY, batch_id TEXT, seq INTEGER, image_b64 TEXT, annotated_b64 TEXT, faces_json TEXT, status TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS leave_staff (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, name TEXT, email TEXT, role TEXT, pin TEXT, department TEXT, navbar_items TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS leave_workflows (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, version))",
        "CREATE TABLE IF NOT EXISTS leave_workflow_stages (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id INTEGER NOT NULL, stage_key TEXT NOT NULL, display_name TEXT NOT NULL, actor_type TEXT NOT NULL, role_key TEXT, sequence INTEGER NOT NULL, department_scoped INTEGER NOT NULL DEFAULT 0, auth_method TEXT NOT NULL DEFAULT 'staff_session', UNIQUE(workflow_id, sequence), UNIQUE(workflow_id, stage_key))",
        "CREATE TABLE IF NOT EXISTS leave_request_stages (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, workflow_id INTEGER, workflow_version INTEGER NOT NULL, stage_key TEXT NOT NULL, display_name TEXT NOT NULL, actor_type TEXT NOT NULL, role_key TEXT, sequence INTEGER NOT NULL, department_scoped INTEGER NOT NULL DEFAULT 0, auth_method TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', actor_id TEXT, actor_name TEXT, decided_at DATETIME, decision_metadata TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(request_id, sequence))",
        "CREATE INDEX IF NOT EXISTS idx_leave_workflows_vendor_active ON leave_workflows(vendor_id, is_active, version)",
        "CREATE INDEX IF NOT EXISTS idx_leave_request_stages_queue ON leave_request_stages(vendor_id, status, actor_type, role_key, sequence)",
        "CREATE TABLE IF NOT EXISTS archive_objects (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, table_name TEXT, row_json TEXT, archived_at DATETIME DEFAULT CURRENT_TIMESTAMP, restored_at DATETIME)",
        "CREATE TABLE IF NOT EXISTS bulk_attendance_config (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER UNIQUE, fields TEXT DEFAULT '[]', updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS lectures (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, subject TEXT NOT NULL, class_year TEXT, division TEXT, branch TEXT, lecture_date DATE, start_time TEXT, teacher TEXT, practical_id INTEGER, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS lecture_attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, lecture_id INTEGER, person_id INTEGER, status TEXT DEFAULT 'present', marked_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(lecture_id, person_id))",
        "CREATE TABLE IF NOT EXISTS classes (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, class_year TEXT, division TEXT, branch TEXT, label TEXT, mapped_subjects TEXT, academic_session_id INTEGER, program_id INTEGER, year_of_study INTEGER, semester INTEGER, status TEXT DEFAULT 'ACTIVE', created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, status TEXT NOT NULL DEFAULT 'PLANNED', created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS academic_programs (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, department_code TEXT, duration_years INTEGER NOT NULL, structure TEXT NOT NULL DEFAULT 'SEMESTER', semesters_per_year INTEGER NOT NULL DEFAULT 2, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))",
        "CREATE TABLE IF NOT EXISTS academic_admin_scopes (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, academic_session_id INTEGER NOT NULL, program_id INTEGER, year_of_study INTEGER NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, username, academic_session_id, program_id, year_of_study))",
        "CREATE TABLE IF NOT EXISTS academic_branch_admin_scopes (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, username, academic_session_id, program_id))",
        "CREATE TABLE IF NOT EXISTS faculty_academic_assignments (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, faculty_username TEXT NOT NULL, class_id INTEGER NOT NULL, subject_name TEXT NOT NULL, assigned_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, faculty_username, class_id, subject_name))",
        "CREATE TABLE IF NOT EXISTS academic_faculty_scope_assignments (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, faculty_username TEXT NOT NULL, academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, year_of_study INTEGER NOT NULL, semester INTEGER, subject_name TEXT NOT NULL, assigned_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_timetable_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL, faculty_username TEXT NOT NULL, subject_name TEXT NOT NULL, practical_id INTEGER, weekday INTEGER NOT NULL, period_number INTEGER NOT NULL, start_time TEXT, end_time TEXT, room TEXT, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_id, weekday, period_number))",
        "CREATE TABLE IF NOT EXISTS academic_timetable_settings (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL, day_start_time TEXT NOT NULL DEFAULT '07:00', day_end_time TEXT NOT NULL DEFAULT '19:00', teaching_weekdays TEXT NOT NULL DEFAULT '[1,2,3,4,5,6,7]', created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_id))",
        "CREATE TABLE IF NOT EXISTS academic_event_types (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, program_id INTEGER NOT NULL, name TEXT NOT NULL, category TEXT NOT NULL, attendance_mode TEXT NOT NULL, color TEXT, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, program_id, name))",
        "CREATE TABLE IF NOT EXISTS academic_calendar_events (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL, event_type_id INTEGER NOT NULL, event_date DATE NOT NULL, period_number INTEGER, start_time TEXT, end_time TEXT, subject_name TEXT, faculty_username TEXT, title TEXT NOT NULL, room TEXT, notes TEXT, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_institution_holidays (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL, name TEXT NOT NULL, holiday_date DATE NOT NULL, notes TEXT, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, academic_session_id, holiday_date))",
        "CREATE TABLE IF NOT EXISTS academic_subjects (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, year_of_study INTEGER NOT NULL, semester INTEGER, name TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, academic_session_id, program_id, year_of_study, name))",
        "CREATE TABLE IF NOT EXISTS academic_practicals (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL, name TEXT NOT NULL, subject_name TEXT NOT NULL, session_type TEXT NOT NULL, faculty_username TEXT, room TEXT, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_practical_groups (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, practical_id INTEGER NOT NULL, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 1, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, practical_id, name))",
        "CREATE TABLE IF NOT EXISTS academic_practical_group_members (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, practical_id INTEGER NOT NULL, group_id INTEGER NOT NULL, person_id INTEGER NOT NULL, assigned_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, practical_id, person_id))",
        "CREATE TABLE IF NOT EXISTS academic_exam_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL, scope_type TEXT NOT NULL DEFAULT 'BRANCH', exam_name TEXT NOT NULL, paper_code TEXT, paper_name TEXT NOT NULL, exam_date DATE NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, room TEXT NOT NULL, invigilator_username TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_exam_invigilators (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, exam_session_id INTEGER NOT NULL, faculty_username TEXT NOT NULL, is_primary INTEGER NOT NULL DEFAULT 0, assigned_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, faculty_username))",
        "INSERT OR IGNORE INTO academic_exam_invigilators (vendor_id, exam_session_id, faculty_username, is_primary, assigned_by) SELECT vendor_id, id, invigilator_username, 1, created_by FROM academic_exam_sessions",
        "CREATE TABLE IF NOT EXISTS academic_exam_session_classes (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, exam_session_id INTEGER NOT NULL, class_id INTEGER NOT NULL, added_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, class_id))",
        "CREATE TABLE IF NOT EXISTS academic_exam_candidates (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, exam_session_id INTEGER NOT NULL, person_id INTEGER NOT NULL, enrollment_id INTEGER, class_id INTEGER, academic_session_id INTEGER, program_id INTEGER, year_of_study INTEGER, semester INTEGER, division TEXT, roll_number TEXT, source TEXT NOT NULL DEFAULT 'CLASS_ROSTER', is_active INTEGER NOT NULL DEFAULT 1, added_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, person_id))",
        "CREATE TABLE IF NOT EXISTS academic_exam_attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, exam_session_id INTEGER NOT NULL, person_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'absent', marked_at DATETIME, marked_by TEXT, evidence_image TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, exam_session_id, person_id))",
        "CREATE TABLE IF NOT EXISTS student_enrollments (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, class_id INTEGER, year_of_study INTEGER NOT NULL, semester INTEGER, division TEXT NOT NULL, roll_number TEXT, status TEXT NOT NULL DEFAULT 'ACTIVE', effective_from DATE NOT NULL, effective_to DATE, source TEXT NOT NULL DEFAULT 'MANUAL', change_reason TEXT NOT NULL DEFAULT 'Initial enrollment', created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_promotion_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, source_class_id INTEGER NOT NULL, source_session_id INTEGER NOT NULL, target_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, source_year_of_study INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL, submitted_by TEXT, reviewed_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, submitted_at DATETIME, applied_at DATETIME, cancelled_at DATETIME, cancellation_reason TEXT)",
        "CREATE TABLE IF NOT EXISTS academic_promotion_items (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, batch_id INTEGER NOT NULL, person_id INTEGER NOT NULL, source_enrollment_id INTEGER NOT NULL, selected INTEGER NOT NULL DEFAULT 1, action TEXT NOT NULL, reason TEXT, target_division TEXT, target_roll_number TEXT, is_open INTEGER NOT NULL DEFAULT 1, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(batch_id, person_id))",
        "CREATE TABLE IF NOT EXISTS academic_promotion_notification_settings (vendor_id INTEGER PRIMARY KEY, email_enabled INTEGER NOT NULL DEFAULT 1, whatsapp_enabled INTEGER NOT NULL DEFAULT 0, year_submitted_template TEXT NOT NULL, branch_submitted_template TEXT NOT NULL, applied_template TEXT NOT NULL, rejected_template TEXT NOT NULL, updated_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS academic_promotion_notification_deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, batch_id INTEGER NOT NULL, event_type TEXT NOT NULL, recipient_username TEXT NOT NULL, channel TEXT NOT NULL, recipient_address TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, message_id TEXT, error TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, attempted_at DATETIME, sent_at DATETIME, UNIQUE(vendor_id, batch_id, event_type, recipient_username, channel))",
        "CREATE TABLE IF NOT EXISTS student_enrollment_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, enrollment_id INTEGER, action TEXT NOT NULL, previous_data TEXT, new_data TEXT, actor_username TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS registration_batches (id TEXT PRIMARY KEY, vendor_id INTEGER, status TEXT DEFAULT 'active', created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS registration_batch_items (id TEXT PRIMARY KEY, batch_id TEXT, seq INTEGER, image_b64 TEXT, annotated_b64 TEXT, faces_json TEXT, status TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS subject_master (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, class_year TEXT, branch TEXT, subject_name TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_year, branch, subject_name))",
        "CREATE TABLE IF NOT EXISTS class_thresholds (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, class_year TEXT, division TEXT, branch TEXT, threshold REAL, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, class_year, division, branch))",
        "CREATE TABLE IF NOT EXISTS automated_report_schedules (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER UNIQUE NOT NULL, enabled INTEGER DEFAULT 0, recipient_email TEXT, timezone TEXT DEFAULT 'Asia/Kolkata', send_time TEXT DEFAULT '08:00', operational_day_cutoff TEXT DEFAULT '07:00', grace_minutes INTEGER DEFAULT 30, frequencies TEXT DEFAULT '[]', daily_days TEXT DEFAULT '[]', weekly_days TEXT DEFAULT '[]', monthly_mode TEXT DEFAULT 'last_working_day', monthly_day INTEGER, report_types TEXT DEFAULT '[\"attendance_detail\", \"attendance_summary\"]', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS automated_report_deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, schedule_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, frequency TEXT NOT NULL, period_start DATE NOT NULL, period_end DATE NOT NULL, status TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, recipient_email TEXT, message_id TEXT, error TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, sent_at DATETIME, UNIQUE(schedule_id, frequency, period_start, period_end))",
        "CREATE TABLE IF NOT EXISTS report_delivery_jobs (id TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, report_kind TEXT NOT NULL, reference_id TEXT, person_id INTEGER, idempotency_key TEXT NOT NULL UNIQUE, recipient_email TEXT NOT NULL, artifact_key TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, message_id TEXT, error TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, prepared_at DATETIME, sent_at DATETIME)",
        "CREATE TABLE IF NOT EXISTS xchat_conversations (id TEXT PRIMARY KEY, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, title TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS xchat_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, tool_name TEXT, message_metadata TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(conversation_id) REFERENCES xchat_conversations(id) ON DELETE CASCADE)",
        "CREATE TABLE IF NOT EXISTS xchat_token_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, conversation_id TEXT, model TEXT, usage_type TEXT DEFAULT 'chat', input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, total_tokens INTEGER DEFAULT 0, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS vendor_whatsapp_settings (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER UNIQUE NOT NULL, instance_name TEXT, phone_number TEXT, status TEXT DEFAULT 'disconnected', auto_punch_alerts INTEGER DEFAULT 1, auto_leave_alerts INTEGER DEFAULT 1, auto_advance_alerts INTEGER DEFAULT 1, auto_late_alerts INTEGER DEFAULT 0, lecture_parent_alerts INTEGER DEFAULT 0, lecture_parent_statuses TEXT DEFAULT '[\"present\", \"absent\"]', lecture_parent_template TEXT, last_connected_at DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS lecture_whatsapp_deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, lecture_id INTEGER NOT NULL, person_id INTEGER NOT NULL, attendance_status TEXT NOT NULL, recipient_phone TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, message_id TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, attempted_at DATETIME, sent_at DATETIME, UNIQUE(vendor_id, lecture_id, person_id, attendance_status))",
        "CREATE TABLE IF NOT EXISTS exam_whatsapp_deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, exam_session_id INTEGER NOT NULL, person_id INTEGER NOT NULL, attendance_status TEXT NOT NULL, recipient_phone TEXT, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, message_id TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, attempted_at DATETIME, sent_at DATETIME, UNIQUE(vendor_id, exam_session_id, person_id, attendance_status))",
        "CREATE TABLE IF NOT EXISTS hostel_alert_settings (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER UNIQUE NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, owner_phone TEXT, cutoff_time TEXT NOT NULL DEFAULT '19:00', escalation_minutes INTEGER NOT NULL DEFAULT 60, timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', student_template TEXT, parent_template TEXT, owner_summary_enabled INTEGER NOT NULL DEFAULT 1, schedule_revision INTEGER NOT NULL DEFAULT 1, leave_checkout_alert_enabled INTEGER NOT NULL DEFAULT 1, leave_checkout_gender_filter TEXT NOT NULL DEFAULT 'female_only', leave_checkout_template TEXT, leave_return_alert_enabled INTEGER NOT NULL DEFAULT 1, leave_return_template TEXT, leave_checkout_voice_enabled INTEGER NOT NULL DEFAULT 1, leave_checkout_voice_template TEXT NOT NULL DEFAULT 'Safe journey, {student_name}.', leave_return_voice_enabled INTEGER NOT NULL DEFAULT 1, leave_return_voice_template TEXT NOT NULL DEFAULT 'Welcome back, {student_name}.', parent_leave_request_template TEXT, parent_leave_cancellation_template TEXT, parent_leave_approved_template TEXT, leave_approved_recipient TEXT NOT NULL DEFAULT 'both', parent_face_reset_requested_template TEXT, parent_face_reset_approved_template TEXT, parent_face_reset_rejected_template TEXT, parent_face_registration_template TEXT, parent_message_enabled TEXT NOT NULL DEFAULT '{}', parent_message_templates_i18n TEXT NOT NULL DEFAULT '{}', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_alert_deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, alert_date DATE NOT NULL, alert_type TEXT NOT NULL, recipient_phone TEXT, status TEXT NOT NULL DEFAULT 'processing', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, attempted_at DATETIME, sent_at DATETIME, UNIQUE(vendor_id, person_id, alert_date, alert_type))",
        "CREATE TABLE IF NOT EXISTS hostel_buildings (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, name TEXT NOT NULL, code TEXT, sort_order INTEGER NOT NULL DEFAULT 0, eligibility_rules TEXT NOT NULL DEFAULT '{}', assigned_branches TEXT NOT NULL DEFAULT '[]', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, name))",
        "CREATE TABLE IF NOT EXISTS hostel_floors (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, building_id INTEGER NOT NULL, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0, eligibility_rules TEXT NOT NULL DEFAULT '{}', assigned_branches TEXT NOT NULL DEFAULT '[]', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(building_id, name))",
        "CREATE TABLE IF NOT EXISTS hostel_rooms (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, floor_id INTEGER NOT NULL, room_number TEXT NOT NULL, room_type TEXT NOT NULL DEFAULT 'Standard', position_index INTEGER NOT NULL DEFAULT 0, eligibility_rules TEXT NOT NULL DEFAULT '{}', assigned_branches TEXT NOT NULL DEFAULT '[]', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(floor_id, room_number))",
        "CREATE TABLE IF NOT EXISTS hostel_beds (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, room_id INTEGER NOT NULL, bed_label TEXT NOT NULL, position_index INTEGER NOT NULL DEFAULT 0, availability_status TEXT NOT NULL DEFAULT 'available', unavailable_reason TEXT, unavailable_note TEXT, unavailable_from DATE, expected_reopening_date DATE, reservation_expires_at DATETIME, reserved_for_person_id INTEGER, reservation_note TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(room_id, bed_label))",
        "CREATE TABLE IF NOT EXISTS hostel_allocations (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, bed_id INTEGER NOT NULL, academic_year TEXT, cycle_id INTEGER, allocation_source TEXT NOT NULL DEFAULT 'manual', allocated_at DATETIME DEFAULT CURRENT_TIMESTAMP, allocated_by TEXT, UNIQUE(vendor_id, person_id), UNIQUE(bed_id))",
        "CREATE TABLE IF NOT EXISTS hostel_allocation_history (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, action TEXT NOT NULL, previous_bed_id INTEGER, new_bed_id INTEGER, actor_username TEXT, reason TEXT, override_reason TEXT, academic_year TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS hostel_staff_permissions (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, username TEXT NOT NULL, building_id INTEGER, access_role TEXT NOT NULL DEFAULT 'viewer', can_export INTEGER NOT NULL DEFAULT 0, can_override_eligibility INTEGER NOT NULL DEFAULT 0, can_view_resident_details INTEGER NOT NULL DEFAULT 0, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, username, building_id))",
        "CREATE TABLE IF NOT EXISTS hostel_occupancy_cycles (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, academic_year TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 0, selection_enabled INTEGER NOT NULL DEFAULT 0, opens_at DATETIME, closes_at DATETIME, hold_duration_seconds INTEGER NOT NULL DEFAULT 300, announcement_sent_at DATETIME, status TEXT NOT NULL DEFAULT 'draft', created_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, academic_year))",
        "CREATE TABLE IF NOT EXISTS hostel_allocation_archive (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, cycle_id INTEGER, academic_year TEXT NOT NULL, person_id INTEGER NOT NULL, student_name TEXT, student_id_code TEXT, branch TEXT, building_name TEXT, floor_name TEXT, room_number TEXT, bed_label TEXT, bed_id INTEGER, allocated_at DATETIME, allocated_by TEXT, allocation_source TEXT, archived_at DATETIME DEFAULT CURRENT_TIMESTAMP, archived_by TEXT, archive_reason TEXT)",
        "CREATE TABLE IF NOT EXISTS hostel_allocation_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, cycle_id INTEGER, academic_year TEXT, person_id INTEGER NOT NULL, branch TEXT, bed_id INTEGER, status TEXT NOT NULL DEFAULT 'queued', queue_position INTEGER, failure_reason TEXT, request_source TEXT NOT NULL DEFAULT 'student_fcfs', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, processed_at DATETIME)",
        "CREATE TABLE IF NOT EXISTS hostel_notification_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, cycle_id INTEGER, person_id INTEGER, event_type TEXT NOT NULL, recipient_phone TEXT, message_body TEXT, status TEXT NOT NULL DEFAULT 'queued', error TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, sent_at DATETIME)",
        "CREATE TABLE IF NOT EXISTS hostel_branches (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, name TEXT NOT NULL, code TEXT, duration_years INTEGER NOT NULL DEFAULT 4, is_active INTEGER NOT NULL DEFAULT 1, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, name))",
        "CREATE TABLE IF NOT EXISTS hostel_promotion_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, academic_cycle TEXT NOT NULL, branch_filter TEXT NOT NULL DEFAULT 'ALL', promoted_count INTEGER NOT NULL DEFAULT 0, completed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'applied', promoted_by TEXT, promoted_at DATETIME DEFAULT CURRENT_TIMESTAMP, reverted_by TEXT, reverted_at DATETIME, notes TEXT)",
        "CREATE TABLE IF NOT EXISTS hostel_promotion_items (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, branch TEXT, previous_year INTEGER, new_year INTEGER, previous_status TEXT, new_status TEXT, previous_login_enabled INTEGER DEFAULT 1, action TEXT NOT NULL, previous_custom_data TEXT)",
        "CREATE TABLE IF NOT EXISTS tuition_promotion_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL, academic_cycle TEXT NOT NULL, program_filter TEXT NOT NULL DEFAULT 'ALL', promoted_count INTEGER NOT NULL DEFAULT 0, completed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'applied', promoted_by TEXT, promoted_at DATETIME DEFAULT CURRENT_TIMESTAMP, reverted_by TEXT, reverted_at DATETIME, notes TEXT)",
        "CREATE TABLE IF NOT EXISTS tuition_promotion_items (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, program_id INTEGER, program_name TEXT, previous_year INTEGER, new_year INTEGER, previous_status TEXT, new_status TEXT, previous_login_enabled INTEGER DEFAULT 1, action TEXT NOT NULL, previous_custom_data TEXT, enrollment_id INTEGER, previous_enrollment_status TEXT, previous_enrollment_year INTEGER, previous_enrollment_semester INTEGER)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_cycles_vendor ON hostel_occupancy_cycles(vendor_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_archive_vendor_year ON hostel_allocation_archive(vendor_id, academic_year)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_requests_vendor_cycle ON hostel_allocation_requests(vendor_id, cycle_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_hostel_notif_vendor_event ON hostel_notification_logs(vendor_id, event_type, created_at)",
        "CREATE TABLE IF NOT EXISTS vendor_email_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, recipient TEXT NOT NULL, subject TEXT, email_type TEXT DEFAULT 'general', status TEXT DEFAULT 'sent', error_message TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE INDEX IF NOT EXISTS idx_vendor_email_logs_vendor ON vendor_email_logs(vendor_id)",

        # --- Performance Indices ---
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_time ON attendance(vendor_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_day_time ON attendance(vendor_id, attendance_date, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_person ON attendance(person_id)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_person ON attendance(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_vendor_person_time ON attendance(vendor_id, person_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_events_person_time ON attendance_events(vendor_id, person_id, event_time_utc)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_events_device_received ON attendance_events(vendor_id, device_id, received_at_utc)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_action_mode_history_resolution ON attendance_action_mode_history(vendor_id, effective_from_utc, id)",
        "CREATE INDEX IF NOT EXISTS idx_shift_assignment_resolution ON shift_assignments(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_shift_version_resolution ON shift_versions(vendor_id, shift_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_person_org_resolution ON person_organization_assignments(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_faces_vendor ON faces(vendor_id)",
        "CREATE INDEX IF NOT EXISTS idx_faces_vendor_display ON faces(vendor_id, display_id)",
        "CREATE INDEX IF NOT EXISTS idx_salary_versions_resolution ON employee_salary_versions(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_salary_reauth_expiry ON salary_reauth_tokens(vendor_id, username, purpose, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_payroll_runs_vendor_period ON payroll_runs(vendor_id, period_start, period_end, finalized_at)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_payroll_runs_unique_status ON payroll_runs(vendor_id, period_start, period_end, status)",
        "CREATE INDEX IF NOT EXISTS idx_payroll_lines_run ON payroll_line_items(payroll_run_id, person_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_faces_vendor_local_uid ON faces(vendor_id, local_uid) WHERE local_uid IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_system_users_vendor ON system_users(vendor_id)",
        "CREATE INDEX IF NOT EXISTS idx_system_users_vendor_person_role ON system_users(vendor_id, person_id, role)",
        "CREATE INDEX IF NOT EXISTS idx_advances_vendor_month_status_person ON advances(vendor_id, deduction_month, status, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_advances_vendor_person ON advances(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_advance_revisions_vendor_person ON advance_revisions(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_advance_revisions_advance ON advance_revisions(advance_id)",
        "CREATE INDEX IF NOT EXISTS idx_parent_users_vendor_selected_person ON parent_users(vendor_id, selected_person_id)",
        "CREATE INDEX IF NOT EXISTS idx_parent_users_vendor_phone ON parent_users(vendor_id, contact_phone)",
        "CREATE INDEX IF NOT EXISTS idx_parent_users_vendor_student_number ON parent_users(vendor_id, student_number)",
        "CREATE INDEX IF NOT EXISTS idx_parent_face_challenges_lookup ON parent_face_challenges(vendor_id, parent_id, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_parent_registration_requests_lookup ON parent_face_registration_requests(vendor_id, parent_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_parent_security_events_lookup ON parent_security_events(vendor_id, parent_id, session_version, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_parent_tokens_vendor_student_number ON parent_tokens(vendor_id, student_number)",
        "CREATE INDEX IF NOT EXISTS idx_leave_requests_vendor_student ON leave_requests(vendor_id, student_id)",
        "CREATE INDEX IF NOT EXISTS idx_person_embeddings_vendor_person ON person_embeddings(vendor_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_face_training_person_status ON face_training_samples(vendor_id, person_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_face_training_source_group ON face_training_samples(vendor_id, source_group_id)",
        "CREATE INDEX IF NOT EXISTS idx_face_visualization_status ON face_visualization_jobs(vendor_id, status, updated_at)",
        "CREATE INDEX IF NOT EXISTS idx_system_users_username_lower ON system_users(LOWER(username))",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_vendor ON active_sessions(vendor_id)",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_user ON active_sessions(username)",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_user_platform_device ON active_sessions(username, platform, device_id)",
        "CREATE INDEX IF NOT EXISTS idx_active_sessions_platform_last_active ON active_sessions(platform, last_active)",
        "CREATE INDEX IF NOT EXISTS idx_vendor_devices_vendor_device ON vendor_devices(vendor_id, device_id)",
        "CREATE INDEX IF NOT EXISTS idx_app_update_status_target ON app_update_device_status(target_version_code, status)",
        "CREATE INDEX IF NOT EXISTS idx_lectures_vendor ON lectures(vendor_id, lecture_date)",
        "CREATE INDEX IF NOT EXISTS idx_lecture_attendance_lecture ON lecture_attendance(lecture_id)",
        "CREATE INDEX IF NOT EXISTS idx_lecture_attendance_person ON lecture_attendance(person_id, vendor_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_lecture_whatsapp_delivery_status ON lecture_whatsapp_deliveries(vendor_id, status, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_exam_whatsapp_delivery_status ON exam_whatsapp_deliveries(vendor_id, status, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_auto_report_due ON automated_report_schedules(enabled, vendor_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_auto_report_delivery_vendor ON automated_report_deliveries(vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_report_delivery_vendor ON report_delivery_jobs(vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_report_delivery_reference ON report_delivery_jobs(vendor_id, reference_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_xchat_conversation_owner ON xchat_conversations(vendor_id, username, updated_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_xchat_message_conversation ON xchat_messages(conversation_id, vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_xchat_token_usage_vendor ON xchat_token_usage(vendor_id, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_sessions_vendor_status ON academic_sessions(vendor_id, status, start_date)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_programs_vendor_active ON academic_programs(vendor_id, is_active, code)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_admin_scope_lookup ON academic_admin_scopes(vendor_id, username, is_active, academic_session_id, year_of_study)"
        ,"CREATE INDEX IF NOT EXISTS idx_branch_admin_scope_lookup ON academic_branch_admin_scopes(vendor_id, username, is_active, academic_session_id, program_id)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_admin_scope ON academic_admin_scopes(vendor_id, username, academic_session_id, COALESCE(program_id, 0), year_of_study)"
        ,"CREATE INDEX IF NOT EXISTS idx_faculty_assignment_class ON faculty_academic_assignments(vendor_id, class_id, subject_name)"
        ,"CREATE INDEX IF NOT EXISTS idx_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, academic_session_id, program_id, year_of_study, semester)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, faculty_username, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), subject_name)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_timetable_class ON academic_timetable_entries(vendor_id, class_id, weekday, period_number)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_timetable_settings_class ON academic_timetable_settings(vendor_id, class_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_event_types_program ON academic_event_types(vendor_id, program_id, is_active)"
        ,"CREATE INDEX IF NOT EXISTS idx_practical_class ON academic_practicals(vendor_id, class_id, status)"
        ,"CREATE INDEX IF NOT EXISTS idx_practical_groups ON academic_practical_groups(vendor_id, practical_id, sort_order)"
        ,"CREATE INDEX IF NOT EXISTS idx_practical_members ON academic_practical_group_members(vendor_id, group_id, person_id)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_calendar_class_date ON academic_calendar_events(vendor_id, class_id, event_date, period_number)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_calendar_period ON academic_calendar_events(vendor_id, class_id, event_date, COALESCE(period_number, 0))"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_institution_holiday ON academic_institution_holidays(vendor_id, academic_session_id, holiday_date)"
        ,"CREATE INDEX IF NOT EXISTS idx_academic_subject_scope ON academic_subjects(vendor_id, academic_session_id, program_id, year_of_study, is_active)"
        ,"CREATE INDEX IF NOT EXISTS idx_promotion_batches_vendor_status ON academic_promotion_batches(vendor_id, status, created_at)"
        ,"CREATE INDEX IF NOT EXISTS idx_promotion_items_batch ON academic_promotion_items(vendor_id, batch_id, selected)"
        ,"CREATE INDEX IF NOT EXISTS idx_promotion_notification_delivery ON academic_promotion_notification_deliveries(vendor_id, batch_id, created_at)"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_open_promotion_enrollment ON academic_promotion_items(vendor_id, source_enrollment_id) WHERE is_open = 1"
        ,"CREATE INDEX IF NOT EXISTS idx_student_enrollment_resolution ON student_enrollments(vendor_id, person_id, effective_from, effective_to)"
        ,"CREATE INDEX IF NOT EXISTS idx_student_enrollment_roster ON student_enrollments(vendor_id, academic_session_id, program_id, year_of_study, division, status)"
        ,"DROP INDEX IF EXISTS uq_student_enrollment_scope_status"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_student_enrollment_active_scope ON student_enrollments(vendor_id, person_id, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), LOWER(TRIM(division))) WHERE status = 'ACTIVE'"
        ,"CREATE UNIQUE INDEX IF NOT EXISTS uq_student_single_active_enrollment ON student_enrollments(vendor_id, person_id) WHERE status = 'ACTIVE'"
    ]
    # Existing SQLite databases can be older than the index definitions below.
    # Create tables/triggers now and defer indexes until additive migrations have
    # supplied every indexed column.
    deferred_indexes = []
    for q in queries:
        if q.lstrip().upper().startswith(("CREATE INDEX", "CREATE UNIQUE INDEX")):
            deferred_indexes.append(q)
        else:
            cur.execute(q)
    
    # Migration: Add columns if they don't exist
    for col in ["last_active_at DATETIME", "battery_level REAL", "geofence_lat REAL", "geofence_lng REAL", "geofence_radius REAL DEFAULT 0", "last_lat REAL", "last_lng REAL"]:
        try:
            cur.execute(f"ALTER TABLE vendor_devices ADD COLUMN {col}")
        except Exception:
            pass
        try:
            cur.execute(f"ALTER TABLE parent_users ADD COLUMN {col}")
        except Exception:
            pass
    
    # Migration: system_users
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN password_plain TEXT")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN has_set_password INTEGER DEFAULT 0")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN force_password_change INTEGER DEFAULT 0")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN person_id INTEGER")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN contact_phone TEXT")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN login_email TEXT")
    except Exception:
        pass
    try:
        cur.execute("UPDATE system_users SET login_email = LOWER(TRIM(username)) WHERE login_email IS NULL AND username LIKE '%@%'")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_system_users_vendor_login_email ON system_users(vendor_id, LOWER(login_email)) WHERE login_email IS NOT NULL")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE system_users ADD COLUMN kiosk_pin TEXT DEFAULT '8888'")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE academic_promotion_batches ADD COLUMN cancellation_reason TEXT")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE academic_timetable_entries ADD COLUMN practical_id INTEGER")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE vendors ADD COLUMN kiosk_pin TEXT DEFAULT '8888'")
    except Exception:
        pass
    for table_name, col_def in [
        ("hostel_buildings", "assigned_branches TEXT NOT NULL DEFAULT '[]'"),
        ("hostel_floors", "assigned_branches TEXT NOT NULL DEFAULT '[]'"),
        ("hostel_rooms", "assigned_branches TEXT NOT NULL DEFAULT '[]'"),
        ("hostel_allocations", "academic_year TEXT"),
        ("hostel_allocations", "cycle_id INTEGER"),
        ("hostel_allocations", "allocation_source TEXT NOT NULL DEFAULT 'manual'"),
        ("hostel_allocation_history", "academic_year TEXT"),
    ]:
        try:
            cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_def}")
        except Exception:
            pass

    for col in [
        "kiosk_username TEXT",
        "threshold REAL DEFAULT 0.60",
        "cooldown INTEGER DEFAULT 30",
        "max_faces_per_frame INTEGER DEFAULT 5",
        "attendance_action_mode TEXT DEFAULT 'automatic'",
        "tuition_attendance_mode TEXT DEFAULT 'lecture_wise'",
        "web_auth_mode TEXT NOT NULL DEFAULT 'both'",
    ]:
        try:
            cur.execute(f"ALTER TABLE vendors ADD COLUMN {col}")
        except Exception:
            pass

    try:
        cur.execute("UPDATE faces SET student_status = 'active' WHERE student_status IS NULL")
        cur.execute("UPDATE faces SET login_enabled = 1 WHERE login_enabled IS NULL")
        cur.execute("UPDATE faces SET hostel_status = 'resident' WHERE hostel_status IS NULL AND vendor_id IN (SELECT id FROM vendors WHERE vertical = 'hostel')")
        cur.execute("UPDATE faces SET hostel_status = 'not_applicable' WHERE hostel_status IS NULL")
    except Exception:
        pass

    baseline_utc = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    cur.execute(
        """INSERT INTO attendance_action_mode_history
           (vendor_id, mode, effective_from_utc, changed_by, created_at)
           SELECT v.id,
                  CASE WHEN LOWER(COALESCE(v.attendance_action_mode, 'automatic')) = 'manual'
                       THEN 'manual' ELSE 'automatic' END,
                  ?, 'schema_migration', ?
           FROM vendors v
           WHERE NOT EXISTS (
               SELECT 1 FROM attendance_action_mode_history h WHERE h.vendor_id = v.id
           )""",
        (baseline_utc, baseline_utc),
    )

    try:
        cur.execute("UPDATE system_users SET has_set_password = 1 WHERE role = 'user' AND password != password_plain AND password_plain IS NOT NULL")
    except Exception:
        pass
    
    for col in ["face_image TEXT", "face_template TEXT", "face_server_template TEXT", "face_server_model_version TEXT", "vendor_id INTEGER", "preferred_language TEXT NOT NULL DEFAULT 'en'"]:
        try:
            cur.execute(f"ALTER TABLE parent_users ADD COLUMN {col}")
        except Exception:
            pass
            
    for col in ["num_rectors INTEGER DEFAULT 0", "num_hods INTEGER DEFAULT 0", "departments TEXT"]:
        try:
            cur.execute(f"ALTER TABLE vendors ADD COLUMN {col}")
        except Exception:
            pass

    try:
        cur.execute("ALTER TABLE leave_staff ADD COLUMN navbar_items TEXT")
    except Exception:
        pass

    try:
        cur.execute("ALTER TABLE leave_staff ADD COLUMN email TEXT")
    except Exception:
        pass

    for c_def in [
        "is_cancellation INTEGER DEFAULT 0",
        "cancellation_reason TEXT",
        "cancellation_status TEXT",
    ]:
        try:
            cur.execute(f"ALTER TABLE leave_requests ADD COLUMN {c_def}")
        except Exception:
            pass
            
    for col in ["max_web_sessions INTEGER DEFAULT 1", "max_staff_users INTEGER", "max_active_students INTEGER", "max_face_profiles INTEGER", "grace_period_days INTEGER DEFAULT 0", "cost_per_employee REAL DEFAULT 0", "setup_fee REAL DEFAULT 0", "setup_fee_paid INTEGER DEFAULT 0", "xchat_billing_mode TEXT DEFAULT 'payg'", "xchat_token_limit INTEGER DEFAULT 0", "xchat_tokens_used INTEGER DEFAULT 0", "xchat_input_tokens INTEGER DEFAULT 0", "xchat_output_tokens INTEGER DEFAULT 0", "xchat_tokens_billed INTEGER DEFAULT 0", "xchat_price_per_1k_tokens REAL DEFAULT 0"]:
        try:
            cur.execute(f"ALTER TABLE subscriptions ADD COLUMN {col}")
        except Exception:
            pass

    try:
        cur.execute("ALTER TABLE xchat_token_usage ADD COLUMN usage_type TEXT DEFAULT 'chat'")
    except Exception:
        pass
            
    for col in ["display_id INTEGER", "local_uid TEXT", "daily_wage REAL DEFAULT 0", "basic_salary REAL DEFAULT 0", "hra REAL DEFAULT 0", "conveyance REAL DEFAULT 0", "special_allowance REAL DEFAULT 0", "pf_enabled INTEGER DEFAULT 0", "esi_enabled INTEGER DEFAULT 0", "gratuity_enabled INTEGER DEFAULT 0", "professional_tax REAL DEFAULT 0", "late_allowance_days INTEGER", "late_deduction_amount REAL DEFAULT 0", "joining_date DATE", "registered_at DATETIME", "student_status TEXT DEFAULT 'active'", "hostel_status TEXT DEFAULT 'not_applicable'", "login_enabled INTEGER DEFAULT 1", "exit_date DATE", "exit_reason TEXT", "status_updated_at DATETIME", "status_updated_by TEXT"]:
        try:
            cur.execute(f"ALTER TABLE faces ADD COLUMN {col}")
        except Exception:
            pass

    for col in [
        "academic_session_id INTEGER", "program_id INTEGER", "year_of_study INTEGER",
        "semester INTEGER", "status TEXT DEFAULT 'ACTIVE'",
    ]:
        try:
            cur.execute(f"ALTER TABLE classes ADD COLUMN {col}")
        except Exception:
            pass

    for col in [
        "enrollment_id INTEGER", "academic_session_id INTEGER", "program_id INTEGER",
        "year_of_study INTEGER", "semester INTEGER",
    ]:
        try:
            cur.execute(f"ALTER TABLE attendance ADD COLUMN {col}")
        except Exception:
            pass

    for col in ["class_id INTEGER", "academic_session_id INTEGER", "program_id INTEGER", "academic_calendar_event_id INTEGER", "timetable_entry_id INTEGER"]:
        try:
            cur.execute(f"ALTER TABLE lectures ADD COLUMN {col}")
        except Exception:
            pass

    try:
        cur.execute("ALTER TABLE class_batches ADD COLUMN class_id INTEGER")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE class_batches ADD COLUMN exam_session_id INTEGER")
    except Exception:
        pass
    for col in ["lecture_id INTEGER", "submitted_by TEXT", "submitted_at DATETIME"]:
        try:
            cur.execute(f"ALTER TABLE class_batches ADD COLUMN {col}")
        except Exception:
            pass
    try:
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_class_batches_class "
            "ON class_batches(vendor_id, class_id, status)"
        )
    except Exception:
        pass
    try:
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_class_batches_exam "
            "ON class_batches(vendor_id, exam_session_id, status)"
        )
    except Exception:
        pass
    try:
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_class_batches_lecture "
            "ON class_batches(vendor_id, lecture_id, status)"
        )
    except Exception:
        pass
    for exam_index in (
        "CREATE INDEX IF NOT EXISTS idx_exam_sessions_schedule ON academic_exam_sessions(vendor_id, exam_date, start_time, end_time, status)",
        "CREATE INDEX IF NOT EXISTS idx_exam_sessions_invigilator ON academic_exam_sessions(vendor_id, invigilator_username, exam_date, status)",
        "CREATE INDEX IF NOT EXISTS idx_exam_invigilators_faculty ON academic_exam_invigilators(vendor_id, faculty_username, exam_session_id)",
        "CREATE INDEX IF NOT EXISTS idx_exam_candidates_room ON academic_exam_candidates(vendor_id, exam_session_id, is_active, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_exam_candidates_conflict ON academic_exam_candidates(vendor_id, person_id, exam_session_id)",
    ):
        try:
            cur.execute(exam_index)
        except Exception:
            pass

    for col in ["device_id TEXT", "platform TEXT", "last_active DATETIME", "created_at DATETIME"]:
        try:
            cur.execute(f"ALTER TABLE active_sessions ADD COLUMN {col}")
        except Exception:
            pass

    for col in ["amount_cash REAL DEFAULT 0", "amount_online REAL DEFAULT 0", "approved_by TEXT", "approved_at DATETIME", "rejection_reason TEXT"]:
        try:
            cur.execute(f"ALTER TABLE advances ADD COLUMN {col}")
        except Exception:
            pass

    for col in [
        "struct_vec BLOB",
        "landmarks_3d TEXT",
        "model_version TEXT DEFAULT 'faceplugin-onnx-v1'",
        "quality_score REAL",
        "source TEXT DEFAULT 'registration'",
        "status TEXT DEFAULT 'trusted'",
        "confirmed_by TEXT",
        "confirmed_at DATETIME",
    ]:
        try:
            cur.execute(f"ALTER TABLE person_embeddings ADD COLUMN {col}")
        except Exception:
            pass

    try:
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_person_embeddings_gallery "
            "ON person_embeddings(vendor_id, status, model_version, person_id)"
        )
    except Exception:
        pass

    try:
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_faces_vendor_local_uid "
            "ON faces(vendor_id, local_uid) WHERE local_uid IS NOT NULL"
        )
    except Exception:
        pass

    cur.execute("""
        UPDATE faces
           SET registered_at = COALESCE(
               (SELECT MIN(pe.created_at) FROM person_embeddings pe
                 WHERE pe.person_id = faces.id AND pe.vendor_id = faces.vendor_id),
               (SELECT MIN(a.timestamp) FROM attendance a
                 WHERE a.person_id = faces.id AND a.vendor_id = faces.vendor_id),
               CURRENT_TIMESTAMP
           )
         WHERE registered_at IS NULL
    """)
    cur.execute("""
        UPDATE faces
           SET registered_at = (
               SELECT esv.effective_to
                 FROM employee_salary_versions esv
                WHERE esv.person_id = faces.id
                  AND esv.vendor_id = faces.vendor_id
                  AND esv.version_number = 1
                  AND esv.effective_to IS NOT NULL
           )
         WHERE EXISTS (
               SELECT 1 FROM employee_salary_versions esv
                WHERE esv.person_id = faces.id
                  AND esv.vendor_id = faces.vendor_id
                  AND esv.version_number = 1
                  AND esv.effective_to IS NOT NULL
                  AND DATE(faces.registered_at) > esv.effective_to
         )
    """)

    cur.execute("""
        INSERT OR IGNORE INTO employee_salary_versions (
            vendor_id, person_id, version_number, effective_from, effective_to,
            daily_wage, basic_salary, hra, conveyance, special_allowance,
            pf_enabled, esi_enabled, gratuity_enabled, professional_tax,
            late_allowance_days, late_deduction_amount, changed_by, change_reason
        )
        SELECT
            f.vendor_id, f.id, 1, COALESCE(DATE(f.registered_at), DATE('now')), NULL,
            COALESCE(f.daily_wage, 0), COALESCE(f.basic_salary, 0),
            COALESCE(f.hra, 0), COALESCE(f.conveyance, 0),
            COALESCE(f.special_allowance, 0), COALESCE(f.pf_enabled, 0),
            COALESCE(f.esi_enabled, 0), COALESCE(f.gratuity_enabled, 0),
            COALESCE(f.professional_tax, 0), f.late_allowance_days,
            f.late_deduction_amount, 'system-registration', 'Initial salary'
        FROM faces f
        WHERE f.vendor_id IS NOT NULL
    """)
    cur.execute("""
        UPDATE employee_salary_versions
           SET effective_from = COALESCE(
                   (SELECT DATE(f.registered_at) FROM faces f
                     WHERE f.id = employee_salary_versions.person_id
                       AND f.vendor_id = employee_salary_versions.vendor_id),
                   DATE('now')
               ),
               change_reason = 'Initial salary'
         WHERE version_number = 1
    """)
    cur.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_faces_registered_at
        AFTER INSERT ON faces
        WHEN NEW.registered_at IS NULL
        BEGIN
            UPDATE faces SET registered_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END
    """)
    cur.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_faces_initial_salary
        AFTER INSERT ON faces
        BEGIN
            INSERT OR IGNORE INTO employee_salary_versions (
                vendor_id, person_id, version_number, effective_from, effective_to,
                daily_wage, basic_salary, hra, conveyance, special_allowance,
                pf_enabled, esi_enabled, gratuity_enabled, professional_tax,
                late_allowance_days, late_deduction_amount, changed_by, change_reason
            ) VALUES (
                NEW.vendor_id, NEW.id, 1,
                COALESCE(DATE(NEW.registered_at), DATE('now')), NULL,
                COALESCE(NEW.daily_wage, 0), COALESCE(NEW.basic_salary, 0),
                COALESCE(NEW.hra, 0), COALESCE(NEW.conveyance, 0),
                COALESCE(NEW.special_allowance, 0), COALESCE(NEW.pf_enabled, 0),
                COALESCE(NEW.esi_enabled, 0), COALESCE(NEW.gratuity_enabled, 0),
                COALESCE(NEW.professional_tax, 0), NEW.late_allowance_days,
                NEW.late_deduction_amount, 'system-registration', 'Initial salary'
            );
        END
    """)

    for q in deferred_indexes:
        cur.execute(q)

    conn.commit()
    cur.close()
    try:
        from services.leave_workflow_service import backfill_legacy_requests
        migrated = backfill_legacy_requests(conn)
        if migrated:
            logger.info("Snapshotted %s legacy leave approval workflows", migrated)
    except Exception as exc:
        logger.warning("Could not backfill legacy leave workflows: %s", exc)


def _init_backup_schema_on_conn(conn):
    cur = conn.cursor()
    # Backup DB only needs data tables for archival
    queries = [
        "CREATE TABLE IF NOT EXISTS attendance (id INTEGER PRIMARY KEY, name TEXT, timestamp DATETIME, status TEXT, captured_image TEXT, activity TEXT, is_late INTEGER DEFAULT 0, device_id TEXT, vendor_id INTEGER, person_id INTEGER, archived_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS backup_metadata (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, start_date DATETIME, end_date DATETIME, record_count INTEGER, status TEXT, archived_by TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
    ]
    for q in queries:
        cur.execute(q)
    conn.commit()
    cur.close()

def check_and_recover():
    """Checks if PostgreSQL is available and if data needs to be migrated from SQLite."""
    if not DATABASE_URL:
        return

    try:
        # Check if SQlite has data
        conn_lite = sqlite3.connect(DB_PATH)
        cur_lite = conn_lite.cursor()
        
        # Simple heuristic: check if audit_logs or attendance has any rows
        has_data = False
        tables_to_check = ['attendance', 'faces', 'vendors', 'audit_logs']
        for table in tables_to_check:
            try:
                cur_lite.execute(f"SELECT COUNT(*) FROM {table}")
                if cur_lite.fetchone()[0] > 0:
                    has_data = True
                    break
            except Exception:
                continue
        conn_lite.close()

        if has_data:
            logger.info("Found data in SQLite fallback. Attempting recovery to PostgreSQL...")
            try:
                import migrate_to_postgres
                if migrate_to_postgres.run_safe_migration():
                    logger.info("Recovery/Migration successful. Clearing SQLite fallback data...")
                    
                    # Open connection again to clear tables
                    conn_lite = sqlite3.connect(DB_PATH)
                    cur_lite = conn_lite.cursor()
                    tables_to_clear = ['attendance', 'faces', 'vendors', 'audit_logs', 'system_settings', 'companies', 'subscriptions', 'active_sessions', 'vendor_devices', 'vendor_device_slots', 'invoices']
                    for table in tables_to_clear:
                        try:
                            cur_lite.execute(f"DELETE FROM {table}")
                        except Exception:
                            continue
                    conn_lite.commit()
                    conn_lite.close()
                    logger.info("SQLite fallback data cleared.")
                else:
                    logger.warning("Recovery migration reported failure. SQLite data preserved for next attempt.")
            except Exception as e:
                logger.error(f"Recovery failed: {e}")
    except Exception as e:
        logger.error(f"Error during recovery check: {e}")

def ensure_archive_table():
    """Ensures the archive_objects table exists for vendor soft-archives."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        # Check if DATABASE_URL is set and we're not in fallback
        is_pg = DATABASE_URL and not getattr(conn, "_is_fallback", False)
        if is_pg:
            # Postgres
            c.execute("""
                CREATE TABLE IF NOT EXISTS archive_objects (
                    id SERIAL PRIMARY KEY,
                    vendor_id INTEGER,
                    table_name TEXT,
                    row_json TEXT,
                    archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    restored_at TIMESTAMP
                )
            """)
        else:
            # SQLite
            c.execute("""
                CREATE TABLE IF NOT EXISTS archive_objects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vendor_id INTEGER,
                    table_name TEXT,
                    row_json TEXT,
                    archived_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    restored_at DATETIME
                )
            """)
        conn.commit()
    except Exception as e:
        logger.error(f"Error ensuring archive_table: {e}")
        if hasattr(conn, "rollback"): conn.rollback()
    finally:
        conn.close()
