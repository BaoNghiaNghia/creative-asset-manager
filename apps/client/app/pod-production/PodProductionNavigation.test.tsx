import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { WorkspaceNavigation, roleBasedNavbarModules } from "../components/WorkspaceNavigation";
import { availableMobileDestinations } from "../components/ResponsiveWorkspaceNav";
import { requiredPermissionForApplicationRoute, routeForPath, usesDesktopWorkspaceSidebar, workspaceRouteForApplicationRoute } from "../AppRoute";
import { isWorkspaceRouteAuthorized } from "../routePermissionGate";
import { POD_SECTIONS, podHref, podSectionForPath } from "./navigation";

describe("POD Production integration",()=>{
  it("shows all nine sections after Tiktok Spy and before Job Queue for granted users",()=>{
    const permissions=["pod_production.read","pod_production.run","etsy_spy.read","ai_operations.read"];
    const html=renderToStaticMarkup(<WorkspaceNavigation active="pod-production" permissions={permissions} showReviewBoard={false}/>);
    expect(html.indexOf(">Tiktok Spy</span>")).toBeLessThan(html.indexOf(">POD Production</span>"));
    expect(html.indexOf(">POD Production</span>")).toBeLessThan(html.indexOf(">Job Queue</span>"));
    for(const s of POD_SECTIONS)expect(html).toContain('href="'+podHref(s.id)+'"');
  });
  it("does not grant access through Etsy Spy or unscoped identity",()=>{
    const html=renderToStaticMarkup(<WorkspaceNavigation active="assets" permissions={["etsy_spy.read"]} showReviewBoard={false}/>);
    expect(html).not.toContain("POD Production");
    expect(renderToStaticMarkup(<WorkspaceNavigation active="assets" showReviewBoard={false}/>)).not.toContain("POD Production");
    const scoped=renderToStaticMarkup(<WorkspaceNavigation active="assets" permissions={["pod_production.read","etsy_spy.read"]} navigationModules={["etsy-spy"]} showReviewBoard={false}/>);
    expect(scoped).not.toContain("POD Production");
    expect(roleBasedNavbarModules(["pod_production.read"])).toContain("pod-production");
    expect(availableMobileDestinations(["pod_production.read"]).some(x=>x.id==="pod-production")).toBe(true);
    expect(availableMobileDestinations(["etsy_spy.read"]).some(x=>x.id==="pod-production")).toBe(false);
    expect(isWorkspaceRouteAuthorized({permissions:["pod_production.read"],navigation_modules:["etsy-spy"]},"pod_production.read","pod-production")).toBe(false);
  });
  it("maps every production route and rejects unknown tool names",()=>{
    for(const s of POD_SECTIONS){expect(routeForPath(podHref(s.id))).toBe("pod-production");expect(podSectionForPath(podHref(s.id))).toBe(s.id);}
    expect(podSectionForPath("/pod-production")).toBe("orders");
    expect(podSectionForPath("/pod-production/unknown")).toBeNull();
    expect(routeForPath("/pod-production-other")).toBe("explorer");
    expect(requiredPermissionForApplicationRoute("pod-production")).toBe("pod_production.read");
    expect(workspaceRouteForApplicationRoute("pod-production")).toBe("pod-production");
    expect(usesDesktopWorkspaceSidebar("pod-production")).toBe(true);
  });
});
