"""add resource-specific academic capacity limits

Revision ID: e84f6b7c2a10
Revises: c3e8a7d91f42
"""

from alembic import op
import sqlalchemy as sa


revision = "e84f6b7c2a10"
down_revision = "c3e8a7d91f42"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("subscriptions", sa.Column("max_staff_users", sa.Integer(), nullable=True))
    op.add_column("subscriptions", sa.Column("max_active_students", sa.Integer(), nullable=True))
    op.add_column("subscriptions", sa.Column("max_face_profiles", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("subscriptions", "max_face_profiles")
    op.drop_column("subscriptions", "max_active_students")
    op.drop_column("subscriptions", "max_staff_users")
