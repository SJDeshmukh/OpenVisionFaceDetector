"""add auditable face training samples and corrections

Revision ID: b82e1f6a3c40
Revises: a24c9e7b1d60
"""

from alembic import op
import sqlalchemy as sa


revision = "b82e1f6a3c40"
down_revision = "a24c9e7b1d60"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "face_training_samples",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("vendor_id", sa.Integer(), sa.ForeignKey("vendors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("embedding_id", sa.Integer(), sa.ForeignKey("person_embeddings.id", ondelete="SET NULL"), nullable=True),
        sa.Column("person_id", sa.Integer(), sa.ForeignKey("faces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("original_person_id", sa.Integer(), nullable=True),
        sa.Column("source_group_id", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("image_reference", sa.Text(), nullable=True),
        sa.Column("augmentation_manifest", sa.Text(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'trusted'")),
        sa.Column("correction_reason", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("confirmed_by", sa.Text(), nullable=True),
        sa.Column("corrected_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("embedding_id", name="uq_face_training_sample_embedding"),
    )
    op.create_index(
        "idx_face_training_person_status",
        "face_training_samples",
        ["vendor_id", "person_id", "status"],
    )
    op.create_index(
        "idx_face_training_source_group",
        "face_training_samples",
        ["vendor_id", "source_group_id"],
    )


def downgrade():
    op.drop_index("idx_face_training_source_group", table_name="face_training_samples")
    op.drop_index("idx_face_training_person_status", table_name="face_training_samples")
    op.drop_table("face_training_samples")
