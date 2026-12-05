"""Operator-only canary: fresh preview, one job, and post-worker readback.

Requires a normal reviewed release containing the canary module. No public
endpoint, no direct SQL updates, no Elasticsearch write methods.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re


# Finite reviewed production campaign. Keep raw tenant and object identifiers
# in operator records, not public source. Each digest binds the exact triple;
# operator arguments cannot expand the two-pair cohort. This is scope binding,
# not authentication: the existing operator/runtime permission boundary stays.
CAMPAIGN_DIGESTS = frozenset({
    "c6c71eaa05ef8c30bb298154699c4fa92334d6666dbe625411cf16acaddada0a",
    "457297aa6115b522d18faf28f185a25f64bce41d7ed0126c3b4a34161b48b05a",
})


def campaign_digest(tenant, pipeline_id, prior_job_id):
    fields = (tenant, pipeline_id, prior_job_id)
    if (not isinstance(tenant, str) or not 1 <= len(tenant) <= 128
            or any(not isinstance(v, str) or not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", v)
                for v in fields[1:])):
        raise ValueError("outside_reviewed_campaign")
    encoded = json.dumps(fields, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def require_campaign_pair(tenant, pipeline_id, prior_job_id):
    if campaign_digest(tenant, pipeline_id, prior_job_id) not in CAMPAIGN_DIGESTS:
        raise ValueError("outside_reviewed_campaign")


def pin_release(commit):
    root = Path(__file__).resolve().parents[4]
    if (not re.fullmatch(r"[0-9a-f]{40}", commit)
            or root.name != commit or root.parent.name != "releases"
            or (root.parent.parent / "current").resolve() != root
            or (root / ".cam-release").read_text().strip() != commit
            or not (root / ".cam-release-ready").is_file()):
        raise RuntimeError("active_release_mismatch")


def run(args):
    require_campaign_pair(args.tenant, args.pipeline_id, args.prior_job_id)
    from app.core.config import get_settings
    from app.modules.pipeline.search_failed_canary import canonical_uuid, queue_reviewed_canary, MARKER
    if not all(canonical_uuid(v) for v in (args.pipeline_id, args.prior_job_id)):
        raise ValueError("canonical_ids_required")
    if args.apply and not re.fullmatch(r"[0-9a-f]{64}", args.review_token or ""):
        raise ValueError("fresh_preview_token_required")
    pin_release(args.release)
    settings = get_settings()
    if not settings.is_production or not str(settings.DATABASE_URL or "").startswith("postgresql"):
        raise RuntimeError("production_required")
    # Explicit local deployed V3 service only; no user-supplied URL.
    if (str(settings.ELASTICSEARCH_URL or "").rstrip("/") not in
            ("http://127.0.0.1:9200", "http://localhost:9200")
            or settings.ELASTICSEARCH_INDEX_PREFIX != "creative-assets"):
        raise RuntimeError("unexpected_search_configuration")
    from app.core.database import SessionLocal
    from app.modules.pipeline.model import AssetPipelineModel as P
    from app.modules.ai_metadata.model import AssetAiAnalysisModel as A
    from app.modules.processing.model import ProcessingJobModel as J
    from app.modules.search.source_index import SearchSourceIndexResolver
    from app.modules.search.index_types import build_search_index_document
    from sqlalchemy import and_, select, text
    import httpx

    with httpx.Client(base_url="http://127.0.0.1:9200", timeout=3,
                      trust_env=False) as client:
        alias = "creative-assets-v3-write"
        def read_json(path):
            return client.get(path).raise_for_status().json()
        def live_index():
            pin_release(args.release)
            health = read_json("/_cluster/health")
            if (health.get("status") != "green" or health.get("unassigned_shards") != 0
                    or health.get("number_of_pending_tasks") != 0):
                raise RuntimeError("search_not_ready")
            aliases = read_json("/_alias/" + alias)
            if len(aliases) != 1:
                raise RuntimeError("ambiguous_write_alias")
            name, entry = next(iter(aliases.items()))
            if entry["aliases"][alias].get("is_write_index") is not True:
                raise RuntimeError("write_alias_unverified")
            mapping = read_json("/" + alias + "/_mapping")
            if set(mapping) != {name}:
                raise RuntimeError("mapping_alias_changed")
            m = mapping[name]["mappings"]
            props = m["properties"]
            if (m.get("dynamic") != "strict" or any(
                props.get(k, {}).get("type") != "keyword" for k in ("parent_id", "ancestor_ids"))):
                raise RuntimeError("mapping_changed")
            if read_json("/" + alias + "/_settings?filter_path=*.settings.index.blocks"):
                raise RuntimeError("search_index_blocked")
            return name
        index = live_index()
        def read_hit(asset_id):
            if not canonical_uuid(asset_id):
                raise ValueError("invalid_asset_id")
            if live_index() != index:
                raise RuntimeError("write_alias_changed")
            hit = read_json("/" + alias + "/_doc/" + asset_id)
            if hit.get("_index") != index:
                raise RuntimeError("document_index_changed")
            return hit

        with SessionLocal() as s:
            if not args.apply:
                s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            s.execute(text("SET LOCAL statement_timeout = '5s'"))
            s.execute(text("SET LOCAL lock_timeout = '500ms'"))
            if s.scalar(text("SELECT current_database()")) != "creative_asset_manager":
                raise RuntimeError("wrong_database")
            if not args.apply and s.scalar(text("SHOW transaction_read_only")) != "on":
                raise RuntimeError("readonly_required")
            if args.apply and not s.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                    {"key": f"cam-search-failed-recovery:{args.tenant}"}):
                s.rollback()
                return {"outcome": "busy", "committed": False}, 2

            def verify_completed(pipeline_id, prior_id):
                row = s.execute(select(P,A,J).select_from(P).join(A,and_(A.id==P.analysis_id,
                    A.tenant_id==P.tenant_id,A.asset_id==P.asset_id)).join(J,and_(
                    J.tenant_id==P.tenant_id,J.entity_id==P.id,
                    J.idempotency_key==f"pipeline:{pipeline_id}:asset_index:{MARKER}"))
                    .where(P.tenant_id==args.tenant,P.id==pipeline_id)).one_or_none()
                if row is None:
                    return False
                p,a,j = row
                if (j.status!="completed" or j.attempt_count!=1 or j.max_attempts!=1
                        or (j.payload_json or {}).get("prior_job_id")!=prior_id
                        or p.state!="completed" or a.status!="completed"
                        or not p.projection_checksum or p.projection_checksum!=a.projection_checksum
                        or p.indexed_projection_checksum!=p.projection_checksum
                        or p.indexed_projection_version!=p.projection_version
                        or p.projection_version!=a.search_projection_version
                        or p.content_hash!=a.content_hash):
                    return False
                doc = build_search_index_document(a,**asdict(
                    SearchSourceIndexResolver(s,point_lookup=True).for_asset(
                        tenant_id=args.tenant,asset_id=p.asset_id))).to_document()
                hit = read_hit(p.asset_id)
                return (hit.get("found") is True and hit.get("_id")==p.asset_id
                        and doc.get("tenant_id")==args.tenant and doc==hit.get("_source"))

            if args.verify:
                verified = verify_completed(args.pipeline_id,args.prior_job_id)
                s.rollback()
                return {"outcome":"verified" if verified else "not_verified",
                        "pipeline_id":args.pipeline_id,"committed":False}, 0 if verified else 2

            # At most two reviewed canaries in this finite operator campaign.
            # Before a second, independently re-read the first's full parity.
            existing = list(s.scalars(select(J).where(
                J.tenant_id==args.tenant,J.job_type=="asset_index",
                J.idempotency_key.like(f"%:{MARKER}")).limit(3)))
            if len(existing)>=2 or any(j.entity_id==args.pipeline_id for j in existing):
                s.rollback()
                return {"outcome":"campaign_budget_or_duplicate","committed":False}, 2
            for j in existing:
                prior_id = (j.payload_json or {}).get("prior_job_id")
                require_campaign_pair(args.tenant, j.entity_id, prior_id)
                if not verify_completed(j.entity_id, prior_id):
                    s.rollback()
                    return {"outcome":"previous_canary_not_verified","committed":False}, 2
            receipt = queue_reviewed_canary(s,settings,tenant_id=args.tenant,
                pipeline_id=args.pipeline_id,prior_id=args.prior_job_id,release=args.release,
                read_index_document=read_hit,review_token=args.review_token,apply=args.apply)
            pin_release(args.release)
            committed = bool(args.apply and receipt.outcome=="queued" and receipt.job_id)
            if committed:
                s.commit()
            else:
                s.rollback()
            return {**asdict(receipt),"committed":committed}, (
                0 if committed or (not args.apply and receipt.outcome=="eligible") else 2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--pipeline-id", required=True)
    parser.add_argument("--prior-job-id", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--review-token")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    try:
        report, code = run(args)
    except Exception as exc:
        report, code = {"outcome":"blocked","error_type":type(exc).__name__}, 2
    print(json.dumps(report,sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
