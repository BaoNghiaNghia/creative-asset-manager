"""Dependency-free security policy tests; no database or production key used."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4
import hashlib
import json
import os
import secrets

from app.modules.authorization import sms_sync_service_auth as auth


class Headers:
    def __init__(self, pairs):
        self.pairs = [(key.lower(), value) for key, value in pairs]

    def __contains__(self, key):
        return key.lower() in self.keys()

    def keys(self):
        return [key for key, _ in self.pairs]

    def getlist(self, key):
        return [value for name, value in self.pairs if name == key.lower()]


class SmsServicePolicyTests(TestCase):
    def setUp(self):
        self.token = "cam_sms_" + secrets.token_urlsafe(32)
        self.user = str(uuid4())
        self.expires = datetime.now(timezone.utc) + timedelta(days=1)
        self.credential = auth.SmsSyncCredential(
            "test-tenant", self.user, hashlib.sha256(self.token.encode()).hexdigest(),
            self.expires,
        )
        self.base = "/api/v1/etsy-spy/listings/1234567890/"
        self.rbac = dict(
            membership_id=str(uuid4()), roles=frozenset({auth.ROLE_KEY}),
            permissions=auth.PERMISSIONS, navigation_modules=None,
        )

    def request(self, method="GET", endpoint="listing-idea-preflight", *,
                host="127.0.0.1", pairs=None):
        return SimpleNamespace(
            scope={"path": self.base + endpoint, "method": method},
            client=SimpleNamespace(host=host),
            headers=Headers(pairs if pairs is not None else [(auth.HEADER, self.token)]),
        )

    def verify(self, request, credential=True):
        with mock.patch.object(auth, "read_credential",
                               return_value=self.credential if credential else None):
            return auth.verify_service_request(request)

    def assert_denied(self, request, status, credential=True):
        with self.assertRaises(auth.SmsSyncAuthError) as exc:
            self.verify(request, credential)
        self.assertEqual(exc.exception.status, status)
        self.assertNotIn(self.token, str(exc.exception))

    def test_four_routes_and_methods(self):
        endpoints = [
            ("GET", "listing-idea-preflight", "etsy_spy.read"),
            ("POST", "sms-sync-readback", "etsy_spy.manage"),
            ("POST", "sms-mockups-incremental-prepare", "etsy_spy.manage"),
            ("POST", "sms-mockups-incremental-readback", "etsy_spy.manage"),
        ]
        for method, endpoint, permission in endpoints:
            with self.subTest(endpoint=endpoint):
                credential, actual, digest = self.verify(self.request(method, endpoint))
                self.assertEqual(credential.tenant_id, "test-tenant")
                self.assertEqual(actual, permission)
                self.assertEqual(digest, self.credential.sha256)
                self.assert_denied(self.request("DELETE", endpoint), 403)

    def test_key_is_not_general_etsy_or_admin_credential(self):
        for endpoint in ("listing-idea-preflight/extra", "sms-sync", "regenerate", "delete"):
            self.assert_denied(self.request("POST", endpoint), 403)
        self.assert_denied(self.request("PUT"), 403)
        request = self.request()
        request.scope["path"] = "/api/v1/auth/identity"
        self.assert_denied(request, 403)

    def test_invalid_missing_duplicate_revoked_key(self):
        self.assert_denied(self.request(pairs=[]), 401)
        self.assert_denied(self.request(pairs=[(auth.HEADER, "invalid")]), 401)
        self.assert_denied(self.request(pairs=[(auth.HEADER, "cam_sms_" + secrets.token_urlsafe(32))]), 401)
        self.assert_denied(self.request(pairs=[(auth.HEADER, self.token)] * 2), 401)
        self.assert_denied(self.request(), 401, credential=False)
        self.assertFalse(auth.has_service_header(SimpleNamespace(cookies={})))
        self.assertTrue(auth.has_service_header(self.request()))

    def test_remote_and_proxied_requests_denied(self):
        self.assert_denied(self.request(host="192.0.2.1"), 403)
        for header in ("forwarded", "x-forwarded-for", "x-forwarded-proto",
                       "x-real-ip", "origin", "sec-fetch-site"):
            self.assert_denied(self.request(pairs=[(auth.HEADER, self.token),
                                                  (header, "127.0.0.1")]), 403)

    def test_scope_cannot_be_selected_by_client(self):
        request = self.request(pairs=[(auth.HEADER, self.token),
                                      ("x-tenant-id", "other-tenant")])
        request.scope["query_string"] = b"tenant_id=other-tenant"
        credential, _, _ = self.verify(request)
        self.assertEqual(credential.tenant_id, "test-tenant")

    def allowed(self, permission="etsy_spy.manage", *, has_oauth=False,
                platform_admin=False, **changes):
        return auth.service_rbac_allowed(
            SimpleNamespace(**(self.rbac | changes)), permission,
            has_oauth=has_oauth, platform_admin=platform_admin,
        )

    def test_durable_membership_and_exact_permissions(self):
        self.assertTrue(self.allowed())
        self.assertFalse(self.allowed(membership_id=""))
        self.assertFalse(self.allowed(roles=frozenset({"tenant_admin"})))
        self.assertFalse(self.allowed(roles=frozenset({auth.ROLE_KEY, "operator"})))
        self.assertFalse(self.allowed(permissions=frozenset({"etsy_spy.read"})))
        self.assertFalse(self.allowed(permissions=auth.PERMISSIONS | {"assets.delete"}))
        self.assertFalse(self.allowed(navigation_modules=frozenset()))
        self.assertFalse(self.allowed(navigation_modules=frozenset({"etsy-spy", "assets"})))
        self.assertFalse(self.allowed(has_oauth=True))
        self.assertFalse(self.allowed(platform_admin=True))
        self.assertTrue(self.allowed("etsy_spy.read", permissions=frozenset({"etsy_spy.read"})))

    def test_credential_file_rejects_invalid_and_expired_data(self):
        value = {"version": 1, "tenant_id": "test-tenant", "user_id": self.user,
                 "sha256": self.credential.sha256, "expires_at": self.expires.isoformat()}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "credential.json"
            real_fstat = os.fstat

            def root_stat(fd):
                st = real_fstat(fd)
                return SimpleNamespace(st_mode=st.st_mode, st_uid=0, st_size=st.st_size)

            with mock.patch.object(auth.os, "fstat", side_effect=root_stat):
                self.assertIsNone(auth.read_credential(path))
                path.write_text(json.dumps(value))
                path.chmod(0o640)
                self.assertEqual(auth.read_credential(path), self.credential)
                path.chmod(0o666)
                self.assertIsNone(auth.read_credential(path))
                path.chmod(0o640)
                for change in ({"expires_at": "2000-01-01T00:00:00+00:00"},
                               {"expires_at": "2099-01-01T00:00:00"},
                               {"sha256": "bad"}, {"tenant_id": "../wrong"},
                               {"user_id": "bad"}, {"version": True},
                               {"unexpected": "value"}):
                    path.write_text(json.dumps(value | change))
                    self.assertIsNone(auth.read_credential(path))
                path.write_text(json.dumps(value))
                link = Path(folder) / "link"
                link.symlink_to(path)
                self.assertIsNone(auth.read_credential(link))
                path.write_bytes(b"x" * 4097)
                self.assertIsNone(auth.read_credential(path))
            if os.geteuid() == 0:
                path.write_text(json.dumps(value))
                path.chmod(0o600)
                with mock.patch.object(auth.os, "fstat", side_effect=lambda fd:
                    SimpleNamespace(st_mode=real_fstat(fd).st_mode, st_uid=1000,
                                    st_size=real_fstat(fd).st_size)):
                    self.assertIsNone(auth.read_credential(path))
