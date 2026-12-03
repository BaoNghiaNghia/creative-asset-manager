"""Opt-in POD Production permissions; grant existing active tenant admins only."""
from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0224_pod_production_rbac"
down_revision = "0223_listing_color_observation"
branch_labels = None
depends_on = None

DEFINITIONS = {
    "pod_production.read": "Read POD Production workspace",
    "pod_production.run": "Prepare POD order artwork and print files",
}


def upgrade():
    bind = op.get_bind()
    now = datetime.now(timezone.utc)
    for key, desc in DEFINITIONS.items():
        permission_id = bind.execute(
            sa.text("SELECT id FROM permissions WHERE permission_key=:key"), {"key": key}
        ).scalar_one_or_none()
        if permission_id is None:
            permission_id = str(uuid4())
            bind.execute(sa.text(
                "INSERT INTO permissions (id,permission_key,description,status,created_at,updated_at) "
                "VALUES (:id,:key,:desc,'active',:now,:now)"
            ), {"id": permission_id, "key": key, "desc": desc, "now": now})
        roles = bind.execute(sa.text(
            "SELECT id FROM roles WHERE role_key='tenant_admin' AND status='active'"
        )).scalars().all()
        for role_id in roles:
            present = bind.execute(sa.text(
                "SELECT id FROM role_permissions WHERE role_id=:role AND permission_id=:permission"
            ), {"role": role_id, "permission": permission_id}).scalar_one_or_none()
            if present is None:
                bind.execute(sa.text(
                    "INSERT INTO role_permissions (id,role_id,permission_id,created_at) "
                    "VALUES (:id,:role,:permission,:now)"
                ), {"id": str(uuid4()), "role": role_id, "permission": permission_id, "now": now})


def downgrade():
    # Keep durable RBAC grants on code rollback.
    pass
