"""Tenant-scoped, lease-aware Muse command discovery.

Discovery is read-only: claiming still requires the atomic command claim API.
In particular an active or malformed lease must never hide later pending work
by consuming the database-side LIMIT before eligibility is checked.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from uuid import UUID
import re
from collections.abc import Iterable

from sqlalchemy import and_, or_, select

from .model import CamMuseCommand


def claimable_commands_query(
    tenant_id: str,
    now: datetime,
    *,
    actions: Iterable[str] | None = None,
):
    """Oldest available first; exclude active and NULL-expiry claimed leases."""
    claimable = or_(
        CamMuseCommand.status == "pending",
        and_(
            CamMuseCommand.status == "claimed",
            CamMuseCommand.lease_expires_at.is_not(None),
            CamMuseCommand.lease_expires_at <= now,
        ),
    )
    query = select(CamMuseCommand).where(
        CamMuseCommand.tenant_id == tenant_id,
        CamMuseCommand.attempts < 5,
        claimable,
    )
    if actions is not None:
        query = query.where(CamMuseCommand.action.in_(tuple(actions)))
    return query.order_by(
        CamMuseCommand.created_at.asc(),
        CamMuseCommand.command_id.asc(),
    )


# Only an admitted runner may supply offers from the existing per-worker
# discovery/claimAllowed checks. This is an advisory selection, not a queue,
# account registration, readiness certificate or render/lease grant.
GATEWAY_OFFER_LIMIT = 160  # four accounts, two flows, twenty offers per flow
GATEWAY_AGE_SECONDS = 1800
_OFFER_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


@dataclass(frozen=True)
class DispatchOffer:
    account_id: str
    worker_id: str
    flow: str
    work_id: str
    ready_since: int
    priority: int = 0
    rerun: bool = False

    @property
    def key(self):
        return self.flow, self.work_id

    @property
    def metadata(self):
        return self.ready_since, self.priority, self.rerun


def video_offer_id(item):
    """Stable exact command/artwork/attempt identity for a fresh video offer."""
    if not isinstance(item,dict) or item.get("phase")!="create_video" or item.get("status")!="pending":
        return None
    command=item.get("commandId")
    listing=item.get("listingId")
    sha=item.get("artworkSha256")
    attempt=item.get("attempts")
    try:
        if str(UUID(command))!=command:return None
    except (TypeError,ValueError,AttributeError):return None
    if (not isinstance(listing,str) or not re.fullmatch(r"[0-9]{5,20}",listing)
            or not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{64}",sha)
            or type(attempt) is not int or not 0<=attempt<5):
        return None
    key=hashlib.sha256(json.dumps([command,listing,sha,attempt],
                       separators=(",",":")).encode()).hexdigest()
    return "video-"+command+"-"+key


def direct_video_offer_supported(claim):
    """Direct-output candidate cannot acquire work requiring assembly.

    Keep strict/legacy items in the original command discovery; never
    silently convert their contracts for a Gateway offer.
    """
    from .story_lite import LITE_POLICY,LITE_OUTPUT,LITE_SOURCE
    from .story_prompts import STORY_VERSION
    if not isinstance(claim,dict) or claim.get("creativePolicy")!=LITE_POLICY:
        return False
    body=claim.get("body")
    return (isinstance(body,dict) and body.get("storyVersion")==STORY_VERSION
            and body.get("storyOutputContract")==LITE_OUTPUT
            and body.get("storySourceContract")==LITE_SOURCE
            and not body.get("storyActionContract") and not body.get("placementProofContract"))


def project_gateway_video_offers(items, binding, now):
    """Project already gated command discovery, not a fresh eligibility query."""
    result=[]
    for item in items[:20]:
        key=video_offer_id(item)
        if key is None or not direct_video_offer_supported(item.get("videoJobClaim")):continue
        try:
            dt=datetime.fromisoformat(item["createdAt"].replace("Z","+00:00"))
            if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone.utc)
            created=int(dt.timestamp())
        except (AttributeError,TypeError,ValueError,KeyError,OverflowError):continue
        if not 0<=created<=now:continue
        # Existing video ordering remains the discovery authority. Assign
        # only the shared age tier here, without inventing a provider score.
        result.append({"accountId":binding.account_id,"workerId":binding.video_worker_id,
            "flow":"video","workId":key,"readySince":created,"priority":0,"rerun":False,
            "commandId":item["commandId"]})
    return result


def plan_gateway_dispatch(db, tenant, offers, now, *, environ):
    """Select up to four independent eligible units without allocating leases.

    Offers come from the existing authenticated runner discovery, including
    its own runtime, policy ACK, source, quota and retry eligibility checks.
    Here recheck explicit account binding and shared resource/cooldown hints.
    The caller MUST still obtain the real claim with its exact account pin
    and use the existing durable submission/receipt flow. No provider call.
    """
    from .worker_accounts import (gateway_claim_binding, WorkerAccountConfigError,
                                  SUPPORTED_POLICY_WORKER_IDS)
    from app.modules.render_resources import service as res

    if (type(now) is not int or now < 0 or not isinstance(offers, (list, tuple))
            or len(offers) > GATEWAY_OFFER_LIMIT):
        raise ValueError("gateway_dispatch_offers_invalid")
    groups = {}
    eligibility = {}
    seen = set()
    for offer in offers:
        if (not isinstance(offer, DispatchOffer)
                or offer.account_id not in SUPPORTED_POLICY_WORKER_IDS
                or offer.flow not in ("image", "video")
                or not all(isinstance(v, str) and _OFFER_ID.fullmatch(v)
                           for v in (offer.worker_id, offer.work_id))
                or type(offer.ready_since) is not int or not 0 <= offer.ready_since <= now
                or type(offer.priority) is not int or not 0 <= offer.priority <= 2147483647
                or type(offer.rerun) is not bool or (offer.rerun and offer.flow != "image")):
            raise ValueError("gateway_dispatch_offer_invalid")
        group = groups.setdefault(offer.key, {"metadata": offer.metadata, "offers": {}})
        if group["metadata"] != offer.metadata:
            raise ValueError("gateway_dispatch_metadata_conflict")
        pair = (offer.account_id, offer.key)
        if pair in seen:
            raise ValueError("gateway_dispatch_offer_duplicate")
        seen.add(pair)
        identity = offer.account_id, offer.worker_id, offer.flow
        if identity not in eligibility:
            try:
                binding = gateway_claim_binding(environ, tenant, offer.worker_id, offer.flow)
                eligibility[identity] = bool(binding and binding.account_id == offer.account_id
                    and res.claim_block_reason(db, tenant, offer.worker_id, offer.flow,
                                               now, environ=environ) is None)
            except (WorkerAccountConfigError, res.ResourceConflict):
                eligibility[identity] = False
        if eligibility[identity]:
            group["offers"][offer.account_id] = offer

    def rank(key):
        ready_since, priority, rerun = groups[key]["metadata"]
        # Give requested reruns one 30-minute age tier of priority.
        # An older continuously eligible regular item can eventually outrank
        # newly arriving reruns. Preserve explicit priority within a tier.
        tier = (now - ready_since) // GATEWAY_AGE_SECONDS + int(rerun)
        return -tier, not rerun, -priority, ready_since, key

    # Ordered augmenting paths maximize independent account utilization:
    # a high-priority flexible unit can move to another eligible account
    # to leave the only possible account for a constrained unit. Never drop
    # an already matched higher-ranked unit or assign a unit twice.
    assigned = {}
    def place(key, visited):
        for account in sorted(groups[key]["offers"]):
            if account in visited:
                continue
            visited.add(account)
            previous = assigned.get(account)
            if previous is None or place(previous, visited):
                assigned[account] = key
                return True
        return False

    for key in sorted(groups, key=rank):
        place(key, set())
        if len(assigned) == len(SUPPORTED_POLICY_WORKER_IDS):
            break
    return tuple(groups[key]["offers"][account] for account, key in
                 sorted(assigned.items(), key=lambda item: rank(item[1])))


def decode_gateway_polls(polls):
    """Decode normalized authenticated discovery responses; no grant."""

    if not isinstance(polls,(tuple,list)) or len(polls)>8:
        raise ValueError("gateway_dispatch_polls_invalid")
    offers=[]
    required={"accountId","workerId","flow","workId","readySince","priority","rerun"}
    sources=set()
    seen=set()
    for payload in polls:
        if (not isinstance(payload,dict)
                or payload.get("gatewayOfferProtocol")!="CAM_MUSE_GATEWAY_OFFER_V1"
                or not isinstance(payload.get("gatewayOffers"),list)
                or len(payload["gatewayOffers"])>20):
            raise ValueError("gateway_dispatch_poll_invalid")
        identity=None
        for wire in payload["gatewayOffers"]:
            if not isinstance(wire,dict):raise ValueError("gateway_dispatch_offer_invalid")
            flow=wire.get("flow")
            fields=required|({"commandId"} if flow=="video" else set())
            if set(wire)!=fields:raise ValueError("gateway_dispatch_offer_invalid")
            account,worker,work=wire["accountId"],wire["workerId"],wire["workId"]
            if (account not in ("muse-01","muse-02","muse-03","muse-04")
                    or not all(isinstance(v,str) and _OFFER_ID.fullmatch(v)
                               for v in (worker,flow,work))
                    or type(wire["readySince"]) is not int or wire["readySince"]<0
                    or type(wire["priority"]) is not int or not 0<=wire["priority"]<=2147483647
                    or type(wire["rerun"]) is not bool
                    or (wire["rerun"] and flow!="image")):
                raise ValueError("gateway_dispatch_offer_invalid")
            if flow=="video":
                command=wire["commandId"]
                if (not isinstance(command,str)
                        or not re.fullmatch(r"[a-f0-9-]{36}",command)
                        or not re.fullmatch(r"video-"+re.escape(command)+r"-[a-f0-9]{64}",work)):
                    raise ValueError("gateway_dispatch_offer_invalid")
            elif flow!="image":
                raise ValueError("gateway_dispatch_offer_invalid")
            current=(account,worker,flow)
            unique=(account,flow,work)
            if unique in seen:raise ValueError("gateway_dispatch_offer_duplicate")
            seen.add(unique)
            if identity is None:identity=current
            elif identity!=current:raise ValueError("gateway_dispatch_poll_identity_conflict")
            offers.append(DispatchOffer(account,worker,flow,work,wire["readySince"],
                                        wire["priority"],wire["rerun"]))
        if identity is not None:
            if identity in sources:raise ValueError("gateway_dispatch_poll_duplicate")
            sources.add(identity)
    return tuple(offers)


def plan_gateway_dispatch_from_polls(db,tenant,polls,now,*,environ):
    """Consume existing authenticated polls; planner rechecks real capacity."""
    return plan_gateway_dispatch(db,tenant,decode_gateway_polls(polls),now,environ=environ)
