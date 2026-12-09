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


def _replace_dimension_check(expression):
    # SQLite development uses a batch copy; PostgreSQL keeps the existing DDL.
    if op.get_context().dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_constraint(CONSTRAINT, type_="check")
            batch.create_check_constraint(CONSTRAINT, expression)
    else:
        op.drop_constraint(CONSTRAINT, TABLE, type_="check")
        op.create_check_constraint(CONSTRAINT, TABLE, expression)


def upgrade():
    _replace_dimension_check(V7)


def downgrade():
    if op.get_bind().scalar(sa.text(
            "SELECT COUNT(*) FROM cam_image_upload_intents WHERE width < 1600")):
        raise RuntimeError("Refusing to invalidate saved V7 crop receipts")
    _replace_dimension_check(LEGACY)
