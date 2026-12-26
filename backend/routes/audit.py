"""Tenant-scoped audit history for institution administrators."""

import csv
from datetime import date, timedelta
import io
import json

from flask import Blueprint, Response, g, jsonify, request

from db_factory import get_db_connection
from services.auth_service import require_auth
from utils import AUDIT_LOG_RETENTION_DAYS, audit_retention_cutoff, prune_expired_audit_logs


audit_bp = Blueprint("audit_bp", __name__)
AUDIT_VIEW_ROLES = {"vendor_admin", "admin", "owner", "year_admin", "branch_admin"}


@audit_bp.route("/audit-logs", methods=["GET"])
@require_auth(roles=AUDIT_VIEW_ROLES)
def tenant_audit_logs():
    """Return audit events only for the authenticated institution.

    Institution administrators see their tenant history. Delegated year and
    branch administrators see their own actions until resource-level scope
    columns are available, preventing cross-branch disclosure.
    """
    try:
        maximum = 5000 if request.args.get("format") == "csv" else 500
        limit = min(max(int(request.args.get("limit", 200)), 1), maximum)
    except (TypeError, ValueError):
        limit = 200
    conn = get_db_connection()
    try:
        if prune_expired_audit_logs(conn):
            conn.commit()
        cutoff = audit_retention_cutoff(AUDIT_LOG_RETENTION_DAYS)
        cursor = conn.cursor()
        params = [g.vendor_id, cutoff]
        query = (
            "SELECT id, timestamp, actor_username, actor_role, target_vendor_id, action, module, status, "
            "details, before_values, after_values, previous_hash, event_hash, ip "
            "FROM audit_logs WHERE target_vendor_id = ? AND timestamp >= ?"
        )
        if g.user_role in {"year_admin", "branch_admin"}:
            query += " AND LOWER(actor_username) = LOWER(?)"
            params.append(g.username)
        filters = {
            "actor": request.args.get("actor", "").strip(),
            "role": request.args.get("role", "").strip(),
            "action": request.args.get("action", "").strip(),
            "module": request.args.get("module", "").strip(),
            "status": request.args.get("status", "").strip().lower(),
            "start_date": request.args.get("start_date", "").strip(),
            "end_date": request.args.get("end_date", "").strip(),
        }
        parsed_dates = {}
        for field in ("start_date", "end_date"):
            if filters[field]:
                try:
                    parsed_dates[field] = date.fromisoformat(filters[field][:10])
                except ValueError:
                    return jsonify({"error": f"{field} must use YYYY-MM-DD"}), 400
        if parsed_dates.get("start_date") and parsed_dates.get("end_date") and parsed_dates["start_date"] > parsed_dates["end_date"]:
            return jsonify({"error": "start_date cannot be after end_date"}), 400
        if filters["actor"]:
            query += " AND LOWER(actor_username) LIKE LOWER(?)"
            params.append(f"%{filters['actor']}%")
        for key, column in (("role", "actor_role"), ("action", "action"), ("module", "module")):
            if filters[key]:
                query += f" AND LOWER({column}) = LOWER(?)"
                params.append(filters[key])
        if filters["status"] in {"success", "failed"}:
            query += " AND LOWER(COALESCE(status, 'success')) = ?"
            params.append(filters["status"])
        if parsed_dates.get("start_date"):
            query += " AND timestamp >= ?"
            params.append(parsed_dates["start_date"].isoformat())
        if parsed_dates.get("end_date"):
            query += " AND timestamp < ?"
            params.append((parsed_dates["end_date"] + timedelta(days=1)).isoformat())
        query += " ORDER BY timestamp DESC, id DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        columns = [
            "id", "timestamp", "actor_username", "actor_role", "target_vendor_id", "action",
            "module", "status", "details", "before_values", "after_values", "previous_hash",
            "event_hash", "ip",
        ]
        logs = []
        for row in cursor.fetchall() or []:
            item = dict(row) if hasattr(row, "keys") else dict(zip(columns, row))
            try:
                item["details"] = json.loads(item.get("details") or "{}")
            except (TypeError, ValueError):
                item["details"] = {"message": "Details unavailable"}
            for field in ("before_values", "after_values"):
                try:
                    item[field] = json.loads(item.get(field)) if item.get(field) else None
                except (TypeError, ValueError):
                    item[field] = None
            timestamp = str(item.get("timestamp") or "").replace(" ", "T")
            if timestamp and not timestamp.endswith("Z") and "+" not in timestamp[10:]:
                timestamp += "Z"
            item["timestamp"] = timestamp
            logs.append(item)
        if request.args.get("format") == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow([
                "Timestamp", "Actor", "Role", "Action", "Module", "Status", "Details",
                "Before", "After", "Event Hash",
            ])
            for item in logs:
                writer.writerow([
                    item.get("timestamp"), item.get("actor_username"), item.get("actor_role"),
                    item.get("action"), item.get("module"), item.get("status"),
                    json.dumps(item.get("details"), default=str),
                    json.dumps(item.get("before_values"), default=str),
                    json.dumps(item.get("after_values"), default=str), item.get("event_hash"),
                ])
            return Response(
                output.getvalue(),
                mimetype="text/csv",
                headers={"Content-Disposition": "attachment; filename=audit_logs.csv"},
            )
        return jsonify({"success": True, "logs": logs, "filters": filters, "retention_days": AUDIT_LOG_RETENTION_DAYS})
    finally:
        conn.close()
