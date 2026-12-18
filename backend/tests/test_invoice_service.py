import sqlite3
import unittest
from datetime import date

from services.invoice_service import (
    InvoiceValidationError,
    allocate_invoice_number,
    amount_in_words,
    default_template,
    draft_document,
    ensure_invoice_configuration_tables,
    peek_invoice_number,
    render_invoice_pdf,
    validate_document,
    validate_template,
)


class InvoiceServiceTest(unittest.TestCase):
    def setUp(self):
        self.vendor = {
            "company_name": "National Electricals",
            "contact_person": "Mr. Bhushan",
            "email": "billing@example.com",
            "phone": "9999999999",
        }
        self.template = default_template(self.vendor)
        self.draft = draft_document(
            self.template,
            [{
                "description": "TapInX subscription",
                "details": "Attendance system for 200 employees",
                "sac": "998314",
                "qty": 1,
                "unit_price": 15000,
                "source": "custom",
            }],
            0,
            {"name": "Monthly", "start_date": "2026-10-01", "end_date": "2026-10-31"},
        )

    def test_template_keeps_editable_key_value_fields(self):
        self.template["bill_to"].append({"key": "GSTIN", "value": "27TEST1234"})
        result = validate_template(self.template, default_template(self.vendor))
        self.assertIn({"key": "GSTIN", "value": "27TEST1234"}, result["bill_to"])

    def test_vendor_email_prefills_editable_invoice_recipient(self):
        self.assertEqual(self.template["recipient_email"], "billing@example.com")
        self.assertEqual(self.draft["recipient_email"], "billing@example.com")
        self.draft["recipient_email"] = "accounts@national-electricals.example"
        document = validate_document(self.draft, self.draft)
        self.assertEqual(document["recipient_email"], "accounts@national-electricals.example")

    def test_invalid_invoice_recipient_is_rejected(self):
        invalid = {**self.draft, "recipient_email": "not-an-email"}
        with self.assertRaises(InvoiceValidationError):
            validate_document(invalid, self.draft)

    def test_document_calculates_total_server_side(self):
        document = validate_document(self.draft, self.draft)
        self.assertEqual(document["amount"], 15000.0)
        self.assertEqual(document["amount_in_words"], "Rupees Fifteen Thousand Only")

    def test_invalid_period_dates_are_rejected_by_date_validation(self):
        invalid = {**self.draft, "due_date": "2026-01-01", "invoice_date": "2026-02-01"}
        with self.assertRaises(InvoiceValidationError):
            validate_document(invalid, self.draft)

    def test_unbounded_invoice_total_is_rejected(self):
        invalid = {**self.draft, "line_items": [{
            "description": "Oversized item", "details": "", "sac": "998314",
            "qty": 2, "unit_price": 999999999.99, "source": "custom",
        }]}
        with self.assertRaises(InvoiceValidationError):
            validate_document(invalid, self.draft)

    def test_amount_words_uses_indian_numbering(self):
        self.assertEqual(amount_in_words("125000.50"), "Rupees One Lakh Twenty Five Thousand and Fifty Paise Only")

    def test_configuration_schema_is_idempotent(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE vendors (id INTEGER PRIMARY KEY)")
        ensure_invoice_configuration_tables(conn)
        ensure_invoice_configuration_tables(conn)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("invoice_profiles", names)
        self.assertIn("invoice_periods", names)
        self.assertIn("invoice_sequences", names)
        conn.close()

    def test_invoice_sequence_is_global_across_tenants_and_prefixes(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE vendors (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY AUTOINCREMENT, details TEXT)")
        ensure_invoice_configuration_tables(conn)
        conn.commit()
        invoice_day = date(2026, 10, 17)

        self.assertEqual(peek_invoice_number(conn, "TPX", invoice_day), "TPX/2026-27/001")
        self.assertEqual(allocate_invoice_number(conn, "TPX", invoice_day), "TPX/2026-27/001")
        self.assertEqual(allocate_invoice_number(conn, "OTHER", invoice_day), "OTHER/2026-27/002")
        self.assertEqual(peek_invoice_number(conn, "TPX", invoice_day), "TPX/2026-27/003")
        self.assertEqual(allocate_invoice_number(conn, "TPX", date(2027, 4, 1)), "TPX/2027-28/001")
        conn.close()

    def test_pdf_is_generated_from_snapshot(self):
        document = validate_document(self.draft, self.draft)
        result = render_invoice_pdf(document, {"name": "Monthly", "start_date": "2026-10-01", "end_date": "2026-10-31"})
        payload = result.read()
        self.assertTrue(payload.startswith(b"%PDF"))
        self.assertGreater(len(payload), 5_000)


if __name__ == "__main__":
    unittest.main()
