import { useEffect, useRef, useState } from "react";
import {
  AccessApiError,
  fetchAccessIdentity,
  switchActiveTenant,
  type AccessIdentity,
} from "../../features/access_management";
import { AccessManagementShell } from "../access-management/AccessManagementPage";
import { ActionMessageToast } from "../components/ActionToast";
import { CenteredLoadingState } from "../components/CenteredLoadingState";
import {
  WorkspaceBackToAssets,
  WorkspacePageHeader,
} from "../components/WorkspacePageHeader";
import {
  buildMcpClientSnippet,
  createMcpKey,
  fetchMcpKeys,
  MCP_CLIENT_TABS,
  McpApiError,
  revokeMcpKey,
  type McpClientKind,
  type McpCredentialItem,
  type McpKeyScope,
  type McpKeysOverview,
  type McpPermissionOption,
} from "./api";
import "./McpConnectPage.css";

type PageState = "loading" | "ready" | "unauthenticated" | "no-tenant" | "error";

const NAME_PRESETS = [
  "Antigravity",
  "Cursor",
  "Claude Desktop",
  "Claude Code",
  "Codex CLI",
  "Automation System",
] as const;

const KNOWN_MUTATION_SCOPES = new Set([
  "realistic_review_ugc.run",
  "realistic_review_ugc.configure",
  "assets.generate",
  "typography_generate.run",
  "typography_reference.upload",
  "typography_reference.manage",
  "etsy_spy.manage",
  "assets.manage",
]);

function isMutationScope(key: string, flag?: boolean): boolean {
  return flag === true || KNOWN_MUTATION_SCOPES.has(key);
}

function formatShortDate(iso: string | null): string {
  if (!iso) return "Never";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "—";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
  }).format(parsed);
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall back to textarea selection copy when clipboard permission is unavailable.
    }
  }
  if (typeof document === "undefined") return false;
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "true");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  } finally {
    document.body.removeChild(area);
  }
  return copied;
}

function badgeStatusFor(item: McpCredentialItem): {
  kind: "active" | "revoked" | "expired";
  label: string;
} {
  if (item.status === "revoked") return { kind: "revoked", label: "Revoked" };
  if (item.is_expired) return { kind: "expired", label: "Expired" };
  return { kind: "active", label: "Active" };
}

export function McpConnectPage() {
  const [pageState, setPageState] = useState<PageState>("loading");
  const [identity, setIdentity] = useState<AccessIdentity | null>(null);
  const [overview, setOverview] = useState<McpKeysOverview | null>(null);
  const [scope, setScope] = useState<McpKeyScope>("mine");
  const [clientTab, setClientTab] = useState<McpClientKind>("antigravity");
  const [toast, setToast] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reloadSeq, setReloadSeq] = useState(0);

  // Create form state
  const [keyName, setKeyName] = useState("");
  const [selectedPermissions, setSelectedPermissions] = useState<Set<string>>(
    new Set(),
  );
  const [permissionsInitialized, setPermissionsInitialized] = useState(false);
  const [expiresDays, setExpiresDays] = useState<string>("90");
  const [rateLimit, setRateLimit] = useState<number>(60);
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState("");
  const [freshSecret, setFreshSecret] = useState<{
    name: string;
    apiKey: string;
  } | null>(null);

  // Revoke modal state
  const [revokeTarget, setRevokeTarget] = useState<McpCredentialItem | null>(
    null,
  );
  const [revokeReason, setRevokeReason] = useState("");
  const [revokeError, setRevokeError] = useState("");
  const [revoking, setRevoking] = useState(false);
  const revokingRef = useRef(false);
  const lastTriggerRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const scopedFetch: typeof fetch = (input, init) =>
      fetch(input, { ...init, signal: controller.signal });

    setPageState("loading");
    setLoadError("");

    fetchAccessIdentity(scopedFetch)
      .then(async (nextIdentity) => {
        setIdentity(nextIdentity);
        if (
          !nextIdentity.active_tenant_id ||
          !nextIdentity.available_tenants.some(
            (item) => item.id === nextIdentity.active_tenant_id,
          )
        ) {
          setPageState("no-tenant");
          return;
        }
        const effectiveScope: McpKeyScope =
          scope === "tenant" &&
          nextIdentity.permissions.includes("tenant_members.manage")
            ? "tenant"
            : "mine";
        if (effectiveScope !== scope) setScope(effectiveScope);
        const nextOverview = await fetchMcpKeys(effectiveScope, scopedFetch);
        setOverview(nextOverview);
        if (!permissionsInitialized) {
          setSelectedPermissions(new Set(nextOverview.default_permissions));
          setPermissionsInitialized(true);
        }
        setPageState("ready");
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        const status =
          error instanceof AccessApiError || error instanceof McpApiError
            ? error.status
            : 0;
        if (status === 401) {
          setPageState("unauthenticated");
          return;
        }
        setLoadError(
          error instanceof Error
            ? error.message
            : "Could not load MCP connection settings.",
        );
        setPageState("error");
      });

    return () => controller.abort();
  }, [scope, reloadSeq]);

  useEffect(() => {
    if (!revokeTarget) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !revokingRef.current) {
        setRevokeTarget(null);
        setRevokeError("");
        lastTriggerRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [revokeTarget]);

  async function handleTenantSwitch(nextTenantId: string) {
    try {
      const updated = await switchActiveTenant(nextTenantId);
      setIdentity(updated);
      setFreshSecret(null);
      setPermissionsInitialized(false);
      setToast(
        `Switched active workspace to ${
          updated.available_tenants.find((t) => t.id === nextTenantId)?.name ||
          nextTenantId
        }.`,
      );
      setReloadSeq((v) => v + 1);
    } catch (error) {
      setToast(
        error instanceof Error ? error.message : "Workspace switch failed.",
      );
    }
  }

  async function handleCopy(text: string, label: string) {
    const ok = await copyTextToClipboard(text);
    setToast(ok ? `Copied ${label}.` : `Select and copy ${label} manually.`);
  }

  async function handleCreateKey(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (creating || !overview) return;
    const trimmedName = keyName.trim();
    if (!trimmedName) {
      setFormError("Enter a descriptive name for this MCP key.");
      return;
    }
    if (selectedPermissions.size === 0) {
      setFormError("Select at least one permission scope.");
      return;
    }
    setCreating(true);
    setFormError("");
    try {
      const permList = [...selectedPermissions];
      const allowMutations = permList.some((k) => {
        const opt = overview.grantable_permissions.find((p) => p.key === k);
        return isMutationScope(k, opt?.is_mutation);
      });
      const created = await createMcpKey({
        name: trimmedName,
        allowed_permissions: permList,
        allow_mutations: allowMutations,
        rate_limit_per_minute: rateLimit,
        expires_in_days: expiresDays === "never" ? null : Number(expiresDays),
      });
      setFreshSecret({
        name: created.credential.name,
        apiKey: created.api_key,
      });
      setKeyName("");
      setToast(`Created MCP key "${created.credential.name}". Save it now.`);
      const refreshed = await fetchMcpKeys(scope);
      setOverview(refreshed);
    } catch (error) {
      setFormError(
        error instanceof Error ? error.message : "Could not create MCP key.",
      );
    } finally {
      setCreating(false);
    }
  }

  async function handleConfirmRevoke() {
    if (!revokeTarget || revokingRef.current) return;
    revokingRef.current = true;
    setRevoking(true);
    setRevokeError("");
    try {
      await revokeMcpKey(
        revokeTarget.credential_id,
        revokeReason.trim() || "Revoked from MCP settings UI",
      );
      const revokedName = revokeTarget.name;
      setRevokeTarget(null);
      setRevokeReason("");
      setToast(`Revoked MCP key "${revokedName}".`);
      const refreshed = await fetchMcpKeys(scope);
      setOverview(refreshed);
      lastTriggerRef.current?.focus();
    } catch (error) {
      setRevokeError(
        error instanceof Error ? error.message : "Could not revoke MCP key.",
      );
    } finally {
      revokingRef.current = false;
      setRevoking(false);
    }
  }

  function handleClientTabKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const index = MCP_CLIENT_TABS.findIndex((item) => item.id === clientTab);
    const nextIndex =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? MCP_CLIENT_TABS.length - 1
          : event.key === "ArrowRight"
            ? (index + 1) % MCP_CLIENT_TABS.length
            : (index - 1 + MCP_CLIENT_TABS.length) % MCP_CLIENT_TABS.length;
    setClientTab(MCP_CLIENT_TABS[nextIndex].id);
    event.currentTarget
      .querySelectorAll<HTMLButtonElement>('[role="tab"]')
      [nextIndex]?.focus();
  }

  const activeTenant = identity?.available_tenants.find(
    (item) => item.id === identity.active_tenant_id,
  );
  const snippet = overview
    ? buildMcpClientSnippet(
        clientTab,
        overview.endpoint_url,
        freshSecret?.apiKey ?? null,
      )
    : null;
  const readPermissions: McpPermissionOption[] = overview
    ? overview.grantable_permissions.filter(
        (p) => !isMutationScope(p.key, p.is_mutation),
      )
    : [];
  const writePermissions: McpPermissionOption[] = overview
    ? overview.grantable_permissions.filter((p) =>
        isMutationScope(p.key, p.is_mutation),
      )
    : [];
  const grantableMutationKeys = writePermissions.map((p) => p.key);
  const hasAnySelectedMutation = grantableMutationKeys.some((k) =>
    selectedPermissions.has(k),
  );

  function toggleSinglePermission(key: string) {
    setSelectedPermissions((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  function handleToggleWorkflowActions(enable: boolean) {
    setSelectedPermissions((prev) => {
      const next = new Set(prev);
      if (enable) {
        const grantableSet = new Set(
          overview?.grantable_permissions.map((p) => p.key) ?? [],
        );
        for (const k of grantableMutationKeys) next.add(k);
        for (const companion of [
          "realistic_review_ugc.read",
          "typography_reference.read",
          "etsy_spy.read",
          "assets.read",
        ]) {
          if (grantableSet.has(companion)) next.add(companion);
        }
      } else {
        for (const k of grantableMutationKeys) next.delete(k);
      }
      return next;
    });
  }

  function renderPermissionOption(perm: McpPermissionOption, mut: boolean) {
    return (
      <label key={perm.key} className="mcp-permission-option">
        <input
          type="checkbox"
          checked={selectedPermissions.has(perm.key)}
          disabled={creating || !overview?.enabled}
          onChange={() => toggleSinglePermission(perm.key)}
        />
        <span>
          <span className="mcp-perm-title-row">
            <code>{perm.key}</code>
            <em className={`mcp-scope-kind ${mut ? "write" : "read"}`}>
              {mut ? "Action" : "Read"}
            </em>
          </span>
          <small>{perm.description}</small>
        </span>
      </label>
    );
  }

  return (
    <AccessManagementShell identity={identity}>
      {pageState === "loading" ? (
        <CenteredLoadingState
          kind="permissions"
          layout="panel"
          title="Loading MCP connection settings…"
          detail="Resolving workspace permissions and active MCP credentials."
        />
      ) : pageState === "unauthenticated" ? (
        <div className="access-state access-state--unauthenticated" role="status">
          <div className="access-state-card">
            <h2>Sign in required</h2>
            <p>
              Sign in to Creative Asset Manager first, then open MCP Connection
              &amp; API Keys to generate your personal Bearer token.
            </p>
            <a className="workspace-page-back-link" href="/">
              Go to CAM sign in
            </a>
          </div>
        </div>
      ) : pageState === "no-tenant" ? (
        <div className="access-state access-state--no-tenant" role="status">
          <div className="access-state-card">
            <h2>No active workspace</h2>
            <p>
              Your account is not assigned to an active workspace yet. Contact a
              workspace administrator to grant membership.
            </p>
            <WorkspaceBackToAssets />
          </div>
        </div>
      ) : pageState === "error" || !overview ? (
        <div className="access-state access-state--error" role="alert">
          <div className="access-state-card">
            <h2>MCP settings unavailable</h2>
            <p>{loadError || "The server could not load MCP settings."}</p>
            <button
              type="button"
              className="primary"
              onClick={() => setReloadSeq((v) => v + 1)}
            >
              Retry
            </button>
          </div>
        </div>
      ) : (
        <>
          <WorkspacePageHeader
            className="access-header"
            route="access"
            eyebrow="Settings · External AI"
            title="MCP Connection & API Keys"
            description="Create scoped Bearer keys and connect Antigravity, Cursor, Claude Desktop, Claude Code, Codex CLI, or external systems to CAM over Stateless Streamable HTTP."
            actionsClassName="access-header-actions"
            actions={
              <>
                {identity && identity.available_tenants.length > 1 ? (
                  <label className="mcp-tenant-select-label">
                    <span>Workspace</span>
                    <select
                      aria-label="Active workspace"
                      value={identity.active_tenant_id}
                      onChange={(e) => void handleTenantSwitch(e.target.value)}
                    >
                      {identity.available_tenants.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.name}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : activeTenant ? (
                  <span className="workspace-page-chip access-tenant-chip">
                    Workspace · {activeTenant.name}
                  </span>
                ) : null}
                <WorkspaceBackToAssets />
              </>
            }
          />
          <ActionMessageToast message={toast} />

          <div className="mcp-connect-content">
            {freshSecret && (
              <section
                className="mcp-secret-banner"
                aria-label="Newly created MCP key"
              >
                <div className="mcp-secret-banner-header">
                  <div>
                    <h2>
                      Save your new key now — shown once ({freshSecret.name})
                    </h2>
                    <p>
                      CAM stores only the SHA-256 hash. Copy this Bearer key or
                      copy the pre-filled client config on the right before
                      closing.
                    </p>
                  </div>
                </div>
                <div className="mcp-secret-value-row">
                  <code className="mcp-secret-code">{freshSecret.apiKey}</code>
                  <div className="mcp-secret-actions">
                    <button
                      type="button"
                      className="primary"
                      onClick={() =>
                        void handleCopy(freshSecret.apiKey, "Bearer key")
                      }
                    >
                      Copy key
                    </button>
                    {snippet && (
                      <button
                        type="button"
                        onClick={() =>
                          void handleCopy(
                            snippet.code,
                            `${snippet.title} config`,
                          )
                        }
                      >
                        Copy {MCP_CLIENT_TABS.find((t) => t.id === clientTab)?.label} config
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setFreshSecret(null)}
                    >
                      Done, hide key
                    </button>
                  </div>
                </div>
              </section>
            )}

            <div className="mcp-top-grid">
              <section className="mcp-card" aria-labelledby="mcp-create-heading">
                <div className="mcp-card-heading">
                  <div>
                    <h2 id="mcp-create-heading">Create MCP API key</h2>
                    <p>
                      Keys inherit at most your own workspace permissions
                      (`platform_admin` is always disabled). Keep keys read-only
                      or enable authorized workflow actions below.
                    </p>
                  </div>
                </div>

                {overview.grantable_permissions.length === 0 ? (
                  <p className="mcp-form-error" role="status">
                    Your current role does not hold any scopes eligible for MCP
                    access in this workspace.
                  </p>
                ) : (
                  <form className="mcp-create-form" onSubmit={handleCreateKey}>
                    <label className="mcp-field">
                      <span>Key name</span>
                      <input
                        required
                        maxLength={120}
                        placeholder="e.g. Antigravity - Work Laptop"
                        value={keyName}
                        disabled={creating || !overview.enabled}
                        onChange={(e) => setKeyName(e.target.value)}
                      />
                    </label>
                    <div
                      className="mcp-preset-chips"
                      aria-label="Suggested client names"
                    >
                      {NAME_PRESETS.map((preset) => (
                        <button
                          key={preset}
                          type="button"
                          disabled={creating || !overview.enabled}
                          onClick={() => setKeyName(preset)}
                        >
                          + {preset}
                        </button>
                      ))}
                    </div>

                    <div className="mcp-form-row">
                      <label className="mcp-field">
                        <span>Expiration</span>
                        <select
                          value={expiresDays}
                          disabled={creating || !overview.enabled}
                          onChange={(e) => setExpiresDays(e.target.value)}
                        >
                          <option value="30">30 days</option>
                          <option value="90">90 days (recommended)</option>
                          <option value="365">365 days</option>
                          <option value="never">No expiration</option>
                        </select>
                      </label>

                      <label className="mcp-field">
                        <span>Rate limit</span>
                        <select
                          value={String(rateLimit)}
                          disabled={creating || !overview.enabled}
                          onChange={(e) => setRateLimit(Number(e.target.value))}
                        >
                          <option value="30">30 req / min</option>
                          <option value="60">60 req / min (default)</option>
                          <option value="120">120 req / min</option>
                          {overview.max_rate_limit_per_minute >= 300 && (
                            <option value="300">300 req / min (multi-agent)</option>
                          )}
                        </select>
                      </label>
                    </div>

                    {grantableMutationKeys.length > 0 && (
                      <label className="mcp-action-mode-toggle">
                        <input
                          type="checkbox"
                          checked={hasAnySelectedMutation}
                          disabled={creating || !overview.enabled}
                          onChange={(e) =>
                            handleToggleWorkflowActions(e.target.checked)
                          }
                        />
                        <span>
                          <strong>
                            Enable Workflow Actions (Read &amp; Write)
                          </strong>
                          <small>
                            Allow connected AI agents to execute authorized
                            GatorHats (Stage 0–5, Products, Reviews), Etsy Spy
                            (Pick/Later, keywords, drafts), and Asset Explorer
                            (tags, ratings, folder notes) actions.
                          </small>
                        </span>
                      </label>
                    )}

                    <fieldset className="mcp-permissions-fieldset">
                      <legend>Allowed MCP scopes</legend>
                      {readPermissions.length > 0 && (
                        <div className="mcp-perm-group">
                          <div className="mcp-perm-group-title">
                            Read Scopes
                          </div>
                          {readPermissions.map((perm) =>
                            renderPermissionOption(perm, false),
                          )}
                        </div>
                      )}
                      {writePermissions.length > 0 && (
                        <div className="mcp-perm-group mcp-perm-group--write">
                          <div className="mcp-perm-group-title">
                            Workflow Action Scopes (Write)
                          </div>
                          {writePermissions.map((perm) =>
                            renderPermissionOption(perm, true),
                          )}
                        </div>
                      )}
                    </fieldset>

                    {formError && (
                      <p className="mcp-form-error" role="alert">
                        {formError}
                      </p>
                    )}

                    <button
                      type="submit"
                      className="primary mcp-submit-btn"
                      disabled={
                        creating ||
                        !overview.enabled ||
                        selectedPermissions.size === 0
                      }
                    >
                      {creating ? "Creating key…" : "Create MCP key"}
                    </button>
                  </form>
                )}
              </section>

              <section className="mcp-card" aria-labelledby="mcp-connect-heading">
                <div className="mcp-card-heading">
                  <div>
                    <h2 id="mcp-connect-heading">Quick connect configuration</h2>
                    <p>
                      Stateless JSON-RPC 2.0 over HTTP POST (`2025-06-18` &amp;
                      `2025-03-26`) with multimodal WebP vision, pre-signed 24h
                      media URLs, and MCP Prompts.
                    </p>
                  </div>
                  <span
                    className={`mcp-status-pill ${
                      overview.enabled ? "online" : "offline"
                    }`}
                  >
                    <i className="mcp-status-dot" aria-hidden="true" />
                    {overview.enabled ? "MCP Live" : "MCP Disabled"}
                  </span>
                </div>

                <div className="mcp-endpoint-box">
                  <code>{overview.endpoint_url}</code>
                  <button
                    type="button"
                    onClick={() =>
                      void handleCopy(overview.endpoint_url, "MCP endpoint URL")
                    }
                  >
                    Copy URL
                  </button>
                </div>

                <ul className="mcp-capacity-note" aria-label="Server transport protections">
                  <li>Transport: Streamable HTTP (POST)</li>
                  <li>Max concurrent: {overview.max_concurrent} slots</li>
                  <li>In-app burst queue: {overview.queue_wait_seconds}s</li>
                </ul>

                <div
                  className="mcp-client-tabs"
                  role="tablist"
                  aria-label="MCP client configuration formats"
                  onKeyDown={handleClientTabKeyDown}
                >
                  {MCP_CLIENT_TABS.map((tab) => (
                    <button
                      key={tab.id}
                      id={`mcp-client-tab-${tab.id}`}
                      type="button"
                      role="tab"
                      aria-selected={clientTab === tab.id}
                      aria-controls={`mcp-client-panel-${tab.id}`}
                      tabIndex={clientTab === tab.id ? 0 : -1}
                      className={clientTab === tab.id ? "active" : ""}
                      onClick={() => setClientTab(tab.id)}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>

                {snippet && (
                  <div
                    id={`mcp-client-panel-${clientTab}`}
                    role="tabpanel"
                    aria-labelledby={`mcp-client-tab-${clientTab}`}
                    className="mcp-snippet-panel"
                  >
                    <div className="mcp-snippet-toolbar">
                      <small>
                        <strong>{snippet.targetFile}:</strong> {snippet.hint}
                      </small>
                      <button
                        type="button"
                        onClick={() =>
                          void handleCopy(
                            snippet.code,
                            `${snippet.title} snippet`,
                          )
                        }
                      >
                        Copy snippet
                      </button>
                    </div>
                    <pre className="mcp-code-pre">
                      <code>{snippet.code}</code>
                    </pre>
                  </div>
                )}
              </section>
            </div>

            <section className="mcp-card" aria-labelledby="mcp-keys-list-heading">
              <div className="mcp-card-heading">
                <div>
                  <h2 id="mcp-keys-list-heading">Issued MCP keys</h2>
                  <p>
                    Revoking a key takes effect immediately on the next request
                    and invalidates all pre-signed media links issued for that
                    key.
                  </p>
                </div>
                {overview.can_manage_tenant_keys && (
                  <div
                    className="mcp-scope-toggle"
                    role="group"
                    aria-label="Credential visibility scope"
                  >
                    <button
                      type="button"
                      className={scope === "mine" ? "active" : ""}
                      onClick={() => setScope("mine")}
                    >
                      My keys
                    </button>
                    <button
                      type="button"
                      className={scope === "tenant" ? "active" : ""}
                      onClick={() => setScope("tenant")}
                    >
                      All workspace keys
                    </button>
                  </div>
                )}
              </div>

              {overview.credentials.length === 0 ? (
                <div className="mcp-empty-keys">
                  No MCP keys created yet in this view. Create your first key
                  above to connect an AI client.
                </div>
              ) : (
                <>
                  <div className="mcp-keys-table-wrap">
                    <table className="mcp-keys-table">
                      <thead>
                        <tr>
                          <th>Name</th>
                          <th>Key prefix</th>
                          {scope === "tenant" && <th>Owner</th>}
                          <th>Permissions</th>
                          <th>Rate limit</th>
                          <th>Created</th>
                          <th>Last used</th>
                          <th>Expires</th>
                          <th>Status</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {overview.credentials.map((item) => {
                          const badge = badgeStatusFor(item);
                          return (
                            <tr key={item.credential_id}>
                              <td>
                                <strong>{item.name}</strong>
                                <div className="mcp-mode-sub">
                                  <span
                                    className={`mcp-mode-chip ${
                                      item.allow_mutations ? "write" : "read"
                                    }`}
                                  >
                                    {item.allow_mutations
                                      ? "Read + Workflow Actions"
                                      : "Read-only"}
                                  </span>
                                </div>
                              </td>
                              <td>
                                <code className="mcp-key-prefix">
                                  {item.key_prefix}…
                                </code>
                              </td>
                              {scope === "tenant" && (
                                <td>
                                  {item.user_display_name ||
                                    item.user_email ||
                                    item.user_id}
                                </td>
                              )}
                              <td>
                                <div className="mcp-perm-chips">
                                  {item.allowed_permissions.map((perm) => (
                                    <span key={perm}>{perm}</span>
                                  ))}
                                </div>
                              </td>
                              <td>{item.rate_limit_per_minute}/min</td>
                              <td>{formatShortDate(item.created_at)}</td>
                              <td>{formatShortDate(item.last_used_at)}</td>
                              <td>{formatShortDate(item.expires_at)}</td>
                              <td>
                                <span className={`mcp-key-badge ${badge.kind}`}>
                                  {badge.label}
                                </span>
                              </td>
                              <td>
                                {item.status === "active" ? (
                                  <button
                                    type="button"
                                    className="mcp-revoke-btn"
                                    aria-haspopup="dialog"
                                    onClick={(e) => {
                                      lastTriggerRef.current = e.currentTarget;
                                      setRevokeTarget(item);
                                      setRevokeReason("");
                                      setRevokeError("");
                                    }}
                                  >
                                    Revoke
                                  </button>
                                ) : (
                                  <small>—</small>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>

                  <div className="mcp-keys-mobile-list">
                    {overview.credentials.map((item) => {
                      const badge = badgeStatusFor(item);
                      return (
                        <article
                          key={item.credential_id}
                          className="mcp-key-mobile-card"
                        >
                          <div className="mcp-key-mobile-top">
                            <div>
                              <strong>{item.name}</strong>
                              <div className="mcp-mode-sub">
                                <code className="mcp-key-prefix">
                                  {item.key_prefix}…
                                </code>{" "}
                                <span
                                  className={`mcp-mode-chip ${
                                    item.allow_mutations ? "write" : "read"
                                  }`}
                                >
                                  {item.allow_mutations
                                    ? "Read + Workflow Actions"
                                    : "Read-only"}
                                </span>
                              </div>
                            </div>
                            <span className={`mcp-key-badge ${badge.kind}`}>
                              {badge.label}
                            </span>
                          </div>
                          <div className="mcp-perm-chips">
                            {item.allowed_permissions.map((perm) => (
                              <span key={perm}>{perm}</span>
                            ))}
                          </div>
                          <div className="mcp-key-mobile-meta">
                            {scope === "tenant" && (
                              <div>
                                Owner
                                <strong>
                                  {item.user_display_name ||
                                    item.user_email ||
                                    item.user_id}
                                </strong>
                              </div>
                            )}
                            <div>
                              Rate limit
                              <strong>
                                {item.rate_limit_per_minute} req/min
                              </strong>
                            </div>
                            <div>
                              Created
                              <strong>
                                {formatShortDate(item.created_at)}
                              </strong>
                            </div>
                            <div>
                              Expires
                              <strong>
                                {formatShortDate(item.expires_at)}
                              </strong>
                            </div>
                          </div>
                          {item.status === "active" && (
                            <button
                              type="button"
                              className="mcp-revoke-btn"
                              aria-haspopup="dialog"
                              onClick={(e) => {
                                lastTriggerRef.current = e.currentTarget;
                                setRevokeTarget(item);
                                setRevokeReason("");
                                setRevokeError("");
                              }}
                            >
                              Revoke
                            </button>
                          )}
                        </article>
                      );
                    })}
                  </div>
                </>
              )}
            </section>

            <section className="mcp-card" aria-labelledby="mcp-tools-heading">
              <div className="mcp-card-heading">
                <div>
                  <h2 id="mcp-tools-heading">Available CAM MCP tools</h2>
                  <p>
                    Read and workflow action tools across Asset Explorer,
                    GatorHats, and Etsy Spy. Detail tools accept{" "}
                    <code>include_inline_image: true</code> for direct
                    multimodal vision inspection.
                  </p>
                </div>
              </div>
              <div className="mcp-tools-grid">
                {overview.tools.map((tool) => {
                  const isWriteTool = tool.read_only === false;
                  return (
                    <article key={tool.name} className="mcp-tool-item">
                      <header>
                        <code>{tool.name}</code>
                        <div className="mcp-tool-badges">
                          <em
                            className={`mcp-scope-kind ${
                              isWriteTool ? "write" : "read"
                            }`}
                          >
                            {isWriteTool ? "Action" : "Read"}
                          </em>
                          <span
                            className={
                              isWriteTool ? "mcp-tool-write-pill" : ""
                            }
                          >
                            {tool.required_permission}
                          </span>
                        </div>
                      </header>
                      <p>{tool.description}</p>
                    </article>
                  );
                })}
              </div>
            </section>
          </div>

          {revokeTarget && (
            <div
              className="mcp-dialog-backdrop"
              onMouseDown={(e) => {
                if (e.target === e.currentTarget && !revoking) {
                  setRevokeTarget(null);
                  lastTriggerRef.current?.focus();
                }
              }}
            >
              <div
                className="mcp-dialog"
                role="dialog"
                aria-modal="true"
                aria-labelledby="mcp-revoke-dialog-title"
              >
                <h2 id="mcp-revoke-dialog-title">
                  Revoke MCP key “{revokeTarget.name}”?
                </h2>
                <p>
                  Any AI client using <code>{revokeTarget.key_prefix}…</code>{" "}
                  will immediately lose access and receive HTTP 401. This action
                  cannot be undone.
                </p>
                <label className="mcp-field">
                  <span>Reason (optional)</span>
                  <input
                    autoFocus
                    maxLength={300}
                    placeholder="e.g. Rotated laptop credential"
                    disabled={revoking}
                    value={revokeReason}
                    onChange={(e) => setRevokeReason(e.target.value)}
                  />
                </label>
                {revokeError && (
                  <p className="mcp-form-error" role="alert">
                    {revokeError}
                  </p>
                )}
                <div className="mcp-dialog-actions">
                  <button
                    type="button"
                    disabled={revoking}
                    onClick={() => {
                      setRevokeTarget(null);
                      lastTriggerRef.current?.focus();
                    }}
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="danger"
                    disabled={revoking}
                    onClick={() => void handleConfirmRevoke()}
                  >
                    {revoking ? "Revoking…" : "Confirm revoke"}
                  </button>
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </AccessManagementShell>
  );
}
