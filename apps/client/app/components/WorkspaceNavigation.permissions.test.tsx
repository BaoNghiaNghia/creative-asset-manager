import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { WorkspaceNavigation, roleBasedNavbarModules, type WorkspaceRoute } from "./WorkspaceNavigation";
import { POD_SECTIONS, podHref } from "../pod-production/navigation";
import { workspaceRouteForApplicationRoute, requiredPermissionForApplicationRoute } from "../AppRoute";

describe("WorkspaceNavigation permissions", () => {
  it.each<WorkspaceRoute>(["assets", "inventory", "operations", "branding-dna", "realistic-review-ugc", "tiktokshop", "etsy-spy", "amazon-spy", "pod-production", "queue", "generation", "review-board", "access"])("opens every authorized group by default with %s active", (active) => {
    const markup = renderToStaticMarkup(<WorkspaceNavigation active={active}
      permissions={["ai_operations.read", "realistic_review_ugc.read", "etsy_spy.read", "pod_production.read", "inventory.read", "public_review.read", "tenant_members.read"]}
      navigationModules={null}
      showReviewBoard={true} />);
    expect(markup.match(/aria-expanded="true"/g)).toHaveLength(7);
    expect(markup).not.toContain('aria-expanded="false"');
    for (const section of POD_SECTIONS) expect(markup).toContain('href="' + podHref(section.id) + '"');
    expect(markup).toContain('id="workspace-ai-operations-submenu"');
    expect(markup).toContain('id="workspace-rrugc-submenu"');
    expect(markup).toContain('id="workspace-tiktokshop-submenu"');
    expect(markup).toContain("Pipeline overview");
    expect(markup).toContain("GatorHats Products");
    expect(markup).toContain("Scout &amp; UGC");
    if (active === "etsy-spy") expect(markup).toMatch(/href="\/etsy-spy"[^>]*aria-current="page"/);
    if (active === "amazon-spy") expect(markup).toMatch(/href="\/amazon-spy"[^>]*aria-current="page"/);
  });

  it("does not expand groups that are excluded by module grants", () => {
    const markup = renderToStaticMarkup(<WorkspaceNavigation active="etsy-spy"
      permissions={["ai_operations.read", "realistic_review_ugc.read", "etsy_spy.read", "pod_production.read"]}
      navigationModules={["etsy-spy"]} showReviewBoard={false} />);
    expect(markup).not.toContain('aria-expanded="true"');
    expect(markup).not.toContain("workspace-ai-operations-submenu");
    expect(markup).not.toContain("workspace-rrugc-submenu");
    expect(markup).not.toContain("workspace-tiktokshop-submenu");
    expect(markup).not.toContain("POD Production");
  });
  it("derives Viewer checkbox defaults from the same legacy navbar visibility", () => {
    const viewerPermissions = [
      "assets.read", "assets.upload", "assets.delete", "search.read",
      "public_review.read", "public_review.resolve", "realistic_review_ugc.read",
      "realistic_review_ugc.run", "realistic_review_ugc.configure",
    ];
    expect(roleBasedNavbarModules(viewerPermissions)).toEqual([
      "assets", "realistic-review-ugc", "tiktokshop", "generation", "review-board",
    ]);
    const html = renderToStaticMarkup(
      <WorkspaceNavigation active="assets" permissions={viewerPermissions}
        showOperations={false} showReviewBoard={true} />,
    );
    expect(html).toContain("Asset Explorer");
    expect(html).toContain(">GatorHats</span>");
    expect(html).toContain("Video Generation");
    expect(html).toContain("Review Board");
    expect(roleBasedNavbarModules(["inventory.read"])).toEqual([
      "assets", "inventory", "generation",
    ]);
  });
  it("maps Inventory to its own sidebar route with inventory.read permission", () => {
    expect(workspaceRouteForApplicationRoute("inventory")).toBe("inventory");
    expect(requiredPermissionForApplicationRoute("inventory")).toBe("inventory.read");
  });

  it("shows only the Inventory overview entry, without obsolete technical subpages", () => {
    const markup = renderToStaticMarkup(<WorkspaceNavigation active="inventory" permissions={["inventory.read"]} showOperations={false} showReviewBoard={false} />);
    expect(markup).toContain('href="/inventory"');
    expect(markup).not.toContain('workspace-inventory-submenu');
    expect(markup).not.toContain('Expand Inventory navigation');
    expect(markup).not.toContain('Collapse Inventory navigation');
    for (const path of ["pipeline", "knowledge", "materials", "prompts", "settings"]) {
      expect(markup).not.toContain(`href="/inventory/${path}"`);
    }
    const denied = renderToStaticMarkup(<WorkspaceNavigation active="assets" permissions={[]} showOperations={false} showReviewBoard={false} />);
    expect(denied).not.toContain('href="/inventory"');
  });

  it("scopes identical shared permission keys to the explicitly granted navbar", () => {
    const branding = renderToStaticMarkup(
      <WorkspaceNavigation active="branding-dna"
        permissions={["ai_operations.read", "ai_provider.configure"]}
        navigationModules={["branding-dna"]} showOperations showReviewBoard={false} />,
    );
    expect(branding).toContain('href="/branding-dna"');
    expect(branding).not.toContain('href="/ai-operations"');
    expect(branding).not.toContain('href="/job-queue"');
    expect(branding).not.toContain('href="/inventory"');
    const jobs = renderToStaticMarkup(
      <WorkspaceNavigation active="queue" permissions={["ai_operations.read", "ai_jobs.retry"]}
        navigationModules={["queue"]} showOperations showReviewBoard={false} />,
    );
    expect(jobs).toContain('href="/job-queue"');
    expect(jobs).not.toContain('href="/ai-operations"');
    expect(jobs).not.toContain('href="/branding-dna"');
  });

  it("keeps TikTokShop and GatorHats independent for explicitly scoped accounts", () => {
    const shared = ["realistic_review_ugc.read", "realistic_review_ugc.run"];
    const tiktok = renderToStaticMarkup(<WorkspaceNavigation active="tiktokshop"
      permissions={shared} navigationModules={["tiktokshop"]}
      showOperations={false} showReviewBoard={false} />);
    expect(tiktok).toContain('href="/tiktokshop/scout-ugc"');
    expect(tiktok).not.toContain('href="/realistic-review-ugc');
    const gatorhats = renderToStaticMarkup(<WorkspaceNavigation active="realistic-review-ugc"
      permissions={shared} navigationModules={["realistic-review-ugc"]}
      showOperations={false} showReviewBoard={false} />);
    expect(gatorhats).toContain('href="/realistic-review-ugc');
    expect(gatorhats).not.toContain('href="/tiktokshop/scout-ugc"');
  });

  it("Etsy Spy is separately granted and does not inherit TikTokShop/UGC rights", () => {
    const denied = renderToStaticMarkup(<WorkspaceNavigation active="assets"
      permissions={["realistic_review_ugc.read"]} navigationModules={["tiktokshop"]}
      showOperations={false} showReviewBoard={false} />);
    expect(denied).not.toContain('href="/etsy-spy"');
    const allowed = renderToStaticMarkup(<WorkspaceNavigation active="etsy-spy"
      permissions={["etsy_spy.read"]} navigationModules={["etsy-spy"]}
      showOperations={false} showReviewBoard={false} />);
    expect(allowed).toContain('href="/etsy-spy"');
    expect(allowed).not.toContain('href="/tiktokshop/scout-ugc"');
    const missingGrant = renderToStaticMarkup(<WorkspaceNavigation active="assets"
      permissions={["etsy_spy.read"]} navigationModules={["tiktokshop"]}
      showOperations={false} showReviewBoard={false} />);
    expect(missingGrant).not.toContain('href="/etsy-spy"');
    expect(roleBasedNavbarModules(["etsy_spy.read"])).toContain("etsy-spy");
    expect(roleBasedNavbarModules(["etsy_spy.read"])).toContain("amazon-spy");
    const amazonOnly = renderToStaticMarkup(<WorkspaceNavigation active="amazon-spy"
      permissions={["etsy_spy.read"]} navigationModules={["amazon-spy"]}
      showOperations={false} showReviewBoard={false} />);
    expect(amazonOnly).toContain('href="/amazon-spy"');
    expect(amazonOnly).not.toContain('href="/etsy-spy"');
    expect(allowed).not.toContain('href="/amazon-spy"');
  });

  it("shows Viewer review workflows while hiding admin destinations", () => {
    const markup = renderToStaticMarkup(
      <WorkspaceNavigation
        active="assets"
        showOperations={false}
        showReviewBoard
        permissions={[
          "assets.read",
          "assets.upload",
          "assets.delete",
          "search.read",
          "public_review.read",
          "public_review.resolve",
          "realistic_review_ugc.read",
          "realistic_review_ugc.run",
          "realistic_review_ugc.configure",
        ]}
      />,
    );

    expect(markup).toContain("Asset Explorer");
    expect(markup).toContain("Video Generation");
    expect(markup).toContain(">GatorHats</span>");
    expect(markup).toContain("Review Board");
    expect(markup).not.toContain("AI Operations");
    expect(markup).not.toContain("Branding DNA");
    expect(markup).not.toContain("Job Queue");
    expect(markup).not.toContain("Access Management");
  });

  it("places Inventory directly after Asset Explorer and keeps its permission independent from AI Operations", () => {
    const markup = renderToStaticMarkup(
      <WorkspaceNavigation active="inventory" showOperations={false} showReviewBoard={false}
        permissions={["inventory.read"]} />
    );
    expect(markup).toContain('href="/inventory"');
    expect(markup.indexOf(">Asset Explorer</span>")).toBeLessThan(markup.indexOf(">Inventory</span>"));
    expect(markup).not.toContain("AI Operations");
    expect(markup).toContain('aria-current="page"');
    const denied = renderToStaticMarkup(
      <WorkspaceNavigation active="assets" permissions={["ai_operations.read"]} showReviewBoard={false} />
    );
    expect(denied).not.toContain('href="/inventory"');
  });

  it("shows privileged destinations when permissions allow them", () => {
    const markup = renderToStaticMarkup(
      <WorkspaceNavigation
        active="assets"
        showOperations
        showReviewBoard={false}
        permissions={["ai_operations.read", "realistic_review_ugc.read", "tenant_members.read"]}
      />,
    );

    expect(markup).toContain("AI Operations");
    expect(markup).toContain("Branding DNA");
    expect(markup).toContain("Job Queue");
    expect(markup).toContain(">GatorHats</span>");
    expect(markup).toContain("Access Management");
  });

  it("places GatorHats Products and Reviews within the Shopify Assets tree", () => {
    const markup = renderToStaticMarkup(
      <WorkspaceNavigation
        active="realistic-review-ugc"
        rrugcStage="stage4"
        showOperations={false}
        showReviewBoard={false}
        permissions={["realistic_review_ugc.read"]}
      />,
    );
    expect(markup).toContain('id="workspace-rrugc-submenu"');
    expect(markup).toContain(">GatorHats</span>");
    expect(markup).not.toContain("Realistic Review UGC");
    expect(markup).toContain('aria-label="Collapse GatorHats navigation"');
    expect(markup).toContain('id="workspace-shopify-submenu"');
    expect(markup).toContain('aria-label="Collapse Shopify Assets navigation"');
    expect(markup).toContain('id="workspace-nowzent-submenu"');
    expect(markup).toContain('id="workspace-embroly-submenu"');
    expect(markup.match(/aria-disabled="true"/g)).toHaveLength(2);
    expect(markup.indexOf(">nowzent</span>")).toBeLessThan(markup.indexOf(">GatorHats</span>"));
    expect(markup.indexOf(">GatorHats</span>")).toBeLessThan(markup.indexOf(">Embroly</span>"));
    expect(markup).toContain('data-rrugc-workflow="products"');
    expect(markup).toContain('data-rrugc-workflow="reviews"');
    expect(markup).toContain('/realistic-review-ugc?workflow=reviews&amp;stage=reviews-stage1');
    expect(markup).toMatch(/aria-current="location"[^>]*data-rrugc-workflow="reviews"/);
    expect(markup).not.toContain("GatorHats workflows");
  });

  it("does not expose GatorHats links to users without RRUGC permission", () => {
    const markup = renderToStaticMarkup(
      <WorkspaceNavigation active="assets" showOperations={false} showReviewBoard={false} permissions={[]} />,
    );
    expect(markup).not.toContain("workspace-shopify-submenu");
    expect(markup).not.toContain("GatorHats Products");
    expect(markup).not.toContain("GatorHats Reviews");
  });

  it("renders the redesigned AI Operations submenu icon system and vector expander", () => {
    const markup = renderToStaticMarkup(
      <WorkspaceNavigation
        active="operations"
        aiOperationsTab="processing"
        showOperations
        showReviewBoard={false}
        permissions={["ai_operations.read", "realistic_review_ugc.read", "tenant_members.read"]}
      />,
    );

    expect(markup).toContain('class="workspace-nav-expander-icon"');
    expect(markup).toContain("Pipeline overview");
    expect(markup).toContain("Configuration");
    expect((markup.match(/workspace-nav-submenu-icon/g) || []).length).toBeGreaterThan(0);
    expect(markup).toContain('aria-current="location"');
  });
});