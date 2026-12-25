export type McpKeyScope = "mine" | "tenant";
export type McpClientKind =
  | "antigravity"
  | "cursor"
  | "claude-desktop"
  | "claude-cli"
  | "codex"
  | "curl";

export type McpPermissionOption = {
  key: string;
  description: string;
  is_mutation?: boolean;
};

export type McpToolSummary = {
  name: string;
  required_permission: string;
  read_only?: boolean;
  description: string;
};

export type McpCredentialItem = {
  credential_id: string;
  tenant_id: string;
  user_id: string;
  user_email: string | null;
  user_display_name: string | null;
  name: string;
  key_prefix: string;
  allowed_permissions: string[];
  allow_mutations: boolean;
  rate_limit_per_minute: number;
  requests_last_hour?: number;
  requests_current_minute?: number;
  expires_in_days_remaining?: number | null;
  status: "active" | "revoked" | string;
  is_expired: boolean;
  expires_at: string | null;
  last_used_at: string | null;
  created_at: string | null;
  revoked_at: string | null;
};

export type McpKeysOverview = {
  enabled: boolean;
  endpoint_url: string;
  transport: string;
  protocol_versions: string[];
  max_concurrent: number;
  queue_wait_seconds: number;
  active_tenant_id: string;
  active_tenant_name: string;
  user_id: string;
  scope: McpKeyScope;
  can_manage_tenant_keys: boolean;
  max_active_keys_per_user: number;
  max_rate_limit_per_minute: number;
  grantable_permissions: McpPermissionOption[];
  default_permissions: string[];
  mutation_permissions?: string[];
  tools: McpToolSummary[];
  prompts_count?: number;
  credentials: McpCredentialItem[];
};

export type CreateMcpKeyPayload = {
  name: string;
  allowed_permissions: string[];
  allow_mutations?: boolean;
  rate_limit_per_minute: number;
  expires_in_days: number | null;
  reason?: string;
};

export type UpdateMcpKeyPayload = {
  name?: string;
  allowed_permissions?: string[];
  allow_mutations?: boolean;
  rate_limit_per_minute?: number;
  expires_in_days?: number | null;
  update_expiration?: boolean;
  reason?: string;
};

export type RotateMcpKeyPayload = {
  name?: string;
  expires_in_days?: number | null;
  clear_expiration?: boolean;
  grace_period_minutes?: number;
  reason?: string;
};

export type CreatedMcpKeyResponse = {
  endpoint_url: string;
  api_key: string;
  credential: McpCredentialItem;
};

export type RotatedMcpKeyResponse = CreatedMcpKeyResponse & {
  previous_credential: McpCredentialItem;
  grace_period_minutes: number;
};

export type McpTokenCheckResult = {
  valid: boolean;
  reason?: string;
  message?: string;
  credential_id?: string;
  key_prefix?: string;
  allow_mutations?: boolean;
  rate_limit_per_minute?: number;
  requests_current_minute?: number;
  requests_last_hour?: number;
  effective_permissions?: string[];
};

export type McpDiagnosticsResponse = {
  ok: boolean;
  enabled: boolean;
  mode: "account" | "token" | string;
  endpoint_url: string;
  protocol_versions: string[];
  capabilities: string[];
  max_concurrent: number;
  queue_wait_seconds: number;
  latency_ms: number;
  total_tools_count: number;
  authorized_tools_count: number;
  authorized_tools: string[];
  resources_count: number;
  resource_templates_count: number;
  prompts_count: number;
  prompt_names: string[];
  token_check: McpTokenCheckResult | null;
};

type Fetcher = typeof fetch;

export class McpApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
  ) {
    super(message);
  }
}

async function mcpRequest<T>(
  url: string,
  init: RequestInit = {},
  fetcher: Fetcher = fetch,
): Promise<T> {
  const response = await fetcher(url, {
    ...init,
    credentials: "same-origin",
    headers: {
      Accept: "application/json",
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });
  if (!response.ok) {
    const payload = (await response.json().catch(() => ({}))) as {
      detail?: string | { code?: string; message?: string };
    };
    const detail = payload.detail;
    const code =
      typeof detail === "object" && detail?.code
        ? detail.code
        : response.status === 401
          ? "authentication_required"
          : "request_failed";
    const message =
      typeof detail === "string"
        ? detail
        : detail?.message || `Request failed (${response.status})`;
    throw new McpApiError(message, response.status, code);
  }
  return response.json() as Promise<T>;
}

export const fetchMcpKeys = (
  scope: McpKeyScope = "mine",
  fetcher: Fetcher = fetch,
): Promise<McpKeysOverview> =>
  mcpRequest<McpKeysOverview>(
    `/api/v1/mcp/keys?scope=${encodeURIComponent(scope)}`,
    {},
    fetcher,
  );

export const createMcpKey = (
  body: CreateMcpKeyPayload,
  fetcher: Fetcher = fetch,
): Promise<CreatedMcpKeyResponse> =>
  mcpRequest<CreatedMcpKeyResponse>(
    "/api/v1/mcp/keys",
    { method: "POST", body: JSON.stringify(body) },
    fetcher,
  );

export const updateMcpKey = (
  credentialId: string,
  body: UpdateMcpKeyPayload,
  fetcher: Fetcher = fetch,
): Promise<{ credential: McpCredentialItem }> =>
  mcpRequest<{ credential: McpCredentialItem }>(
    `/api/v1/mcp/keys/${encodeURIComponent(credentialId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    fetcher,
  );

export const rotateMcpKey = (
  credentialId: string,
  body: RotateMcpKeyPayload,
  fetcher: Fetcher = fetch,
): Promise<RotatedMcpKeyResponse> =>
  mcpRequest<RotatedMcpKeyResponse>(
    `/api/v1/mcp/keys/${encodeURIComponent(credentialId)}/rotate`,
    { method: "POST", body: JSON.stringify(body) },
    fetcher,
  );

export const revokeMcpKey = (
  credentialId: string,
  reason = "",
  fetcher: Fetcher = fetch,
): Promise<{ credential: McpCredentialItem }> =>
  mcpRequest<{ credential: McpCredentialItem }>(
    `/api/v1/mcp/keys/${encodeURIComponent(credentialId)}/revoke`,
    { method: "POST", body: JSON.stringify({ reason }) },
    fetcher,
  );

export const runMcpDiagnostics = (
  apiKey?: string | null,
  fetcher: Fetcher = fetch,
): Promise<McpDiagnosticsResponse> =>
  mcpRequest<McpDiagnosticsResponse>(
    "/api/v1/mcp/diagnostics",
    {
      method: "POST",
      body: JSON.stringify({ api_key: apiKey?.trim() || null }),
    },
    fetcher,
  );

export const MCP_CLIENT_TABS: ReadonlyArray<{ id: McpClientKind; label: string }> = [
  { id: "antigravity", label: "Antigravity" },
  { id: "cursor", label: "Cursor / Windsurf" },
  { id: "claude-desktop", label: "Claude Desktop" },
  { id: "claude-cli", label: "Claude Code CLI" },
  { id: "codex", label: "Codex CLI" },
  { id: "curl", label: "cURL Smoke Test" },
];

export function buildMcpClientSnippet(
  client: McpClientKind,
  endpointUrl: string,
  rawKey?: string | null,
): { title: string; targetFile: string; code: string; hint: string } {
  const bearerValue = rawKey?.trim() || "<YOUR_CAM_MCP_KEY>";
  const authHeader = `Bearer ${bearerValue}`;

  if (client === "antigravity") {
    return {
      title: "Google Antigravity",
      targetFile: "mcp_config.json",
      hint: "Paste into your Antigravity MCP configuration file (uses serverUrl).",
      code: JSON.stringify(
        {
          mcpServers: {
            cam: {
              serverUrl: endpointUrl,
              headers: {
                Authorization: authHeader,
              },
            },
          },
        },
        null,
        2,
      ),
    };
  }

  if (client === "cursor") {
    return {
      title: "Cursor / Windsurf / VS Code",
      targetFile: ".cursor/mcp.json",
      hint: "Paste into .cursor/mcp.json or ~/.cursor/mcp.json (uses url).",
      code: JSON.stringify(
        {
          mcpServers: {
            cam: {
              url: endpointUrl,
              headers: {
                Authorization: authHeader,
              },
            },
          },
        },
        null,
        2,
      ),
    };
  }

  if (client === "claude-desktop") {
    return {
      title: "Claude Desktop",
      targetFile: "claude_desktop_config.json",
      hint: "Paste into claude_desktop_config.json (bridges Streamable HTTP with Bearer auth via mcp-remote).",
      code: JSON.stringify(
        {
          mcpServers: {
            cam: {
              command: "npx",
              args: [
                "-y",
                "mcp-remote",
                endpointUrl,
                "--header",
                `Authorization: ${authHeader}`,
              ],
            },
          },
        },
        null,
        2,
      ),
    };
  }

  if (client === "claude-cli") {
    return {
      title: "Claude Code CLI",
      targetFile: "Terminal",
      hint: "Run once in your terminal to register CAM as a Streamable HTTP MCP server.",
      code: `claude mcp add --transport http cam ${endpointUrl} --header "Authorization: ${authHeader}"`,
    };
  }

  if (client === "codex") {
    return {
      title: "OpenAI Codex CLI",
      targetFile: "~/.codex/config.toml",
      hint: "Paste into ~/.codex/config.toml to connect Codex CLI directly over Streamable HTTP.",
      code: [
        "[mcp_servers.cam]",
        `url = ${JSON.stringify(endpointUrl)}`,
        `http_headers = { Authorization = ${JSON.stringify(authHeader)} }`,
      ].join("\n"),
    };
  }

  return {
    title: "HTTP JSON-RPC 2.0 Verification",
    targetFile: "Terminal",
    hint: "Verify connectivity and inspect available CAM tools over stateless POST.",
    code: [
      `curl -sS -X POST ${endpointUrl} \\`,
      `  -H "Authorization: ${authHeader}" \\`,
      `  -H "Content-Type: application/json" \\`,
      `  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'`,
    ].join("\n"),
  };
}
