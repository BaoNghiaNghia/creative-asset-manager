"""Exercise the production dependency chain with synthetic in-memory fixtures."""
import asyncio
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.core import database as core_db
from app.core.database import Base
from app.modules.auth_persistence.model import AuthAuditEventModel, TenantModel, UserModel
from app.modules.auth_persistence.tenant_membership import TenantMembershipService
from app.modules.authorization import principal as principals
from app.modules.authorization import sms_sync_service_auth as auth
from app.modules.authorization.model import RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.etsy_spy.model import EtsySpyPicked
from tests.modules.etsy_spy.test_listing_sms_sync_route import (
    AUDIT, BASE, KEY, PREFLIGHT, REPORT, TENANT, payload, scenario,
)


def test_service_key_real_routes_rbac_revocation_and_audit(scenario, monkeypatch):
    client, db, _ = scenario
    Base.metadata.create_all(db.bind)
    factory = sessionmaker(bind=db.bind, expire_on_commit=False)
    service = TenantMembershipService(db)
    service.create_tenant(name="Fixture", slug="fixture", tenant_id=TENANT)
    service.create_tenant(name="Other", slug="other", tenant_id="other-tenant")
    seed_tenant_rbac(db, TENANT)
    user = UserModel(display_name="Fixture service", status="active")
    db.add(user)
    db.flush()
    membership = service.add_member(tenant_id=TENANT, user_id=user.id)
    role = TenantAuthorizationService(db).create_custom_role(
        tenant_id=TENANT, role_key=auth.ROLE_KEY, name="Fixture service",
        permission_keys=set(auth.PERMISSIONS),
    )
    TenantAuthorizationService(db).assign_role(
        tenant_id=TENANT, membership_id=membership.id, role_id=role.id,
    )
    user_id, membership_id, role_id = user.id, membership.id, role.id
    db.add(EtsySpyPicked(tenant_id="other-tenant", listing_key="9999999999",
                        picked_at=datetime.now(timezone.utc)))
    db.commit()
    token = "cam_sms_" + secrets.token_urlsafe(32)
    credential = auth.SmsSyncCredential(
        TENANT, user_id, hashlib.sha256(token.encode()).hexdigest(),
        datetime.now(timezone.utc) + timedelta(days=1),
    )
    monkeypatch.setattr(auth, "read_credential", lambda: credential)
    monkeypatch.setattr(core_db, "SessionLocal", factory)
    monkeypatch.setattr(principals, "SessionLocal", factory)
    monkeypatch.setattr(principals, "get_google_session", lambda _: None)
    monkeypatch.setattr(principals, "get_microsoft_session", lambda _: None)
    client.app.dependency_overrides.pop(principals.require_authenticated_principal)
    headers = {auth.HEADER: token}
    prepare = BASE + "/listings/" + KEY + "/sms-mockups-incremental-prepare"
    readback = BASE + "/listings/" + KEY + "/sms-mockups-incremental-readback"

    async def request(method, path, *, key=headers, peer="127.0.0.1", **kw):
        transport = httpx.ASGITransport(app=client.app, client=(peer, 4321))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as local:
            return await local.request(method, path, headers=key, **kw)

    def call(method, path, **kw):
        return asyncio.run(request(method, path, **kw))

    assert call("GET", PREFLIGHT, key={}).status_code == 401
    assert call("GET", PREFLIGHT, key={auth.HEADER: "invalid"}).status_code == 401
    assert call("GET", PREFLIGHT, peer="192.0.2.1").status_code == 403
    assert call("GET", PREFLIGHT, key=headers | {"X-Forwarded-For": "127.0.0.1"}).status_code == 403
    assert call("GET", AUDIT).status_code == 403
    assert call("PUT", PREFLIGHT, json={"brief": "denied"}).status_code == 403
    assert call("GET", PREFLIGHT.replace(KEY, "9999999999")).status_code == 404
    reply = call("GET", PREFLIGHT)
    assert reply.status_code == 200, reply.text
    candidate = reply.json()["sms_sync_v2"]["candidate_id"]
    assert call("POST", prepare, json={}).status_code == 422
    assert call("POST", readback, json={}).status_code == 422
    reply = call("POST", REPORT, json=payload(candidate))
    assert reply.status_code == 200, reply.text
    db.expire_all()
    audit = db.scalar(select(AuthAuditEventModel).where(
        AuthAuditEventModel.action == "sms_sync_v2_readback_reported"
    ))
    assert audit.actor_id == user_id
    assert audit.tenant_id == TENANT

    # The key never caches RBAC decisions.
    from app.modules.auth_persistence.model import TenantMembershipModel
    member = db.get(TenantMembershipModel, membership_id)
    member.status = "suspended"
    db.commit()
    assert call("GET", PREFLIGHT).status_code == 403
    member.status = "active"
    db.commit()
    assert call("GET", PREFLIGHT).status_code == 200
    member.navigation_modules_json = ["etsy-spy"]
    db.commit()
    assert call("GET", PREFLIGHT).status_code == 403
    member.navigation_modules_json = None
    db.get(RoleModel, role_id).status = "disabled"
    db.commit()
    assert call("GET", PREFLIGHT).status_code == 403
    db.get(RoleModel, role_id).status = "active"
    db.get(TenantModel, TENANT).status = "suspended"
    db.commit()
    assert call("GET", PREFLIGHT).status_code == 403
    db.get(TenantModel, TENANT).status = "active"
    db.get(UserModel, user_id).status = "disabled"
    db.commit()
    assert call("GET", PREFLIGHT).status_code == 403
    db.get(UserModel, user_id).status = "active"
    db.commit()
    monkeypatch.setattr(auth, "read_credential", lambda: None)
    assert call("GET", PREFLIGHT).status_code == 401


def test_enrollment_uses_minimal_role_and_protected_files(scenario, monkeypatch, tmp_path):
    import json
    import stat
    from types import SimpleNamespace
    import pytest
    from app.modules.authorization.model import MembershipRoleModel
    from app.operations import sms_sync_auth_cli as cli

    _, db, _ = scenario
    Base.metadata.create_all(db.bind)
    TenantMembershipService(db).create_tenant(name="Fixture", slug="fixture", tenant_id=TENANT)
    seed_tenant_rbac(db, TENANT)
    db.commit()
    factory = sessionmaker(bind=db.bind, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", factory)
    monkeypatch.setattr(cli, "get_settings", lambda: SimpleNamespace(
        APP_ENV="production", DATABASE_URL="postgresql://fixture.invalid/not-used"))
    monkeypatch.setattr(cli.os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli.os, "fchown", lambda *args: None)
    monkeypatch.setattr(cli.grp, "getgrnam", lambda _: SimpleNamespace(gr_gid=0))
    root = tmp_path / "keys"
    root.mkdir(mode=0o700)
    class TestDirectory(type(root)):
        def lstat(self):
            info = super().lstat()
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
    monkeypatch.setattr(cli, "CREDENTIAL_PATH", TestDirectory(root / "metadata.json"))
    monkeypatch.setattr(cli, "TOKEN_PATH", TestDirectory(root / "client.key"))

    with pytest.raises(ValueError):
        cli.provision(tenant_id=TENANT, days=91, reason="test")
    result = cli.provision(tenant_id=TENANT, days=10, reason="Synthetic enrollment")
    assert result["state"] == "enrolled" and result["tenant_id"] == TENANT
    token = cli.TOKEN_PATH.read_text().strip()
    credential = json.loads(cli.CREDENTIAL_PATH.read_text())
    assert hashlib.sha256(token.encode()).hexdigest() == credential["sha256"]
    assert token not in cli.CREDENTIAL_PATH.read_text()
    assert stat.S_IMODE(cli.TOKEN_PATH.stat().st_mode) == 0o600
    assert stat.S_IMODE(cli.CREDENTIAL_PATH.stat().st_mode) == 0o640
    assert token not in json.dumps(result)
    db.expire_all()
    effective = TenantAuthorizationService(db).get_effective_permissions(
        tenant_id=TENANT, user_id=credential["user_id"])
    assert effective.roles == frozenset({auth.ROLE_KEY})
    assert effective.permissions == auth.PERMISSIONS and effective.navigation_modules is None
    records = db.scalars(select(AuthAuditEventModel).where(
        AuthAuditEventModel.action == "sms_sync_service_enrolled")).all()
    assert len(records) == 1 and token not in json.dumps(records[0].detail_json)
    with pytest.raises(ValueError):
        cli.provision(tenant_id=TENANT, days=10, reason="Duplicate enrollment")
    assert cli.TOKEN_PATH.read_text().strip() == token
    assert len(db.scalars(select(MembershipRoleModel).where(
        MembershipRoleModel.tenant_membership_id == effective.membership_id)).all()) == 1
