"""Add asynchronous face visualization jobs.

Revision ID: c71e9b4a2f30
Revises: b82e1f6a3c40
"""

from alembic import op
import sqlalchemy as sa


revision = "c71e9b4a2f30"
down_revision = "b82e1f6a3c40"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "face_visualization_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("vendor_id", sa.Integer(), sa.ForeignKey("vendors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("person_id", sa.Integer(), sa.ForeignKey("faces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("source_sha256", sa.Text(), nullable=True),
        sa.Column("artifact_manifest", sa.Text(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("requested_by", sa.Text(), nullable=True),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("vendor_id", "person_id", name="uq_face_visualization_person"),
    )
    op.create_index(
        "idx_face_visualization_status",
        "face_visualization_jobs",
        ["vendor_id", "status", "updated_at"],
    )


def downgrade():
    op.drop_index("idx_face_visualization_status", table_name="face_visualization_jobs")
    op.drop_table("face_visualization_jobs")
