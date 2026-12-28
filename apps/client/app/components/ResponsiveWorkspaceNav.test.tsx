import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { ResponsiveWorkspaceNav, availableMobileDestinations, splitMobileDestinations } from "./ResponsiveWorkspaceNav";

describe("responsive mobile workspace navigation", () => {
  it("limits destinations using the same permission gates as the desktop sidebar", () => {
    const viewer = availableMobileDestinations([]);
    expect(viewer.map(item => item.id)).toEqual(["assets", "generation"]);
    expect(availableMobileDestinations(["public_review.read"]).map(item => item.id))
      .toEqual(["assets", "review-board", "generation"]);
    expect(availableMobileDestinations(["inventory.read"]).map(item => item.id))
      .toEqual(["assets", "inventory", "generation"]);
    const admin = availableMobileDestinations([
      "ai_operations.read", "realistic_review_ugc.read",
      "public_review.read", "tenant_members.read",
    ]);
    expect(admin.map(item => item.id)).toEqual([
      "assets", "operations", "realistic-review-ugc", "tiktokshop", "branding-dna", "review-board",
      "generation", "queue", "access",
    ]);
  });

  it("enforces selected navbar modules on mobile even where permission keys overlap", () => {
    const scoped = availableMobileDestinations(
      ["ai_operations.read", "ai_provider.configure", "ai_jobs.retry"],
      ["branding-dna"],
    );
    expect(scoped.map(item => item.id)).toEqual(["branding-dna"]);
    const queue = availableMobileDestinations(
      ["ai_operations.read", "ai_jobs.retry"],
      ["queue"],
    );
    expect(queue.map(item => item.id)).toEqual(["queue"]);
    expect(availableMobileDestinations(["assets.read", "inventory.read"], []).length).toBe(0);
    expect(availableMobileDestinations(["realistic_review_ugc.read"], ["realistic-review-ugc"]))
      .toEqual([{ id: "realistic-review-ugc", href: "/realistic-review-ugc", title: "Shopify Assets", shortTitle: "Shopify Assets" }]);
    expect(availableMobileDestinations(["realistic_review_ugc.read"], ["tiktokshop"])
      .map(item => item.id)).toEqual(["tiktokshop"]);
    expect(availableMobileDestinations(["etsy_spy.read"]).map(item => item.id))
      .toEqual(["assets", "etsy-spy", "generation"]);
    expect(availableMobileDestinations(["etsy_spy.read"], ["etsy-spy"]))
      .toEqual([{ id: "etsy-spy", href: "/etsy-spy", title: "Tiktok Spy", shortTitle: "Tiktok Spy" }]);
  });

  it("keeps at most four discoverable tabs and exposes the rest in More", () => {
    const admin = availableMobileDestinations([
      "ai_operations.read", "realistic_review_ugc.read",
      "public_review.read", "tenant_members.read",
    ]);
    const split = splitMobileDestinations(admin);
    expect(split.tabs).toHaveLength(4);
    expect(split.tabs[0].shortTitle).toBe("Assets");
    expect(split.more.map(item => item.shortTitle)).toEqual(["Brand", "Reviews", "Video", "Queue", "Access"]);
    expect(splitMobileDestinations(availableMobileDestinations([])).more).toEqual([]);
  });

  it("renders navigable, labeled mobile tabs alongside tablet/desktop nav", () => {
    const html = renderToStaticMarkup(<ResponsiveWorkspaceNav active="assets" />);
    expect(html).toContain('aria-label="Mobile workspace navigation"');
    expect(html).toContain('aria-label="Asset Explorer"');
    expect(html).toContain('aria-current="page"');
    expect(html).toContain('aria-label="Open workspace navigation"');
    expect(html).toContain('aria-controls="responsive-nav-drawer"');
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain("Assets");
    expect(html).toContain("Video");
  });
});