"""Add idempotent WhatsApp delivery tracking for exam attendance.

Revision ID: e73b1c9d4a20
Revises: d42f6a8c1e90
Create Date: 2026-12-24
"""

from alembic import op


revision = "e73b1c9d4a20"
down_revision = "d42f6a8c1e90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """CREATE TABLE IF NOT EXISTS exam_whatsapp_deliveries (
            id SERIAL PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
            exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE,
            person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
            attendance_status TEXT NOT NULL,
            recipient_phone TEXT,
            status TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            message_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            attempted_at TIMESTAMP,
            sent_at TIMESTAMP,
            UNIQUE(vendor_id, exam_session_id, person_id, attendance_status)
        )"""
    )
    op.execute(
        """CREATE INDEX IF NOT EXISTS idx_exam_whatsapp_delivery_status
           ON exam_whatsapp_deliveries(vendor_id, status, created_at)"""
    )


def downgrade() -> None:
    raise RuntimeError("Exam WhatsApp delivery history must be retained")
