from logging.config import fileConfig
import os

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.database import Base
from app.modules.processing import model as processing_models  # noqa: F401
from app.modules.assets import model as asset_models  # noqa: F401
from app.modules.storage import model as storage_models  # noqa: F401
from app.modules.external_ingestion import model as external_ingestion_models  # noqa: F401
from app.modules.search import operations_model as search_operation_models  # noqa: F401
from app.modules.ai_metadata import model as ai_metadata_models  # noqa: F401
from app.modules.ai_governance import model as ai_governance_models  # noqa: F401
from app.modules.metadata import model as metadata_models  # noqa: F401
from app.modules.auth_persistence import model as auth_persistence_models  # noqa: F401
from app.modules.authorization import model as authorization_models  # noqa: F401
from app.modules.etsy_spy import model as etsy_spy_models  # noqa: F401
from app.modules.amazon_spy import model as amazon_spy_models  # noqa: F401
from app.modules.agent_harness import model as agent_harness_models  # noqa: F401
from app.modules.tag import model as tag_models  # noqa: F401
from app.modules.source_sync import model as source_sync_models  # noqa: F401
from app.modules.retention import model as retention_models  # noqa: F401
from app.modules.authorization import folder_scope as folder_scope_models  # noqa: F401
from app.modules.inventory import model as inventory_models  # noqa: F401
from app.modules.branding_dna import model as branding_dna_models  # noqa: F401
from app.modules.branding_dna import access_declaration_model as branding_dna_access_declaration_models  # noqa: F401
from app.modules.branding_dna import access_review_model as branding_dna_access_review_models  # noqa: F401
from app.modules.branding_dna import evidence_model as branding_dna_evidence_models  # noqa: F401
from app.modules.branding_dna import evidence_assessment_model as branding_dna_evidence_assessment_models  # noqa: F401
from app.modules.branding_dna import dna_version_model as branding_dna_version_models  # noqa: F401
from app.modules.branding_dna import scout_session_model as branding_dna_scout_session_models  # noqa: F401
from app.modules.branding_dna import knowledge_model as branding_dna_knowledge_models  # noqa: F401
from app.modules.branding_dna import handoff_model as branding_dna_handoff_models  # noqa: F401
from app.modules.inventory.jobs import model as inventory_job_models  # noqa: F401
from app.modules.realistic_review_ugc import model as rrugc_models  # noqa: F401
from app.modules.realistic_review_ugc import typography_model as rrugc_typography_models  # noqa: F401
from app.modules.inventory import persistence_model as inventory_persistence_models  # noqa: F401
from app.modules.video_generation import model as video_generation_models  # noqa: F401
from app.modules.visual_search import backfill_model as visual_search_backfill_models  # noqa: F401
from app.modules.creative_pipeline import model as creative_pipeline_models  # noqa: F401
from app.modules.public_review import model as public_review_models  # noqa: F401
from app.modules.video_cache import model as video_cache_models  # noqa: F401
from app.modules.mcp import model as mcp_models  # noqa: F401

config = context.config
if (
    config.config_file_name is not None
    and config.attributes.get("configure_logger", True)
):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

database_url = config.attributes.get("database_url") or os.getenv("DATABASE_URL")
if database_url:
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        context.configure(
            connection=supplied_connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
