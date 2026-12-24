"""Enable parent WhatsApp for present and absent attendance by default.

Revision ID: a24c9e7b1d60
Revises: f18c2a7d9b40
"""

from alembic import op
import sqlalchemy as sa


revision = "a24c9e7b1d60"
down_revision = "f18c2a7d9b40"
branch_labels = None
depends_on = None


_ALL_STATUSES = '["present", "absent"]'


def upgrade():
    # Rows still carrying the former product default are upgraded. Custom
    # configurations containing any other status set remain untouched.
    op.execute(
        sa.text(
            """UPDATE vendor_whatsapp_settings
                  SET lecture_parent_statuses = :all_statuses,
                      updated_at = CURRENT_TIMESTAMP
                WHERE lecture_parent_statuses IS NULL
                   OR TRIM(lecture_parent_statuses) IN ('', '["absent"]', '["absent" ]')"""
        ).bindparams(all_statuses=_ALL_STATUSES)
    )
    op.alter_column(
        "vendor_whatsapp_settings",
        "lecture_parent_statuses",
        server_default=sa.text("'[\"present\", \"absent\"]'"),
        existing_type=sa.Text(),
    )


def downgrade():
    op.alter_column(
        "vendor_whatsapp_settings",
        "lecture_parent_statuses",
        server_default=sa.text("'[\"absent\"]'"),
        existing_type=sa.Text(),
    )
