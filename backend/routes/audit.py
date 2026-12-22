"""Tenant-scoped audit history for institution administrators."""

import json

from flask import Blueprint, g, jsonify, request

from db_factory import get_db_connection
from services.auth_service import require_auth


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
        limit = min(max(int(request.args.get("limit", 200)), 1), 500)
    except (TypeError, ValueError):
        limit = 200
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        params = [g.vendor_id]
        query = (
            "SELECT id, timestamp, actor_username, actor_role, target_vendor_id, action, details, ip "
            "FROM audit_logs WHERE target_vendor_id = ?"
        )
        if g.user_role in {"year_admin", "branch_admin"}:
            query += " AND LOWER(actor_username) = LOWER(?)"
            params.append(g.username)
        query += " ORDER BY timestamp DESC, id DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        columns = ["id", "timestamp", "actor_username", "actor_role", "target_vendor_id", "action", "details", "ip"]
        logs = []
        for row in cursor.fetchall() or []:
            item = dict(row) if hasattr(row, "keys") else dict(zip(columns, row))
            try:
                item["details"] = json.loads(item.get("details") or "{}")
            except (TypeError, ValueError):
                item["details"] = {"message": "Details unavailable"}
            timestamp = str(item.get("timestamp") or "").replace(" ", "T")
            if timestamp and not timestamp.endswith("Z") and "+" not in timestamp[10:]:
                timestamp += "Z"
            item["timestamp"] = timestamp
            logs.append(item)
        return jsonify({"success": True, "logs": logs})
    finally:
        conn.close()
