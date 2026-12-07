# CAM SMS service authorization V1

## Scope

VPS-local, non-interactive service credential for the existing SMS operator
workflow. Does not call SMS, issue marketplace changes, auto-approve payloads,
or remove the need for exact SMS MCP confirmation. No database schema migration,
new dependency, public API key endpoint, or change to browser OAuth. The existing
V4.1 receipt, reservation, original-PNG verification and readback gates remain.

Only the following listing-specific routes accept the explicit
`X-CAM-SMS-Sync-Key` header:

- GET listing-idea-preflight
- POST sms-sync-readback
- POST sms-mockups-incremental-prepare
- POST sms-mockups-incremental-readback

All other methods/routes reject the credential. Only a direct loopback request
without proxy/browser forwarding headers is accepted. The credential has one
configured tenant and a dedicated non-OAuth application user with the custom
`cam_sms_sync_service` role (only `etsy_spy.read`, `etsy_spy.manage`). Each
request rechecks active user, tenant, membership, role, permissions and absence
of platform admin/OAuth identity. No principal cache or admin fallback is used.
The service membership must use role-based permissions (navbar assignments must
remain NULL); a navbar assignment cannot expand its role grants.

## Release and activation

This is an authentication-sensitive release. Use the existing reviewed backend
release workflow after the negative-policy tests and full application RBAC/SMS
regression tests pass; preserve the current production hotfix lineage. Do not
modify the immutable deployed release in place. No migration is necessary.
Code alone is disabled until an authorized operator enrolls a service identity.

With the production runtime's existing approved environment and an authorized
root operator, execute the new module's explicit enrollment command:

```sh
python -m app.operations.sms_sync_auth_cli provision \
  --tenant creative-assets-prod --days 90 \
  --reason "Approved CAM SMS VPS integration" --confirm-provision
```

The command uses the existing membership and role services and logs attributable
enrollment. It creates a new service user, membership and minimal custom role;
it refuses existing role or credential files rather than overwriting them.
It writes a root-only token file (0600) and a root-owned, API-group-readable
credential metadata file (0640) in the standard CAM configuration directory.
Only SHA-256 of the key is present in the server-verifier metadata. Never print
the plaintext key or pass it in a command line, chat, Git, or process log.
The status command reports only availability, not credentials.

```sh
python -m app.operations.sms_sync_auth_cli status
```

The local client must load the token file internally, send the dedicated header
over direct localhost transport to the API and use the configured trusted Host.
Do not route service-key traffic through the public reverse proxy.

## Acceptance gate

- Existing health/readiness and OAuth-authenticated routes unchanged.
- No header / wrong / revoked / expired key: HTTP 401 on protected routes.
- Valid key on a different method/route, via proxy or with inactive RBAC:
  HTTP 403.
- Valid local key on the exact authorized preflight: HTTP 200 for an authorized
  picked listing in the configured tenant. Nonexistent/other-tenant object:
  HTTP 404, never disclose that tenant's data.
- Existing SMS receipt/prepare/readback validation and audit remain intact.
- Run the existing principal/navigation and listing_sms_sync_route/
  sms_mockup_incremental tests with authorized dependencies, in addition to
  the isolated policy unit tests. Do not use a live database for unit tests.

## Revocation / rollback

Suspend the dedicated membership or disable its custom role via the existing
CAM access administration interface, or have an authorized VPS operator
remove the verifier metadata from its active path. All new requests then fail
closed without restart. Key expiry is limited to 90 days. Initial enrollment
is deliberately non-overwriting; rotation/re-enrollment requires an explicit
operator-reviewed credential lifecycle procedure. Do not restore a revoked key.

If release verification fails, follow the standard backend rollback workflow,
without an Alembic downgrade, keeping the previous live release and its
hotfixes. Do not delete production images, jobs, or historical audit events.

## Initial approved batch

I1756, I1773, I1764, I1820 and I1758: 30 native PNGs at 1600 px, existing C1717
template, no Christmas. Existing draft:
`/opt/creative-asset-manager/ops/cam-sms-five-draft-37025d864b41c440.json`.
Re-read SMS snapshots after template assignment and revalidate the candidate
and pack before reserving any operation. Do not use the stale pre-template
snapshot. No images have been written by this change.
