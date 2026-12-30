import sqlite3

import pytest

pytest.importorskip('flask')
from flask import Flask, g
from routes import vendor


def test_only_vendor_admin_can_change_tenant_schedule(tmp_path, monkeypatch):
    path = tmp_path / 'test.sqlite'
    conn = sqlite3.connect(path)
    conn.executescript('''
      CREATE TABLE vendors (id INTEGER PRIMARY KEY, vertical TEXT);
      CREATE TABLE hostel_evening_config_versions (
        id INTEGER PRIMARY KEY, vendor_id INTEGER, enabled BOOLEAN, start_time TEXT,
        end_time TEXT, timezone TEXT, effective_from_utc TIMESTAMP, changed_by TEXT);
      INSERT INTO vendors VALUES (7, 'hostel'), (8, 'hostel');
    ''')
    conn.close()
    monkeypatch.setattr(vendor, 'get_db_connection', lambda: sqlite3.connect(path))
    monkeypatch.setattr(vendor, 'vendor_has_feature', lambda vendor_id, feature: True)
    monkeypatch.setattr('utils.log_audit', lambda *args, **kwargs: None)
    active = {'role': 'staff', 'vendor': 7}

    def authenticate():
        g.user_role = active['role']
        g.username = 'actor@example.com'
        return active['vendor'], None

    monkeypatch.setattr(vendor, 'authenticate_vendor_access', authenticate)
    app = Flask(__name__)
    app.register_blueprint(vendor.vendor_bp)
    client = app.test_client()
    payload = {'enabled': True, 'start_time': '19:00', 'end_time': '21:00', 'timezone': 'Asia/Kolkata'}
    assert client.put('/hostel-evening/config', json=payload).status_code == 403
    active['role'] = 'vendor_admin'
    assert client.put('/hostel-evening/config', json=payload, headers={'X-Leave-Staff-Token': 'staff'}).status_code == 403
    saved = client.put('/hostel-evening/config', json=payload)
    assert saved.status_code == 200
    assert saved.json['config']['start_time'] == '19:00'
    active['vendor'] = 8
    assert client.get('/hostel-evening/config').json['config'] is None
