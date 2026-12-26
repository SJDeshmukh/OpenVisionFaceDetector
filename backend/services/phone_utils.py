"""International phone normalization and intelligent matching helpers.

Student and parent contact numbers come from mixed sources:
- Web forms with country calling code selectors (e.g. ``+919370449595``)
- Bulk Excel imports without country codes (e.g. ``9370449595``)
- Formatted entries with spaces, hyphens, or trunk/IDD prefixes
  (e.g. ``+91 93704 49595``, ``09370449595``, ``00919370449595``, ``919370449595``)

These helpers compare numbers by separating calling codes from national
digits without blindly truncating to the last 10 digits.
"""

from __future__ import annotations

import re

# Longest-first list matching InternationalPhoneInput.jsx plus common ITU codes.
_CALLING_CODES = tuple(sorted({
    "971", "966", "974", "965", "968", "973", "977", "880", "254", "234", "353",
    "91", "92", "94", "44", "65", "60", "61", "64", "49", "33", "39", "34", "31",
    "41", "81", "82", "86", "27", "55", "52", "1",
}, key=len, reverse=True))


def digits_only(value) -> str:
    """Return only ASCII digits from ``value``."""
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _clean_raw_and_digits(value) -> tuple[str, str, bool]:
    raw = str(value or "").strip()
    has_intl_prefix = raw.startswith("+") or raw.startswith("00")
    digits = digits_only(raw)
    if raw.startswith("00") and digits.startswith("00"):
        digits = digits[2:]
    return raw, digits, has_intl_prefix


def parse_phone_number(value, default_dial: str | None = None) -> tuple[str | None, str]:
    """Parse a phone string into ``(dial_code_or_none, national_digits)``."""
    raw, digits, has_intl_prefix = _clean_raw_and_digits(value)
    if not digits:
        return None, ""

    default_code = digits_only(default_dial) if default_dial else ""

    if has_intl_prefix:
        for code in _CALLING_CODES:
            if digits.startswith(code):
                rest = digits[len(code):].lstrip("0")
                if 6 <= len(rest) <= 14:
                    return code, rest
        return None, digits.lstrip("0")

    if digits.startswith("0"):
        return None, digits.lstrip("0")

    # Numbers with > 10 digits and no '+' likely include a calling code
    # (e.g. 919370449595, 971501234567, 15551234567). Never strip a calling
    # code from a 10-digit local number because Indian mobiles start with 91/65/etc.
    if len(digits) > 10:
        if default_code and digits.startswith(default_code):
            rest = digits[len(default_code):].lstrip("0")
            if 6 <= len(rest) <= 10:
                return default_code, rest
        for code in _CALLING_CODES:
            if digits.startswith(code):
                rest = digits[len(code):].lstrip("0")
                if 6 <= len(rest) <= 10:
                    return code, rest

    return None, digits


def is_valid_phone_digits(value) -> bool:
    """Return True when the normalized digit count is within ITU-T E.164 bounds."""
    _, digits, _ = _clean_raw_and_digits(value)
    return 7 <= len(digits) <= 15


def normalize_phone_storage(value, country_code: str | None = None) -> str:
    """Normalize a phone number to ``+<dial><national>`` when possible."""
    raw, digits, has_intl_prefix = _clean_raw_and_digits(value)
    if not digits:
        return ""
    if has_intl_prefix:
        return f"+{digits}"
    dial = digits_only(country_code) if country_code else ""
    parsed_dial, national = parse_phone_number(raw, default_dial=dial or None)
    if parsed_dial and national:
        return f"+{parsed_dial}{national}"
    if dial and national:
        return f"+{dial}{national}"
    return digits


def phone_search_tail(value, country_code: str | None = None) -> str:
    """Return a digit tail suitable for SQL pre-filtering formatted numbers."""
    _, national = parse_phone_number(value, default_dial=country_code)
    if not national:
        national = digits_only(value)
    if len(national) >= 8:
        return national[-8:]
    return national


def phones_match(entered, stored, country_code: str | None = None) -> bool:
    """Intelligently match two phone strings across country-code formats.

    Rules:
    - Formatting (spaces, hyphens, parentheses, ``+``, ``00``, trunk ``0``) is ignored.
    - Exact digit match after stripping ``00`` always succeeds.
    - If both numbers carry an explicit country code, both code and national
      digits must match (so ``+1 9876543210`` never matches ``+91 9876543210``).
    - If only one side has a country code (e.g. ``+919370449595`` vs bulk-imported
      ``9370449595``, or ``+97150123456`` vs ``050123456``), national digits must match.
    - If neither side has a country code, national digits must match.
    """
    _, d_entered, _ = _clean_raw_and_digits(entered)
    _, d_stored, _ = _clean_raw_and_digits(stored)
    if not (7 <= len(d_entered) <= 15 and 7 <= len(d_stored) <= 15):
        return False
    if d_entered == d_stored:
        return True

    req_dial = digits_only(country_code) if country_code else ""
    dial_e, nat_e = parse_phone_number(entered, default_dial=req_dial or None)
    dial_s, nat_s = parse_phone_number(stored, default_dial=req_dial or None)

    if dial_e is None and req_dial and nat_e:
        # Respect the explicitly selected country code when matching against
        # another full international number, while still matching local imports.
        dial_e = req_dial

    if not nat_e or not nat_s:
        return False

    if dial_e and dial_s:
        return dial_e == dial_s and nat_e == nat_s

    return nat_e == nat_s


def sql_strip_phone_expr(column_sql: str, is_pg: bool) -> str:
    """Return a SQL expression that strips common phone formatting characters."""
    if is_pg:
        return f"regexp_replace(COALESCE({column_sql}, ''), '[^0-9]', '', 'g')"
    expr = f"COALESCE({column_sql}, '')"
    for ch in (" ", "-", "(", ")", "+", "."):
        expr = f"REPLACE({expr}, '{ch}', '')"
    return expr
