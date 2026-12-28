import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

logger = logging.getLogger(__name__)

_MONEY = Decimal("0.01")
_PERCENT_MIN = Decimal("0")
_PERCENT_MAX = Decimal("100")
# Statutory ceilings current from 17 Sep 2026 (PF) and 20 Nov 2026 (ESI).
PF_WAGE_CEILING = Decimal("25000")
ESI_WAGE_CEILING = Decimal("21000")


def validate_statutory_percentage(value, field, default):
    """Return a bounded statutory percentage suitable for payroll calculations."""
    if value in (None, ""):
        value = default
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} must be a number between 0 and 100")
    if not parsed.is_finite() or parsed < _PERCENT_MIN or parsed > _PERCENT_MAX:
        raise ValueError(f"{field} must be between 0 and 100")
    return float(parsed)


def validate_gratuity_threshold(value, default=5):
    """Validate the configurable completed-service threshold."""
    if value in (None, ""):
        value = default
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("gratuity_threshold_years must be a whole number between 0 and 100")
    if not parsed.is_finite() or parsed != parsed.to_integral_value() or parsed < 0 or parsed > 100:
        raise ValueError("gratuity_threshold_years must be a whole number between 0 and 100")
    return int(parsed)


def _money(value, field):
    try:
        parsed = Decimal(str(value or 0)).quantize(_MONEY, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} must be a valid non-negative amount")
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f"{field} must be a valid non-negative amount")
    return parsed


def _prorated_components(gross_pay, config):
    """Build salary components without ever changing attendance-earned gross pay.

    Stored component amounts describe the employee's salary mix. Daily-wage payroll
    can cover a partial month, so fixed component values must be scaled to the gross
    actually earned in the requested period rather than replacing that gross.
    """
    gross = _money(gross_pay, "gross_pay")
    configured = {
        "basic": _money(config.get("basic_salary"), "basic_salary"),
        "hra": _money(config.get("hra"), "hra"),
        "conveyance": _money(config.get("conveyance"), "conveyance"),
        "special_allowance": _money(config.get("special_allowance"), "special_allowance"),
    }
    configured_total = sum(configured.values(), Decimal("0"))
    if configured_total > 0:
        basic = (gross * configured["basic"] / configured_total).quantize(_MONEY, rounding=ROUND_HALF_UP)
        hra = (gross * configured["hra"] / configured_total).quantize(_MONEY, rounding=ROUND_HALF_UP)
        conveyance = (gross * configured["conveyance"] / configured_total).quantize(_MONEY, rounding=ROUND_HALF_UP)
    else:
        basic = (gross * Decimal("0.50")).quantize(_MONEY, rounding=ROUND_HALF_UP)
        hra = (gross * Decimal("0.20")).quantize(_MONEY, rounding=ROUND_HALF_UP)
        conveyance = Decimal("0.00")
    # Put the rounding remainder in the balancing component so the components
    # always reconcile exactly to attendance-earned gross.
    special = gross - basic - hra - conveyance
    if special < 0:
        # This is only possible through cent-level rounding on very small gross.
        hra += special
        special = Decimal("0.00")
    return gross, {
        "basic": basic,
        "hra": hra,
        "conveyance": conveyance,
        "special_allowance": special,
    }


def set_vendor_statutory_flags(cursor, vendor_id, enabled):
    """Set PF and ESI together for every employee in exactly one vendor."""
    flag = 1 if enabled else 0
    cursor.execute(
        "UPDATE faces SET pf_enabled = ?, esi_enabled = ? WHERE vendor_id = ?",
        (flag, flag, vendor_id),
    )
    return max(0, int(cursor.rowcount or 0))

def calculate_salary_breakdown(
    gross_pay,
    config,
    pf_percent=12.0,
    esi_percent=0.75,
    gratuity_percent=4.81,
    gratuity_threshold_years=5,
):
    """
    Calculates the bifurcation of gross salary into components and statutory deductions.
    config can contain:
    - basic_salary, hra, conveyance, special_allowance (overrides)
    - pf_enabled, esi_enabled, gratuity_enabled, professional_tax (flags/amounts)
    - tenure_years (for gratuity eligibility)
    """
    pf_percent = Decimal(str(validate_statutory_percentage(pf_percent, "pf_percentage", 12.0)))
    esi_percent = Decimal(str(validate_statutory_percentage(esi_percent, "esi_percentage", 0.75)))
    gratuity_percent = Decimal(str(validate_statutory_percentage(
        gratuity_percent, "gratuity_percentage", 4.81
    )))
    gratuity_threshold_years = validate_gratuity_threshold(gratuity_threshold_years)
    gross_calc, components = _prorated_components(gross_pay, config)
    basic = components["basic"]
    
    # 2. Statutory Deductions (Employee contribution)
    pf_employee = Decimal("0.00")
    if config.get('pf_enabled'):
        pf_basis = min(basic, PF_WAGE_CEILING)
        pf_employee = (pf_basis * pf_percent / Decimal("100")).quantize(_MONEY, rounding=ROUND_HALF_UP)
        
    esi_employee = Decimal("0.00")
    if config.get('esi_enabled') and gross_calc <= ESI_WAGE_CEILING:
        esi_employee = (gross_calc * esi_percent / Decimal("100")).quantize(_MONEY, rounding=ROUND_HALF_UP)
        
    pt = _money(config.get('professional_tax'), "professional_tax")
    
    # 3. Provisions (Employer contribution/cost factors)
    gratuity_cost = Decimal("0.00")
    if config.get('gratuity_enabled'):
        try:
            tenure = Decimal(str(config.get('tenure_years', 0) or 0))
        except (InvalidOperation, TypeError, ValueError):
            tenure = Decimal("0")
        if tenure >= gratuity_threshold_years:
            gratuity_cost = (basic * gratuity_percent / Decimal("100")).quantize(_MONEY, rounding=ROUND_HALF_UP)
        
    total_statutory = pf_employee + esi_employee + pt
    net_before_advances = gross_calc - total_statutory
    
    return {
        "components": {
            "basic": float(components["basic"]),
            "hra": float(components["hra"]),
            "conveyance": float(components["conveyance"]),
            "special_allowance": float(components["special_allowance"])
        },
        "deductions": {
            "pf": float(pf_employee),
            "esi": float(esi_employee),
            "pt": float(pt),
            "total_statutory": float(total_statutory)
        },
        "provisions": {
            "gratuity": float(gratuity_cost)
        },
        "gross": float(gross_calc),
        "net_before_advances": float(net_before_advances)
    }

def get_approved_advances(conn, person_id, month_str):
    """
    Fetch owner-approved advances that must be deducted from payroll.
    month_str: YYYY-MM
    """
    c = conn.cursor()
    # Support both PG and SQLite
    is_pg = getattr(conn, "_is_pg", False)
    if is_pg:
        c.execute("SELECT id, amount FROM advances WHERE person_id = %s AND deduction_month = %s AND status = 'approved'", (person_id, month_str))
    else:
        c.execute("SELECT id, amount FROM advances WHERE person_id = ? AND deduction_month = ? AND status = 'approved'", (person_id, month_str))
    return c.fetchall()


# Kept as a compatibility alias for older imports. The behavior is intentionally
# approved-only: pending owner requests are never payroll deductions.
get_pending_advances = get_approved_advances

def mark_advances_deducted(conn, advance_ids):
    if not advance_ids:
        return
    c = conn.cursor()
    is_pg = getattr(conn, "_is_pg", False)
    if is_pg:
        # Convert to tuple for IN clause
        if len(advance_ids) == 1:
            c.execute("UPDATE advances SET status = 'deducted' WHERE id = %s", (advance_ids[0],))
        else:
            c.execute("UPDATE advances SET status = 'deducted' WHERE id IN %s", (tuple(advance_ids),))
    else:
        placeholders = ', '.join(['?'] * len(advance_ids))
        c.execute(f"UPDATE advances SET status = 'deducted' WHERE id IN ({placeholders})", advance_ids)
    conn.commit()
