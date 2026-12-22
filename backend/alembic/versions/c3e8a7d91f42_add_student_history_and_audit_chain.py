"""Add single-active enrollment protection and tamper-evident audit fields.

Revision ID: c3e8a7d91f42
Revises: a91c6e4b2d10
Create Date: 2026-12-22
"""

from alembic import op


revision = "c3e8a7d91f42"
down_revision = "a91c6e4b2d10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Stop with a useful message instead of silently choosing one of two active
    # enrollments. Existing conflicts must be corrected by an administrator.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM student_enrollments
                WHERE status = 'ACTIVE'
                GROUP BY vendor_id, person_id
                HAVING COUNT(*) > 1
            ) THEN
                RAISE EXCEPTION 'Duplicate active student enrollments exist; correct them before migration';
            END IF;
        END $$
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_student_single_active_enrollment "
        "ON student_enrollments(vendor_id, person_id) WHERE status = 'ACTIVE'"
    )
    for statement in (
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS module TEXT",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'success'",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS before_values TEXT",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS after_values TEXT",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS previous_hash TEXT",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS event_hash TEXT",
        "CREATE INDEX IF NOT EXISTS idx_audit_vendor_filters ON audit_logs(target_vendor_id, module, status, timestamp)",
    ):
        op.execute(statement)


def downgrade() -> None:
    # Enrollment and audit integrity fields are intentionally retained. A
    # destructive downgrade requires an approved data-retention migration.
    raise RuntimeError("Student history/audit-chain downgrade requires a reviewed data migration")
