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
  permissions: ["assets.read", "search.read"],
  navigation_modules: ["assets"],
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
  ],
  default_permissions: [
    "assets.read",
    "search.read",
    "realistic_review_ugc.read",
    "etsy_spy.read",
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
  it("allows any signed-in member to mint a one-time MCP key, view client snippets, and revoke it", async () => {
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
            status: "active",
            is_expired: false,
            expires_at: "2027-03-24T00:00:00+00:00",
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
        if (url === "/api/v1/mcp/keys/cred-101/revoke" && method === "POST") {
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
    expect(host.textContent).toContain("Read Scopes");
    expect(host.textContent).toContain("Workflow Action Scopes (Write)");
    expect(host.textContent).toContain("Claude Desktop");
    expect(host.textContent).toContain("Codex CLI");
    expect(host.textContent).toContain(
      "https://creative-assets.ddns.net/api/v1/mcp",
    );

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
    expect(actionToggle).not.toBeUndefined();
    await act(async () => {
      actionToggle!.click();
    });

    const form = host.querySelector("form.mcp-create-form");
    expect(form).not.toBeNull();
    await act(async () => {
      form!.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      );
    });
    await flushAsync();

    expect(host.textContent).toContain("cam_mcp_aabbccddeeff_supertest12345");
    expect(host.textContent).toContain("My Antigravity Laptop");
    expect(host.textContent).toContain("realistic_review_ugc.read");
    expect(host.textContent).toContain("realistic_review_ugc.run");
    expect(host.textContent).toContain("etsy_spy.manage");
    expect(host.textContent).toContain("assets.manage");
    expect(host.textContent).toContain("Read + Workflow Actions");
    expect(host.textContent).toContain("cam_explorer_asset_action");
    expect(host.textContent).toContain("cam_etsy_spy_action");

    const revokeBtn = Array.from(host.querySelectorAll("button")).find(
      (b) => b.textContent === "Revoke",
    );
    expect(revokeBtn).not.toBeUndefined();
    await act(async () => {
      revokeBtn!.click();
    });

    const dialog = host.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();

    const confirmBtn = Array.from(dialog!.querySelectorAll("button")).find(
      (b) => b.textContent === "Confirm revoke",
    );
    expect(confirmBtn).not.toBeUndefined();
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
