import { useEffect, useRef, useState } from "react";
import { fetchAccessIdentity } from "../../features/access_management";
import { BrandIcon } from "./Icons";
import { ShopifyNavigation } from "./ShopifyNavigation";
import { PodProductionNavigation } from "../pod-production/PodProductionNavigation";
import { WorkspaceNavigation, WorkspaceNavigationIcon, mayViewReviewBoard, type WorkspaceRoute } from "./WorkspaceNavigation";
import { currentRrugcStage, rrugcWorkflowHref, workflowGroupForStage, RRUGC_WORKFLOW_GROUPS } from "../realistic-review-ugc/workflowRouting";

type MobileDestination = { id: WorkspaceRoute; href: string; title: string; shortTitle: string };

const ALL_MOBILE_DESTINATIONS: readonly MobileDestination[] = [
  { id: "assets", href: "/", title: "Asset Explorer", shortTitle: "Assets" },
  { id: "inventory", href: "/inventory", title: "Inventory", shortTitle: "Inventory" },
  { id: "operations", href: "/ai-operations", title: "AI Operations", shortTitle: "AI Ops" },
  { id: "realistic-review-ugc", href: "/realistic-review-ugc", title: "Shopify Assets", shortTitle: "Shopify Assets" },
  { id: "tiktokshop", href: "/tiktokshop/scout-ugc", title: "Tiktokshop · Scout & UGC", shortTitle: "TikTok" },
  { id: "etsy-spy", href: "/etsy-spy", title: "Etsy Spy", shortTitle: "Etsy" },
  { id: "amazon-spy", href: "/amazon-spy", title: "Amazon Spy", shortTitle: "Amazon" },
  { id: "pod-production", href: "/pod-production/orders", title: "POD Production", shortTitle: "POD" },
  { id: "branding-dna", href: "/branding-dna", title: "Branding DNA", shortTitle: "Brand" },
  { id: "review-board", href: "/review-board", title: "Review Board", shortTitle: "Reviews" },
  { id: "generation", href: "/video-generation", title: "Video Generation", shortTitle: "Video" },
  { id: "queue", href: "/job-queue", title: "Job Queue", shortTitle: "Queue" },
  { id: "access", href: "/settings/access", title: "Access Management", shortTitle: "Access" },
];

/** Navigation on phones uses the same permission model as the desktop sidebar. */
export function availableMobileDestinations(permissions: readonly string[], navigationModules: readonly string[] | null = null): readonly MobileDestination[] {
  return ALL_MOBILE_DESTINATIONS.filter(item => {
    if (navigationModules !== null && !navigationModules.includes(item.id)) return false;
    if (item.id === "operations" || item.id === "queue" || item.id === "branding-dna") return permissions.includes("ai_operations.read");
    if (item.id === "inventory") return permissions.includes("inventory.read");
    if (item.id === "realistic-review-ugc") return permissions.includes("realistic_review_ugc.read");
    if (item.id === "tiktokshop") return permissions.includes("realistic_review_ugc.read");
    if (item.id === "etsy-spy" || item.id === "amazon-spy") return permissions.includes("etsy_spy.read");
    if (item.id === "pod-production") return permissions.includes("pod_production.read");
    if (item.id === "review-board") return mayViewReviewBoard(permissions);
    if (item.id === "access") return permissions.includes("tenant_members.read");
    return true;
  });
}

export function splitMobileDestinations(destinations: readonly MobileDestination[]) {
  // Keep the four most-used destinations stable as permissions load and routes change.
  return { tabs: destinations.slice(0, 4), more: destinations.slice(4) };
}

export function ResponsiveWorkspaceNav({ active }: { active: WorkspaceRoute }) {
  const [permissions, setPermissions] = useState<readonly string[]>([]);
  const [navigationModules, setNavigationModules] = useState<readonly string[] | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const [navDrawerOpen, setNavDrawerOpen] = useState(false);
  const navTrigger = useRef<HTMLButtonElement>(null);
  const navDrawer = useRef<HTMLElement>(null);
  const [ugcOpen, setUgcOpen] = useState(false);
  const ugcButton = useRef<HTMLButtonElement>(null);
  const moreButton = useRef<HTMLButtonElement>(null);
  const morePanel = useRef<HTMLElement>(null);
  const firstMoreLink = useRef<HTMLAnchorElement>(null);
  const firstUgcLink = useRef<HTMLAnchorElement>(null);

  useEffect(() => {
    let alive = true;
    fetchAccessIdentity()
      .then(identity => { if (alive) { setPermissions(identity.permissions); setNavigationModules(identity.navigation_modules ?? null); } })
      .catch(() => { if (alive) { setPermissions([]); setNavigationModules([]); } });
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    if (!moreOpen) return;
    firstMoreLink.current?.focus();
    const previousOverflow = document.body.style.overflowY;
    document.body.style.overflowY = "hidden";
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMoreOpen(false);
        moreButton.current?.focus();
        return;
      }
      if (event.key !== "Tab" || !morePanel.current) return;
      const focusable = Array.from(morePanel.current.querySelectorAll<HTMLElement>('a[href], button:not([disabled])'));
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflowY = previousOverflow;
    };
  }, [moreOpen]);

  useEffect(() => {
    if (!ugcOpen) return;
    firstUgcLink.current?.focus();
    const previousOverflow = document.body.style.overflowY;
    document.body.style.overflowY = "hidden";
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setUgcOpen(false);
        ugcButton.current?.focus();
      } else if (event.key === "Tab") {
        const dialog = document.getElementById("mobile-rrugc-workflow-dialog");
        if (!dialog) return;
        const focusable = Array.from(dialog.querySelectorAll<HTMLElement>('a[href], button:not([disabled])'));
        if (!focusable.length) return;
        if (event.shiftKey && document.activeElement === focusable[0]) {
          event.preventDefault();
          focusable[focusable.length - 1].focus();
        } else if (!event.shiftKey && document.activeElement === focusable[focusable.length - 1]) {
          event.preventDefault();
          focusable[0].focus();
        }
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflowY = previousOverflow;
    };
  }, [ugcOpen]);

  useEffect(() => {
    if (!navDrawerOpen) return;
    const previous = document.body.style.overflowY;
    document.body.style.overflowY = "hidden";
    navDrawer.current?.querySelector<HTMLElement>('a[href], button:not([disabled])')?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setNavDrawerOpen(false);
        navTrigger.current?.focus();
      }
      if (event.key !== "Tab" || !navDrawer.current) return;
      const focusable = Array.from(navDrawer.current.querySelectorAll<HTMLElement>('a[href], button:not([disabled])'));
      if (!focusable.length) return;
      if (event.shiftKey && document.activeElement === focusable[0]) {
        event.preventDefault();
        focusable[focusable.length - 1].focus();
      } else if (!event.shiftKey && document.activeElement === focusable[focusable.length - 1]) {
        event.preventDefault();
        focusable[0].focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflowY = previous;
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [navDrawerOpen]);

  const destinations = availableMobileDestinations(permissions, navigationModules);
  const { tabs, more } = splitMobileDestinations(destinations);
  const selectedInMore = more.some(item => item.id === active);
  const activeUgcGroup = workflowGroupForStage(currentRrugcStage());

  return <>
    <div className="responsive-workspace-nav">
      <a className="responsive-workspace-brand" href="/" aria-label="Creative Asset Manager">
        <span><BrandIcon /></span>
        <strong>Creative Asset Manager</strong>
      </a>
      <button ref={navTrigger} type="button" className="responsive-nav-drawer-trigger"
        aria-label="Open workspace navigation" aria-haspopup="dialog"
        aria-controls="responsive-nav-drawer" aria-expanded={navDrawerOpen}
        onClick={() => { setMoreOpen(false); setUgcOpen(false); setNavDrawerOpen(true); }}>
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
        <span>Menu</span>
      </button>
      <nav className="mobile-workspace-tabs" aria-label="Mobile workspace navigation">
        {tabs.map(item => item.id === "realistic-review-ugc" ? <button
          key={item.id}
          type="button"
          ref={ugcButton}
          className={"mobile-workspace-tab" + (active === item.id || ugcOpen ? " active" : "")}
          aria-label="Choose Shopify Assets shop and module"
          aria-haspopup="dialog"
          aria-expanded={ugcOpen}
          aria-controls="mobile-rrugc-workflow-dialog"
          onClick={() => { setMoreOpen(false); setUgcOpen(value => !value); }}
        >
          <WorkspaceNavigationIcon name={item.id} />
          <span>{item.shortTitle}</span>
        </button> : <a
          key={item.id}
          href={item.href}
          className={"mobile-workspace-tab" + (active === item.id ? " active" : "")}
          aria-current={active === item.id ? "page" : undefined}
          aria-label={item.title}
          title={item.title}
        >
          <WorkspaceNavigationIcon name={item.id} />
          <span>{item.shortTitle}</span>
        </a>)}
        {more.length > 0 && <button
          ref={moreButton}
          type="button"
          className={"mobile-workspace-tab mobile-workspace-more" + (selectedInMore || moreOpen ? " active" : "")}
          aria-haspopup="dialog"
          aria-expanded={moreOpen}
          aria-controls="mobile-workspace-more-dialog"
          aria-label="More workspaces"
          onClick={() => { setUgcOpen(false); setMoreOpen(value => !value); }}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" />
          </svg>
          <span>More</span>
        </button>}
      </nav>
    </div>
    {navDrawerOpen && <div className="responsive-nav-drawer-layer">
      <button type="button" className="responsive-nav-drawer-scrim" aria-label="Close workspace navigation"
        onClick={() => { setNavDrawerOpen(false); navTrigger.current?.focus(); }} />
      <section ref={navDrawer} className="responsive-nav-drawer-panel" id="responsive-nav-drawer"
        role="dialog" aria-modal="true" aria-label="Workspace navigation">
        <header className="responsive-nav-drawer-heading">
          <div><strong>Operations Console</strong><small>Creative Assets Platform</small></div>
          <button type="button" aria-label="Close workspace navigation"
            onClick={() => { setNavDrawerOpen(false); navTrigger.current?.focus(); }}>
            <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2"><path d="M18 6 6 18M6 6l12 12"/></svg>
          </button>
        </header>
        <WorkspaceNavigation active={active}
          showOperations={permissions.includes("ai_operations.read")}
          showReviewBoard={mayViewReviewBoard(permissions)}
          permissions={permissions} navigationModules={navigationModules} />
      </section>
    </div>}
    {active === "realistic-review-ugc" && <nav className="tablet-rrugc-workflow-nav" aria-label="GatorHats sections">
      {RRUGC_WORKFLOW_GROUPS.map(group => <a
        key={group.id} href={rrugcWorkflowHref(group.id)}
        className={activeUgcGroup === group.id ? "active" : undefined}
        aria-current={activeUgcGroup === group.id ? "location" : undefined}
      >{group.title}</a>)}
    </nav>}
    {ugcOpen && <div className="mobile-workspace-more-layer">
      <button className="mobile-workspace-more-scrim" type="button" aria-label="Close Shopify Assets menu" onClick={() => {setUgcOpen(false);ugcButton.current?.focus();}} />
      <section id="mobile-rrugc-workflow-dialog" className="mobile-workspace-more-panel" role="dialog" aria-modal="true" aria-label="Shopify Assets workspaces">
        <header className="mobile-workspace-more-heading">
          <div><strong>Shopify Assets</strong><small>Choose a shop and module</small></div>
          <button type="button" aria-label="Close Shopify Assets menu" onClick={() => {setUgcOpen(false);ugcButton.current?.focus();}}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12" /></svg>
          </button>
        </header>
        <div className="workspace-navigation mobile-shopify-tree">
          <ShopifyNavigation idPrefix="mobile-shopify" firstLinkRef={firstUgcLink} selected={active === "realistic-review-ugc" ? activeUgcGroup : undefined} />
        </div>
      </section>
    </div>}
    {moreOpen && more.length > 0 && <div className="mobile-workspace-more-layer">
      <button className="mobile-workspace-more-scrim" type="button" onClick={() => setMoreOpen(false)} aria-label="Close workspace menu" />
      <section ref={morePanel} id="mobile-workspace-more-dialog" className="mobile-workspace-more-panel" role="dialog" aria-modal="true" aria-label="More workspaces">
        <header className="mobile-workspace-more-heading">
          <div>
            <strong>Workspaces</strong>
            <small>Switch to another area</small>
          </div>
          <button type="button" aria-label="Close workspace menu" onClick={() => { setMoreOpen(false); moreButton.current?.focus(); }}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12" /></svg>
          </button>
        </header>
        <div className="mobile-workspace-more-items">
          {more.map((item, index) => item.id === "realistic-review-ugc" ? <div key={item.id} className="workspace-navigation mobile-shopify-tree">
            <ShopifyNavigation idPrefix="more-shopify" firstLinkRef={index === 0 ? firstMoreLink : undefined} selected={active === item.id ? activeUgcGroup : undefined} />
          </div> : item.id === "pod-production" ? <div key={item.id} className="workspace-navigation mobile-shopify-tree"><PodProductionNavigation active={active === item.id} idPrefix="more-pod" firstLinkRef={index === 0 ? firstMoreLink : undefined} /></div> : <a
            key={item.id}
            ref={index === 0 ? firstMoreLink : undefined}
            href={item.href}
            className={active === item.id ? "active" : undefined}
            aria-current={active === item.id ? "page" : undefined}
          >
            <WorkspaceNavigationIcon name={item.id} />
            <span>{item.title}</span>
            <svg className="mobile-workspace-more-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="m9 18 6-6-6-6" /></svg>
          </a>)}
        </div>
      </section>
    </div>}
  </>;
}