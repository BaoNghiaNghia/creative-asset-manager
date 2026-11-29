"""Durable private replay staging for two already-reviewed V7 canary outputs.

No production claim, renderer dispatch, QA approval, Drive commit or gallery
write is authorized here. The operator pins the entire expected manifest;
the dedicated image worker receives an expiring per-role replay lease.
All filesystem names are derived from validated server scope, not user paths.
"""
from __future__ import annotations

import contextlib
import fcntl
import hmac
import json
import os
import secrets
import stat
import tempfile
from pathlib import Path

from . import policy as p, v7_binary_stage as binary, v7_output as v7

PROTOCOL = "CAM_MUSE_IMAGE_V7_PRIVATE_REPLAY_STAGE_V1"
WORKER = "muse-image-01"
TENANT = "creative-assets-prod"
LISTING = "1276850250"
PACK = "dba9fc44ced1c427c8bb9571b46b6adf282832bf479f82b68edc856b5925d508"
CREATIVE = "1bf5c33ac2b139aebb53594b364ff5d57146d8c646b0983b19d5506acf1591c7"
ARTWORK = "3569d83f5237b3a6b47bcf4740d6e893f89603eb1d2fe93e08773e0e947fa3a1"
LOCK = "b7e872b58e2636e7496abe56fd5c1ef8f6a363145fa044b1c74567387bbc2c2c"
BUNDLE = "438e15a2a591314bd2260b10d5087316f59f8c4d367f65a83fe30936e3485cc7"
OUTPUTS = {
    1: "68f0e55e25bfb2ea920375fe9c9b2d7ff0e49814066ebabd1cb1d1624921286b",
    3: "f9bca28082daf30767f3806aca170da273ea04013fdd70fb886b758509d3eb4e",
}
ARTIFACT_PINS = {
    1: {
        "output.png": OUTPUTS[1],
        "blank.png": "7fd84b7e7c30f27d82e5f3d6fb8aeda3212ff03fbb904211bead6b8da39ebaf8",
        "safe-mask.png": "b77da0df095093b65208e4d9fc1a43c0c6b70e928f1ff8e9448732b594ee9438",
        "provider-receipt.json": "733f0254845b1885f06efbc2e22acbf0d819da6bad8ead700c8da96a484f3b44",
        "geometry.json": "d4a8551406ff9ff110d6604ea2c21a7bbee6c32330e934c40d3b3300903f7896",
        "composition-receipt.json": "d9f30a3e4fb1954d9ddce00d771a88f1f31e1ac371f769a6190e297181257468",
    },
    3: {
        "output.png": OUTPUTS[3],
        "blank.png": "e0217c80a94764d25e05beacc3ba4d2605bafbffae8227e9f9756b88ecbd34b4",
        "safe-mask.png": "f0d7eaba725e568c8ab559f39200374f5250828cc118c18f8b35c190de26d8e6",
        "provider-receipt.json": "b6dba94f077b62125d9aaf8f6453688832e9bd3c56d771e256890407423ab42e",
        "geometry.json": "8fe152220445b51f27aa69325a77af0ea08860a984033ea0af3da1a6bec73bde",
        "composition-receipt.json": "95209c6011a1c4a1c90fb9616ff93413192c6dfeacef6efd4d89c0c44c0f48af",
        "full-composite.png": "8815eb328c9540ab6eb513c7f5c26cfcf49067e20d9f0d0d90278495a2258833",
    },
}
CANDIDATE_PINS = {1:"e267f25d23c53b9357b15b9f67af965cfcd2c0e8dc95f846da302f962fceed5b",
                  3:"d0f1b90f4b223baa00c2e20d4099148583dd276eb9fff03627b19670ac8fd0b1"}
BASE = Path("/var/lib/creative-asset-manager/v7-private-replay")
LEASE_SECONDS = 3600
MAX_METADATA = 512 * 1024
MIN_FREE_BYTES = 1024**3

def json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")

def validate_replay_manifest(tenant, manifest):
    p.require(tenant == TENANT and isinstance(manifest,dict)
              and isinstance(manifest.get("scope"),dict),"v7_replay_scope_unavailable")
    scope=manifest["scope"]
    sha=binary.validate_manifest(manifest,scope)
    role=scope["role"]
    p.require(scope["listingId"]==LISTING and scope["packId"]==PACK
              and scope["epoch"]==2 and role in OUTPUTS
              and scope["artworkSha256"]==ARTWORK and scope["placementLockSha256"]==LOCK
              and scope["creativePlanSha256"]==CREATIVE and scope["bundleSha256"]==BUNDLE
              and scope["method"]==v7.HYBRID
              and manifest["artifacts"]["output.png"]["sha256"]==OUTPUTS[role],
              "v7_replay_scope_unavailable")
    p.require(manifest["blankNativeDimensions"]==[1600,1600]
              and ((role==1 and manifest["outputDimensions"]==[1600,1600]
                    and manifest["crop"] is None)
                   or (role==3 and manifest["outputDimensions"]==[1400,1400]
                    and manifest["crop"]==[122,100,1522,1500])),
              "v7_replay_geometry_changed")
    p.require({name:entry["sha256"] for name,entry in manifest["artifacts"].items()}
              ==ARTIFACT_PINS[role]
              and manifest["candidateReceiptSha256"]==CANDIDATE_PINS[role],
              "v7_replay_evidence_changed")
    return sha

def _secure_dir(path, create=False):
    if create:
        path.mkdir(mode=0o700,exist_ok=True)
    s=path.lstat()
    p.require(stat.S_ISDIR(s.st_mode) and s.st_uid==os.geteuid()
              and s.st_mode & 0o077==0,"v7_stage_private_directory_required")
    return path

def _read(path, cap):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        p.require(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
                  and s.st_mode & 0o077==0 and s.st_size<=cap,
                  "v7_stage_private_file_invalid")
        raw=f.read(cap+1)
        p.require(len(raw)==s.st_size and len(raw)<=cap,"v7_stage_file_changed")
        return raw

def _read_json(path):
    raw=_read(path,MAX_METADATA)
    try:
        return json.loads(raw)
    except (ValueError,UnicodeError,RecursionError) as exc:
        raise p.Conflict("v7_stage_metadata_invalid") from exc

def _fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)

def _atomic(path, raw):
    # Caller holds the per-role flock. A crash before replace leaves no
    # authoritative partial artifact. Reconcile stale temp files on next lock.
    fd,tmp=tempfile.mkstemp(prefix=".tmp-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        _fsync_dir(path.parent)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

class ReplayStore:
    def __init__(self,root=BASE):
        self.root=Path(root)

    @contextlib.contextmanager
    def _locked(self,role,create=False):
        p.require(type(role) is int and role in OUTPUTS,"v7_replay_role_invalid")
        try:
            root=_secure_dir(self.root,create=create)
            folder=_secure_dir(root/f"role-{role:02d}",create=create)
        except FileNotFoundError as exc:
            raise p.Conflict("v7_replay_grant_not_found") from exc
        fd=os.open(folder/".lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            s=os.fstat(fd)
            p.require(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
                      and s.st_mode & 0o077==0,"v7_stage_private_file_invalid")
            fcntl.flock(fd,fcntl.LOCK_EX)
            for path in folder.glob(".tmp-*"):
                st=path.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid():
                    path.unlink()
            yield folder
        finally:
            os.close(fd)

    def issue(self,tenant,manifest,now,*,rotate=False):
        """Operator only. Identical grant may be renewed, never rebound."""
        sha=validate_replay_manifest(tenant,manifest)
        role=manifest["scope"]["role"]
        with self._locked(role,create=True) as folder:
            grant_path=folder/"grant.json"
            if grant_path.exists():
                old=_read_json(grant_path)
                p.require(old["stageId"]==sha and old["manifest"]==manifest,
                          "v7_replay_immutable_grant")
                p.require(rotate is True or old["expiresAtEpoch"]<=now,
                          "v7_replay_grant_already_issued")
                generation=old["leaseGeneration"]+1
            else:
                p.require(rotate is False,"v7_replay_grant_not_found")
                generation=1
            lease=secrets.token_urlsafe(48)
            body={"protocol":PROTOCOL,"tenantId":tenant,"workerId":WORKER,
                  "stageId":sha,"manifest":manifest,
                  "leaseSha256":p.digest(lease),"leaseGeneration":generation,
                  "issuedAtEpoch":now,"expiresAtEpoch":now+LEASE_SECONDS}
            _atomic(grant_path,json_bytes(body))
            return {"protocol":PROTOCOL,"stageId":sha,"scope":manifest["scope"],
                    "v7LeaseId":lease,"leaseGeneration":generation,
                    "expiresAtEpoch":body["expiresAtEpoch"],
                    "rendererAllowed":False,"publicationAuthorized":False,
                    "newAttemptsAuthorized":False}

    def _authorize(self,folder,identity,listing,role,stage_id,lease,now,binding):
        p.require(identity.tenant==TENANT and identity.worker==WORKER
                  and identity.kind=="muse" and listing==LISTING,
                  "v7_replay_scope_unavailable")
        try: grant=_read_json(folder/"grant.json")
        except FileNotFoundError as exc:
            raise p.Conflict("v7_replay_grant_not_found") from exc
        manifest=grant["manifest"]
        sha=validate_replay_manifest(identity.tenant,manifest)
        scope=manifest["scope"]
        p.require(grant["protocol"]==PROTOCOL and grant["tenantId"]==identity.tenant
                  and grant["workerId"]==identity.worker
                  and role==scope["role"] and sha==stage_id==grant["stageId"],
                  "v7_replay_scope_unavailable")
        p.require(isinstance(lease,str) and 48<=len(lease)<=128
                  and hmac.compare_digest(p.digest(lease),grant["leaseSha256"])
                  and grant["expiresAtEpoch"]>now,"v7_replay_lease_invalid_or_expired")
        p.require(binding=={k:scope[k] for k in (
            "v7ClaimId","epoch","role","attemptId","artworkSha256","placementLockSha256")},
            "v7_replay_binding_mismatch")
        return manifest

    def begin(self,identity,listing,role,stage_id,lease,now,binding,manifest):
        with self._locked(role) as folder:
            allowed=self._authorize(folder,identity,listing,role,stage_id,lease,now,binding)
            p.require(allowed==manifest,"v7_replay_manifest_changed")
            path=folder/"manifest.json"
            if path.exists():
                p.require(_read_json(path)==manifest,"v7_replay_manifest_changed")
            else: _atomic(path,json_bytes(manifest))
            return self._complete(folder,allowed,stage_id)

    def _status(self,folder,manifest,stage_id):
        files=manifest["artifacts"]
        present=[]
        for name,desc in sorted(files.items()):
            path=folder/name
            if path.exists():
                raw=_read(path,desc["bytes"])
                p.require(len(raw)==desc["bytes"] and binary.digest(raw)==desc["sha256"],
                          "v7_stage_saved_bytes_changed")
                present.append(name)
        proof_path=folder/"stage-evidence.json"
        evidence=None
        if proof_path.exists():
            evidence=_read_json(proof_path)
            p.require(len(present)==len(files) and evidence["stageSha256"]==stage_id
                      and evidence["stageEvidenceSha256"]==p.canonical_sha({
                          k:v for k,v in evidence.items() if k!="stageEvidenceSha256"}),
                      "v7_stage_evidence_changed")
        return {"protocol":PROTOCOL,"stageId":stage_id,
                "status":"STAGED_BYTES_VERIFIED" if evidence else "AWAITING_ARTIFACTS",
                "receivedArtifacts":present,"missingArtifacts":sorted(set(files)-set(present)),
                "stageEvidenceSha256":evidence["stageEvidenceSha256"] if evidence else None,
                "allDeclaredBytesVerified":evidence is not None,
                "qaApproved":False,"storageVerified":False,"rendererAllowed":False,
                "publicationAuthorized":False,"newAttemptsAuthorized":False}

    def status(self,identity,listing,role,stage_id,lease,now,binding):
        with self._locked(role) as folder:
            m=self._authorize(folder,identity,listing,role,stage_id,lease,now,binding)
            p.require((folder/"manifest.json").exists(),"v7_stage_not_started")
            return self._complete(folder,m,stage_id)

    def _complete(self,folder,m,stage_id):
        status=self._status(folder,m,stage_id)
        if not status["missingArtifacts"] and not status["allDeclaredBytesVerified"]:
            files={n:_read(folder/n,d["bytes"]) for n,d in m["artifacts"].items()}
            proof=binary.verify_complete_stage(m,m["scope"],files)
            _atomic(folder/"stage-evidence.json",json_bytes(proof))
            status=self._status(folder,m,stage_id)
        return status

    def put(self,identity,listing,role,stage_id,lease,now,binding,name,raw,content_type,sha):
        with self._locked(role) as folder:
            m=self._authorize(folder,identity,listing,role,stage_id,lease,now,binding)
            p.require((folder/"manifest.json").exists()
                      and _read_json(folder/"manifest.json")==m,"v7_stage_not_started")
            binary.verify_artifact(m,m["scope"],name,raw,content_type=content_type,claimed_sha=sha)
            target=folder/name
            if target.exists():
                p.require(_read(target,len(raw))==raw,"v7_stage_immutable_artifact")
            else:
                fs=os.statvfs(folder)
                p.require(fs.f_bavail*fs.f_frsize>=MIN_FREE_BYTES+len(raw),
                          "v7_stage_disk_headroom_required")
                _atomic(target,raw)
            return self._complete(folder,m,stage_id)

def contract():
    body={"protocol":PROTOCOL,"scope":"existing_canary_preview_bytes_only",
          "status":"PRIVATE_REPLAY_STAGE_AVAILABLE","workerId":WORKER,
          "listingId":LISTING,"packId":PACK,"packEpoch":2,"roles":[1,3],
          "bundleSha256":BUNDLE,"leaseSeconds":LEASE_SECONDS,
          "binaryStageProtocol":binary.PROTOCOL,
          "paths":{"operatorGrant":"POST /image-runtime/operator/v7-replay-grant",
                   "begin":"POST /jobs/{listingId}/v7-stage",
                   "artifact":"PUT /jobs/{listingId}/v7-stage/{stageId}/{artifact}",
                   "status":"GET /jobs/{listingId}/v7-stage/{stageId}"},
          "headers":binary.HEADERS,"maxPngBytes":binary.PNG_CAP,
          "maxEvidenceBytes":binary.EVIDENCE_CAP,"maxStageBytes":binary.TOTAL_CAP,
          "renewalOperatorOnly":True,"operatorGrantRequired":True,
          "newAttemptsAuthorized":False,"rendererAllowed":False,
          "qaApprovalAvailable":False,"storageCommitAvailable":False,
          "publicationAuthorized":False,"fullAutoAllowed":False}
    return {**body,"replayContractSha256":p.canonical_sha(body)}
