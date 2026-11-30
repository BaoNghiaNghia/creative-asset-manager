"""Authenticated, read-only V7 rollout gate.

A contract announcement is not a render grant. Historical operator preview
evidence remains immutable and cannot be promoted to production by this GET.
"""
from sqlalchemy import select
from . import policy as p, v7_output as v7
from .model import ImagePack, ImageRole
from .readiness import compatible_revision

PROTOCOL="CAM_MUSE_IMAGE_V7_AUTOMATION_GATE_V1"
CANARY_TENANT="creative-assets-prod"
CANARY_PACK="dba9fc44ced1c427c8bb9571b46b6adf282832bf479f82b68edc856b5925d508"
CANARY_PREVIEW_GATE="df3dbe380ac29646e00e3f7bdd195b10b23759bc613f178d0b4183dabe64345c"
CANARY_PLAN="1bf5c33ac2b139aebb53594b364ff5d57146d8c646b0983b19d5506acf1591c7"
CANARY_LOCK="b7e872b58e2636e7496abe56fd5c1ef8f6a363145fa044b1c74567387bbc2c2c"
CROP_REVISION="0222_cam_image_v7_crop"


def describe(db, identity, schema):
    p.require(identity.kind=="muse" and identity.worker=="muse-image-01",
              "dedicated_image_worker_required")
    compatible=(schema.get("centralSchemaReady") is True
                and compatible_revision(schema.get("migrationRevision")))
    value={"protocol":PROTOCOL,"status":"PREPARED_DISABLED",
      "releaseCommit":schema.get("releaseCommit"),
      "migrationRevision":schema.get("migrationRevision"),
      "outputContractSha256":v7.contract()["contractSha256"],
      "storageSchemaCompatible":compatible,
      "outputContractPublished":True,
      "productionReceiptWireVerified":False,"v7RunnerBundleVerified":False,
      "canaryProductionValidated":False,"automaticNextProductVerified":False,
      "claimEnabled":False,"rendererCallsAuthorized":False,
      "creativePlanRenderAllowed":False,"galleryAllowed":False,
      "automaticProductionActivationAllowed":False,"scope":"read_only",
      "blockers":([] if compatible else ["V7_STORAGE_SCHEMA_NOT_VERIFIED"])+[
        "V7_MUSE_BUNDLE_AND_WIRE_NOT_VERIFIED",
        "TRUSTED_ORIGIN_AND_COMPOSITOR_ADAPTER_NOT_LIVE",
        "V7_CANARY_PRODUCTION_RECEIPTS_NOT_VERIFIED",
        "FULL_AUTO_13_END_TO_END_NOT_VERIFIED"]}
    if compatible and identity.tenant==CANARY_TENANT:
        pack=db.get(ImagePack,(identity.tenant,CANARY_PACK))
        if pack is not None:
            rows=db.scalars(select(ImageRole).where(ImageRole.tenant_id==identity.tenant,
                     ImageRole.pack_id==pack.pack_id).order_by(ImageRole.role)).all()
            verified=[r.role for r in rows if r.status=="verified"]
            published=[]
            for row in rows:
                if row.status!="verified" or not isinstance(row.receipt_state,dict):
                    continue
                try:
                    receipt=p.StoredReceipt(**row.receipt_state)
                    if receipt.placement_sha==pack.placement_sha256 and receipt.publication_ready:
                        published.append(row.role)
                except (TypeError,ValueError):
                    continue
            value["canary"]={"listingId":pack.listing_key,"packId":pack.pack_id,
                "packEpoch":pack.epoch,"packRevision":pack.pack_revision,
                "placementLockSha256":pack.placement_sha256,
                "historicalOperatorPreviewGateSha256":CANARY_PREVIEW_GATE,
                "historicalPinnedCreativePlanSha256":CANARY_PLAN,
                "historicalEvidenceIsAuthorization":False,
                "originalLockUnchanged":pack.placement_sha256==CANARY_LOCK,
                "centralVerifiedRoles":verified,"publicationReadyRoles":published,
                "holdRoles":[r.role for r in rows if r.status=="hold"],
                "missingRoles":[r.role for r in rows if r.status!="verified"],
                "newAttemptsAuthorized":False,"priorBlankGrantReusable":False}
    return {**value,"gateSha256":p.canonical_sha(value)}
