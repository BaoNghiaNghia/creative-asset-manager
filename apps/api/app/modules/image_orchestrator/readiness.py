"""Read-only evidence for the central Image V6.1 production gate.

A code release and a compatible schema are necessary, not sufficient, for
execution. Never infer adapter availability or restore proof from these fields.
"""
from pathlib import Path
import re

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import model
from .qa_submission import ImageQARecordSubmission
from app.modules.render_resources.model import RenderResource

# 0223 adds nullable gallery color metadata; 0224 adds POD RBAC grants;
# 0225 adds a processing_jobs index; 0226 adds an SMS Listing Ideas table.
# 0227 adds only a generated occasion rank and index to Etsy listings.
# 0228 adds another generated Etsy occasion rank/index only.
# 0229 adds only the V4 generated Etsy occasion rank/index.
# None changes the central image/resource tables. Review every later migration.
EXPECTED_REVISION = "0222_cam_image_v7_crop"
COMPATIBLE_REVISIONS = frozenset({
    EXPECTED_REVISION,
    "0223_listing_color_observation",
    "0224_pod_production_rbac",
    "0225_deferred_error_lookup",
    "0226_etsy_listing_idea_status",
    "0227_etsy_occasion_rank_v2",
    "0228_etsy_occasion_rank_v3",
    "0229_etsy_occasion_rank_v4",
})

def compatible_revision(revision):
    return isinstance(revision, str) and revision in COMPATIBLE_REVISIONS

TABLES = (
    model.ImageFlowControl, model.ImageBatch, model.ImagePack, model.ImageRole,
    model.ImageCommand, model.ImageCapabilityState, model.ImageUploadIntent,
    model.ImagePlanApproval, model.ImageQAApproval, ImageQARecordSubmission,
    RenderResource,
)
REQUIRED_COLUMNS = {
    cls.__table__.name: frozenset(col.name for col in cls.__table__.columns)
    for cls in TABLES
}


def release_commit():
    # Resolve from the running code, not the mutable current symlink.
    try:
        value = (Path(__file__).resolve().parents[5] / ".cam-release").read_text(
            encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return value if re.fullmatch(r"[a-f0-9]{40}", value) else None


def schema_evidence(db):
    result = {
        "releaseCommit": release_commit(),
        "schemaExpectedRevision": EXPECTED_REVISION,
        "migrationRevision": None,
        "centralSchemaReady": False,
        "releasePhase": "CENTRAL_SCHEMA_UNVERIFIED",
        "imageSchemaTablesVerified": 0,
    }
    # Production is PostgreSQL. SQLite fixtures must not masquerade as live.
    if db.get_bind().dialect.name != "postgresql":
        return result
    try:
        with db.begin_nested():
            versions = list(db.scalars(text("SELECT version_num FROM alembic_version")))
            if len(versions) != 1:
                return result
            result["migrationRevision"] = versions[0]
            rows = db.execute(text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND "
                "(table_name LIKE 'cam_image_%' OR table_name = 'cam_render_resources')"
            )).all()
        found = {}
        for table, column in rows:
            found.setdefault(table, set()).add(column)
        count = sum(columns <= found.get(table, set())
                    for table, columns in REQUIRED_COLUMNS.items())
        result["imageSchemaTablesVerified"] = count
        if compatible_revision(versions[0]) and count == len(REQUIRED_COLUMNS):
            result.update(centralSchemaReady=True,
                          releasePhase="CENTRAL_SCHEMA_READY_DISABLED")
    except SQLAlchemyError:
        # Do not expose SQL, credentials or provider exceptions in readiness.
        pass
    return result
