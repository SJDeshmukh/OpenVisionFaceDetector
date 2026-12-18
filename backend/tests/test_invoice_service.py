import sqlite3
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import ModuleType
from unittest.mock import patch
import sys

from services.invoice_service import (
    InvoiceValidationError,
    allocate_invoice_number,
    amount_in_words,
    build_invoice_email,
    default_template,
    deliver_invoice_email,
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

    def test_default_billed_by_uses_openvisionx_invoice_identity(self):
        self.assertEqual(self.template["bill_from"], [
            {"key": "Company", "value": "OpenVisionX (TapInX)"},
            {"key": "Name", "value": "Pratibha Jayant Deshmukh"},
            {"key": "Address", "value": "Govind Nagar, Nashik, Maharashtra, 422009"},
            {"key": "GSTIN", "value": "27BKEPD0576R1ZQ"},
            {"key": "Email", "value": "openvisionx@gmail.com"},
            {"key": "Phone", "value": "+91 93704 49595"},
        ])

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

    def test_draft_prefills_configurable_cgst_and_sgst(self):
        self.assertEqual(
            self.draft["tax_lines"],
            [
                {"label": "CGST", "rate": 0, "amount": 0},
                {"label": "SGST", "rate": 0, "amount": 0},
            ],
        )

    def test_document_adds_configured_tax_amounts_to_grand_total(self):
        self.draft["tax_lines"] = [
            {"label": "CGST", "rate": 9, "amount": 1350},
            {"label": "SGST", "rate": 9, "amount": 1350},
        ]
        document = validate_document(self.draft, self.draft)
        self.assertEqual(document["subtotal"], 15000.0)
        self.assertEqual(document["tax_total"], 2700.0)
        self.assertEqual(document["amount"], 17700.0)
        self.assertEqual(document["amount_in_words"], "Rupees Seventeen Thousand Seven Hundred Only")

    def test_tax_percentage_above_one_hundred_is_rejected(self):
        self.draft["tax_lines"] = [{"label": "CGST", "rate": 101, "amount": 1350}]
        with self.assertRaises(InvoiceValidationError):
            validate_document(self.draft, self.draft)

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

    def test_invoice_email_is_vendor_and_period_aware(self):
        document = validate_document(self.draft, self.draft)
        document["invoice_number"] = "TPX/2026-27/001"
        message = build_invoice_email(
            self.vendor,
            document,
            {"name": "Monthly", "start_date": "2026-10-01", "end_date": "2026-10-31"},
        )
        self.assertEqual(message["recipient"], "billing@example.com")
        self.assertIn("Monthly Invoice", message["subject"])
        self.assertIn("October 2026", message["subject"])
        self.assertIn("National Electricals", message["body"])
        self.assertIn("01 Oct 2026 to 31 Oct 2026", message["body"])
        self.assertEqual(message["filename"], "TapInX_Invoice_TPX-2026-27-001.pdf")

    def test_invoice_email_sanitizes_headers_and_escapes_html(self):
        document = validate_document(self.draft, self.draft)
        document["invoice_number"] = "TPX/2026-27/001"
        vendor = {**self.vendor, "company_name": "National\r\nBcc: attacker@example.com <Electricals>"}
        message = build_invoice_email(vendor, document, {"name": "Monthly", "start_date": "2026-10-01", "end_date": "2026-10-31"})
        self.assertNotIn("\r", message["subject"])
        self.assertNotIn("\n", message["subject"])
        self.assertIn("&lt;Electricals&gt;", message["html"])

    def test_invoice_delivery_attaches_pdf_and_records_sent_status(self):
        document = validate_document(self.draft, self.draft)
        document["invoice_number"] = "TPX/2026-27/001"
        details = {
            "invoice_document": document,
            "billing_period": {"name": "Monthly", "start_date": "2026-10-01", "end_date": "2026-10-31"},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "invoice-email.sqlite"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                "CREATE TABLE vendors (id INTEGER PRIMARY KEY, company_name TEXT, contact_person TEXT);"
                "CREATE TABLE invoices (id INTEGER PRIMARY KEY, vendor_id INTEGER, details TEXT);"
                "CREATE TABLE vendor_email_logs (id INTEGER PRIMARY KEY, vendor_id INTEGER, recipient TEXT, "
                "subject TEXT, email_type TEXT, status TEXT);"
            )
            conn.execute("INSERT INTO vendors VALUES (1, 'National Electricals', 'Mr. Bhushan')")
            conn.execute("INSERT INTO invoices VALUES (1, 1, ?)", (json.dumps(details),))
            conn.commit()
            conn.close()

            def connection():
                test_conn = sqlite3.connect(db_path)
                test_conn.row_factory = sqlite3.Row
                return test_conn

            sent = {}

            def send_email(subject, body, recipient, attachments, **kwargs):
                sent.update({"subject": subject, "body": body, "recipient": recipient, "attachments": attachments, **kwargs})
                log_conn = connection()
                log_conn.execute(
                    "INSERT INTO vendor_email_logs (vendor_id, recipient, subject, email_type, status) VALUES (?, ?, ?, ?, ?)",
                    (kwargs["vendor_id"], recipient, subject, kwargs["email_type"], "sent"),
                )
                log_conn.commit()
                log_conn.close()
                return "<invoice-message@example.com>"

            utils_stub = ModuleType("utils")
            utils_stub.get_db_connection = connection
            with patch.dict(sys.modules, {"utils": utils_stub}), patch("services.email_service.send_email", side_effect=send_email):
                result = deliver_invoice_email(1)

            self.assertEqual(result["status"], "sent")
            self.assertEqual(sent["recipient"], "billing@example.com")
            self.assertEqual(sent["email_type"], "invoice")
            self.assertTrue(sent["attachments"][0]["content"].startswith(b"%PDF"))
            conn = connection()
            stored = json.loads(conn.execute("SELECT details FROM invoices WHERE id = 1").fetchone()[0])
            conn.close()
            self.assertEqual(stored["email_delivery"]["status"], "sent")
            self.assertEqual(stored["email_delivery"]["message_id"], "<invoice-message@example.com>")


if __name__ == "__main__":
    unittest.main()
