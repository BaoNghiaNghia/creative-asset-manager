"""Independent photographic garment color observations; preserve V1 metadata."""
from alembic import op
import sqlalchemy as sa
revision = "0223_listing_color_observation"
down_revision = "0222_cam_image_v7_crop"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("etsy_spy_listing_images", sa.Column("garment_color_observation", sa.JSON(), nullable=True))

def downgrade():
    op.drop_column("etsy_spy_listing_images", "garment_color_observation")
