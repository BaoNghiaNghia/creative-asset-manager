"""Dedicated Muse identities, with opt-in verified gateway enrollment.

Every account authenticates with its own random bearer secret. CAM stores only
SHA-256 fingerprints supplied through its protected environment. Separate
worker cooldowns never pause or advance the other account's local budget.

No new DB instance, no renderer and no automatic login session duplication.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Mapping

WORKER_IDS = ("muse-01", "muse-02")
# Policy protocol compatibility is separate from the active auth roster.
# New workers must not claim until account binding and fencing are verified.
PENDING_WORKER_IDS = ("muse-03", "muse-04")
# Deployment roles are explicit worker identities, never physical account IDs.
VIDEO_ONLY_WORKER = "muse-03"
DISABLED_IMAGE_WORKER = "muse-image-03"
SUPPORTED_POLICY_WORKER_IDS = (*WORKER_IDS, *PENDING_WORKER_IDS)
PROTOCOL = "CAM_MUSE_DUAL_WORKER_V1"
POLICY_VERSION = "2026-11-23.dual-worker.1"
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{48,128})\Z")


class WorkerAccountConfigError(ValueError):
    pass


@dataclass(frozen=True)
class WorkerIdentity:
    id: str
    legacy: bool = False


REGISTRY_FILE_NAME = "muse-worker-registration-v1.json"
REGISTRY_MAX_BYTES = 16 * 1024  # bounded space for four bindings and reviewed receipt references


def registration_file(environ: Mapping[str, str]) -> Path:
    """Find the protected project ops registry across release symlink switches."""
    explicit = environ.get("CAM_MUSE_WORKER_REGISTRATION_FILE")
    if explicit:
        return Path(explicit)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "ops" / REGISTRY_FILE_NAME
        if candidate.is_file():
            return candidate
    # No registry at all is legacy mode; a malformed one fails closed.
    return Path.cwd() / "ops" / REGISTRY_FILE_NAME


def _validated_roster(obj: object) -> dict[str, str]:
    if not isinstance(obj, dict) or set(obj) != set(WORKER_IDS):
        raise WorkerAccountConfigError("Exactly two configured worker IDs required")
    if any(not isinstance(v, str) or not HEX64.fullmatch(v) for v in obj.values()):
        raise WorkerAccountConfigError("Invalid worker token hash")
    if len(set(obj.values())) != 2:
        raise WorkerAccountConfigError("Worker tokens must be distinct")
    return dict(obj)


def read_registration(environ: Mapping[str, str]) -> dict | None:
    """Use a root-controlled 0600 registry, without saving any raw token."""
    path = registration_file(environ)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not path.is_file() or path.is_symlink()
            or info.st_size < 50 or info.st_size > REGISTRY_MAX_BYTES
            or (info.st_mode & 0o077)):
        raise WorkerAccountConfigError("Muse worker registry permissions invalid")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise WorkerAccountConfigError("Invalid Muse worker registry") from exc
    if (not isinstance(raw, dict)
            or raw.get("schema") != "CAM_MUSE_WORKER_REGISTRATION_V1"
            or not isinstance(raw.get("workers"), dict)):
        raise WorkerAccountConfigError("Invalid Muse worker registry schema")
    return raw


@dataclass(frozen=True)
class GatewayAccountBinding:
    """Operator-owned mapping; not a provider session or admission grant."""
    account_id: str
    resource_id: str
    image_worker_id: str | None
    video_worker_id: str
    provider_identity_sha256: str
    verification_receipt_sha256: str

    @property
    def binding_sha256(self) -> str:
        # Bind the lease to the actual registered provider identity as well
        # as both worker IDs. A later registration edit cannot silently
        # authorize a child render using the previous account's grant.
        payload = [self.account_id, self.resource_id, self.image_worker_id,
                   self.video_worker_id, self.provider_identity_sha256]
        return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def gateway_account_bindings(environ: Mapping[str, str], tenant: str):
    """Read explicit mappings from the existing protected registration file.

    Never derive a physical account from a worker-name suffix. A mapping
    records an evidence reference; it is not independent proof that the
    provider session is live or that all legacy renderers have drained.
    """
    return _gateway_account_bindings(read_registration(environ), environ, tenant)


def _gateway_account_bindings(record, environ, tenant):
    if record is None or "gatewayAccountBindings" not in record:
        return ()
    raw = record["gatewayAccountBindings"]
    if (not isinstance(raw, dict) or set(raw) != {"tenantId", "accounts"}
            or not tenant or raw["tenantId"] != tenant
            or tenant != environ.get("CAM_MUSE_TENANT_ID")):
        raise WorkerAccountConfigError("Gateway binding tenant or schema invalid")
    accounts = raw["accounts"]
    if not isinstance(accounts, dict) or not 1 <= len(accounts) <= 4:
        raise WorkerAccountConfigError("Gateway account count invalid")
    required = {"resourceId", "imageWorkerId", "videoWorkerId",
                "providerIdentitySha256", "verificationReceiptSha256"}
    image_ids = {f"muse-image-{n:02d}" for n in range(1, 5)} - {DISABLED_IMAGE_WORKER}
    result = []
    seen = {"resourceId": set(), "imageWorkerId": set(),
            "videoWorkerId": set(), "providerIdentitySha256": set()}
    for account_id, item in sorted(accounts.items()):
        if (account_id not in SUPPORTED_POLICY_WORKER_IDS
                or not isinstance(item, dict) or set(item) != required
                or any(not isinstance(item[key], str) for key in required - {"imageWorkerId"})):
            raise WorkerAccountConfigError("Gateway account binding invalid")
        video = item["videoWorkerId"]
        member = record["workers"].get(video)
        # An explicit null participates in the lease digest. An old paired
        # receipt cannot authorize a video-only deployment.
        image = item["imageWorkerId"]
        if video == VIDEO_ONLY_WORKER:
            if image is not None:
                raise WorkerAccountConfigError("Video-only worker cannot have an Image mapping")
        elif not isinstance(image, str) or image not in image_ids:
            raise WorkerAccountConfigError("Gateway worker role mismatch")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item["resourceId"])
                or video not in SUPPORTED_POLICY_WORKER_IDS
                or not isinstance(member, dict)
                or member.get("status") not in ("active", "pending_activation")
                or not HEX64.fullmatch(item["providerIdentitySha256"])
                or not HEX64.fullmatch(item["verificationReceiptSha256"])):
            raise WorkerAccountConfigError("Gateway account binding evidence invalid")
        for key, values in seen.items():
            if item[key] in values:
                raise WorkerAccountConfigError("Gateway account binding collision")
            values.add(item[key])
        result.append(GatewayAccountBinding(
            account_id, item["resourceId"], item["imageWorkerId"], video,
            item["providerIdentitySha256"], item["verificationReceiptSha256"]))
    return tuple(result)


def gateway_binding_for(environ: Mapping[str, str], tenant: str,
                        worker: str, flow: str) -> GatewayAccountBinding:
    """Resolve only after the caller authenticates the exact worker identity."""
    if flow not in ("image", "video"):
        raise WorkerAccountConfigError("Gateway flow invalid")
    for binding in gateway_account_bindings(environ, tenant):
        expected = binding.image_worker_id if flow == "image" else binding.video_worker_id
        if expected is not None and expected == worker:
            return binding
    raise WorkerAccountConfigError("Gateway worker account binding missing")


def gateway_claim_binding(environ: Mapping[str, str], tenant: str,
                          worker: str, flow: str) -> GatewayAccountBinding | None:
    """Return a binding only for an explicitly fenced account.

    The protected operator registry is the control plane; a pending account
    mapping or a request header alone cannot switch the claim protocol.
    Evidence hashes are references to reviewed receipts, not proof by themselves.
    Never change or remove an activation entry before drain/reconciliation.
    """
    return _gateway_claim_binding(read_registration(environ), environ, tenant, worker, flow)


def _gateway_claim_binding(record, environ, tenant, worker, flow):
    if flow not in ("image", "video"):
        raise WorkerAccountConfigError("Gateway flow invalid")
    if flow == "image" and worker in (DISABLED_IMAGE_WORKER, VIDEO_ONLY_WORKER, None):
        raise WorkerAccountConfigError("Image execution disabled for this identity")
    # Reserve the two new enrollment identities without deriving their
    # physical account from a suffix. Until an explicit mapping exists,
    # their credentials can authenticate config but cannot get a legacy
    # unpinned Image grant. Preserve already mapped base-account drain.
    extra_image = flow == "image" and worker in ("muse-image-03", "muse-image-04")
    if record is None:
        if extra_image:
            raise WorkerAccountConfigError("Additional gateway Image account requires binding")
        return None
    # Additional mapped physical accounts are never legacy Image grants.
    # Match the explicit binding rather than assuming the worker suffix.
    # Existing two-account mappings can continue their reviewed legacy drain.
    pending_image = None
    if flow == "image":
        mappings = _gateway_account_bindings(record, environ, tenant)
        if extra_image and not any(b.image_worker_id == worker for b in mappings):
            raise WorkerAccountConfigError("Additional gateway Image account requires binding")
        pending_image = next((b for b in mappings
            if worker in (b.image_worker_id, b.video_worker_id)
            and (b.account_id not in WORKER_IDS or b.video_worker_id not in WORKER_IDS)), None)
    if "gatewayClaimActivation" not in record:
        if pending_image is not None:
            raise WorkerAccountConfigError("Additional gateway Image account requires activation")
        return None
    activation = record["gatewayClaimActivation"]
    if not isinstance(activation, dict) or not activation:
        raise WorkerAccountConfigError("Gateway claim activation invalid")
    bindings = _gateway_account_bindings(record, environ, tenant)
    by_account = {b.account_id: b for b in bindings}
    for account, evidence in activation.items():
        binding = by_account.get(account)
        if (binding is None or not isinstance(evidence, dict)
                or set(evidence) != {"bindingSha256", "drainReceiptSha256", "integrationReceiptSha256"}
                or record["workers"][binding.video_worker_id].get("status") != "active"
                or evidence["bindingSha256"] != binding.binding_sha256
                or any(not isinstance(value, str) or not HEX64.fullmatch(value)
                       for value in evidence.values())):
            raise WorkerAccountConfigError("Gateway claim activation evidence invalid")
    if pending_image is not None and pending_image.account_id not in activation:
        raise WorkerAccountConfigError("Additional gateway Image account requires activation")
    # Shared legacy video credentials cannot distinguish physical accounts.
    if flow == "video" and worker == "legacy":
        raise WorkerAccountConfigError("Gateway claims require exact worker identity")
    # The legacy video-token image API can use a video worker ID. Reject
    # that path for the activated account rather than permitting a bypass.
    for binding in bindings:
        if binding.account_id not in activation:
            continue
        if flow == "image" and worker == binding.video_worker_id:
            raise WorkerAccountConfigError("Gateway claims require exact image worker identity")
        expected = binding.image_worker_id if flow == "image" else binding.video_worker_id
        if expected == worker:
            return binding
    return None


def activated_image_workers(record, environ, tenant, video_roster, workers):
    """Admit new Image identities only through the existing reviewed binding."""
    if (not record or "gatewayClaimActivation" not in record
            or environ.get("CAM_MUSE_DUAL_WORKERS_ENABLED", "false").lower() == "true"):
        return frozenset()
    state = record.get("activation")
    if (not isinstance(state, dict) or state.get("enabled") is not True
            or state.get("protocol") != PROTOCOL or state.get("policyVersion") != POLICY_VERSION):
        raise WorkerAccountConfigError("Gateway registration activation invalid")
    members = record["workers"]
    if any(not isinstance(members.get(w), dict) or members[w].get("status") != "active"
           or members[w].get("token_sha256") != video_roster.get(w) or w not in video_roster
           for w in WORKER_IDS):
        raise WorkerAccountConfigError("Gateway worker registry changed during authorization")
    base = {w: video_roster[w] for w in WORKER_IDS}
    additional, _ = _extra_gateway_fingerprints(record, environ, base, allow_active=True)
    if {**base, **additional} != video_roster:
        raise WorkerAccountConfigError("Gateway worker registry changed during authorization")
    activation = record["gatewayClaimActivation"]
    if not isinstance(activation, dict) or not activation:
        raise WorkerAccountConfigError("Gateway claim activation invalid")
    return frozenset(
        binding.image_worker_id
        for binding in _gateway_account_bindings(record, environ, tenant)
        if binding.image_worker_id is not None and binding.image_worker_id in workers
        and binding.account_id in activation
        and _gateway_claim_binding(record, environ, tenant, binding.image_worker_id, "image") == binding
    )


def worker_execution_readiness(
    environ: Mapping[str, str], worker_id: str
) -> dict[str, object]:
    """Operator-verified runtime capability, separate from authentication.

    Identity/authentication alone is insufficient to reserve a CAM command.
    Keep working Muse-01 available; new Muse-02 is fail-closed until its
    independent persistent runner and authorized renderer are both proven.
    The private registry is the single operator-owned source of truth.
    """
    if worker_id == "legacy":
        return {"ready": True, "persistentRunnerVerified": True,
                "rendererVerified": False, "reason": None}
    if worker_id == "muse-01":
        return {"ready": True, "persistentRunnerVerified": True,
                "rendererVerified": False, "reason": None}
    if worker_id not in SUPPORTED_POLICY_WORKER_IDS:
        return {"ready": False, "persistentRunnerVerified": False,
                "rendererVerified": False, "reason": "unknown_worker"}
    if worker_id not in WORKER_IDS and worker_id not in (load_roster(environ) or {}):
        return {"ready": False, "persistentRunnerVerified": False,
                "rendererVerified": False, "reason": "gateway_worker_not_admitted"}
    registered = read_registration(environ)
    member = (registered.get("workers", {}).get(worker_id)
              if isinstance(registered, dict) else None)
    if not isinstance(member, dict):
        return {"ready": False, "persistentRunnerVerified": False,
                "rendererVerified": False, "reason": "worker_not_registered"}
    persistent = member.get("persistentRunnerVerified") is True
    renderer = member.get("rendererVerified") is True
    return {"ready": persistent and renderer,
            "persistentRunnerVerified": persistent,
            "rendererVerified": renderer,
            "scheduledRendererSelfTestVerified":
                member.get("scheduledRendererSelfTestVerified") is True,
            "camOutputContractVerified":
                member.get("canaryOutputContractVerified") is True,
            "camUploadReceiptVerified":
                member.get("canaryUploadReceiptVerified") is True,
            "rendererVerificationScope":
                member.get("rendererVerificationScope"),
            "reason": None if persistent and renderer else
            "worker_runtime_or_renderer_not_verified"}


def legacy_claims_draining(environ: Mapping[str, str]) -> bool:
    """Stop NEW legacy claims, not heartbeat/finish, before swapping ownership."""
    record = read_registration(environ)
    if record is None:
        return False
    state = record.get("activation")
    return isinstance(state, dict) and state.get("drainLegacyClaims") is True


def _extra_gateway_fingerprints(record, environ, base_roster, *, allow_active):
    """Validate additional members using the same protected registry snapshot.

    Pending credentials remain config-only. Additional active identities
    require an explicit exact binding, reviewed activation references and all
    existing runtime/canary flags. This cannot enroll an account by itself.
    The legacy environment roster never widens implicitly.
    """
    members = record.get("workers")
    if not isinstance(members, dict):
        raise WorkerAccountConfigError("Invalid Muse worker registry")
    extras = set(members) - set(WORKER_IDS)
    if not extras <= set(SUPPORTED_POLICY_WORKER_IDS) - set(WORKER_IDS):
        raise WorkerAccountConfigError("Unknown additional Muse worker")
    active, pending = {}, {}
    for worker in sorted(extras):
        entry = members[worker]
        if not isinstance(entry, dict):
            raise WorkerAccountConfigError("Additional Muse worker invalid")
        fp = entry.get("token_sha256")
        if not isinstance(fp, str) or not HEX64.fullmatch(fp):
            raise WorkerAccountConfigError("Invalid additional Muse fingerprint")
        if entry.get("status") == "pending_activation":
            if set(entry) != {"status", "token_sha256"}:
                raise WorkerAccountConfigError("Invalid additional pending worker")
            pending[worker] = fp
            continue
        if (not allow_active or entry.get("status") != "active"
                or not all(entry.get(field) is True for field in (
                    "persistentRunnerVerified", "rendererVerified",
                    "scheduledRendererSelfTestVerified", "canaryOutputContractVerified",
                    "canaryUploadReceiptVerified"))):
            raise WorkerAccountConfigError("Additional Muse worker not admitted")
        tenant = environ.get("CAM_MUSE_TENANT_ID", "")
        binding = _gateway_claim_binding(record, environ, tenant, worker, "video")
        if binding is None:
            raise WorkerAccountConfigError("Additional Muse worker requires verified account activation")
        active[worker] = fp
    fingerprints = [*base_roster.values(), *active.values(), *pending.values()]
    if len(set(fingerprints)) != len(fingerprints):
        raise WorkerAccountConfigError("Muse worker fingerprints must be distinct")
    reserved = {hashlib.sha256(environ[key].encode()).hexdigest()
                for key in ("CAM_MUSE_BRIDGE_TOKEN", "CAM_MUSE_COMMAND_TOKEN")
                if environ.get(key)}
    if reserved.intersection(pending.values()):
        raise WorkerAccountConfigError("Pending fingerprint collides with existing credential")
    return active, pending


def authorize_pending_gateway_worker(
    authorization: str | None, *, environ: Mapping[str, str], legacy_token: str
) -> WorkerIdentity | None:
    """Authenticate pending 03/04 for config-only preflight, never job routes."""
    match = BEARER.fullmatch(authorization or "")
    if match is None or environ.get("CAM_MUSE_DUAL_WORKERS_ENABLED", "false").lower() == "true":
        return None
    active = load_roster(environ)
    if active is None:
        return None
    record = read_registration(environ)
    if record is None:
        return None
    base = {i: active[i] for i in WORKER_IDS}
    state = record.get("activation")
    if (not isinstance(state, dict) or state.get("enabled") is not True
            or state.get("protocol") != PROTOCOL or state.get("policyVersion") != POLICY_VERSION
            or any(not isinstance(record["workers"].get(w), dict)
                   or record["workers"][w].get("status") != "active"
                   or record["workers"][w].get("token_sha256") != base[w] for w in WORKER_IDS)):
        raise WorkerAccountConfigError("Worker registry changed during authentication")
    additional, pending = _extra_gateway_fingerprints(
        record, environ, base,
        allow_active=environ.get("CAM_MUSE_DUAL_WORKERS_ENABLED", "false").lower() != "true")
    if {**base, **additional} != active:
        raise WorkerAccountConfigError("Muse worker registry changed during authorization")
    # Reject a legacy credential accidentally assigned to a pending identity.
    legacy_fp = hashlib.sha256(legacy_token.encode()).hexdigest()
    if any(hmac.compare_digest(fp, legacy_fp) for fp in pending.values()):
        raise WorkerAccountConfigError("Pending credential collides with legacy worker")
    actual = hashlib.sha256(match.group(1).encode("ascii")).hexdigest()
    selected = None
    for worker, fp in pending.items():
        if hmac.compare_digest(actual, fp):
            selected = worker
    return WorkerIdentity(selected) if selected else None


def load_roster(environ: Mapping[str, str]) -> dict[str, str] | None:
    """Dual account roster, from env or the protected persistent CAM registry.

    A scoped operator action can activate the stable 0600 registry when systemd
    environment files are not writable from the authorized CAM workspace.
    No raw Bearer tokens are saved, and flag OFF preserves legacy behavior.
    """
    if environ.get("CAM_MUSE_DUAL_WORKERS_ENABLED", "false").lower() == "true":
        try:
            roster = json.loads(environ.get("CAM_MUSE_WORKER_TOKEN_HASHES_JSON", ""))
        except (TypeError, ValueError) as exc:
            raise WorkerAccountConfigError("Invalid dual Muse worker roster") from exc
        return _validated_roster(roster)
    record = read_registration(environ)
    state = record.get("activation") if record else None
    if not isinstance(state, dict) or state.get("enabled") is not True:
        return None
    if state.get("protocol") != PROTOCOL or state.get("policyVersion") != POLICY_VERSION:
        raise WorkerAccountConfigError("Muse registry policy version mismatched")
    members = record["workers"]
    if not set(WORKER_IDS) <= set(members) or any(
        not isinstance(members.get(i), dict) or members[i].get("status") != "active"
        for i in WORKER_IDS
    ):
        raise WorkerAccountConfigError("Muse registry worker activation incomplete")
    active = _validated_roster({i: members[i].get("token_sha256") for i in WORKER_IDS})
    additional, _ = _extra_gateway_fingerprints(record, environ, active, allow_active=True)
    return {**active, **additional}


def authorize_worker(
    authorization: str | None, *, environ: Mapping[str, str],
    legacy_token: str
) -> WorkerIdentity | None:
    m = BEARER.fullmatch(authorization or "")
    if not m:
        return None
    candidate_hash = hashlib.sha256(m.group(1).encode("ascii")).hexdigest()
    roster = load_roster(environ)
    if roster is None:
        valid = hmac.compare_digest(candidate_hash,
                                    hashlib.sha256(legacy_token.encode()).hexdigest())
        return WorkerIdentity("legacy", True) if valid else None
    selected = None
    # All comparisons run regardless of match to avoid short-circuiting.
    legacy_hash = hashlib.sha256(legacy_token.encode()).hexdigest()
    if any(hmac.compare_digest(fp, legacy_hash) for worker_id, fp in roster.items()
           if worker_id not in WORKER_IDS):
        raise WorkerAccountConfigError("Additional credential collides with legacy worker")
    for worker_id in roster:
        if hmac.compare_digest(candidate_hash, roster[worker_id]):
            selected = worker_id
    return WorkerIdentity(selected) if selected else None


def authorize_preregistered_worker(
    authorization: str | None, *, registry_file: str | Path
) -> WorkerIdentity | None:
    """Authenticate a pending Muse-02 ONLY for read-only config discovery.

    Pending registration does not authorize command/job claim routes. Those
    continue to require an active dual roster in production.
    """
    match = BEARER.fullmatch(authorization or "")
    if match is None:
        return None
    path = Path(registry_file)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    if not path.is_file() or stat.st_size < 10 or stat.st_size > REGISTRY_MAX_BYTES:
        raise WorkerAccountConfigError("Invalid pending worker registry")
    if stat.st_mode & 0o007:
        raise WorkerAccountConfigError("Pending worker registry is world accessible")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, ValueError, OSError) as exc:
        raise WorkerAccountConfigError("Malformed pending worker registry") from exc
    workers = data.get("workers") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("schema") != "CAM_MUSE_WORKER_REGISTRATION_V1" or not isinstance(workers, dict):
        raise WorkerAccountConfigError("Invalid pending worker schema")
    entry = workers.get("muse-02")
    if not isinstance(entry, dict) or entry.get("status") != "pending_activation":
        return None
    expected = entry.get("token_sha256")
    if not isinstance(expected, str) or not HEX64.fullmatch(expected):
        raise WorkerAccountConfigError("Invalid Muse-02 credential fingerprint")
    actual = hashlib.sha256(match.group(1).encode("ascii")).hexdigest()
    return WorkerIdentity("muse-02") if hmac.compare_digest(actual, expected) else None


def verify_lease_owner(details: dict | None, worker_id: str, *, enabled: bool,
                       active_workers=WORKER_IDS) -> bool:
    """Legacy leases remain valid only when dual account rollout is disabled."""
    if not enabled:
        return True
    return (isinstance(details, dict)
            and details.get("museWorkerOwner") == worker_id
            and worker_id in active_workers
            and worker_id in SUPPORTED_POLICY_WORKER_IDS)


def worker_config(identity: WorkerIdentity, *, v33_enabled: bool,
                  v33_pilots: int, active_workers=WORKER_IDS) -> dict:
    return {
        "protocol": PROTOCOL,
        "policyVersion": POLICY_VERSION,
        "workerId": identity.id,
        "workerCount": 1 if identity.legacy else len(active_workers),
        "dualEnabled": not identity.legacy,
        "pollPath": "/api/v1/muse-bridge/commands/wait?waitSeconds=20&limit=1",
        "workPath": "/api/v1/muse-bridge/video-work?limit=3",
        "claimPolicy": "one_command_one_worker_atomic_lease",
        "leaseSeconds": 1800,
        "maxConcurrentClaimsPerWorker": 1,
        "cooldownScope": "authenticated_worker_account",
        "cooldownPolicy": "stop_claiming_on_429_respect_provider_retry_after",
        "cooldownReportPath": "/api/v1/muse-bridge/workers/cooldown",
        "cooldownReportProviderStatus": 429,
        "yieldUnstartedCommandPath": "/api/v1/muse-bridge/commands/{commandId}/yield",
        "cooldownRequiresProviderBackoff": True,
        "failoverRevision": "2026-11-23.cooldown-failover.1",
        "failoverPreference": list(active_workers),
        "preserveClaimedVideoLeaseOnCooldown": True,
        "pollDuringCooldown": False,
        "v33Enabled": v33_enabled,
        "v33PilotCount": v33_pilots,
        "v33RequiresGenuineTwoTake": True,
        "targetDurationSeconds": 12,
        "canGenerateVideo": False,  # Bridge cannot render; Muse client must do so.
        "updates": "both workers fetch fresh config; never copy login sessions",
        "artifactPolicy": "SHA256_verified_immutable_per_aspect",
    }


@dataclass(frozen=True)
class CooldownState:
    worker_id: str
    cooldown_until: datetime | None = None
    reason: str | None = None

    def may_claim(self, now: datetime) -> bool:
        return self.cooldown_until is None or now >= self.cooldown_until


def record_cooldown(
    state: CooldownState, *, status_code: int, retry_after_seconds: int,
    now: datetime, reason: str = "provider_quota"
) -> CooldownState:
    """Independent account throttle; never alters a peer's state or limits."""
    if state.worker_id not in SUPPORTED_POLICY_WORKER_IDS or status_code != 429:
        raise ValueError("Cooldown requires a real per-account HTTP 429")
    if not 60 <= retry_after_seconds <= 86400:
        raise ValueError("Retry-After must be a bounded documented interval")
    if now.tzinfo is None:
        raise ValueError("Timezone-aware clock required")
    until = now + timedelta(seconds=retry_after_seconds)
    if state.cooldown_until and state.cooldown_until > until:
        until = state.cooldown_until
    return CooldownState(state.worker_id, until, reason)


def load_cooldown_state(file: str | Path, *, worker_id: str) -> CooldownState:
    """Read only THIS Muse account's durable quota state after a restart."""
    if worker_id not in SUPPORTED_POLICY_WORKER_IDS:
        raise WorkerAccountConfigError("Unknown Muse worker ID")
    path = Path(file)
    if not path.exists():
        return CooldownState(worker_id)
    if not path.is_file() or path.stat().st_size > 4096:
        raise WorkerAccountConfigError("Muse cooldown state is invalid")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["schema"] != "CAM_MUSE_COOLDOWN_V1" or raw["workerId"] != worker_id:
            raise ValueError("Mismatched account")
        until = (datetime.fromisoformat(raw["cooldownUntil"])
                 if raw.get("cooldownUntil") else None)
        if until is not None and until.tzinfo is None:
            raise ValueError("Timezone missing")
        return CooldownState(worker_id, until, raw.get("reason"))
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise WorkerAccountConfigError(
            "Bad Muse cooldown state; do not automatically claim jobs"
        ) from exc


def save_cooldown_state(file: str | Path, state: CooldownState) -> None:
    """No tokens, cookies or model data are ever serialized."""
    if state.worker_id not in SUPPORTED_POLICY_WORKER_IDS:
        raise WorkerAccountConfigError("Unknown Muse worker ID")
    path = Path(file)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {
        "schema": "CAM_MUSE_COOLDOWN_V1",
        "workerId": state.worker_id,
        "cooldownUntil": (state.cooldown_until.isoformat()
                          if state.cooldown_until else None),
        "reason": state.reason,
    }
    tmp = path.with_name(path.name + "." + str(os.getpid()) + ".partial")
    try:
        tmp.write_text(json.dumps(content, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)