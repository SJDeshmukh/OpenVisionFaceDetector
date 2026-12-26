import json
import logging
import re

logger = logging.getLogger(__name__)

_REGISTRATION_FIELD_ALIASES = {
    'full_name': 'name',
    'student_name': 'name',
    'name_of_student': 'name',
    'resident_name': 'name',
    'name_of_resident': 'name',
    'employee_name': 'name',
    'name_of_employee': 'name',
    'person_name': 'name',
    'name_of_person': 'name',
    'mobile': 'phone',
    'mobile_number': 'phone',
    'phone_number': 'phone',
    'student_phone': 'phone',
    'contact_phone': 'phone',
    'dept': 'department',
    'work_shift': 'shift',
}

_ALLOWED_REGISTRATION_FIELD_TYPES = {
    'text', 'number', 'select', 'multiselect', 'email', 'tel', 'date', 'time', 'class_select'
}
_BLOCKED_REGISTRATION_FIELD_NAMES = {'__proto__', 'prototype', 'constructor'}
_MAX_REGISTRATION_FIELDS = 100
_MAX_REGISTRATION_OPTIONS = 200


def canonical_registration_field(value):
    """Return the stable payload key used for registration validation."""
    raw_key = str(value or '').strip()
    # Registration keys are configured by a SuperAdmin, so accept common
    # PascalCase/camelCase spellings as well as spaces, hyphens and underscores.
    # For example, EmployeeName and employeeName both become employee_name.
    raw_key = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1_\2', raw_key)
    raw_key = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', raw_key)
    key = re.sub(r'[^a-z0-9]+', '_', raw_key.lower()).strip('_')
    return _REGISTRATION_FIELD_ALIASES.get(key, key)


def validate_registration_values(config, core_values=None, custom_values=None):
    """
    Validate enabled required registration fields against core and dynamic data.

    Returns ``None`` when valid, otherwise a small error object suitable for an
    API 400 response.  Aliases allow older mobile clients to keep working while
    SuperAdmin labels and field names change.
    """
    if not isinstance(config, list):
        return None

    values = {}
    for source in (custom_values or {}, core_values or {}):
        if not isinstance(source, dict):
            continue
        for raw_key, raw_value in source.items():
            key = canonical_registration_field(raw_key)
            # Core columns take precedence over duplicate custom aliases.
            if key and (key not in values or source is core_values):
                values[key] = raw_value

    for item in normalize_registration_config(config):
        if not item.get('enabled', True) or not item.get('required', False):
            continue
        raw_field = item.get('field') or item.get('name')
        key = canonical_registration_field(raw_field)
        value = values.get(key)
        if isinstance(value, (list, tuple, set, dict)):
            missing = len(value) == 0
        else:
            text = str(value or '').strip()
            missing = not text or (key == 'shift' and text.casefold() == 'no shift')
        if missing:
            label = str(item.get('label') or raw_field or key).strip() or key
            return {
                'error': f'{label} is required',
                'field': str(raw_field or key),
            }
    return None


def load_registration_config(vendor_id, conn):
    """Load the same effective registration schema returned to mobile clients."""
    cursor = conn.cursor()
    cursor.execute('SELECT registration_config FROM vendors WHERE id = ?', (vendor_id,))
    row = cursor.fetchone()
    raw = row[0] if row else None
    try:
        config = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        config = []
    if not isinstance(config, list):
        config = []

    if not config:
        try:
            cursor.execute('SELECT fields FROM bulk_attendance_config WHERE vendor_id = ?', (vendor_id,))
            fallback = cursor.fetchone()
            raw_fields = fallback[0] if fallback else None
            fields = json.loads(raw_fields) if isinstance(raw_fields, str) else raw_fields
            if isinstance(fields, list):
                for item in fields:
                    if not isinstance(item, dict):
                        continue
                    field = item.get('field') or item.get('name')
                    if field:
                        config.append({
                            'field': field,
                            'label': item.get('label') or field,
                            'type': item.get('type') or 'text',
                            'required': bool(item.get('required', False)),
                            'enabled': item.get('enabled', True) is not False,
                            'options': item.get('options') or [],
                        })
        except Exception as exc:
            logger.debug('Could not load registration fallback for vendor %s: %s', vendor_id, exc)

    return hydrate_registration_config(vendor_id, normalize_registration_config(config), conn=conn)

def normalize_registration_config(config):
    """Return a bounded, deterministic registration schema safe for dynamic forms."""
    if not isinstance(config, list):
        raise ValueError("registration configuration must be a list")
    if len(config) > _MAX_REGISTRATION_FIELDS:
        raise ValueError(f"registration configuration supports at most {_MAX_REGISTRATION_FIELDS} fields")
    normalized = []
    seen = set()
    for raw in config:
        if not isinstance(raw, dict):
            continue
        field = str(raw.get('field') or raw.get('key') or raw.get('name') or '').strip()[:128]
        if not field or field.lower() in seen:
            continue
        if field.lower() in _BLOCKED_REGISTRATION_FIELD_NAMES:
            raise ValueError(f"unsupported registration field name: {field}")
        seen.add(field.lower())
        item = {
            'field': field,
            'name': field,
            'label': (str(raw.get('label') or field).strip() or field)[:160],
        }
        field_type = str(raw.get('type') or 'text').strip().lower() or 'text'
        if field_type == 'dropdown':
            field_type = 'select'
        if field_type not in _ALLOWED_REGISTRATION_FIELD_TYPES:
            raise ValueError(f"unsupported registration field type: {field_type}")
        if (
            canonical_registration_field(field) in {'name', 'phone'}
            or bool(raw.get('is_name'))
            or bool(raw.get('is_phone'))
            or bool(raw.get('is_id'))
        ):
            # Names, phone numbers, and identifiers must remain strings so
            # leading zeroes and formatted values survive edits and exports.
            field_type = 'text'
        item['type'] = field_type
        item['required'] = bool(raw.get('required', False))
        item['enabled'] = raw.get('enabled', True) is not False
        for flag in ('default', 'is_name', 'is_phone', 'is_id'):
            if flag in raw:
                item[flag] = bool(raw.get(flag))
        options_source = str(raw.get('options_source') or '').strip()
        if options_source in {'company_shifts', 'leave_departments', 'hostel_branches', 'hostel_academic_years'}:
            item['options_source'] = options_source
        options = raw.get('options')
        if not isinstance(options, list):
            options = []
        normalized_options = []
        seen_options = set()
        for option in options[:_MAX_REGISTRATION_OPTIONS]:
            value = str(option or '').strip()[:160]
            identity = value.casefold()
            if value and identity not in seen_options:
                normalized_options.append(value)
                seen_options.add(identity)
        item['options'] = normalized_options if field_type in {'select', 'multiselect'} else []
        normalized.append(item)
    return normalized

def hydrate_registration_config(vendor_id, config, conn=None):
    """
    Hydrates registration configuration with dynamic data sources.
    Timetable shifts are exposed as a registration field so newly created
    shifts immediately become assignable from every registration client.
    """
    if not isinstance(config, list):
        return config

    updated_config = list(config)
    conn_internal = None
    if conn is None:
        from db_factory import get_db_connection
        conn_internal = get_db_connection()
        conn = conn_internal

    hydrated_config = []
    cached_depts = None
    cached_shifts = None
    cached_hostel_branches = None
    cached_hostel_years = None
    has_shift_field = False
    has_branch_field = False
    has_year_field = False
    vendor_vertical = ""
    try:
        vc = conn.cursor()
        vc.execute("SELECT vertical FROM vendors WHERE id = ?", (vendor_id,))
        vrow = vc.fetchone()
        if vrow:
            vendor_vertical = str(
                (vrow["vertical"] if hasattr(vrow, "keys") else vrow[0]) or ""
            ).strip().lower()
    except Exception:
        vendor_vertical = ""

    if vendor_vertical == 'hostel':
        cached_hostel_branches, cached_hostel_years = _fetch_hostel_branch_and_year_options(vendor_id, conn)

    for field in updated_config:
        if not isinstance(field, dict):
            hydrated_config.append(field)
            continue
            
        new_field = dict(field)
        new_field['type'] = str(new_field.get('type') or 'text').strip().lower() or 'text'
        source = new_field.get('options_source')
        field_name = str(new_field.get('field') or new_field.get('name') or '').strip()
        canonical_name = canonical_registration_field(field_name)
        if vendor_vertical == 'hostel' and (
            field_name.lower() == 'class_id'
            or canonical_name == 'class_id'
        ):
            # Room/Block allocation is managed separately on the Hostel Allocation map.
            new_field['required'] = False
        if vendor_vertical == 'hostel' and canonical_name in {'branch', 'stream', 'course'}:
            has_branch_field = True
            existing_opts = new_field.get('options') if isinstance(new_field.get('options'), list) else []
            merged = []
            seen_b = set()
            for opt in [*(cached_hostel_branches or []), *existing_opts]:
                val = str(opt or '').strip()
                key = val.casefold()
                if val and key not in seen_b:
                    seen_b.add(key)
                    merged.append(val)
            new_field['field'] = 'branch'
            new_field['name'] = 'branch'
            new_field['type'] = 'select'
            new_field['options'] = merged
            new_field['options_source'] = 'hostel_branches'
        if vendor_vertical == 'hostel' and canonical_name in {'academic_year', 'year', 'class_year', 'year_of_study', 'study_year'}:
            has_year_field = True
            new_field['field'] = 'academic_year'
            new_field['name'] = 'academic_year'
            new_field['label'] = new_field.get('label') or 'Academic Year'
            new_field['type'] = 'select'
            new_field['options'] = list(cached_hostel_years or ['Year 1', 'Year 2', 'Year 3', 'Year 4'])
            new_field['options_source'] = 'hostel_academic_years'
        is_shift_field = field_name.lower().replace('-', '_').replace(' ', '_') in {
            'shift', 'work_shift'
        }
        if is_shift_field:
            has_shift_field = True
            if cached_shifts is None:
                cached_shifts = _fetch_vendor_shifts(vendor_id, conn)
            # Faces and attendance persist this core value in ``faces.shift``.
            # Keep the registration key canonical even if an older schema used
            # labels such as "Work Shift".
            new_field['field'] = 'shift'
            new_field['name'] = 'shift'
            new_field['type'] = 'select'
            new_field['options'] = list(cached_shifts)
            new_field['options_source'] = 'company_shifts'
        # Other dynamic lists are populated only when the Superadmin explicitly
        # configured their source.
        if source == 'leave_departments':
            if cached_depts is None:
                cached_depts = _fetch_vendor_departments(vendor_id, conn)
            
            # Map departments to options
            new_field['options'] = list(cached_depts) if cached_depts else []
            logger.debug(f"Hydrated field {new_field.get('field')} with {len(new_field['options'])} departments for vendor {vendor_id}")

        hydrated_config.append(new_field)

    if vendor_vertical == 'hostel':
        if not has_branch_field and cached_hostel_branches:
            hydrated_config.append({
                'field': 'branch',
                'name': 'branch',
                'label': 'Branch',
                'type': 'select',
                'required': True,
                'enabled': True,
                'options_source': 'hostel_branches',
                'options': list(cached_hostel_branches),
            })
        if not has_year_field:
            hydrated_config.append({
                'field': 'academic_year',
                'name': 'academic_year',
                'label': 'Academic Year',
                'type': 'select',
                'required': False,
                'enabled': True,
                'options_source': 'hostel_academic_years',
                'options': list(cached_hostel_years or ['Year 1', 'Year 2', 'Year 3', 'Year 4']),
            })

    if not has_shift_field:
        if cached_shifts is None:
            cached_shifts = _fetch_vendor_shifts(vendor_id, conn)
        if cached_shifts:
            hydrated_config.append({
                'field': 'shift',
                'name': 'shift',
                'label': 'Shift',
                'type': 'select',
                'required': False,
                'enabled': True,
                'options_source': 'company_shifts',
                'options': list(cached_shifts),
            })
    
    if conn_internal:
        conn_internal.close()
    return hydrated_config


def _fetch_hostel_branch_and_year_options(vendor_id, conn=None):
    """Return active TapInX hostel branches and dynamic Year 1..max(duration_years) options."""
    should_close = False
    if conn is None:
        from db_factory import get_db_connection
        conn = get_db_connection()
        should_close = True

    names = []
    seen = set()
    max_duration = 0
    try:
        c = conn.cursor()
        is_pg = bool(getattr(conn, "_is_pg", False))
        try:
            if is_pg:
                c.execute("SAVEPOINT sp_hostel_branches")
            c.execute(
                """SELECT name, duration_years FROM hostel_branches
                    WHERE vendor_id = ? AND COALESCE(is_active, 1) = 1
                    ORDER BY name ASC""",
                (vendor_id,),
            )
            rows = c.fetchall() or []
            if is_pg:
                c.execute("RELEASE SAVEPOINT sp_hostel_branches")
            for row in rows:
                b_name = str((row["name"] if hasattr(row, "keys") else row[0]) or "").strip()
                dur_raw = row["duration_years"] if hasattr(row, "keys") else row[1]
                try:
                    dur = int(dur_raw or 0)
                except (TypeError, ValueError):
                    dur = 0
                if dur > max_duration:
                    max_duration = dur
                if b_name and b_name.casefold() not in seen:
                    seen.add(b_name.casefold())
                    names.append(b_name)
        except Exception as exc:
            logger.debug("hostel_branches lookup skipped for vendor %s: %s", vendor_id, exc)
            if is_pg:
                try:
                    c.execute("ROLLBACK TO SAVEPOINT sp_hostel_branches")
                except Exception:
                    pass

        for dept in (_fetch_vendor_departments(vendor_id, conn) or []):
            val = str(dept or "").strip()
            if val and val.casefold() not in seen:
                seen.add(val.casefold())
                names.append(val)
    except Exception as exc:
        logger.debug("Could not hydrate hostel branch options for vendor %s: %s", vendor_id, exc)
    finally:
        if should_close:
            conn.close()

    if max_duration < 1:
        max_duration = 4
    year_options = [f"Year {i}" for i in range(1, max_duration + 1)]
    return names, year_options


def _fetch_vendor_shifts(vendor_id, conn=None):
    """Return the vendor's active timetable shift names in display order."""
    should_close = False
    if conn is None:
        from db_factory import get_db_connection
        conn = get_db_connection()
        should_close = True

    try:
        c = conn.cursor()
        c.execute("SELECT shifts FROM companies WHERE vendor_id = ? ORDER BY id", (vendor_id,))
        rows = c.fetchall()
        names = []
        seen = set()
        for row in rows:
            raw_shifts = row[0] if row else None
            try:
                shifts = json.loads(raw_shifts) if isinstance(raw_shifts, str) else raw_shifts
            except (TypeError, ValueError, json.JSONDecodeError):
                shifts = []
            if not isinstance(shifts, list):
                continue
            for shift in shifts:
                if not isinstance(shift, dict) or shift.get('active', True) is False:
                    continue
                name = str(shift.get('name') or '').strip()
                key = name.casefold()
                if name and key not in seen:
                    seen.add(key)
                    names.append(name)
        return names
    except Exception as exc:
        logger.debug("Could not hydrate timetable shifts for vendor %s: %s", vendor_id, exc)
        return []
    finally:
        if should_close:
            conn.close()

def _fetch_vendor_departments(vendor_id, conn=None):
    """Fetches the list of departments for a given vendor."""
    from db_factory import get_db_connection
    import sqlite3
    
    should_close = False
    if conn is None:
        conn = get_db_connection()
        should_close = True
        
    try:
        c = conn.cursor()
        # Use simple select, handle both SQLite and Postgres
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute("SELECT departments FROM vendors WHERE id = %s", (vendor_id,))
        else:
            c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
            
        res = c.fetchone()
        if res and res[0]:
            try:
                return json.loads(res[0])
            except Exception as e:
                logger.error(f"Error parsing departments for vendor {vendor_id}: {e}")
                return []
        return []
    except Exception as e:
        logger.error(f"Error fetching departments for vendor {vendor_id}: {e}")
        return []
    finally:
        if should_close:
            conn.close()
