"""Add asynchronous face visualization jobs.

Revision ID: c71e9b4a2f30
Revises: b82e1f6a3c40
"""

from alembic import op


revision = "c71e9b4a2f30"
down_revision = "b82e1f6a3c40"
branch_labels = None
depends_on = None


def upgrade():
    # init_schemas() may have already created this table before Alembic runs
    # on a legacy production database. Keep adoption/restarts idempotent.
    op.execute(
        """CREATE TABLE IF NOT EXISTS face_visualization_jobs (
            id SERIAL PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
            person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'queued',
            source_sha256 TEXT,
            artifact_manifest TEXT NOT NULL DEFAULT '{}',
            requested_by TEXT,
            task_id TEXT,
            error_message TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TIMESTAMP,
            CONSTRAINT uq_face_visualization_person UNIQUE (vendor_id, person_id)
        )"""
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_face_visualization_status "
        "ON face_visualization_jobs (vendor_id, status, updated_at)"
    )


def downgrade():
    op.drop_index("idx_face_visualization_status", table_name="face_visualization_jobs")
    op.drop_table("face_visualization_jobs")
