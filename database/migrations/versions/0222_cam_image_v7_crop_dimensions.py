"""Permit V7 non-upscaled Role 03 crop dimensions in upload intents.

Revision ID: 0222_cam_image_v7_crop
Revises: 0221_cam_image_qa_records

This changes storage capacity only, not worker authorization. The
method-specific CAM QA ledger must approve a V7 output; V6.1 remains 1600+.
"""
from alembic import op
import sqlalchemy as sa

revision = "0222_cam_image_v7_crop"
down_revision = "0221_cam_image_qa_records"
branch_labels = None
depends_on = None

TABLE = "cam_image_upload_intents"
CONSTRAINT = "ck_cam_image_upload_dimensions"
LEGACY = "width BETWEEN 1600 AND 4096 AND width = height"
V7 = ("width BETWEEN 1280 AND 4096 AND width = height AND "
      "(width >= 1600 OR (role = 3 AND width <= 1440))")


def upgrade():
    op.drop_constraint(CONSTRAINT, TABLE, type_="check")
    op.create_check_constraint(CONSTRAINT, TABLE, V7)


def downgrade():
    if op.get_bind().scalar(sa.text(
            "SELECT COUNT(*) FROM cam_image_upload_intents WHERE width < 1600")):
        raise RuntimeError("Refusing to invalidate saved V7 crop receipts")
    op.drop_constraint(CONSTRAINT, TABLE, type_="check")
    op.create_check_constraint(CONSTRAINT, TABLE, LEGACY)
