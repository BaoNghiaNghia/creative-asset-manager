// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { describeDrive, ImageGenDriveCard, type DriveStatus } from "./ImageGenDriveCard";

const ready: DriveStatus = {
  configured: true, connected: true, reconnect_required: false, upload_ready: true,
  sharing_status: "link_viewer", expected_account_email: "a***@example.com",
};
const blocked = { ...ready, connected: false, reconnect_required: true, upload_ready: false,
  error_code: "google_refresh_token_rejected" };

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState({}, "", "/");
});

it("separates Google rejection from account, configuration, permission and verification failures", () => {
  expect(describeDrive(blocked).connect).toBe(true);
  expect(describeDrive(blocked).help).toContain("Google đã từ chối");
  expect(describeDrive({ ...ready, reason: "wrong_account", upload_ready: false }).connect).toBe(true);
  for (const status of [
    { ...blocked, configured: false }, { ...blocked, credential_state: "status_unavailable" },
    { ...ready, upload_ready: false }, { ...ready, sharing_status: "public" },
    { ...ready, connected: false }, { ...ready, upload_ready: false, reason: "owner_or_write_access" },
  ]) {
    expect(describeDrive(status).connect).toBeFalsy();
    expect(describeDrive(status).ready).toBeFalsy();
  }
  expect(describeDrive(ready).ready).toBe(true);
  expect(describeDrive({ ...ready, sharing_status: "restricted" }).ready).toBe(true);
});

it("uses fresh admin status on return and retry, never URL success, arbitrary URLs or provider details", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  window.history.replaceState({}, "", "/ai-operations?tab=providers&managed_storage=imagegen_connected&auth_message=never-render");
  const fetcher = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ ...blocked, folder_url: "https://example.invalid", extra: "never-render" })))
    .mockResolvedValueOnce(new Response("never-render", { status: 503 }))
    .mockResolvedValueOnce(new Response(JSON.stringify(ready)));
  vi.stubGlobal("fetch", fetcher);
  const host = document.createElement("div");
  const root = createRoot(host);
  try {
    await act(async () => root.render(<ImageGenDriveCard />));
    expect(fetcher).toHaveBeenCalledWith("/api/auth/google/imagegen-drive/status", expect.objectContaining({cache: "no-store"}));
    expect(host.innerHTML).toContain('/api/auth/google/connect-imagegen-drive');
    expect(host.innerHTML).not.toMatch(/example.invalid|never-render|connect-managed-storage/);
    await act(async () => host.querySelector("button")!.click());
    expect(host.innerHTML).not.toMatch(/connect-imagegen-drive|never-render/);
    expect(host.querySelector('[role="alert"]')).toBeTruthy();
    await act(async () => host.querySelector("button")!.click());
    expect(host.textContent).toContain("Sẵn sàng tải lên");
    expect(host.innerHTML).toContain("connect-imagegen-drive");
    expect(host.innerHTML).not.toContain("Trợ giúp OAuth");
  } finally { await act(async () => root.unmount()); }
});
