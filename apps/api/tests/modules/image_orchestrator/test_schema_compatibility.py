"""Reviewed additive migration compatibility; no live schema or claim changes."""
from unittest.mock import MagicMock
from pathlib import Path
import os

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.modules.image_orchestrator import readiness, v7_rollout
from app.modules.image_orchestrator.identity import ImageIdentity

OLD = "0222_cam_image_v7_crop"
NEW = "0223_listing_color_observation"
POD = "0224_pod_production_rbac"
DEFERRED = "0225_deferred_error_lookup"
LISTING_IDEA = "0226_etsy_listing_idea_status"
OCCASION = "0227_etsy_occasion_rank_v2"
OCCASION_V3 = "0228_etsy_occasion_rank_v3"
OCCASION_V4 = "0229_etsy_occasion_rank_v4"


def database(revisions, missing=None, dialect="postgresql"):
    db = MagicMock()
    db.get_bind.return_value.dialect.name = dialect
    db.scalars.return_value = revisions
    db.execute.return_value.all.return_value = [
        (table, column)
        for table, columns in readiness.REQUIRED_COLUMNS.items()
        for column in columns
        if (table, column) != missing
    ]
    return db


@pytest.mark.parametrize("revision", [OLD, NEW, POD, DEFERRED, LISTING_IDEA, OCCASION, OCCASION_V3, OCCASION_V4])
def test_reviewed_revision_and_complete_columns_ready(revision):
    result = readiness.schema_evidence(database([revision]))
    assert result["migrationRevision"] == revision
    assert result["centralSchemaReady"]
    assert result["imageSchemaTablesVerified"] == len(readiness.REQUIRED_COLUMNS) == 11


@pytest.mark.parametrize("revision", ["0221_unknown", "0224_unreviewed", "9999_future", None])
def test_unknown_revision_is_not_ready_even_with_all_columns(revision):
    result = readiness.schema_evidence(database([revision]))
    assert not result["centralSchemaReady"]
    assert result["imageSchemaTablesVerified"] == 11


@pytest.mark.parametrize("revision", [OLD, NEW, POD, DEFERRED, LISTING_IDEA, OCCASION, OCCASION_V3, OCCASION_V4])
def test_missing_required_column_stays_fail_closed(revision):
    table, columns = next(iter(readiness.REQUIRED_COLUMNS.items()))
    result = readiness.schema_evidence(database([revision], missing=(table, next(iter(columns)))))
    assert not result["centralSchemaReady"]
    assert result["imageSchemaTablesVerified"] == 10


@pytest.mark.parametrize("revisions", [[], [OLD, NEW]])
def test_single_migration_head_still_required(revisions):
    assert not readiness.schema_evidence(database(revisions))["centralSchemaReady"]


def test_sqlite_and_query_errors_do_not_report_readiness():
    assert not readiness.schema_evidence(database([NEW], dialect="sqlite"))["centralSchemaReady"]
    db = database([NEW])
    db.execute.side_effect = SQLAlchemyError("fixture")
    assert not readiness.schema_evidence(db)["centralSchemaReady"]


@pytest.mark.parametrize("revision,ready,compatible", [
    (OLD, True, True), (NEW, True, True), (NEW, False, False),
    (POD, True, True), (DEFERRED, True, True), (DEFERRED, False, False),
    (LISTING_IDEA, True, True), (LISTING_IDEA, False, False),
    (OCCASION, True, True), (OCCASION, False, False),
    (OCCASION_V3, True, True), (OCCASION_V3, False, False),
    (OCCASION_V4, True, True), (OCCASION_V4, False, False),
    ("0224_unreviewed", True, False),
])
def test_v7_gate_uses_same_compatibility_but_never_enables_render(revision, ready, compatible):
    db = MagicMock()
    identity = ImageIdentity("test-tenant", "muse-image-01", "muse")
    gate = v7_rollout.describe(db, identity, {
        "centralSchemaReady": ready, "migrationRevision": revision,
    })
    assert gate["storageSchemaCompatible"] is compatible
    assert ("V7_STORAGE_SCHEMA_NOT_VERIFIED" not in gate["blockers"]) is compatible
    assert gate["status"] == "PREPARED_DISABLED"
    assert not gate["rendererCallsAuthorized"]
    assert not gate["automaticProductionActivationAllowed"]
    assert not gate["galleryAllowed"]
    db.get.assert_not_called()


def test_migration_heads_reviewed_for_image_compatibility():
    # A new migration must explicitly review image schema compatibility.
    from alembic.script import ScriptDirectory
    root = Path(__file__).resolve().parents[5]
    scripts = ScriptDirectory(os.path.join(root, "database", "migrations"))
    heads = scripts.get_heads()
    assert len(heads) == 1
    assert readiness.compatible_revision(heads[0])
    assert scripts.get_revision(NEW).down_revision == OLD
    assert scripts.get_revision(POD).down_revision == NEW
    assert scripts.get_revision(DEFERRED).down_revision == POD
    assert scripts.get_revision(LISTING_IDEA).down_revision == DEFERRED
    assert scripts.get_revision(OCCASION).down_revision == LISTING_IDEA
    assert scripts.get_revision(OCCASION_V3).down_revision == OCCASION
    assert scripts.get_revision(OCCASION_V4).down_revision == OCCASION_V3
