// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { buildMcpClientSnippet } from "./api";
import { McpConnectPage } from "./McpConnectPage";

(
  globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

const sampleIdentity = {
  user_id: "viewer-a",
  actor_id: "viewer-a",
  active_tenant_id: "tenant-a",
  available_tenants: [
    { id: "tenant-a", name: "Bao Nghia Creative", slug: "bao-nghia" },
  ],
  roles: ["viewer"],
  permissions: ["assets.read", "search.read", "public_review.read", "public_review.resolve"],
  navigation_modules: ["assets", "review-board"],
  is_processing_admin: false,
  authorization_source: "tenant_rbac",
  display_name: "Viewer A",
  email: "viewer@example.test",
  avatar_url: null,
};

const sampleOverview = {
  enabled: true,
  endpoint_url: "https://creative-assets.ddns.net/api/v1/mcp",
  transport: "streamable-http",
  protocol_versions: ["2025-06-18", "2025-03-26", "2024-11-05"],
  max_concurrent: 4,
  queue_wait_seconds: 15,
  active_tenant_id: "tenant-a",
  active_tenant_name: "Bao Nghia Creative",
  user_id: "viewer-a",
  scope: "mine" as const,
  can_manage_tenant_keys: false,
  max_active_keys_per_user: 20,
  max_rate_limit_per_minute: 120,
  prompts_count: 5,
  grantable_permissions: [
    { key: "assets.read", description: "Browse connected sources and assets." },
    { key: "search.read", description: "Run Unified Search V3." },
    {
      key: "assets.manage",
      description: "Curate Asset Explorer tags, ratings, and folder notes.",
      is_mutation: true,
    },
    {
      key: "realistic_review_ugc.read",
      description: "Read GatorHats Products & Reviews data.",
      is_mutation: false,
    },
    {
      key: "realistic_review_ugc.run",
      description: "Run GatorHats UI workflows.",
      is_mutation: true,
    },
    {
      key: "etsy_spy.read",
      description: "Read Etsy Spy listings, keywords, and design inventory.",
      is_mutation: false,
    },
    {
      key: "etsy_spy.manage",
      description: "Run Etsy Spy Pick/Later, keywords, and TikTok drafts.",
      is_mutation: true,
    },
    {
      key: "public_review.read",
      description: "Read Review Board annotation issues and threads.",
      is_mutation: false,
    },
    {
      key: "public_review.resolve",
      description: "Resolve and reopen Review Board annotation issues.",
      is_mutation: true,
    },
  ],
  default_permissions: [
    "assets.read",
    "search.read",
    "realistic_review_ugc.read",
    "etsy_spy.read",
    "public_review.read",
  ],
  tools: [
    {
      name: "cam_list_sources",
      required_permission: "assets.read",
      read_only: true,
      description: "Discover sources.",
    },
    {
      name: "cam_search_assets",
      required_permission: "search.read",
      read_only: true,
      description: "Search V3.",
    },
    {
      name: "cam_explorer_asset_action",
      required_permission: "assets.manage",
      read_only: false,
      description: "Assign tags, ratings, and folder notes.",
    },
    {
      name: "cam_gatorhats_query",
      required_permission: "realistic_review_ugc.read",
      read_only: true,
      description: "Query GatorHats Products & Reviews datasets.",
    },
    {
      name: "cam_gatorhats_keyword_action",
      required_permission: "realistic_review_ugc.run",
      read_only: false,
      description: "Run GatorHats keyword, brief, Stage 1, and Style Lab actions.",
    },
    {
      name: "cam_etsy_spy_query",
      required_permission: "etsy_spy.read",
      read_only: true,
      description: "Query Etsy Spy listings, keywords, and queues.",
    },
    {
      name: "cam_etsy_spy_action",
      required_permission: "etsy_spy.manage",
      read_only: false,
      description: "Run Etsy Spy Pick/Unpick/Later, keywords, and drafts.",
    },
    {
      name: "cam_review_board_query",
      required_permission: "public_review.read",
      read_only: true,
      description: "Query Review Board issues and pinned comment threads.",
    },
    {
      name: "cam_review_board_action",
      required_permission: "public_review.resolve",
      read_only: false,
      description: "Resolve/reopen Review Board issues and manage shares.",
    },
  ],
  credentials: [],
};

async function flushAsync() {
  for (let i = 0; i < 6; i += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
}

describe("MCP client snippet builder", () => {
  it("generates schema-valid configs for Antigravity, Cursor, Claude Desktop, Claude CLI, Codex CLI, and cURL", () => {
    const endpoint = "https://creative-assets.ddns.net/api/v1/mcp";
    const rawVal = "cam_mcp_1122334455_testvalue";

    const agy = JSON.parse(
      buildMcpClientSnippet("antigravity", endpoint, rawVal).code,
    );
    expect(agy.mcpServers.cam.serverUrl).toBe(endpoint);
    expect(agy.mcpServers.cam.url).toBeUndefined();
    expect(agy.mcpServers.cam.headers.Authorization).toBe("Bearer " + rawVal);

    const cursor = JSON.parse(
      buildMcpClientSnippet("cursor", endpoint, rawVal).code,
    );
    expect(cursor.mcpServers.cam.url).toBe(endpoint);
    expect(cursor.mcpServers.cam.serverUrl).toBeUndefined();

    const desktop = JSON.parse(
      buildMcpClientSnippet("claude-desktop", endpoint, rawVal).code,
    );
    expect(desktop.mcpServers.cam.command).toBe("npx");
    expect(desktop.mcpServers.cam.args).toContain("mcp-remote");
    expect(desktop.mcpServers.cam.args).toContain(endpoint);
    expect(desktop.mcpServers.cam.args).toContain(
      "Authorization: Bearer " + rawVal,
    );

    const claude = buildMcpClientSnippet("claude-cli", endpoint, rawVal).code;
    expect(claude).toContain("claude mcp add --transport http cam");
    expect(claude).toContain("Bearer " + rawVal);

    const codex = buildMcpClientSnippet("codex", endpoint, rawVal).code;
    expect(codex).toContain("[mcp_servers.cam]");
    expect(codex).toContain(`url = "${endpoint}"`);
    expect(codex).toContain(`Authorization = "Bearer ${rawVal}"`);

    const curl = buildMcpClientSnippet("curl", endpoint, null).code;
    expect(curl).toContain("<YOUR_CAM_MCP_KEY>");
    expect(curl).toContain("tools/list");
  });
});

describe("McpConnectPage self-service workflow", () => {
  it("supports diagnostics, minting, in-place editing, zero-downtime rotation, and revoking MCP keys", async () => {
    const credentials: Array<Record<string, unknown>> = [];
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (input, init) => {
        const url =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        const method = (init?.method || "GET").toUpperCase();
        if (url.startsWith("/api/v1/auth/identity")) {
          return new Response(JSON.stringify(sampleIdentity), { status: 200 });
        }
        if (url.startsWith("/api/v1/mcp/keys") && method === "GET") {
          return new Response(
            JSON.stringify({ ...sampleOverview, credentials }),
            { status: 200 },
          );
        }
        if (url === "/api/v1/mcp/diagnostics" && method === "POST") {
          return new Response(
            JSON.stringify({
              ok: true,
              enabled: true,
              mode: "account",
              endpoint_url: sampleOverview.endpoint_url,
              protocol_versions: sampleOverview.protocol_versions,
              capabilities: ["tools", "prompts", "resources", "completions", "logging"],
              max_concurrent: 4,
              queue_wait_seconds: 15,
              latency_ms: 1.4,
              total_tools_count: 19,
              authorized_tools_count: 12,
              authorized_tools: ["cam_list_sources", "cam_review_board_query"],
              resources_count: 5,
              resource_templates_count: 3,
              prompts_count: 5,
              prompt_names: ["gatorhats-keyword-to-stage2", "review-board-triage"],
              token_check: null,
            }),
            { status: 200 },
          );
        }
        if (url === "/api/v1/mcp/keys" && method === "POST") {
          const body = JSON.parse(String(init?.body || "{}"));
          const created = {
            credential_id: "cred-101",
            tenant_id: "tenant-a",
            user_id: "viewer-a",
            user_email: "viewer@example.test",
            user_display_name: "Viewer A",
            name: body.name,
            key_prefix: "cam_mcp_aabbccddeeff",
            allowed_permissions: body.allowed_permissions,
            allow_mutations: Boolean(body.allow_mutations),
            rate_limit_per_minute: body.rate_limit_per_minute,
            requests_last_hour: 14,
            requests_current_minute: 2,
            expires_in_days_remaining: 5,
            status: "active",
            is_expired: false,
            expires_at: "2026-12-30T00:00:00+00:00",
            last_used_at: null,
            created_at: "2026-12-24T02:45:00+00:00",
            revoked_at: null,
          };
          credentials.splice(0, credentials.length, created);
          return new Response(
            JSON.stringify({
              endpoint_url: sampleOverview.endpoint_url,
              api_key: "cam_mcp_aabbccddeeff_supertest12345",
              credential: created,
            }),
            { status: 201 },
          );
        }
        if (url === "/api/v1/mcp/keys/cred-101" && method === "PATCH") {
          const body = JSON.parse(String(init?.body || "{}"));
          credentials[0] = {
            ...credentials[0],
            name: body.name || credentials[0].name,
            rate_limit_per_minute:
              body.rate_limit_per_minute || credentials[0].rate_limit_per_minute,
          };
          return new Response(JSON.stringify({ credential: credentials[0] }), {
            status: 200,
          });
        }
        if (url === "/api/v1/mcp/keys/cred-101/rotate" && method === "POST") {
          const rotated = {
            ...credentials[0],
            credential_id: "cred-102",
            key_prefix: "cam_mcp_998877665544",
          };
          const prev = { ...credentials[0], expires_in_days_remaining: 1 };
          credentials.splice(0, credentials.length, rotated);
          return new Response(
            JSON.stringify({
              endpoint_url: sampleOverview.endpoint_url,
              api_key: "cam_mcp_998877665544_rotatedsecret999",
              credential: rotated,
              previous_credential: prev,
              grace_period_minutes: 60,
            }),
            { status: 201 },
          );
        }
        if (url === "/api/v1/mcp/keys/cred-102/revoke" && method === "POST") {
          credentials[0] = {
            ...credentials[0],
            status: "revoked",
            revoked_at: "2026-12-24T02:46:00+00:00",
          };
          return new Response(JSON.stringify({ credential: credentials[0] }), {
            status: 200,
          });
        }
        return new Response(JSON.stringify({ detail: "Not found" }), {
          status: 404,
        });
      });

    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(<McpConnectPage />);
    });
    await flushAsync();

    expect(host.textContent).toContain("MCP Connection & API Keys");
    expect(host.textContent).toContain("Workflow prompts: 5");
    expect(host.textContent).toContain("cam_review_board_query");
    expect(host.textContent).toContain("cam_review_board_action");

    // 1. Run 1-click connection diagnostics
    const testBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Test MCP connection",
    );
    expect(testBtn).not.toBeUndefined();
    await act(async () => {
      testBtn!.click();
    });
    await flushAsync();
    expect(host.textContent).toContain("MCP Healthy");
    expect(host.textContent).toContain("12/19 tools");

    // 2. Mint key with workflow actions enabled
    const nameInput = host.querySelector<HTMLInputElement>(
      'input[placeholder*="Antigravity"]',
    );
    expect(nameInput).not.toBeNull();
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype,
        "value",
      )?.set;
      setter?.call(nameInput, "My Antigravity Laptop");
      nameInput!.dispatchEvent(new Event("input", { bubbles: true }));
      nameInput!.dispatchEvent(new Event("change", { bubbles: true }));
    });

    const actionToggle = Array.from(
      host.querySelectorAll<HTMLLabelElement>("label.mcp-action-mode-toggle"),
    )[0]?.querySelector("input");
    // Workflow actions (Read & Write) are pre-selected by default on load
    expect(actionToggle!.checked).toBe(true);

    // Exercise quick scope preset chips: Tiktok Spy Full -> Read-Only -> Full Access
    const tiktokPresetBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Tiktok Spy Full",
    );
    const readOnlyPresetBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Read-Only",
    );
    const fullAccessPresetBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent?.includes("Full Access"),
    );
    expect(tiktokPresetBtn).not.toBeUndefined();
    expect(readOnlyPresetBtn).not.toBeUndefined();
    expect(fullAccessPresetBtn).not.toBeUndefined();
    expect(fullAccessPresetBtn!.getAttribute("aria-pressed")).toBe("true");

    await act(async () => {
      tiktokPresetBtn!.click();
    });
    expect(tiktokPresetBtn!.getAttribute("aria-pressed")).toBe("true");
    expect(actionToggle!.checked).toBe(true);

    await act(async () => {
      readOnlyPresetBtn!.click();
    });
    expect(readOnlyPresetBtn!.getAttribute("aria-pressed")).toBe("true");
    expect(actionToggle!.checked).toBe(false);

    await act(async () => {
      fullAccessPresetBtn!.click();
    });
    expect(fullAccessPresetBtn!.getAttribute("aria-pressed")).toBe("true");
    expect(actionToggle!.checked).toBe(true);

    const form = host.querySelector("form.mcp-create-form");
    await act(async () => {
      form!.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      );
    });
    await flushAsync();

    expect(host.textContent).toContain("cam_mcp_aabbccddeeff_supertest12345");
    expect(host.textContent).toContain("14 req (1h)");
    expect(host.textContent).toContain("Expires in 5d");
    expect(host.textContent).toContain("public_review.resolve");
    expect(host.textContent).toContain("etsy_spy.manage");

    // 3. Edit key in place
    const editBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Edit",
    );
    expect(editBtn).not.toBeUndefined();
    await act(async () => {
      editBtn!.click();
    });
    const editForm = host.querySelector('form[role="dialog"]');
    expect(editForm).not.toBeNull();
    const editNameInput = editForm!.querySelector<HTMLInputElement>("input");
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype,
        "value",
      )?.set;
      setter?.call(editNameInput, "My Antigravity Workstation");
      editNameInput!.dispatchEvent(new Event("input", { bubbles: true }));
      editNameInput!.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => {
      editForm!.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      );
    });
    await flushAsync();
    expect(host.textContent).toContain("My Antigravity Workstation");

    // 4. Rotate key with 60-minute grace period
    const rotateBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Rotate",
    );
    expect(rotateBtn).not.toBeUndefined();
    await act(async () => {
      rotateBtn!.click();
    });
    const rotateDialog = host.querySelector('[role="dialog"]');
    const confirmRotateBtn = Array.from(
      rotateDialog!.querySelectorAll("button"),
    ).find((b) => b.textContent === "Confirm rotate");
    await act(async () => {
      confirmRotateBtn!.click();
    });
    await flushAsync();
    expect(host.textContent).toContain("cam_mcp_998877665544_rotatedsecret999");
    expect(host.textContent).toContain("60 minutes");

    // 5. Revoke rotated key
    const revokeBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Revoke",
    );
    await act(async () => {
      revokeBtn!.click();
    });
    const dialog = host.querySelector('[role="dialog"]');
    const confirmBtn = Array.from(dialog!.querySelectorAll("button")).find(
      (b) => b.textContent === "Confirm revoke",
    );
    await act(async () => {
      confirmBtn!.click();
    });
    await flushAsync();

    expect(host.textContent).toContain("Revoked");
    expect(fetchMock).toHaveBeenCalled();

    await act(async () => {
      root.unmount();
    });
  });

  it("shows sign-in guidance cleanly when unauthenticated (401)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: {
            code: "authentication_required",
            message: "Authentication is required",
          },
        }),
        { status: 401 },
      ),
    );

    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(<McpConnectPage />);
    });
    await flushAsync();

    expect(host.textContent).toContain("Sign in required");
    expect(host.textContent).toContain("Go to CAM sign in");

    await act(async () => {
      root.unmount();
    });
  });
});
