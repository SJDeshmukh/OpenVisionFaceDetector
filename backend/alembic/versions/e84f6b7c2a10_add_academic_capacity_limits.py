"""add resource-specific academic capacity limits

Revision ID: e84f6b7c2a10
Revises: c3e8a7d91f42
"""

from alembic import op


revision = "e84f6b7c2a10"
down_revision = "c3e8a7d91f42"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy production schemas received these columns from bootstrap before
    # Alembic became authoritative, so adoption must be idempotent.
    op.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS max_staff_users INTEGER")
    op.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS max_active_students INTEGER")
    op.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS max_face_profiles INTEGER")


def downgrade():
    op.execute("ALTER TABLE subscriptions DROP COLUMN IF EXISTS max_face_profiles")
    op.execute("ALTER TABLE subscriptions DROP COLUMN IF EXISTS max_active_students")
    op.execute("ALTER TABLE subscriptions DROP COLUMN IF EXISTS max_staff_users")
