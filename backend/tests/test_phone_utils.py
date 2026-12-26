import sqlite3
import unittest

from services.phone_utils import (
    is_valid_phone_digits,
    normalize_phone_storage,
    parse_phone_number,
    phone_search_tail,
    phones_match,
    sql_strip_phone_expr,
)


class PhoneUtilsTests(unittest.TestCase):
    def test_matches_country_code_and_plain_bulk_number(self):
        self.assertTrue(phones_match("+919370449595", "9370449595"))
        self.assertTrue(phones_match("9370449595", "+919370449595"))
        self.assertTrue(phones_match("+91 93704 49595", "9370449595"))
        self.assertTrue(phones_match("919370449595", "9370449595"))
        self.assertTrue(phones_match("00919370449595", "9370449595"))
        self.assertTrue(phones_match("09370449595", "+919370449595"))
        self.assertTrue(phones_match("9370449595", "+91-93704-49595", country_code="+91"))
        self.assertTrue(phones_match("+918329381552", "+91 83293 81552", country_code="+91"))

    def test_preserves_ten_digit_numbers_starting_with_calling_code_digits(self):
        self.assertEqual(parse_phone_number("9123456780"), (None, "9123456780"))
        self.assertTrue(phones_match("+91 91234 56780", "9123456780"))
        self.assertTrue(phones_match("+919123456780", "9123456780", country_code="+91"))

    def test_handles_non_ten_digit_international_numbers(self):
        self.assertTrue(phones_match("+97150123456", "50123456"))
        self.assertTrue(phones_match("+97150123456", "050123456"))
        self.assertTrue(phones_match("+6581234567", "81234567"))
        self.assertTrue(phones_match("+6581234567", "6581234567"))
        self.assertTrue(phones_match("+447911123456", "07911123456"))
        self.assertEqual(phone_search_tail("+97150123456"), "50123456")

    def test_rejects_mismatched_country_codes_or_digits(self):
        self.assertFalse(phones_match("+19876543210", "+919876543210"))
        self.assertFalse(phones_match("9876543210", "+19876543210", country_code="+91"))
        self.assertFalse(phones_match("+919876543210", "+919876543211"))
        self.assertFalse(phones_match("12345", "12345"))

    def test_normalize_and_validate(self):
        self.assertEqual(normalize_phone_storage("9370449595", country_code="+91"), "+919370449595")
        self.assertEqual(normalize_phone_storage("+91 93704 49595", country_code="+91"), "+919370449595")
        self.assertEqual(normalize_phone_storage("00919370449595"), "+919370449595")
        self.assertEqual(normalize_phone_storage("919370449595"), "+919370449595")
        self.assertTrue(is_valid_phone_digits("+919370449595"))
        self.assertTrue(is_valid_phone_digits("9370449595"))
        self.assertFalse(is_valid_phone_digits("12345"))

    def test_sqlite_strip_expr_finds_formatted_phones(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE faces (id INTEGER PRIMARY KEY, phone TEXT)")
        conn.executemany(
            "INSERT INTO faces (phone) VALUES (?)",
            [("+91 93704 49595",), ("+91-83293-81552",), ("9123456780",)],
        )
        expr = sql_strip_phone_expr("phone", is_pg=False)
        for entered in ("9370449595", "+918329381552", "+91 91234 56780"):
            tail = phone_search_tail(entered)
            rows = conn.execute(f"SELECT phone FROM faces WHERE {expr} LIKE ?", (f"%{tail}%",)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertTrue(phones_match(entered, rows[0][0]))
        conn.close()


if __name__ == "__main__":
    unittest.main()
