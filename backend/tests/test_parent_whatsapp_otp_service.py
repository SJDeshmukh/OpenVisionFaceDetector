import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-parent-otp")

from services.parent_whatsapp_otp_service import (
    ParentOtpCooldownError,
    ParentOtpError,
    cancel_parent_whatsapp_otp,
    create_parent_whatsapp_otp,
    ensure_parent_whatsapp_otp_table,
    mask_phone_for_display,
    verify_parent_whatsapp_otp,
)


class _Conn:
    _is_pg = False

    def __init__(self):
        self._conn = sqlite3.connect(":memory:")

    def cursor(self):
        return self._conn.cursor()

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


class TestParentWhatsappOtpService(unittest.TestCase):
    def setUp(self):
        self.conn = _Conn()
        ensure_parent_whatsapp_otp_table(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_create_verify_and_single_use(self):
        cid, code = create_parent_whatsapp_otp(self.conn, 10, 42, "STU-1", "+919370449595", "web-dev-1")
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

        # Cooldown blocks immediate resend
        with self.assertRaises(ParentOtpCooldownError):
            create_parent_whatsapp_otp(self.conn, 10, 42, "STU-1", "+919370449595", "web-dev-1")

        # Wrong device rejected
        with self.assertRaises(ParentOtpError):
            verify_parent_whatsapp_otp(self.conn, cid, code, "other-device")

        # Wrong code increments attempts
        wrong = "000000" if code != "000000" else "111111"
        with self.assertRaises(ParentOtpError) as ctx:
            verify_parent_whatsapp_otp(self.conn, cid, wrong, "web-dev-1")
        self.assertIn("remaining", str(ctx.exception))

        # Correct code succeeds
        result = verify_parent_whatsapp_otp(self.conn, cid, code, "web-dev-1")
        self.assertEqual(result["vendor_id"], 10)
        self.assertEqual(result["person_id"], 42)
        self.assertEqual(result["student_number"], "STU-1")

        # Re-use rejected
        with self.assertRaises(ParentOtpError):
            verify_parent_whatsapp_otp(self.conn, cid, code, "web-dev-1")

    def test_cancel_and_mask(self):
        cid, _ = create_parent_whatsapp_otp(self.conn, 10, 42, "STU-1", "+919370449595", "web-dev-1")
        cancel_parent_whatsapp_otp(self.conn, cid)
        with self.assertRaises(ParentOtpError):
            verify_parent_whatsapp_otp(self.conn, cid, "123456", "web-dev-1")
        self.assertEqual(mask_phone_for_display("+919370449595"), "+91 ******9595")
        self.assertEqual(mask_phone_for_display("9370449595"), "******9595")

    def test_max_attempts_lockout(self):
        cid, code = create_parent_whatsapp_otp(self.conn, 10, 42, "STU-1", "+919370449595", "web-dev-1")
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(ParentOtpError):
                verify_parent_whatsapp_otp(self.conn, cid, wrong, "web-dev-1")
        # Even the right code fails once locked out
        with self.assertRaises(ParentOtpError):
            verify_parent_whatsapp_otp(self.conn, cid, code, "web-dev-1")


if __name__ == "__main__":
    unittest.main()
