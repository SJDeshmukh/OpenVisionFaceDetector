"""Editable TapInX invoice configuration, validation, and PDF rendering."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
import json
import logging
import os
import re
import threading
from xml.sax.saxutils import escape


MAX_TEXT = 500
MAX_LONG_TEXT = 2_000
MAX_LINE_ITEMS = 8
MAX_KEY_VALUES = 7
MAX_NOTES = 5
MAX_PAYMENT_STAGES = 3
MAX_TAX_LINES = 3
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
logger = logging.getLogger(__name__)


class InvoiceValidationError(ValueError):
    pass


def ensure_invoice_configuration_tables(conn):
    """Create the small configuration tables for both SQLite and PostgreSQL."""
    c = conn.cursor()
    is_pg = getattr(conn, "_is_pg", False)
    if is_pg:
        c.execute(
            """CREATE TABLE IF NOT EXISTS invoice_profiles (
                vendor_id INTEGER PRIMARY KEY REFERENCES vendors(id) ON DELETE CASCADE,
                template_json TEXT NOT NULL,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS invoice_periods (
                id SERIAL PRIMARY KEY,
                vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                start_date DATE NOT NULL,
                end_date DATE NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(vendor_id, name, start_date, end_date)
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS invoice_sequences (
                financial_year TEXT PRIMARY KEY,
                last_value INTEGER NOT NULL
            )"""
        )
    else:
        c.execute(
            """CREATE TABLE IF NOT EXISTS invoice_profiles (
                vendor_id INTEGER PRIMARY KEY,
                template_json TEXT NOT NULL,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS invoice_periods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                start_date DATE NOT NULL,
                end_date DATE NOT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(vendor_id, name, start_date, end_date)
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS invoice_sequences (
                financial_year TEXT PRIMARY KEY,
                last_value INTEGER NOT NULL
            )"""
        )
    c.execute("CREATE INDEX IF NOT EXISTS idx_invoice_periods_vendor ON invoice_periods(vendor_id)")


def _text(value, field, limit=MAX_TEXT, required=False):
    value = "" if value is None else str(value).strip()
    if required and not value:
        raise InvoiceValidationError(f"{field} is required")
    if len(value) > limit:
        raise InvoiceValidationError(f"{field} must be at most {limit} characters")
    return value


def _iso_date(value, field):
    value = _text(value, field, 10, required=True)
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise InvoiceValidationError(f"{field} must be a valid YYYY-MM-DD date") from exc


def _email(value, field, required=False):
    value = _text(value, field, 254, required=required).lower()
    if value and ("\r" in value or "\n" in value or not EMAIL_PATTERN.fullmatch(value)):
        raise InvoiceValidationError(f"{field} must be a valid email address")
    return value


def _money(value, field, allow_zero=True):
    try:
        result = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvoiceValidationError(f"{field} must be a valid amount") from exc
    if not result.is_finite():
        raise InvoiceValidationError(f"{field} must be a valid amount")
    minimum = Decimal("0") if allow_zero else Decimal("0.01")
    if result < minimum or result > Decimal("999999999.99"):
        raise InvoiceValidationError(f"{field} is outside the allowed range")
    return result


def _quantity(value, field):
    try:
        result = Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvoiceValidationError(f"{field} must be a valid quantity") from exc
    if not result.is_finite():
        raise InvoiceValidationError(f"{field} must be a valid quantity")
    if result <= 0 or result > Decimal("1000000"):
        raise InvoiceValidationError(f"{field} must be greater than zero")
    return result


def _percentage(value, field):
    try:
        result = Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvoiceValidationError(f"{field} must be a valid percentage") from exc
    if not result.is_finite():
        raise InvoiceValidationError(f"{field} must be a valid percentage")
    if result < 0 or result > 100:
        raise InvoiceValidationError(f"{field} must be between 0 and 100")
    return result


def _key_values(value, field):
    if not isinstance(value, list) or len(value) > MAX_KEY_VALUES:
        raise InvoiceValidationError(f"{field} must be a list with at most {MAX_KEY_VALUES} entries")
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise InvoiceValidationError(f"{field}[{index}] must be an object")
        key = _text(item.get("key"), f"{field}[{index}].key", 80, required=True)
        val = _text(item.get("value"), f"{field}[{index}].value", MAX_LONG_TEXT)
        result.append({"key": key, "value": val})
    return result


def default_template(vendor):
    company_name = _text(vendor.get("company_name"), "vendor.company_name", 200) or "Vendor"
    contact = _text(vendor.get("contact_person"), "vendor.contact_person", 200)
    phone = _text(vendor.get("phone"), "vendor.phone", 100)
    email = _text(vendor.get("email"), "vendor.email", 200)
    bill_to = [{"key": "Company", "value": company_name}]
    if contact:
        bill_to.append({"key": "Attn", "value": contact})
    if email:
        bill_to.append({"key": "Email", "value": email})
    if phone:
        bill_to.append({"key": "Phone", "value": phone})
    return {
        "brand_name": "TapInX",
        "brand_tagline": "ATTENDANCE MANAGEMENT SYSTEM",
        "product_of": "A PRODUCT OF OpenVisionX",
        "invoice_title": "INVOICE",
        "invoice_badge": "SERVICE INVOICE",
        "number_prefix": "TPX",
        "currency": "INR",
        "recipient_email": _email(vendor.get("email"), "vendor.email"),
        "bill_from": [
            {"key": "Company", "value": "OpenVisionX (TapInX)"},
            {"key": "Name", "value": "Pratibha Jayant Deshmukh"},
            {"key": "Address", "value": "Govind Nagar, Nashik, Maharashtra, 422009"},
            {"key": "GSTIN", "value": "27BKEPD0576R1ZQ"},
            {"key": "Email", "value": "openvisionx@gmail.com"},
            {"key": "Phone", "value": "+91 93704 49595"},
        ],
        "bill_to": bill_to,
        "payment_details": [
            {"key": "Account name", "value": "Sudhanshu Jayant Deshmukh"},
            {"key": "Bank", "value": "State Bank of India"},
            {"key": "Branch", "value": "Govind Nagar, Nashik"},
            {"key": "Account no.", "value": "39868906010"},
            {"key": "IFSC", "value": "SBIN0061400"},
        ],
        "notes": [
            "Supplier is not registered under GST; no GST has been charged on this invoice.",
            "Please quote the invoice number in your payment reference.",
        ],
        "signatory_label": "Authorised signatory",
        "signatory_name": "For OpenVisionX (TapInX)",
        "footer_thanks": "Thank you for choosing TapInX.",
        "footer_product": "TapInX | An OpenVisionX product",
    }


def validate_template(raw, fallback):
    if not isinstance(raw, dict):
        raise InvoiceValidationError("template must be an object")
    merged = deepcopy(fallback)
    for key, limit in {
        "brand_name": 100,
        "brand_tagline": 150,
        "product_of": 150,
        "invoice_title": 80,
        "invoice_badge": 80,
        "number_prefix": 20,
        "currency": 10,
        "signatory_label": 100,
        "signatory_name": 200,
        "footer_thanks": 200,
        "footer_product": 200,
    }.items():
        if key in raw:
            merged[key] = _text(raw.get(key), f"template.{key}", limit, required=key in {"brand_name", "invoice_title", "number_prefix"})
    if "recipient_email" in raw:
        merged["recipient_email"] = _email(raw.get("recipient_email"), "template.recipient_email", required=True)
    for key in ("bill_from", "bill_to", "payment_details"):
        if key in raw:
            merged[key] = _key_values(raw[key], f"template.{key}")
    if len(merged["payment_details"]) > 6:
        raise InvoiceValidationError("template.payment_details must contain at most 6 entries")
    if "notes" in raw:
        if not isinstance(raw["notes"], list) or len(raw["notes"]) > MAX_NOTES:
            raise InvoiceValidationError(f"template.notes must contain at most {MAX_NOTES} entries")
        merged["notes"] = [_text(item, "template.notes", MAX_LONG_TEXT, required=True) for item in raw["notes"]]
    return merged


def calculate_subscription(vendor, subscription):
    max_employees = int(subscription.get("max_employees") or 0)
    max_devices = int(subscription.get("max_users") or 0)
    employee_rate = _money(subscription.get("cost_per_employee") or 0, "cost_per_employee")
    device_rate = _money(subscription.get("cost_per_user") or 0, "cost_per_user")
    setup_fee = _money(subscription.get("setup_fee") or 0, "setup_fee") if not subscription.get("setup_fee_paid") else Decimal("0")
    items = []
    if max_employees and employee_rate:
        items.append({"description": "TapInX employee subscription", "details": f"Configured access for {max_employees} employees", "sac": "998314", "qty": max_employees, "unit_price": float(employee_rate), "source": "employees"})
    if max_devices and device_rate:
        items.append({"description": "TapInX device subscription", "details": f"Configured access for {max_devices} devices", "sac": "998314", "qty": max_devices, "unit_price": float(device_rate), "source": "devices"})
    if setup_fee:
        items.append({"description": "Setup and configuration", "details": "One-time TapInX setup, configuration and deployment", "sac": "998314", "qty": 1, "unit_price": float(setup_fee), "source": "setup_fee"})
    if not items:
        items.append({"description": "TapInX Attendance Management System", "details": "Subscription and support services", "sac": "998314", "qty": 1, "unit_price": 0, "source": "custom"})
    return items


def fiscal_year_label(day):
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def proposed_number(prefix, invoice_count, invoice_day=None):
    invoice_day = invoice_day or date.today()
    safe_prefix = re.sub(r"[^A-Za-z0-9_-]", "", prefix or "TPX")[:20] or "TPX"
    return f"{safe_prefix}/{fiscal_year_label(invoice_day)}/{invoice_count + 1:03d}"


def _existing_sequence_max(conn, financial_year):
    """Find the highest legacy suffix before the global sequence is initialized."""
    c = conn.cursor()
    c.execute("SELECT details FROM invoices")
    pattern = re.compile(rf"^[^/]+/{re.escape(financial_year)}/(\d+)$")
    highest = 0
    for row in c.fetchall():
        raw = row["details"] if hasattr(row, "keys") else row[0]
        try:
            details = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        number = str((details.get("invoice_document") or {}).get("invoice_number") or "")
        match = pattern.fullmatch(number)
        if match:
            highest = max(highest, int(match.group(1)))
    return highest


def peek_invoice_number(conn, prefix, invoice_day=None):
    """Preview the next global number without consuming it."""
    invoice_day = invoice_day or date.today()
    financial_year = fiscal_year_label(invoice_day)
    ensure_invoice_configuration_tables(conn)
    c = conn.cursor()
    c.execute("SELECT last_value FROM invoice_sequences WHERE financial_year = ?", (financial_year,))
    row = c.fetchone()
    last_value = int(row[0]) if row else _existing_sequence_max(conn, financial_year)
    return proposed_number(prefix, last_value, invoice_day)


def allocate_invoice_number(conn, prefix, invoice_day=None):
    """Atomically allocate a tenant-independent sequence number in the active transaction."""
    invoice_day = invoice_day or date.today()
    financial_year = fiscal_year_label(invoice_day)
    ensure_invoice_configuration_tables(conn)
    c = conn.cursor()
    c.execute("SELECT last_value FROM invoice_sequences WHERE financial_year = ?", (financial_year,))
    if not c.fetchone():
        initial_value = _existing_sequence_max(conn, financial_year)
        c.execute(
            "INSERT INTO invoice_sequences (financial_year, last_value) VALUES (?, ?) "
            "ON CONFLICT(financial_year) DO NOTHING",
            (financial_year, initial_value),
        )
    c.execute(
        "UPDATE invoice_sequences SET last_value = last_value + 1 "
        "WHERE financial_year = ? RETURNING last_value",
        (financial_year,),
    )
    row = c.fetchone()
    if not row:
        raise RuntimeError("Unable to allocate invoice sequence")
    next_value = int(row[0])
    safe_prefix = re.sub(r"[^A-Za-z0-9_-]", "", prefix or "TPX")[:20] or "TPX"
    return f"{safe_prefix}/{financial_year}/{next_value:03d}"


def draft_document(template, line_items, invoice_count, period=None, invoice_number=None):
    today = date.today()
    return {
        "invoice_number": invoice_number or proposed_number(template.get("number_prefix"), invoice_count, today),
        "invoice_date": today.isoformat(),
        "due_date": (today + timedelta(days=7)).isoformat(),
        "due_date_label": "Within 7 days",
        "reference": period.get("name", "") if period else "",
        "recipient_email": template.get("recipient_email", ""),
        "template": deepcopy(template),
        "line_items": deepcopy(line_items),
        "gst_label": "Not applicable",
        "tax_lines": [
            {"label": "CGST", "rate": 0, "amount": 0},
            {"label": "SGST", "rate": 0, "amount": 0},
        ],
        "payment_schedule": [],
    }


def validate_document(raw, fallback):
    if not isinstance(raw, dict):
        raise InvoiceValidationError("invoice must be an object")
    template = validate_template(raw.get("template", fallback["template"]), fallback["template"])
    invoice_date = _iso_date(raw.get("invoice_date"), "invoice.invoice_date")
    due_date = _iso_date(raw.get("due_date"), "invoice.due_date")
    if due_date < invoice_date:
        raise InvoiceValidationError("invoice.due_date cannot be before invoice.invoice_date")
    line_items = raw.get("line_items")
    if not isinstance(line_items, list) or not line_items or len(line_items) > MAX_LINE_ITEMS:
        raise InvoiceValidationError(f"invoice.line_items must contain 1 to {MAX_LINE_ITEMS} items")
    normalized_items = []
    total = Decimal("0")
    for index, item in enumerate(line_items):
        if not isinstance(item, dict):
            raise InvoiceValidationError(f"invoice.line_items[{index}] must be an object")
        qty = _quantity(item.get("qty"), f"invoice.line_items[{index}].qty")
        unit_price = _money(item.get("unit_price"), f"invoice.line_items[{index}].unit_price")
        amount = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        total += amount
        normalized_items.append({
            "description": _text(item.get("description"), f"invoice.line_items[{index}].description", 300, required=True),
            "details": _text(item.get("details"), f"invoice.line_items[{index}].details", MAX_LONG_TEXT),
            "sac": _text(item.get("sac"), f"invoice.line_items[{index}].sac", 30),
            "qty": float(qty),
            "unit_price": float(unit_price),
            "amount": float(amount),
            "source": _text(item.get("source"), f"invoice.line_items[{index}].source", 50),
        })
    if total > Decimal("999999999.99"):
        raise InvoiceValidationError("invoice subtotal exceeds the allowed range")
    tax_lines = raw.get("tax_lines", [])
    if not isinstance(tax_lines, list) or len(tax_lines) > MAX_TAX_LINES:
        raise InvoiceValidationError(f"invoice.tax_lines must contain at most {MAX_TAX_LINES} taxes")
    normalized_taxes = []
    tax_total = Decimal("0")
    for index, item in enumerate(tax_lines):
        if not isinstance(item, dict):
            raise InvoiceValidationError(f"invoice.tax_lines[{index}] must be an object")
        tax_amount = _money(item.get("amount"), f"invoice.tax_lines[{index}].amount")
        tax_total += tax_amount
        normalized_taxes.append({
            "label": _text(item.get("label"), f"invoice.tax_lines[{index}].label", 40, required=True),
            "rate": float(_percentage(item.get("rate"), f"invoice.tax_lines[{index}].rate")),
            "amount": float(tax_amount),
        })
    grand_total = total + tax_total
    if grand_total > Decimal("999999999.99"):
        raise InvoiceValidationError("invoice total exceeds the allowed range")
    schedule = raw.get("payment_schedule", [])
    if not isinstance(schedule, list) or len(schedule) > MAX_PAYMENT_STAGES:
        raise InvoiceValidationError(f"invoice.payment_schedule must contain at most {MAX_PAYMENT_STAGES} stages")
    normalized_schedule = []
    for index, item in enumerate(schedule):
        if not isinstance(item, dict):
            raise InvoiceValidationError(f"invoice.payment_schedule[{index}] must be an object")
        normalized_schedule.append({
            "label": _text(item.get("label"), f"invoice.payment_schedule[{index}].label", 200, required=True),
            "note": _text(item.get("note"), f"invoice.payment_schedule[{index}].note", 300),
            "amount": float(_money(item.get("amount"), f"invoice.payment_schedule[{index}].amount")),
        })
    return {
        "invoice_number": _text(raw.get("invoice_number"), "invoice.invoice_number", 80, required=True),
        "invoice_date": invoice_date,
        "due_date": due_date,
        "due_date_label": _text(raw.get("due_date_label"), "invoice.due_date_label", 100),
        "reference": _text(raw.get("reference"), "invoice.reference", 300),
        "recipient_email": _email(
            raw.get("recipient_email", template.get("recipient_email")),
            "invoice.recipient_email",
            required=True,
        ),
        "gst_label": _text(raw.get("gst_label"), "invoice.gst_label", 100),
        "template": template,
        "line_items": normalized_items,
        "tax_lines": normalized_taxes,
        "payment_schedule": normalized_schedule,
        "subtotal": float(total),
        "tax_total": float(tax_total),
        "amount": float(grand_total),
        "amount_in_words": amount_in_words(grand_total),
    }


def _email_header(value, fallback, limit=240):
    value = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
    value = re.sub(r"\s+", " ", value)
    return (value or fallback)[:limit]


def _email_period_label(period, document):
    period = period or {}
    try:
        start = date.fromisoformat(str(period.get("start_date") or ""))
        end = date.fromisoformat(str(period.get("end_date") or ""))
    except ValueError:
        start = end = None
    if start and end:
        if start.year == end.year and start.month == end.month:
            return start.strftime("%B %Y"), f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"
        return f"{start.strftime('%d %b %Y')} – {end.strftime('%d %b %Y')}", f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"
    reference = _email_header(document.get("reference"), "the selected billing period", 120)
    return reference, reference


def build_invoice_email(vendor, document, period=None):
    """Build safe, vendor- and period-aware invoice email content."""
    vendor_name = _email_header(vendor.get("company_name"), "Valued Customer", 160)
    contact_name = _email_header(vendor.get("contact_person"), "", 120)
    recipient = _email(document.get("recipient_email"), "invoice.recipient_email", required=True)
    invoice_number = _email_header(document.get("invoice_number"), "Invoice", 80)
    period_name = _email_header((period or {}).get("name"), "Service", 80)
    period_label, period_range = _email_period_label(period, document)
    invoice_date = date.fromisoformat(str(document.get("invoice_date"))).strftime("%d %b %Y")
    due_date = date.fromisoformat(str(document.get("due_date"))).strftime("%d %b %Y")
    amount = _money(document.get("amount"), "invoice.amount")
    currency = _email_header((document.get("template") or {}).get("currency"), "INR", 10)
    greeting = contact_name or f"Accounts Team at {vendor_name}"
    subject = _email_header(
        f"TapInX {period_name} Invoice {invoice_number} — {period_label} — {vendor_name}",
        f"TapInX Invoice {invoice_number}",
    )
    body = (
        f"Dear {greeting},\n\n"
        f"Please find attached the TapInX {period_name.lower()} invoice for {vendor_name}, "
        f"covering {period_range}.\n\n"
        f"Invoice number: {invoice_number}\n"
        f"Invoice date: {invoice_date}\n"
        f"Due date: {due_date}\n"
        f"Amount due: {currency} {amount:,.2f}\n\n"
        "Kindly quote the invoice number in your payment reference. If you have any questions "
        "about this invoice, please reply to this email and our team will assist you.\n\n"
        "Warm regards,\nTapInX Billing Team\nOpenVisionX"
    )
    html = (
        f"<p>Dear {escape(greeting)},</p>"
        f"<p>Please find attached the TapInX {escape(period_name.lower())} invoice for "
        f"<strong>{escape(vendor_name)}</strong>, covering {escape(period_range)}.</p>"
        "<table style='border-collapse:collapse'>"
        f"<tr><td style='padding:4px 18px 4px 0'>Invoice number</td><td><strong>{escape(invoice_number)}</strong></td></tr>"
        f"<tr><td style='padding:4px 18px 4px 0'>Invoice date</td><td>{escape(invoice_date)}</td></tr>"
        f"<tr><td style='padding:4px 18px 4px 0'>Due date</td><td>{escape(due_date)}</td></tr>"
        f"<tr><td style='padding:4px 18px 4px 0'>Amount due</td><td><strong>{escape(currency)} {amount:,.2f}</strong></td></tr>"
        "</table>"
        f"<p>Kindly quote <strong>{escape(invoice_number)}</strong> in your payment reference. "
        "If you have any questions about this invoice, please reply to this email and our team will assist you.</p>"
        "<p>Warm regards,<br><strong>TapInX Billing Team</strong><br>OpenVisionX</p>"
    )
    safe_number = re.sub(r"[^A-Za-z0-9_-]+", "-", invoice_number).strip("-") or "Invoice"
    return {
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "html": html,
        "filename": f"TapInX_Invoice_{safe_number}.pdf",
    }


def record_invoice_email_status(invoice_id, status, *, message_id=None, error=None):
    """Persist delivery status in the immutable invoice snapshot metadata."""
    from utils import get_db_connection

    logger.info("Invoice email status update invoice_id=%s status=%s", invoice_id, status)
    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT details FROM invoices WHERE id = ?", (invoice_id,))
        row = c.fetchone()
        if not row:
            logger.warning("Invoice email status update skipped: invoice_id=%s was not found", invoice_id)
            return
        raw = row["details"] if hasattr(row, "keys") else row[0]
        details = load_json(raw, {})
        delivery = dict(details.get("email_delivery") or {})
        delivery.update({"status": status})
        if message_id:
            delivery["message_id"] = str(message_id)
        if error:
            delivery["error"] = str(error)[:500]
        else:
            delivery.pop("error", None)
        details["email_delivery"] = delivery
        c.execute("UPDATE invoices SET details = ? WHERE id = ?", (json.dumps(details), invoice_id))
        conn.commit()
        logger.info("Invoice email status persisted invoice_id=%s status=%s", invoice_id, status)
    except Exception:
        conn.rollback()
        logger.exception("Unable to record invoice email status for invoice %s", invoice_id)
    finally:
        conn.close()


def deliver_invoice_email(invoice_id):
    """Render and send one stored invoice without trusting request-time content."""
    from services.email_service import send_email
    from utils import get_db_connection

    logger.info("Invoice email delivery started invoice_id=%s", invoice_id)
    conn = get_db_connection()
    conn.row_factory = __import__("sqlite3").Row
    try:
        c = conn.cursor()
        c.execute(
            "SELECT i.details, i.vendor_id, v.company_name, v.contact_person "
            "FROM invoices i JOIN vendors v ON v.id = i.vendor_id WHERE i.id = ?",
            (invoice_id,),
        )
        row = c.fetchone()
        if not row:
            raise LookupError("Invoice not found")
        data = dict(row)
    finally:
        conn.close()
    details = load_json(data.get("details"), {})
    document = details.get("invoice_document")
    if not isinstance(document, dict):
        raise InvoiceValidationError("Invoice has no printable document snapshot")
    message = build_invoice_email(data, document, details.get("billing_period"))
    logger.info(
        "Invoice email prepared invoice_id=%s vendor_id=%s recipient=%s invoice_number=%s",
        invoice_id,
        data["vendor_id"],
        message["recipient"],
        document.get("invoice_number"),
    )

    # A retry after a worker restart must not resend an invoice already logged as sent.
    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT 1 FROM vendor_email_logs WHERE vendor_id = ? AND recipient = ? "
            "AND subject = ? AND email_type = 'invoice' AND status = 'sent' LIMIT 1",
            (data["vendor_id"], message["recipient"], message["subject"]),
        )
        already_sent = bool(c.fetchone())
    finally:
        conn.close()
    if already_sent:
        logger.info("Invoice email already sent; skipping duplicate invoice_id=%s recipient=%s", invoice_id, message["recipient"])
        record_invoice_email_status(invoice_id, "sent")
        return {"status": "already_sent", "recipient": message["recipient"]}

    record_invoice_email_status(invoice_id, "sending")
    pdf = render_invoice_pdf(document, details.get("billing_period"))
    logger.info("Invoice PDF rendered for email invoice_id=%s bytes=%s", invoice_id, len(pdf.getvalue()))
    message_id = send_email(
        message["subject"],
        message["body"],
        message["recipient"],
        [{"filename": message["filename"], "content": pdf.getvalue(), "mimetype": "application/pdf"}],
        html_body=message["html"],
        vendor_id=data["vendor_id"],
        email_type="invoice",
    )
    record_invoice_email_status(invoice_id, "sent", message_id=message_id)
    logger.info("Invoice email delivery completed invoice_id=%s recipient=%s", invoice_id, message["recipient"])
    return {"status": "sent", "recipient": message["recipient"], "message_id": message_id}


def queue_invoice_email(invoice_id):
    """Queue delivery, with a local background fallback when the broker is unavailable."""
    logger.info("Queueing invoice email invoice_id=%s queue=reports", invoice_id)
    record_invoice_email_status(invoice_id, "queued")
    try:
        from tasks import send_invoice_email_task
        queued_task = send_invoice_email_task.apply_async(args=[invoice_id], queue="reports")
        logger.info("Invoice email queued invoice_id=%s task_id=%s queue=reports", invoice_id, queued_task.id)
        return "queued"
    except Exception as exc:
        logger.warning("Invoice email could not be queued invoice_id=%s error=%s; using local delivery fallback", invoice_id, exc, exc_info=True)

    def _deliver():
        try:
            deliver_invoice_email(invoice_id)
        except Exception as exc:
            record_invoice_email_status(invoice_id, "failed", error=exc)
            logger.exception("Invoice email delivery failed for invoice %s", invoice_id)

    record_invoice_email_status(invoice_id, "queued_local")
    try:
        threading.Thread(target=_deliver, daemon=True, name=f"invoice-email-{invoice_id}").start()
        logger.info("Invoice email local fallback started invoice_id=%s", invoice_id)
    except Exception as exc:
        record_invoice_email_status(invoice_id, "failed", error=exc)
        logger.exception("Unable to start local invoice email delivery for invoice %s", invoice_id)
        return "failed"
    return "queued_local"


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _under_thousand(number):
    words = []
    if number >= 100:
        words.extend([_ONES[number // 100], "Hundred"])
        number %= 100
    if number >= 20:
        words.append(_TENS[number // 10])
        number %= 10
    if number:
        words.append(_ONES[number])
    return " ".join(words)


def amount_in_words(amount):
    amount = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    if rupees == 0:
        words = "Zero"
    else:
        parts = []
        for divisor, label in ((10_000_000, "Crore"), (100_000, "Lakh"), (1_000, "Thousand")):
            value, rupees = divmod(rupees, divisor)
            if value:
                parts.extend([_under_thousand(value), label])
        if rupees:
            parts.append(_under_thousand(rupees))
        words = " ".join(parts)
    suffix = f" and { _under_thousand(paise) } Paise" if paise else ""
    return f"Rupees {words}{suffix} Only"


def _value_for(entries, key, default=""):
    for item in entries or []:
        if str(item.get("key", "")).lower() == key.lower():
            return str(item.get("value", ""))
    return default


def render_invoice_pdf(document, period=None):
    """Render the branded, single-page TapInX marketing invoice."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Paragraph, Table, TableStyle
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    page_width, page_height = A4
    c = canvas.Canvas(buffer, pagesize=A4)
    navy = colors.HexColor("#1c1738")
    pink = colors.HexColor("#e83d74")
    purple = colors.HexColor("#8267ff")
    muted = colors.HexColor("#6b6781")
    pale = colors.HexColor("#f5f2fa")
    border = colors.HexColor("#ddd8eb")
    font = "Helvetica"
    font_bold = "Helvetica-Bold"
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if os.path.exists(font_path):
        pdfmetrics.registerFont(TTFont("InvoiceSans", font_path))
        font = "InvoiceSans"
    if os.path.exists(bold_path):
        pdfmetrics.registerFont(TTFont("InvoiceSans-Bold", bold_path))
        font_bold = "InvoiceSans-Bold"

    template = document["template"]
    asset_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets", "invoice"))

    def asset(name):
        candidate = os.path.abspath(os.path.join(asset_dir, name))
        if not candidate.startswith(asset_dir + os.sep) or not os.path.isfile(candidate):
            return None
        return candidate

    def draw_image(name, x, y, width, height):
        path = asset(name)
        if path:
            c.drawImage(ImageReader(path), x, y, width, height, preserveAspectRatio=True, anchor="c", mask="auto")

    def draw_fit(text, x, y, max_width, size, *, bold=False, align="left", color=navy):
        value = str(text or "")
        face = font_bold if bold else font
        current_size = size
        while current_size > 5.5 and pdfmetrics.stringWidth(value, face, current_size) > max_width:
            current_size -= 0.25
        if pdfmetrics.stringWidth(value, face, current_size) > max_width:
            while value and pdfmetrics.stringWidth(value + "…", face, current_size) > max_width:
                value = value[:-1]
            value += "…"
        c.setFont(face, current_size)
        c.setFillColor(color)
        if align == "right":
            c.drawRightString(x, y, value)
        elif align == "center":
            c.drawCentredString(x, y, value)
        else:
            c.drawString(x, y, value)

    def display_date(value):
        try:
            return date.fromisoformat(str(value)).strftime("%d %b %Y")
        except (TypeError, ValueError):
            return str(value or "")

    # Header band, logo lock-up, and the two-colour brand rule.
    c.setFillColor(navy)
    c.rect(0, page_height - 46.2 * mm, page_width, 46.2 * mm, fill=1, stroke=0)
    try:
        c.saveState()
        gradient_path = c.beginPath()
        gradient_path.rect(0, page_height - 46.9 * mm, page_width, 0.7 * mm)
        c.clipPath(gradient_path, stroke=0, fill=0)
        c.linearGradient(0, page_height - 46.9 * mm, page_width, page_height - 46.9 * mm, (pink, purple), extend=True)
        c.restoreState()
    except AttributeError:
        c.setFillColor(pink)
        c.rect(0, page_height - 46.9 * mm, page_width / 2, 0.7 * mm, fill=1, stroke=0)
        c.setFillColor(purple)
        c.rect(page_width / 2, page_height - 46.9 * mm, page_width / 2, 0.7 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.roundRect(14 * mm, page_height - 29 * mm, 22 * mm, 22 * mm, 4.5 * mm, fill=1, stroke=0)
    draw_image("tapinx-mark.png", 16.7 * mm, page_height - 26.3 * mm, 16.6 * mm, 16.6 * mm)
    draw_fit(template["brand_name"], 42 * mm, page_height - 16.5 * mm, 76 * mm, 31, bold=True, color=colors.white)
    draw_fit(template.get("brand_tagline", ""), 42.5 * mm, page_height - 21.9 * mm, 77 * mm, 7.2, color=colors.HexColor("#ccc8d8"))
    c.setStrokeColor(colors.HexColor("#5c5573"))
    c.setLineWidth(0.4)
    c.line(42 * mm, page_height - 24.6 * mm, 118 * mm, page_height - 24.6 * mm)
    draw_image("openvisionx-mark.png", 42 * mm, page_height - 34.2 * mm, 9 * mm, 9 * mm)
    product_of = str(template.get("product_of", "A PRODUCT OF OpenVisionX") or "")
    product_prefix, separator, product_brand = product_of.rpartition(" ")
    if not separator:
        product_prefix, product_brand = "", product_of
    draw_fit(product_prefix, 52.5 * mm, page_height - 29.5 * mm, 50 * mm, 6.5, color=colors.HexColor("#ccc8d8"))
    draw_fit(product_brand, 52.5 * mm, page_height - 34.0 * mm, 52 * mm, 13.5, bold=True, color=colors.white)
    draw_fit(template.get("invoice_title", "INVOICE"), page_width - 14 * mm, page_height - 17.6 * mm, 65 * mm, 31, bold=True, align="right", color=colors.white)
    badge = template.get("invoice_badge", "")
    if badge:
        c.setFillColor(pink)
        c.roundRect(page_width - 54 * mm, page_height - 27 * mm, 40 * mm, 7 * mm, 3.5 * mm, fill=1, stroke=0)
        draw_fit(badge, page_width - 34 * mm, page_height - 24.4 * mm, 35 * mm, 7.3, bold=True, align="center", color=colors.white)

    def label_value(x, y, label, value, width):
        draw_fit(label.upper(), x, y, width, 6.3, bold=True, color=muted)
        draw_fit(value, x, y - 6.2 * mm, width, 9.4, bold=True)

    c.setFillColor(colors.HexColor("#e5e3ea")); c.setStrokeColor(colors.HexColor("#e5e3ea"))
    c.roundRect(14 * mm, page_height - 54.0 * mm, page_width - 28 * mm, 15.5 * mm, 2.5 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white); c.setStrokeColor(border)
    c.roundRect(14 * mm, page_height - 52.7 * mm, page_width - 28 * mm, 15.5 * mm, 2.5 * mm, fill=1, stroke=1)
    header_y = page_height - 42.4 * mm
    label_value(20 * mm, header_y, "Invoice no.", document["invoice_number"], 38 * mm)
    label_value(63 * mm, header_y, "Invoice date", display_date(document["invoice_date"]), 34 * mm)
    label_value(102 * mm, header_y, "Due date", document.get("due_date_label") or display_date(document["due_date"]), 30 * mm)
    label_value(138 * mm, header_y, "Reference", document.get("reference", ""), 53 * mm)

    styles = getSampleStyleSheet()
    normal = ParagraphStyle("invoiceNormal", parent=styles["Normal"], fontName=font, fontSize=8.2, leading=11.3, textColor=muted)
    small_bold = ParagraphStyle("invoiceBold", parent=normal, fontName=font_bold, fontSize=10.5, leading=13, textColor=navy)
    section = ParagraphStyle("invoiceSection", parent=normal, fontName=font_bold, fontSize=7.5, leading=9, textColor=pink)

    def party_box(x, y, title, entries):
        c.setFillColor(colors.white); c.setStrokeColor(border)
        c.roundRect(x, y, 88.5 * mm, 43.2 * mm, 2.5 * mm, fill=1, stroke=1)
        c.setFillColor(pink); c.rect(x, y + 3.6 * mm, 0.8 * mm, 36 * mm, fill=1, stroke=0)
        flow = [Paragraph(escape(title), section), Paragraph(" ", ParagraphStyle("partyGap", parent=normal, fontSize=2, leading=3))]
        for index, item in enumerate(entries[:7]):
            val = str(item.get("value", ""))
            if not val:
                continue
            key = str(item.get("key", ""))
            text = escape(val) if key.lower() in {"company", "name", "address"} else f"{escape(key)}: {escape(val)}"
            flow.append(Paragraph(text, small_bold if index == 0 else normal))
        table = Table([[flow]], colWidths=[81 * mm], rowHeights=[39 * mm])
        table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5.3 * mm), ("TOPPADDING", (0, 0), (-1, -1), 2.5 * mm)]))
        table.wrapOn(c, 81 * mm, 39 * mm); table.drawOn(c, x, y + 2 * mm)

    party_y = page_height - 101.4 * mm
    party_box(14 * mm, party_y, "BILLED BY", template.get("bill_from", []))
    party_box(107.5 * mm, party_y, "BILLED TO", template.get("bill_to", []))

    table_y = page_height - 107.8 * mm
    white_section = ParagraphStyle("invoiceSectionWhite", parent=section, textColor=colors.white)
    item_body = ParagraphStyle("invoiceItem", parent=normal, fontSize=8, leading=11)
    item_title = ParagraphStyle("invoiceItemTitle", parent=item_body, fontName=font_bold, fontSize=10, leading=13, textColor=navy)
    rows = [[Paragraph("DESCRIPTION", white_section), Paragraph("SAC", white_section), Paragraph("QTY", white_section), Paragraph("AMOUNT", white_section)]]
    for item in document["line_items"][:8]:
        desc = f"<font name='{font_bold}' color='#1c1738' size='10'>{escape(item['description'])}</font>"
        if item.get("details"):
            desc += f"<br/><font color='#6b6781' size='8'>{escape(item['details'])}</font>"
        rows.append([Paragraph(desc, item_body), item.get("sac", ""), f"{item['qty']:g}", f"₹{item['amount']:,.2f}"])
    item_count = max(1, len(document["line_items"][:8]))
    row_heights = [9.3 * mm] + ([27 * mm] if item_count == 1 else [None] * item_count)
    invoice_table = Table(rows, colWidths=[116 * mm, 22 * mm, 15 * mm, 29 * mm], rowHeights=row_heights, repeatRows=1)
    invoice_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), font_bold), ("FONTNAME", (1, 1), (-1, -1), font),
        ("FONTSIZE", (0, 0), (-1, -1), 8), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, 0), 3 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 3 * mm), ("TOPPADDING", (0, 1), (-1, -1), 4 * mm),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 5 * mm), ("LEFTPADDING", (0, 0), (0, -1), 5 * mm),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 5 * mm), ("LINEBELOW", (0, 1), (-1, -1), 0.4, border),
    ]))
    _, table_h = invoice_table.wrap(page_width - 28 * mm, 60 * mm)
    invoice_table.drawOn(c, 14 * mm, table_y - table_h)
    after_items = table_y - table_h - 5 * mm

    draw_fit("AMOUNT IN WORDS", 14 * mm, after_items, 70 * mm, 6.8, bold=True, color=muted)
    draw_fit(document["amount_in_words"], 14 * mm, after_items - 6 * mm, 92 * mm, 9.6, bold=True)
    schedule = document.get("payment_schedule") or []
    totals_x = 121.5 * mm
    subtotal = Decimal(str(document.get("subtotal", document["amount"])))
    total_rows = [("Subtotal", f"₹{subtotal:,.2f}", False)]
    tax_lines = document.get("tax_lines") or []
    if tax_lines:
        for tax in tax_lines[:MAX_TAX_LINES]:
            rate = Decimal(str(tax.get("rate") or 0))
            rate_label = f"{rate.normalize():f}" if rate else "0"
            total_rows.append((f"{tax.get('label', 'Tax')} ({rate_label}%)", f"₹{Decimal(str(tax.get('amount') or 0)):,.2f}", False))
    elif document.get("gst_label"):
        total_rows.append(("GST", document.get("gst_label", ""), False))
    total_rows.append(("Grand total", f"₹{Decimal(str(document['amount'])):,.2f}", True))
    for index, (label, value, is_grand_total) in enumerate(total_rows):
        row_y = after_items + (1 - index * 5.8) * mm
        draw_fit(label, totals_x, row_y, 45 * mm, 8, bold=is_grand_total, color=navy if is_grand_total else muted)
        draw_fit(value, page_width - 14 * mm, row_y, 42 * mm, 8.4 if is_grand_total else 8, bold=is_grand_total, align="right")
    final_total_y = after_items + (1 - (len(total_rows) - 1) * 5.8) * mm
    due_y = final_total_y - 13 * mm
    c.setFillColor(navy); c.roundRect(118 * mm, due_y, 78 * mm, 11.5 * mm, 2 * mm, fill=1, stroke=0)
    c.setFillColor(pink); c.roundRect(118 * mm, due_y, 2 * mm, 11.5 * mm, 1 * mm, fill=1, stroke=0)
    draw_fit("AMOUNT DUE NOW", 123 * mm, due_y + 4.1 * mm, 35 * mm, 7.5, bold=True, color=colors.white)
    draw_fit(f"₹{document['amount']:,.2f}", page_width - 17 * mm, due_y + 3.7 * mm, 37 * mm, 11.3, bold=True, align="right", color=colors.white)

    lower_y = page_height - 223.5 * mm
    c.setFillColor(colors.white); c.setStrokeColor(border)
    c.roundRect(14 * mm, lower_y, 88.5 * mm, 38 * mm, 2.5 * mm, fill=1, stroke=1)
    c.setFillColor(pink); c.rect(14 * mm, lower_y + 3.5 * mm, 0.8 * mm, 31 * mm, fill=1, stroke=0)
    draw_fit("PAYMENT DETAILS", 20 * mm, lower_y + 31 * mm, 60 * mm, 7.4, bold=True, color=pink)
    y = lower_y + 23.5 * mm
    for item in template.get("payment_details", [])[:6]:
        draw_fit(item.get("key", ""), 20 * mm, y, 25 * mm, 7.2, color=muted)
        draw_fit(item.get("value", ""), 45.5 * mm, y, 52 * mm, 7.2, bold=True)
        y -= 5 * mm
    c.setFillColor(colors.white); c.setStrokeColor(border)
    c.roundRect(107.5 * mm, lower_y, 88.5 * mm, 38 * mm, 2.5 * mm, fill=1, stroke=1)
    c.setFillColor(purple); c.rect(107.5 * mm, lower_y + 3.5 * mm, 0.8 * mm, 31 * mm, fill=1, stroke=0)
    draw_fit("PAYMENT SCHEDULE" if schedule else "BILLING PERIOD", 113 * mm, lower_y + 31 * mm, 60 * mm, 7.4, bold=True, color=purple)
    if schedule:
        y = lower_y + 22.5 * mm
        for stage in schedule[:3]:
            if y == lower_y + 22.5 * mm:
                c.setFillColor(pale); c.roundRect(111 * mm, y - 5 * mm, 81 * mm, 11 * mm, 2 * mm, fill=1, stroke=0)
            draw_fit(stage.get("label", ""), 114.5 * mm, y, 45 * mm, 8.2, bold=True)
            draw_fit(f"₹{float(stage.get('amount') or 0):,.2f}", page_width - 21 * mm, y, 31 * mm, 8.2, bold=True, align="right")
            draw_fit(stage.get("note", ""), 114.5 * mm, y - 4 * mm, 47 * mm, 6.5, color=pink if y == lower_y + 22.5 * mm else muted)
            y -= 12 * mm
    else:
        draw_fit((period or {}).get("name", "Custom period"), 113 * mm, lower_y + 22 * mm, 73 * mm, 9, bold=True)
        if period:
            draw_fit(f"{display_date(period.get('start_date'))} to {display_date(period.get('end_date'))}", 113 * mm, lower_y + 15 * mm, 73 * mm, 7, color=muted)
        draw_fit(f"Total: ₹{document['amount']:,.2f}", page_width - 19 * mm, lower_y + 8 * mm, 55 * mm, 9, bold=True, align="right")

    notes_y = lower_y - 7.5 * mm
    draw_fit("NOTES & TERMS", 14 * mm, notes_y, 80 * mm, 7.4, bold=True, color=pink)
    note_style = ParagraphStyle("invoiceNote", parent=normal, fontSize=7.2, leading=11, leftIndent=5 * mm, firstLineIndent=-3.5 * mm, bulletIndent=1.2 * mm)
    for note in template.get("notes", [])[:5]:
        paragraph = Paragraph(f"<font color='#8267ff'>•</font>&nbsp;&nbsp;{escape(str(note))}", note_style)
        _, height = paragraph.wrap(117 * mm, 12 * mm)
        notes_y -= height
        paragraph.drawOn(c, 14 * mm, notes_y)
    signature_y = 34 * mm
    draw_image("authorised-signature.png", page_width - 68 * mm, signature_y, 54 * mm, 13 * mm)
    c.setStrokeColor(border); c.line(page_width - 74 * mm, signature_y - 1 * mm, page_width - 14 * mm, signature_y - 1 * mm)
    draw_fit(template.get("signatory_label", ""), page_width - 14 * mm, signature_y - 5 * mm, 60 * mm, 7, align="right", color=muted)
    draw_fit(template.get("signatory_name", ""), page_width - 14 * mm, signature_y - 10 * mm, 72 * mm, 8, bold=True, align="right")
    c.setStrokeColor(border); c.line(14 * mm, 22 * mm, page_width - 14 * mm, 22 * mm)
    draw_image("openvisionx-mark.png", 14 * mm, 10.5 * mm, 9 * mm, 9 * mm)
    draw_fit(template.get("footer_thanks", ""), 25.5 * mm, 15.5 * mm, 85 * mm, 8.2, bold=True)
    draw_fit("This is a computer-generated invoice.", 25.5 * mm, 11.0 * mm, 85 * mm, 6.7, color=muted)
    draw_fit(template.get("footer_product", ""), page_width - 14 * mm, 15.5 * mm, 80 * mm, 6.7, align="right", color=muted)
    draw_fit(f"Invoice {document['invoice_number']}  |  Page 1 of 1", page_width - 14 * mm, 11.0 * mm, 90 * mm, 6.7, align="right", color=muted)
    c.setTitle(f"Invoice {document['invoice_number']}")
    c.setSubject("TapInX Attendance Management System")
    c.setAuthor("OpenVisionX")
    c.showPage(); c.save(); buffer.seek(0)
    return buffer


def load_json(value, default=None):
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return deepcopy(default)
