import { describe, expect, it } from "vitest";
import { requiredPermissionForApplicationRoute, routeForPath, usesDesktopWorkspaceSidebar, workspaceRouteForApplicationRoute, shouldUnmountForMaintenance } from "./AppRoute";

describe("responsive workspace routing", () => {
  it("keeps Etsy Spy mounted during backend updates but still gates failed authorization", () => {
    expect(shouldUnmountForMaintenance("etsy-spy", "allowed", true)).toBe(false);
    expect(shouldUnmountForMaintenance("amazon-spy", "allowed", true)).toBe(false);
    expect(shouldUnmountForMaintenance("amazon-spy", "maintenance", true)).toBe(true);
    expect(shouldUnmountForMaintenance("etsy-spy", "allowed", false)).toBe(false);
    expect(shouldUnmountForMaintenance("etsy-spy", "maintenance", true)).toBe(true);
    expect(shouldUnmountForMaintenance("inventory", "allowed", true)).toBe(true);
  });

  it("maps internal application routes to the shared workspace navigation", () => {
    expect(workspaceRouteForApplicationRoute("explorer")).toBe("assets");
    expect(workspaceRouteForApplicationRoute("ai-operations")).toBe("operations");
    expect(workspaceRouteForApplicationRoute("branding-dna")).toBe("branding-dna");
    expect(workspaceRouteForApplicationRoute("inventory")).toBe("inventory");
    expect(workspaceRouteForApplicationRoute("job-queue")).toBe("queue");
    expect(workspaceRouteForApplicationRoute("video-generation")).toBe("generation");
    expect(workspaceRouteForApplicationRoute("realistic-review-ugc")).toBe("realistic-review-ugc");
    expect(workspaceRouteForApplicationRoute("tiktokshop-scout-ugc")).toBe("tiktokshop");
    expect(workspaceRouteForApplicationRoute("etsy-spy")).toBe("etsy-spy");
    expect(workspaceRouteForApplicationRoute("amazon-spy")).toBe("amazon-spy");
    expect(workspaceRouteForApplicationRoute("review-board")).toBe("review-board");
    expect(workspaceRouteForApplicationRoute("access-management")).toBe("access");
  });

  it("uses the existing permission-aware desktop sidebar on Etsy Spy, Inventory and Branding", () => {
    expect(usesDesktopWorkspaceSidebar("etsy-spy")).toBe(true);
    expect(usesDesktopWorkspaceSidebar("amazon-spy")).toBe(true);
    expect(usesDesktopWorkspaceSidebar("inventory")).toBe(true);
    expect(usesDesktopWorkspaceSidebar("branding-dna")).toBe(true);
    expect(usesDesktopWorkspaceSidebar("explorer")).toBe(false);
    expect(usesDesktopWorkspaceSidebar("tiktokshop-scout-ugc")).toBe(false);
    expect(usesDesktopWorkspaceSidebar("public-review")).toBe(false);
    expect(workspaceRouteForApplicationRoute("etsy-spy")).toBe("etsy-spy");
    expect(requiredPermissionForApplicationRoute("etsy-spy")).toBe("etsy_spy.read");
    expect(requiredPermissionForApplicationRoute("amazon-spy")).toBe("etsy_spy.read");
  });

  it("does not show workspace navigation on public or legal routes", () => {
    expect(workspaceRouteForApplicationRoute("public-review")).toBeNull();
    expect(workspaceRouteForApplicationRoute("privacy")).toBeNull();
    expect(workspaceRouteForApplicationRoute("terms")).toBeNull();
    expect(workspaceRouteForApplicationRoute("under-construction")).toBeNull();
  });

  it("keeps route parsing compatible with responsive navigation", () => {
    expect(routeForPath("/")).toBe("explorer");
    expect(routeForPath("/ai-operations")).toBe("ai-operations");
    expect(routeForPath("/branding-dna")).toBe("branding-dna");
    expect(routeForPath("/branding-dna/products")).toBe("branding-dna");
    expect(routeForPath("/branding-character")).toBe("branding-dna");
    expect(routeForPath("/branding-character/products")).toBe("branding-dna");
    expect(routeForPath("/settings/access")).toBe("access-management");
    expect(routeForPath("/settings/mcp")).toBe("mcp-connect");
    expect(routeForPath("/mcp-connect")).toBe("mcp-connect");
    expect(routeForPath("/tiktokshop/scout-ugc")).toBe("tiktokshop-scout-ugc");
    expect(routeForPath("/etsy-spy")).toBe("etsy-spy");
    expect(routeForPath("/etsy-spy/")).toBe("etsy-spy");
    expect(routeForPath("/amazon-spy")).toBe("amazon-spy");
    expect(routeForPath("/amazon-spy/")).toBe("amazon-spy");
    expect(routeForPath("/under-construction")).toBe("under-construction");
    expect(routeForPath("/under-construction/")).toBe("under-construction");
  });

  it("gates privileged workspaces before their page can issue protected API calls", () => {
    expect(requiredPermissionForApplicationRoute("ai-operations")).toBe("ai_operations.read");
    expect(requiredPermissionForApplicationRoute("branding-dna")).toBe("ai_operations.read");
    expect(requiredPermissionForApplicationRoute("inventory")).toBe("inventory.read");
    expect(requiredPermissionForApplicationRoute("job-queue")).toBe("ai_operations.read");
    expect(requiredPermissionForApplicationRoute("realistic-review-ugc")).toBe("realistic_review_ugc.read");
    expect(requiredPermissionForApplicationRoute("tiktokshop-scout-ugc")).toBe("realistic_review_ugc.read");
    expect(requiredPermissionForApplicationRoute("etsy-spy")).toBe("etsy_spy.read");
    expect(requiredPermissionForApplicationRoute("access-management")).toBe("tenant_members.read");
    expect(requiredPermissionForApplicationRoute("explorer")).toBeNull();
    expect(requiredPermissionForApplicationRoute("video-generation")).toBeNull();
    expect(requiredPermissionForApplicationRoute("mcp-connect")).toBeNull();
    expect(workspaceRouteForApplicationRoute("mcp-connect")).toBe("access");
  });
});
