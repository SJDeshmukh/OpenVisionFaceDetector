"""Authoritative allocation repair for vendor-visible person serial numbers."""


RETRYABLE_TRANSACTION_SQLSTATES = {
    "40001",  # serialization_failure
    "40P01",  # deadlock_detected
    "55P03",  # lock_not_available / lock timeout
}


class VendorMutationBusyError(RuntimeError):
    """Raised when a tenant mutation cannot acquire its transaction lock."""

    pgcode = "55P03"


def _is_postgres_connection(conn):
    if getattr(conn, "_is_pg", False):
        return True
    module_name = getattr(type(conn), "__module__", "")
    return module_name.startswith("psycopg")


def transaction_sqlstate(error):
    """Return a PostgreSQL SQLSTATE from a wrapped exception chain, if any."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = getattr(current, "pgcode", None) or getattr(current, "sqlstate", None)
        if code:
            return str(code)
        current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
    return None


def is_retryable_transaction_error(error):
    return transaction_sqlstate(error) in RETRYABLE_TRANSACTION_SQLSTATES


def acquire_vendor_mutation_locks(conn, vendor_ids):
    """Serialize person mutations for one or more tenants in stable order.

    The lock is transaction-scoped, so commit/rollback always releases it.
    A bounded PostgreSQL lock timeout prevents a request from waiting forever;
    callers should roll back and return a retryable response when this raises.
    """
    if not _is_postgres_connection(conn):
        return []

    normalized_ids = set()
    for vendor_id in vendor_ids or []:
        if vendor_id is None:
            continue
        try:
            normalized_id = int(vendor_id)
        except (TypeError, ValueError):
            continue
        if normalized_id > 0:
            normalized_ids.add(normalized_id)
    normalized_ids = sorted(normalized_ids)
    if not normalized_ids:
        return []

    cursor = conn.cursor()
    try:
        cursor.execute("SET LOCAL lock_timeout = '3s'")
        for vendor_id in normalized_ids:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (vendor_id,))
    except Exception as error:
        if is_retryable_transaction_error(error):
            raise VendorMutationBusyError(
                "Tenant data is currently being updated; retry the transaction."
            ) from error
        raise
    finally:
        cursor.close()
    return normalized_ids


def compact_vendor_display_ids(conn, vendor_id):
    """Make one vendor's display IDs gapless while preserving current order.

    The caller owns the transaction. Updating only changed rows is important:
    the faces update trigger records those rows in ``face_sync_changes``, which
    lets every kiosk receive the new numbers through its normal delta sync.
    """
    if vendor_id is None:
        return []

    is_pg = _is_postgres_connection(conn)
    placeholder = "%s" if is_pg else "?"
    cursor = conn.cursor()

    # Identify any faculty faces associated with this vendor so their records
    # do not displace students or employees (faculty accounts use usernames/emails,
    # not serial display IDs).
    faculty_pids = set()
    try:
        cursor.execute(
            f"SELECT person_id FROM system_users WHERE vendor_id = {placeholder} AND LOWER(role) = 'faculty' AND person_id IS NOT NULL",
            (vendor_id,),
        )
        faculty_pids.update(int(row[0]) for row in (cursor.fetchall() or []) if row[0] is not None)
    except Exception:
        pass

    try:
        if is_pg:
            cursor.execute(
                f"SELECT id FROM faces WHERE vendor_id = {placeholder} AND custom_data IS NOT NULL AND custom_data::text LIKE '%%\"person_type\": \"faculty\"%%'",
                (vendor_id,),
            )
        else:
            cursor.execute(
                f"SELECT id FROM faces WHERE vendor_id = {placeholder} AND custom_data IS NOT NULL AND custom_data LIKE '%\"person_type\": \"faculty\"%'",
                (vendor_id,),
            )
        faculty_pids.update(int(row[0]) for row in (cursor.fetchall() or []) if row[0] is not None)
    except Exception:
        pass

    # Ensure faculty faces do not hold a serial display_id
    if faculty_pids:
        try:
            placeholders = ",".join([placeholder] * len(faculty_pids))
            cursor.execute(
                f"UPDATE faces SET display_id = NULL WHERE vendor_id = {placeholder} AND id IN ({placeholders}) AND display_id IS NOT NULL",
                (vendor_id, *faculty_pids),
            )
        except Exception:
            pass

    # Use the same per-vendor transaction lock as face registration so an
    # enrollment cannot allocate MAX(display_id)+1 during compaction.
    if is_pg:
        cursor.execute(
            f"SELECT pg_advisory_xact_lock({placeholder})",
            (int(vendor_id),),
        )

        faculty_clause = ""
        faculty_params = []
        if faculty_pids:
            fac_ph = ",".join(["%s"] * len(faculty_pids))
            faculty_clause = f"AND id NOT IN ({fac_ph})"
            faculty_params = list(faculty_pids)

        # PostgreSQL can rank and update the whole vendor roster in one
        # statement. The previous row-by-row loop added one database round
        # trip per employee, which made deleting an early serial increasingly
        # slow as a vendor's roster grew.
        cursor.execute(
            f"""
            WITH ranked AS (
                SELECT id,
                       ROW_NUMBER() OVER (
                           ORDER BY CASE WHEN display_id IS NULL THEN 1 ELSE 0 END,
                                    display_id ASC,
                                    id ASC
                       )::integer AS expected_display_id
                FROM faces
                WHERE vendor_id = %s
                {faculty_clause}
            ), updated AS (
                UPDATE faces AS f
                   SET display_id = ranked.expected_display_id
                  FROM ranked
                 WHERE f.id = ranked.id
                   AND f.vendor_id = %s
                   AND f.display_id IS DISTINCT FROM ranked.expected_display_id
                RETURNING f.id, f.display_id
            )
            SELECT id, display_id FROM updated ORDER BY display_id ASC, id ASC
            """,
            (vendor_id, *faculty_params, vendor_id),
        )
        changed = [
            {"person_id": int(row[0]), "display_id": int(row[1])}
            for row in (cursor.fetchall() or [])
        ]
        cursor.close()
        return changed

    faculty_clause = ""
    faculty_params = []
    if faculty_pids:
        fac_ph = ",".join(["?"] * len(faculty_pids))
        faculty_clause = f"AND id NOT IN ({fac_ph})"
        faculty_params = list(faculty_pids)

    cursor.execute(
        f"SELECT id, display_id FROM faces "
        f"WHERE vendor_id = {placeholder} {faculty_clause} "
        "ORDER BY CASE WHEN display_id IS NULL THEN 1 ELSE 0 END, display_id ASC, id ASC",
        (vendor_id, *faculty_params),
    )
    rows = cursor.fetchall() or []
    changed = []
    for expected_display_id, row in enumerate(rows, start=1):
        person_id = int(row[0])
        current_display_id = row[1]
        try:
            current_display_id = int(current_display_id) if current_display_id is not None else None
        except (TypeError, ValueError):
            current_display_id = None
        if current_display_id == expected_display_id:
            continue
        cursor.execute(
            f"UPDATE faces SET display_id = {placeholder} WHERE id = {placeholder} AND vendor_id = {placeholder}",
            (expected_display_id, person_id, vendor_id),
        )
        changed.append({"person_id": person_id, "display_id": expected_display_id})
    cursor.close()
    return changed


def compact_all_vendor_display_ids(conn):
    """Repair existing gaps for every vendor and return changed assignments."""
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT vendor_id FROM faces WHERE vendor_id IS NOT NULL ORDER BY vendor_id")
    vendor_ids = [row[0] for row in (cursor.fetchall() or [])]
    cursor.close()

    changed = {}
    for vendor_id in vendor_ids:
        vendor_changes = compact_vendor_display_ids(conn, vendor_id)
        if vendor_changes:
            changed[int(vendor_id)] = vendor_changes
    return changed
