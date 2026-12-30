import sqlite3
from datetime import datetime, timezone

import pytest

from services.hostel_evening_store import record_verification, save_schedule


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


@pytest.fixture
def database():
    conn = sqlite3.connect(':memory:')
    conn.executescript('''
        CREATE TABLE faces (id INTEGER PRIMARY KEY, vendor_id INTEGER NOT NULL);
        CREATE TABLE hostel_evening_config_versions (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, enabled BOOLEAN, start_time TEXT,
            end_time TEXT, timezone TEXT, effective_from_utc TIMESTAMP, changed_by TEXT);
        CREATE TABLE hostel_evening_verifications (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER, config_id INTEGER,
            round_date DATE, verified_at_utc TIMESTAMP, received_at_utc TIMESTAMP,
            device_id TEXT, source_event_id TEXT,
            UNIQUE(vendor_id, person_id, round_date), UNIQUE(vendor_id, source_event_id));
        INSERT INTO faces VALUES (1, 7), (2, 7), (3, 8);
    ''')
    yield conn
    conn.close()


def test_offline_replay_uses_schedule_at_scan_time(database):
    c = database.cursor()
    save_schedule(c, 7, True, '19:00', '21:00', 'Asia/Kolkata', 'admin', utc('2026-12-29T00:00:00'))
    save_schedule(c, 7, True, '20:00', '22:00', 'Asia/Kolkata', 'admin', utc('2026-12-31T00:00:00'))
    result = record_verification(c, 7, 1, utc('2026-12-30T13:45:00'), utc('2026-12-31T02:00:00'), 'device-event-1')
    assert result == {'recorded': True, 'round_date': '2026-12-30', 'config_id': 1}
    assert not record_verification(c, 7, 1, utc('2026-12-30T13:45:00'), utc('2026-12-31T02:00:00'), 'device-event-1')['recorded']
    assert not record_verification(c, 7, 1, utc('2026-12-30T14:00:00'), utc('2026-12-31T02:00:00'), 'device-event-2')['recorded']
    assert c.execute('SELECT count(*) FROM hostel_evening_verifications').fetchone()[0] == 1


def test_cross_vendor_and_duplicate_source_are_rejected(database):
    c = database.cursor()
    save_schedule(c, 7, True, '19:00', '21:00', 'Asia/Kolkata', 'admin', utc('2026-12-29T00:00:00'))
    when = utc('2026-12-30T14:00:00')
    with pytest.raises(ValueError, match='not registered'):
        record_verification(c, 7, 3, when, when, 'foreign')
    record_verification(c, 7, 1, when, when, 'same-source')
    with pytest.raises(ValueError, match='another verification'):
        record_verification(c, 7, 2, when, when, 'same-source')


def test_disabled_or_outside_window_is_not_recorded(database):
    c = database.cursor()
    save_schedule(c, 7, True, '19:00', '21:00', 'Asia/Kolkata', 'admin', utc('2026-12-29T00:00:00'))
    save_schedule(c, 7, False, '19:00', '21:00', 'Asia/Kolkata', 'admin', utc('2026-12-31T00:00:00'))
    with pytest.raises(ValueError, match='outside'):
        record_verification(c, 7, 1, utc('2026-12-30T12:00:00'), utc('2026-12-30T12:00:00'), 'early')
    with pytest.raises(ValueError, match='not configured'):
        record_verification(c, 7, 1, utc('2026-12-31T14:00:00'), utc('2026-12-31T14:00:00'), 'disabled')
