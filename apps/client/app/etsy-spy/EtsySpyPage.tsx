import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { WorkspacePageHeader } from "../components/WorkspacePageHeader";
import { fetchAccessIdentity } from "../../features/access_management";
import {
  spyFetch, readableTime, garmentQuerySuffix, updatePickedListingGarments, advancePickedGarmentBundle,
  type SpyTab, type Page, type Summary, type ExtractionOverview, type ImageAgentStatus, type Listing, type ReviewAssessment,
  type Keyword, type SpyLog, type AgentStatus, type GarmentCode,
  type ObservedDaysSummary, type ObservedDayBucket, type DayGroupsSummary, type MarketplaceScope,
} from "./api";
import "./EtsySpyPage.css";
import "../styles/cam-evo-tokens.css";
import "./EtsySpyEvo.css";
import "./EtsySpyHeader.css";
import { KeywordTreeView } from "./KeywordTreeView";
import { DesignCell } from "./DesignCell";
import { ImageProgress } from "./ImageProgress";
import {
  PickedGarmentCells, GarmentToolbar, allGarments, pickedPage, garmentSets,
  type GarmentMode, type PickedSetRow,
} from "./PickedGarments";
import { MuseMonitor } from "./MuseMonitor";
import { ScoutMonitor } from "./ScoutMonitor";
import { EtsySpyQuickInspect } from "./EtsySpyWorkspaceV2";
import { EtsyDeferredImage } from "./EtsyDeferredImage";
import { EtsyNoResultsArtwork } from "./EtsyNoResultsArtwork";
import { OccasionIcon } from "./OccasionIcon";
import "./EtsySpyImages.css";
import "./EtsySpyDayCarousel.css";
import "./EtsySpySort.css";
import "./EtsySpyReviewAudit.css";
import "./EtsySpyWorkspaceV2.css";
import "./EtsySpyCommandBar.css";
import "./EtsySpyEtsyBadges.css";
import { TrademarkSignal } from "./TrademarkSignal";
import "./EtsySpyQuickInspect.css";
import "./EtsySpyDesktopFit.css";
import "./EtsySpyDemandMetrics.css";
import { ObservedAge, ObservedClock } from "./ObservedAge";
import "./EtsySpyDesignPlacementCard.css";
import "./EtsySpyViewportFit.css";
import { pickedBackoff, pickedPollInterval, reconcilePickedPage } from "./pickedPageReconciliation";
import { canQueueTikTokDraft } from "./TikTokListingCell";
import { SmsListingIdeasStatus } from "./SmsListingIdeasStatus";
import "./EtsySpyOccasionBadges.css";
import "./EtsySpyTableLayout.css";
import { EtsyProductTableSkeleton } from "./EtsyProductTableSkeleton";
import { GarmentPickModal } from "./GarmentPickModal";
import { GarmentBundleBar, resolveActiveGarment, resolveTargetGarments } from "./GarmentBundleBar";

// Keep the service workflows and handlers intact, but hide these four admin panels
// from Etsy Spy. Actions remain available through the rest of CAM and APIs.
const SHOW_ETSY_OPERATIONS_PANELS = false;

type VisibleSpyTab = Exclude<SpyTab, "trademarks">;
const TABS: { id: VisibleSpyTab; title: string; subtitle: string }[] = [
  { id: "products", title: "Products", subtitle: "Eligible Etsy listings" },
  { id: "keywords", title: "Keyword Tree", subtitle: "Discovery branches" },
  { id: "logs", title: "System Logs", subtitle: "Agent diagnostics" },
];
// Products is the default navigation surface; TM-only UI and deep links are disabled.
const SORTS: Record<VisibleSpyTab, readonly { id: string; text: string }[]> = {
  products: [
    { id: "pageTitle", text: "Product / Etsy" }, { id: "keywordSms", text: "Keyword SMS" },
    { id: "occasion", text: "Occasion" },
    { id: "badge", text: "Etsy Badge" },
    { id: "metrics", text: "Demand" }, { id: "observedAt", text: "Observed" },
    { id: "listingIdeas", text: "Listing Ideas" },
  ],
  keywords: [
    { id: "keyword", text: "Keyword" }, { id: "depth", text: "Depth" },
    { id: "priority", text: "Priority" }, { id: "status", text: "Status" },
    { id: "matchedCount", text: "Listings" },
  ],
  logs: [
    { id: "at", text: "Time (GMT+7)" }, { id: "level", text: "Level" },
    { id: "source", text: "Source" }, { id: "phase", text: "Phase" },
    { id: "keyword", text: "Keyword" },
  ],
};
const DEMAND_METRICS = [
  { id: "bought24h", label: "Bought", period: "24h" },
  { id: "views24h", label: "Views", period: "24h" },
  { id: "inCarts", label: "Carts", period: "" },
] as const;

const MEDIA_SORTS = [
  { id: "listingImage", label: "Tất cả" },
  { id: "listingImageMuse", label: "MUSE" },
  { id: "listingImageExtension", label: "EXT" },
  { id: "listingImageRecent", label: "Mới lưu" },
] as const;
const isMediaSort = (sort: string) => MEDIA_SORTS.some(item => item.id === sort);

type TikTokListingOverview = {
  enabled: boolean; auto_on_pick: boolean; draft_only: true;
  ytrends_enabled?: boolean;
  keyword_source: string; counts: Record<string, number>;
};
const LISTING_IDEA_VIEWS = [
  {id: "active", label: "Chưa + Đã có"},
  {id: "unlisted", label: "Chưa listing"},
  {id: "listed", label: "Đã có Idea"},
  {id: "discarded", label: "Discard / Deleted"},
  {id: "all", label: "Tất cả"},
] as const;
type ListingIdeaView = typeof LISTING_IDEA_VIEWS[number]["id"];
function parseListingIdeaView(value: string | null): ListingIdeaView {
  return LISTING_IDEA_VIEWS.find(item => item.id === value)?.id ?? "active";
}
function ListingIdeasFilter({value, onChange, compact = false}: {
  value: ListingIdeaView; onChange: (value: ListingIdeaView) => void; compact?: boolean;
}) {
  const label = LISTING_IDEA_VIEWS.find(item => item.id === value)?.label;
  const title = "Lọc Listing Ideas: " + label;
  const select = <select className="etsy-listing-idea-filter" aria-label="Lọc Listing Ideas"
    title={title}
    value={value} onChange={event => onChange(parseListingIdeaView(event.target.value))}>
    {LISTING_IDEA_VIEWS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
  </select>;
  if (!compact) return select;
  // Keep the actual native select focusable and clickable. The visual icon
  // replaces its text field, so the sticky table header stays one line.
  return <span className={"etsy-listing-idea-filter-icon" + (value !== "all" ? " active" : "")}
    title={title}>
    <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 5h18l-7 8v5l-4 2v-7L3 5Z" />
    </svg>
    {select}
  </span>;
}

function parseMarketplaceScope(value: string | null): MarketplaceScope {
  return value === "etsy" || value === "amazon" ? value : "all";
}

type Options = {
  tab: VisibleSpyTab; page: number; pageSize: number; q: string;
  marketplace: MarketplaceScope;
  pickState: "eligible" | "picked" | "later";
  listingIdeas: ListingIdeaView;
  blacklistView: boolean; winKeywordsView: boolean; galleryMode?: boolean;
  observedDay: string; group: string; tm: string;
  sessionId: string; source: string; badge: string;
  status: string; level: string; phase: string; sort: string; dir: "asc" | "desc";
};
export function titleKeywordFallback(title: string | null | undefined): string {
  const first = String(title || "").normalize("NFKC").split(/[,|;]/, 1)[0]
    .replace(/[\u0000-\u001f\u007f]/g, " ").trim().replace(/\s+/g, " ")
    .replace(/^["'“”‘’\s]+|["'“”‘’\s]+$/g, "").trim();
  const bounded = first.length <= 150 ? first : first.slice(0, 150).replace(/\s+\S*$/, "").trim();
  return bounded.length >= 3 && /\p{L}/u.test(bounded) &&
    !/^(none|null|undefined|n\/?a)$/i.test(bounded) ? bounded : "";
}

export function vietnamCalendarDay(moment: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Ho_Chi_Minh", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date(moment.getTime() - 6 * 60 * 60 * 1000));
  const value = (part: string) => parts.find(item => item.type === part)?.value || "00";
  return value("year") + "-" + value("month") + "-" + value("day");
}

export function recentObservedDays(today: string): string[] {
  const start = new Date(today + "T00:00:00Z");
  return Array.from({ length: 28 }, (_, index) => {
    const at = new Date(start);
    at.setUTCDate(start.getUTCDate() - index);
    return at.toISOString().slice(0, 10);
  });
}

const baseOptions: Options = {
  tab: "products", page: 1, pageSize: 200, q: "", marketplace: "all", pickState: "eligible", listingIdeas: "active",
  blacklistView: false, winKeywordsView: false, observedDay: vietnamCalendarDay(), group: "", tm: "",
  sessionId: "", source: "", badge: "", status: "", level: "", phase: "",
  sort: "observedAt", dir: "desc",
};
function fromLocation(): Options {
  if (typeof window === "undefined") return baseOptions;
  const p = new URLSearchParams(window.location.search);
  const legacyAmazonPath = window.location.pathname === "/amazon-spy" || window.location.pathname.startsWith("/amazon-spy/");
  // Old TM/Logs bookmarks safely land on Products; never load TMHunt UI.
  const wasLogsTab = p.get("tab") === "logs" || p.get("tab") === "trademarks";
  const tab = wasLogsTab ? "products" : TABS.find(t => t.id === p.get("tab"))?.id || "products";
  return {
    ...baseOptions, tab,
    galleryMode: tab === "products" && p.get("pick_state") === "picked" && p.get("image_gallery") === "true" && !p.get("panel"),
    marketplace: p.get("marketplace") ? parseMarketplaceScope(p.get("marketplace")) : (legacyAmazonPath ? "amazon" : "all"),
    pickState: p.get("pick_state") === "picked" ? "picked"
      : p.get("pick_state") === "later" ? "later" : "eligible",
    blacklistView: tab === "products" && p.get("panel") === "blacklist",
    winKeywordsView: tab === "products" && p.get("panel") === "win-keywords",
    observedDay: p.get("image_gallery") === "true" || p.get("observed_day") === "all" ? "all"
      : /^\d{4}-\d{2}-\d{2}$/.test(p.get("observed_day") || "")
        ? p.get("observed_day")!
        : p.get("pick_state") === "picked" ? "all" : vietnamCalendarDay(),
    listingIdeas: parseListingIdeaView(p.get("listing_ideas")),
    group: (p.get("group") || "").slice(0,40),
    tm: !wasLogsTab && p.get("tm") === "hide_live" ? "hide_live" : "",
    page: Math.max(1, Math.min(100000, Number(p.get("page")) || 1)),
    pageSize: [200, 400, 1000].includes(Number(p.get("page_size"))) ? Number(p.get("page_size")) : 200,
    q: wasLogsTab ? "" : p.get("q") || "", sessionId: p.get("session_id") || "",
    source: p.get("source") || "", badge: p.get("badge") || "",
    status: p.get("status") || "",
    level: p.get("level") || "", phase: p.get("phase") || "",
    sort: wasLogsTab ? "observedAt" : p.get("sort") || (tab === "products" ? "observedAt" : "updatedAt"),
    dir: p.get("dir") === "asc" ? "asc" : "desc",
  };
}
function queryFor(o: Options): URLSearchParams {
  const query = new URLSearchParams();
  query.set("page", String(o.page));
  query.set("page_size", String(o.pageSize));
  if (o.q.trim()) query.set("q", o.q.trim());
  if (o.tab === "products" && o.pickState !== "eligible" && !o.blacklistView && !o.winKeywordsView)
    query.set("pick_state", o.pickState);
  if (o.tab === "products" && !o.blacklistView && !o.winKeywordsView) {
    const gallery = o.pickState === "picked" && o.galleryMode;
    if (gallery) query.set("image_gallery", "true");
    else if (o.pickState === "picked") query.set("listing_ideas", o.listingIdeas);
    query.set("observed_day", gallery ? "all" : o.observedDay);
    if (!gallery && o.group) query.set("group", o.group);
    if (!gallery && o.tm) query.set("tm", o.tm);
    if (o.marketplace !== "all") query.set("marketplace", o.marketplace);
  }
  if (o.tab === "products" && o.blacklistView) query.set("panel", "blacklist");
  if (o.tab === "products" && o.winKeywordsView) query.set("panel", "win-keywords");
  if (o.sessionId) query.set("session_id", o.sessionId);
  if (o.source) query.set("source", o.source);
  if (o.badge) query.set("badge", o.badge);
  if (o.status) query.set("status", o.status);
  if (o.level) query.set("level", o.level);
  if (o.phase) query.set("phase", o.phase);
  if (o.sort) query.set("sort", o.sort);
  query.set("dir", o.dir);
  return query;
}
function apiQuery(o: Options): URLSearchParams {
  const result = queryFor(o);
  result.delete("panel");
  result.delete("source");
  result.delete("badge");
  result.delete("status");
  result.delete("level");
  result.delete("phase");
  if (o.tab !== "products") result.delete("tm");
  if (o.tab === "products") {
    if (result.get("observed_day") === "all") result.delete("observed_day");
    for (const key of ["source", "badge"] as const) if (o[key]) result.set(key, o[key]);
  } else if (o.tab === "keywords") {
    if (o.status) result.set("status", o.status);
  } else {
    if (o.level) result.set("level", o.level);
    if (o.source) result.set("source", o.source);
    if (o.phase) result.set("phase", o.phase);
  }
  return result;
}
const SUMMARY_ICONS = [
  "M20 12.5 12.5 20a2 2 0 0 1-2.8 0l-6.7-6.7a2 2 0 0 1-.6-1.4V4a2 2 0 0 1 2-2h7.9a2 2 0 0 1 1.4.6l6.3 6.3a2 2 0 0 1 0 2.8ZM7.5 7.5h.01",
  "M4 12.5 9 17l11-11",
  "M12 7v5l3 2M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20",
  "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20M5 5l14 14",
  "m12 2 3.2 6.5 7.2 1-5.2 5.1 1.2 7.3-6.4-3.4L5.6 21l1.2-7.3L1.6 9.6l7.2-1L12 2Z",
  "M15.5 7.5a5 5 0 1 0-1 4.2L21 18v3h-3v-3h-3v-3l-1.7-1.7",
  "m12 2 10 5-10 5L2 7l10-5Zm-10 10 10 5 10-5M2 17l10 5 10-5",
  "M2 3h2l2.5 11h12L21 6H5M9 20h.01M18 20h.01",
  "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 5v5l3 2",
  "M10.3 3.5 1.9 18a2 2 0 0 0 1.7 3h16.8a2 2 0 0 0 1.7-3L13.7 3.5a2 2 0 0 0-3.4 0ZM12 9v4m0 4h.01",
  "M12 9v4m0 4h.01M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20",
] as const;
function safeEtsyImageUrl(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 1600) return null;
  try {
    const parsed = new URL(value.trim());
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || parsed.port) return null;
    if (parsed.hostname === "m.media-amazon.com") {
      return parsed.pathname.startsWith("/images/I/") ? parsed.origin + parsed.pathname : null;
    }
    if (!["i.etsystatic.com", "img.etsystatic.com"].includes(parsed.hostname) ||
        parsed.search || parsed.hash) return null;
    return parsed.href;
  } catch { return null; }
}

function isAmazonListingItem(item: Pick<Listing, "marketplace" | "amazonAsin" | "representativeAsin" | "url">): boolean {
  return item.marketplace === "amazon" || Boolean(item.amazonAsin) || Boolean(item.representativeAsin) ||
    Boolean(item.url && /^https:\/\/(?:www\.)?amazon\.com\//i.test(item.url));
}

function resolveProductExternalUrl(item: Pick<Listing, "marketplace" | "amazonAsin" | "representativeAsin" | "url">, isAmazon: boolean): string | null {
  if (!isAmazon) return item.url;
  if (item.url && /^https:\/\/(?:www\.)?amazon\.com\//i.test(item.url)) return item.url;
  const asin = item.representativeAsin || item.amazonAsin;
  return asin ? "https://www.amazon.com/dp/" + encodeURIComponent(asin) : item.url;
}

// Images do not need to rerender when Scout sync updates keyword, carts, or
// queue status in the same listing. React.memo compares these primitive props.
export const ProductThumbnail = memo(function ProductThumbnail({ thumb, full, url, title,
  listingKey, glyph = "E", canEdit = false, onChanged }: {
  thumb: string | null; full: string | null; url: string | null | undefined; title: string;
  listingKey?: string; glyph?: "E" | "A"; canEdit?: boolean; onChanged?: () => void;
}) {
  const [broken, setBroken] = useState(false);
  const [useFullFallback, setUseFullFallback] = useState(false);
  const [menu, setMenu] = useState<{x: number; y: number} | null>(null);
  const [editing, setEditing] = useState(false);
  const [input, setInput] = useState("");
  const [loaded, setLoaded] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const submitLock = useRef(false);
  const trigger = useRef<HTMLElement | null>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const valid = safeEtsyImageUrl(input.trim());
  useEffect(() => { setBroken(false); setUseFullFallback(false); }, [thumb, full]);
  const activeThumbSrc = useFullFallback && full ? full : (thumb ?? full);
  useEffect(() => { if (menu) menuButton.current?.focus(); }, [menu]);
  useEffect(() => { if (editing) inputRef.current?.focus(); }, [editing]);
  const close = () => {
    if (submitLock.current) return;
    setMenu(null); setEditing(false); trigger.current?.focus();
  };
  useEffect(() => {
    if (!menu && !editing) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitLock.current) {
        setMenu(null); setEditing(false); trigger.current?.focus();
      }
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [menu, editing]);
  const openMenu = (event: React.MouseEvent<HTMLElement>) => {
    if (!canEdit || !listingKey) return;
    event.preventDefault(); event.stopPropagation();
    trigger.current = event.currentTarget;
    setMenu({x: Math.max(8, Math.min(event.clientX, window.innerWidth - 278)),
      y: Math.max(8, Math.min(event.clientY, window.innerHeight - 60))});
  };
  const keyMenu = (event: React.KeyboardEvent<HTMLElement>) => {
    if (!canEdit || !listingKey || !(event.key === "ContextMenu" ||
      (event.shiftKey && event.key === "F10"))) return;
    event.preventDefault();
    trigger.current = event.currentTarget;
    const r = event.currentTarget.getBoundingClientRect();
    setMenu({x: Math.max(8, Math.min(r.left, window.innerWidth - 278)),
      y: Math.max(8, Math.min(r.bottom, window.innerHeight - 60))});
  };
  const startEditing = () => {
    setMenu(null); setInput(""); setLoaded(null); setFailed(null); setError(""); setEditing(true);
  };
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canEdit || !listingKey || !valid || loaded !== valid || submitLock.current) return;
    submitLock.current = true; setSaving(true); setError("");
    try {
      await spyFetch("/listings/" + encodeURIComponent(listingKey) + "/thumbnail/reextract", {
        method: "POST", body: JSON.stringify({image_url: valid}),
      });
      setEditing(false); onChanged?.(); trigger.current?.focus();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Khong the doi thumbnail.");
    } finally { submitLock.current = false; setSaving(false); }
  };
  return <>
    {(!activeThumbSrc || broken) ?
      <span className={"etsy-product-glyph" + (glyph === "A" ? " is-amazon" : "")} tabIndex={canEdit ? 0 : undefined}
        aria-label={canEdit ? "Doi thumbnail" : undefined} aria-hidden={!canEdit}
        onContextMenu={openMenu} onKeyDown={keyMenu}>{glyph}</span> :
      <a className="etsy-product-thumbnail-link" href={full ?? activeThumbSrc ?? url ?? "#"}
        target="_blank" rel="noopener noreferrer"
        onContextMenu={openMenu} onKeyDown={keyMenu}
        title={canEdit ? "View full image (right-click to replace thumbnail)" : (glyph === "A" ? "View full Amazon product image" : "View full Etsy product image")}
        aria-label={"View full image of " + title}>
        <EtsyDeferredImage className="etsy-product-thumbnail" src={activeThumbSrc} alt=""
          width={68} height={68} onFailure={() => {
            if (glyph === "A" && !useFullFallback && full && full !== activeThumbSrc) setUseFullFallback(true);
            else setBroken(true);
          }} />
      </a>}
    {menu && createPortal(<div className="etsy-thumbnail-menu-layer" onClick={close}>
      <div className="etsy-thumbnail-menu" role="menu"
        style={{left: menu.x, top: menu.y}} onClick={event => event.stopPropagation()}>
        <button type="button" ref={menuButton} role="menuitem" onClick={startEditing}>
          <span aria-hidden="true">↻</span> Đổi thumbnail &amp; tách lại design
        </button>
      </div>
    </div>, document.body)}
    {editing && createPortal(<div className="etsy-thumbnail-dialog-backdrop" onMouseDown={event => {
      if (event.target === event.currentTarget) close();
    }}>
      <form className="etsy-thumbnail-dialog" role="dialog" aria-modal="true"
        aria-label="Đổi thumbnail và tách lại design" onSubmit={submit}
        onKeyDown={event => {
          if (event.key !== "Tab") return;
          const nodes = Array.from(event.currentTarget.querySelectorAll<HTMLElement>("input:not(:disabled),button:not(:disabled)"));
          if (!nodes.length) return;
          if (event.shiftKey && document.activeElement === nodes[0]) { event.preventDefault(); nodes.at(-1)?.focus(); }
          else if (!event.shiftKey && document.activeElement === nodes.at(-1)) { event.preventDefault(); nodes[0].focus(); }
        }}>
        <div className="etsy-thumbnail-dialog-heading">
          <div><h2>Đổi thumbnail</h2><p>#{listingKey} · {title}</p></div>
          <button type="button" className="etsy-thumbnail-close" aria-label="Đóng" disabled={saving} onClick={close}>×</button>
        </div>
        <label htmlFor={"etsy-thumbnail-url-" + listingKey}>{glyph === "A" ? "Link ảnh mới (Amazon CDN)" : "Link ảnh mới (Etsy CDN)"}</label>
        <input id={"etsy-thumbnail-url-" + listingKey} ref={inputRef} type="url"
          value={input} disabled={saving} maxLength={1600}
          placeholder={glyph === "A" ? "https://m.media-amazon.com/images/I/..." : "https://i.etsystatic.com/.../il_fullxfull.jpg"}
          onChange={event => { setInput(event.target.value); setLoaded(null); setFailed(null); setError(""); }} />
        <div className="etsy-thumbnail-preview-grid">
          <div><span>Ảnh hiện tại</span>{thumb && <img src={thumb} alt="Ảnh hiện tại" />}</div>
          <div><span>Ảnh mới</span>{valid && failed !== valid ?
            <img key={valid} src={valid} alt="Ảnh mới" referrerPolicy="no-referrer"
              onLoad={() => setLoaded(valid)} onError={() => { setLoaded(null); setFailed(valid); }} /> :
            <p>{failed && failed === valid ? "Không tải được ảnh" : "Dán link ảnh để xem trước"}</p>}</div>
        </div>
        <p className="etsy-thumbnail-hint">Ảnh mới sẽ được lưu và đưa vào hàng đợi tách design. Design cũ vẫn được giữ đến khi có kết quả mới.</p>
        {input.trim() && !valid && <p role="alert" className="etsy-thumbnail-error">Chỉ hỗ trợ link ảnh HTTPS trực tiếp từ i.etsystatic.com, img.etsystatic.com hoặc m.media-amazon.com.</p>}
        {error && <p role="alert" className="etsy-thumbnail-error">{error}</p>}
        <div className="etsy-thumbnail-actions">
          <button type="button" disabled={saving} onClick={close}>Hủy</button>
          <button type="submit" disabled={saving || !valid || loaded !== valid}>
            {saving ? "Đang lưu…" : "Lưu & tách lại design"}
          </button>
        </div>
      </form>
    </div>, document.body)}
  </>;
});

export function EtsyDemandBadge({ label, marketplace }: { label: string | null | undefined; marketplace?: "etsy" | "amazon" }) {
  if (!label?.trim()) return <span className="etsy-muted">—</span>;
  // Treat only real, source-provided labels as demand badges. Unknown
  // labels stay neutral; CAM review verdicts are always a separate control.
  const normalized = label.trim().toLowerCase();
  const kind = (normalized === "bestseller" || normalized === "best seller") ? "bestseller" :
    (normalized === "popular now" || normalized === "amazon's choice") ? "popular" : "other";
  const prefix = marketplace === "amazon" ? "Amazon: " : "Etsy: ";
  return <span className={"etsy-pill etsy-demand " + kind}
    data-etsy-badge-kind={kind} title={prefix + label.trim()}
    aria-label={prefix + label.trim()}>
    {kind === "bestseller" && <svg className="etsy-demand-icon" viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth="1.8"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M6 2h4l2 5 2-5h4l-3 7M9 9 6 2" />
      <circle cx="12" cy="15.5" r="6" />
      <path d="m12 11.7 1.1 2.3 2.5.4-1.8 1.8.4 2.5-2.2-1.2-2.2 1.2.4-2.5-1.8-1.8 2.5-.4Z" />
    </svg>}
    {kind === "popular" && <svg className="etsy-demand-icon" viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth="1.8"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12.5 2c1.3 3.3-.9 5.1-.9 7.4 0 1.5 1.1 2.6 2.5 3 1.3-2.1 2.2-3.3 2-5.2C19.5 10.7 21 13 21 16a9 9 0 0 1-18 0c0-3.2 1.4-6.3 4.5-8.5-.1 2.6.9 4 2.4 4.8C9.9 8.6 10.4 5.3 12.5 2Z"/>
    </svg>}
    <span>{label.trim()}</span>
  </span>;
}

function ReviewAssessmentBadge({ audit, itemReviews, cartLowerBound, inCarts }: {
  audit: ReviewAssessment | null | undefined;
  itemReviews?: number | null; cartLowerBound?: boolean | null; inCarts: number | null;
}) {
  const eligibleToAudit = cartLowerBound === true && Number(inCarts) >= 20 &&
    Number.isInteger(itemReviews) && Number(itemReviews) > 3;
  if (!audit && !eligibleToAudit) return null;
  if (!audit) return <span className="etsy-review-proof-waiting"
    role="img" aria-label="CAM Review: Chưa phân tích"
    title="CAM Review · Chưa phân tích: có 20+ carts và hơn 3 review của chính listing; chưa có bằng chứng đã đọc modal">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>
    </svg>
    <span className="etsy-review-visually-hidden">Review · chưa phân tích</span>
  </span>;
  const label = audit.verdict === "take" ? "Nên lấy"
    : audit.verdict === "skip" ? "Không nên lấy" : "Cần xem xét";
  const themes = Array.isArray(audit.concerns) ? audit.concerns.slice(0, 5) : [];
  const evidence = Array.isArray(audit.evidence) ? audit.evidence.slice(0, 5) : [];
  return <details className={"etsy-review-proof verdict-" + audit.verdict}
    data-review-verdict={audit.verdict}>
    <summary aria-label={"CAM Review: " + label}
      title={"CAM Review · " + label + " · Đã đọc " + audit.sampled + " review của chính sản phẩm. Bấm để xem bằng chứng."}>
      {audit.verdict === "take"
        ? <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>
          </svg>
        : <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="m12 3 9 16H3L12 3Z"/><path d="M12 9v4m0 3h.01"/>
          </svg>}
      <span className="etsy-review-visually-hidden">Review · {label}</span>
    </summary>
    <div className="etsy-review-proof-details">
      <strong>{label}</strong>
      <p>{audit.reason}</p>
      <small>{audit.sampled} review đã đọc · {audit.pages} trang
        {audit.average != null ? " · " + audit.average.toFixed(1) + "/5 sao" : ""}
        {audit.itemReviews != null ? " · " + audit.itemReviews + " review của listing" : ""}
      </small>
      {themes.length > 0 && <div className="etsy-review-proof-concerns">
        <strong>Rủi ro được nhắc đến</strong>
        {themes.map(item => <span key={item.key}>{item.label}: {item.count}</span>)}
      </div>}
      {evidence.length > 0 && <div className="etsy-review-proof-samples">
        <strong>Review làm bằng chứng</strong>
        {evidence.map((sample, i) => <blockquote key={i}>
          <span>{sample.stars != null ? sample.stars + "/5 ★" : "Chưa rõ sao"}</span>
          {sample.text}
        </blockquote>)}
      </div>}
      <small>Chỉ review của sản phẩm · không tự Pick/Later · không dùng sao của shop</small>
    </div>
  </details>;
}

const ProductRow = memo(function ProductRow({ item, canPick, busy, pending, onPick, onLater, selectable, selectDisabled, selected,
  onSelect, onListingQueued, optimizerEnabled, onInspect, isInspected, showDesign, showTrademark, mediaSort,
  onAddGarment, onAdvanceBundle, advancingBundle, garmentMode, sets, activeGarment, selectGarment }: {
  garmentMode: GarmentMode; sets?: PickedSetRow["sets"]; activeGarment: GarmentCode;
  selectGarment: (key: string, code: GarmentCode) => void;
  item: Listing; canPick: boolean; busy: boolean; pending?: "pick" | "later";
  onPick: (item: Listing) => void; onLater: (item: Listing) => void;
  selectable: boolean; selectDisabled: boolean; selected: boolean;
  onSelect: (listingKey: string, checked: boolean) => void;
  onListingQueued: () => void; optimizerEnabled: boolean;
  onInspect: (item: Listing) => void; isInspected: boolean; showDesign: boolean; showTrademark: boolean;
  mediaSort?: "muse" | "extension" | "recent";
  onAddGarment?: (item: Listing) => void;
  onAdvanceBundle?: (item: Listing, sku: GarmentCode) => void;
  advancingBundle?: boolean;
}) {
  const isAmazon = isAmazonListingItem(item);
  const setManualGarment = (code: GarmentCode) => {
    // A bulk SEO selection belongs to the garment that was checked.
    if (selected && code !== activeGarment) onSelect(item.listingKey, false);
    selectGarment(item.listingKey, code);
  };
  const externalUrl = resolveProductExternalUrl(item, isAmazon);
  const [imagePreview, setImagePreview] = useState<{
    left: number; bottom: number; width: number; maxHeight: number; imageMaxHeight: number;
  } | null>(null);
  const [fullImageFailed, setFullImageFailed] = useState(false);
  const firstGalleryImage = Array.isArray(item.metadata?.imageUrls) ? item.metadata?.imageUrls[0] : undefined;
  const previewThumb = safeEtsyImageUrl(
    item.thumbnailUrl ?? item.metadata?.thumbnailUrl ?? firstGalleryImage ?? item.fullImageUrl ?? item.metadata?.fullImageUrl,
  );
  const previewFull = safeEtsyImageUrl(
    item.fullImageUrl ?? item.metadata?.fullImageUrl ?? firstGalleryImage ?? item.thumbnailUrl ?? item.metadata?.thumbnailUrl,
  );
  const previewSource = fullImageFailed ? previewThumb : previewFull ?? previewThumb;
  useEffect(() => { setFullImageFailed(false); }, [previewFull]);
  // Full image is loaded only on hover in a viewport-anchored body portal.
  // Never couple its position or visibility to the sidebar/navigation height.
  useEffect(() => {
    if (!imagePreview) return;
    const hide = () => setImagePreview(null);
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    return () => {
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
    };
  }, [imagePreview]);
  const showImagePreview = (event: React.PointerEvent<HTMLTableRowElement>) => {
    if (event.pointerType === "touch" || !previewSource) return;
    // The old 248px sidebar-sized preview is enlarged by exactly 15%, but
    // its anchor is the viewport bottom-left (not the navigation rail).
    const gutter = 16;
    const width = Math.min(Math.round(248 * 1.15), window.innerWidth - gutter * 2);
    const maxHeight = Math.min(Math.round(440 * 1.15), window.innerHeight - gutter * 2);
    if (width < 160 || maxHeight < 172) return;
    setImagePreview({
      left: gutter, bottom: gutter, width, maxHeight,
      imageMaxHeight: Math.min(Math.round(360 * 1.15), maxHeight - 82),
    });
  };
  const sms = Array.isArray(item.keywordSms) ? item.keywordSms :
    (Array.isArray(item.metadata?.keywordSms) ? item.metadata.keywordSms : []);
  const sourceSms = sms.map(value => typeof value === "string" ? value.trim() : "")
    .filter(Boolean);
  const fallback = sourceSms.length ? "" : titleKeywordFallback(item.pageTitle);
  const smsText = (sourceSms.length ? sourceSms : fallback ? [fallback] : []).join(", ");
  const visibleOccasions = item.occasions?.slice(0, 4) ?? [];
  const smsStatus = sourceSms.length
    ? item.keywordSmsStatus || item.metadata?.keywordSmsStatus || "ready"
    : fallback ? "title_fallback" : item.keywordSmsStatus || item.metadata?.keywordSmsStatus || "not_checked";
  return <>
    <tr className={"etsy-product-row" + (selected ? " is-selected" : "") +
      (isInspected ? " is-inspected" : "")}
      onPointerEnter={showImagePreview}
      onPointerLeave={() => setImagePreview(null)}
      onPointerCancel={() => setImagePreview(null)}>
    {selectable && <td className="etsy-select-cell">
      <input type="checkbox" className="etsy-row-checkbox"
        aria-label={"Chọn sản phẩm " + item.pageTitle}
        checked={selected} disabled={!canPick || busy || selectDisabled}
        title={selectDisabled ? "Sản phẩm đã chạy, đang xử lý hoặc worker chưa bật" : undefined}
        onChange={event => onSelect(item.listingKey, event.target.checked)} />
    </td>}
    <td className="etsy-title" data-etsy-col="pageTitle">
      <div className="etsy-product-identity">
        <ProductThumbnail thumb={previewThumb} full={previewFull}
          url={externalUrl} title={item.pageTitle} listingKey={item.listingKey}
          glyph={isAmazon ? "A" : "E"}
          canEdit={canPick && showDesign} onChanged={onListingQueued} />
        <div className="etsy-product-copy">
          <button type="button"
            className={"etsy-v2-inspect-trigger etsy-product-title-trigger" + (isInspected ? " active" : "")}
            aria-label={"Quick Inspect " + item.pageTitle} aria-pressed={isInspected}
            title="Xem nhanh sản phẩm" onClick={() => { setImagePreview(null); onInspect(item); }}>
            <strong title={item.pageTitle}>{item.pageTitle}</strong>
          </button>
          {(isAmazon || !item.picked || externalUrl) && <div className="etsy-title-meta">
            {isAmazon ? <>
              <span className="etsy-amz-meta-line">
                <span className="etsy-marketplace-tag is-amazon"
                  title={(item.fulfillmentLabel || "Amazon") + (item.brandName ? " · " + item.brandName : "")}>
                  {item.fulfillmentClass === "MERCH_ON_DEMAND" ? "Amazon Merch"
                    : item.fulfillmentClass === "FBA_3P" ? "Amazon FBA" : "Amazon"}
                </span>
                <small title={"Redesign ID #" + item.listingKey}>ASIN {item.amazonAsin || item.representativeAsin || item.listingKey}</small>
                {item.priceUsd != null && <small className="etsy-amz-price">${item.priceUsd.toFixed(2)}</small>}
              </span>
              {externalUrl && <a className="etsy-view-marketplace-link is-amazon" href={externalUrl} target="_blank" rel="noopener noreferrer">View on Amazon <span aria-hidden="true">↗</span></a>}
            </> : <>
              {!item.picked && <small>#{item.listingKey}</small>}
              {externalUrl && <a href={externalUrl} target="_blank" rel="noopener noreferrer">View on Etsy <span aria-hidden="true">↗</span></a>}
            </>}
          </div>}
          {item.picked && ["pending", "backfill_waiting", "retry_wait", "sending",
            "blocked_auth", "needs_review", "failed", "needs_source"].includes(item.smsPush?.status || "") && <span
            className={"etsy-sms-push-status status-" + item.smsPush?.status}
            title={item.smsPush?.status === "sent"
              ? "SMS Idea Inbox đã xác nhận" +
                (item.smsPush.code ? " · " + item.smsPush.code : "") +
                (item.smsPush.sentAt ? " · " + readableTime(item.smsPush.sentAt) : "")
              : item.smsPush ? "SMS queue: " + item.smsPush.status +
                (item.smsPush.updatedAt ? " · " + readableTime(item.smsPush.updatedAt) : "")
                : "Windows Agent chưa đồng bộ trạng thái gửi SMS"}
            aria-label={"SMS: " + (item.smsPush?.status === "sent" ? "Đã có trên SMS"
              : item.smsPush?.status || "Chưa đồng bộ")}>
            {item.smsPush?.status === "sent" ? "SMS"
              : ["pending", "backfill_waiting", "retry_wait", "sending"].includes(item.smsPush?.status || "")
                ? "◷ Chờ SMS"
              : item.smsPush?.status === "blocked_auth" ? "SMS thiếu quyền"
              : item.smsPush?.status === "needs_review" ? "SMS cần kiểm tra"
              : item.smsPush?.status === "failed" ? "SMS gửi lỗi"
              : item.smsPush?.status === "needs_source" ? "SMS thiếu nguồn"
              : "SMS chưa đồng bộ"}
          </span>}
          {showDesign && item.extraction?.status === "needs_review" && item.extraction.job_id &&
            <a className="etsy-extraction-open"
              href={"/api/v1/etsy-spy/image-agents/assets/" + encodeURIComponent(item.extraction.job_id)}
              target="_blank" rel="noopener noreferrer"
              title="Open transparent PNG for manual artwork and rights review">
              View PNG
            </a>}
          {showDesign && item.extraction?.status === "needs_ai" &&
            item.extraction?.candidate_ready && item.extraction.job_id && <>
              <a className="etsy-extraction-open etsy-extraction-candidate"
                href={"/api/v1/etsy-spy/image-agents/candidates/" + encodeURIComponent(item.extraction.job_id)}
                target="_blank" rel="noopener noreferrer"
                title="Review transparent candidate only. Original needs_ai job is unchanged; not print-ready.">
                Review draft PNG
              </a>
            </>}
          {item.galleryLater && <small className="etsy-later-match-reason" title="Sản phẩm đang ở Later; ảnh vẫn được giữ">Later · ảnh đã lưu</small>}
          {item.later && <small className="etsy-later-match-reason"
            title={item.laterReason || "Grouped by Later keyword theme"}>
            {item.laterManual ? "Later mẫu" : item.laterAutoKeyword ? "Theo mùa" : "Tự gom"} · {item.laterReason || "Chủ đề thiết kế liên quan"}
          </small>}
          {item.picked && <GarmentBundleBar
            item={item}
            activeGarment={activeGarment}
            canManage={canPick}
            advancing={advancingBundle}
            onSelectGarment={setManualGarment}
            onAddGarment={onAddGarment ? () => onAddGarment(item) : undefined}
            onAdvanceBundle={onAdvanceBundle ? sku => onAdvanceBundle(item, sku) : undefined}
          />}
        </div>
      </div>
    </td>
    {showTrademark && <td data-etsy-col="trademark"><TrademarkSignal item={item} onChanged={onListingQueued} /></td>}
    {showDesign && <td className="etsy-design-cell" data-etsy-col="design"><DesignCell item={item}
      canRetry={canPick && item.picked} onRetryQueued={onListingQueued}
      onPreviewStart={() => setImagePreview(null)} />
      <ImageProgress key={item.listingKey} item={item} /></td>}
    {showDesign && <td className="etsy-redesign-cell" data-etsy-col="redesign">
      <span className="etsy-redesign-placeholder" title="Chưa có dữ liệu Redesign riêng">—</span>
    </td>}
    {item.picked && <PickedGarmentCells item={item} sets={sets ?? garmentSets(item)} mode={garmentMode}
      active={activeGarment} onSelect={setManualGarment} sourceSort={mediaSort} canManage={canPick}
      optimizerEnabled={optimizerEnabled} onChanged={onListingQueued} onPreviewStart={() => setImagePreview(null)}/>}
    <td className="etsy-sms-cell" data-etsy-col="keywordSms">
      {smsText ? <div className="etsy-sms-preview"
        title={smsStatus === "title_fallback" ? "Keyword mặc định lấy từ title · " + smsText : smsText}>
        <span className="etsy-sms-list">{smsText}</span>
      </div> : <span className="etsy-muted"
        title={smsStatus === "not_checked" ? "Chưa kiểm tra gợi ý Etsy" :
          "Chưa có gợi ý hợp lệ · " + smsStatus}>
        {smsStatus === "not_checked" ? "Chưa kiểm tra" : "None"}
      </span>}
    </td>
    <td data-etsy-col="occasion" className="etsy-occasion-cell">
      {visibleOccasions.length ? <div className="etsy-occasion-badges">
        {[0, 2].filter(start => start < visibleOccasions.length).map(start => <div className="etsy-occasion-badge-row" key={start}>
          {visibleOccasions.slice(start, start + 2).map(occasion => <span key={occasion.key}
            className={"etsy-occasion-badge" + (occasion.primary ? " is-primary" : "")}
            data-occasion-key={occasion.key} title={(occasion.primary ? "Primary occasion: " : "Title theme: ") + occasion.label}>
            <OccasionIcon group={occasion.key}/><span>{occasion.label}</span>
          </span>)}
        </div>)}
      </div> : <span className="etsy-muted">—</span>}
    </td>
    <td data-etsy-col="badge"><div className="etsy-badge-stack">
      <EtsyDemandBadge label={item.badge || item.searchBadge} marketplace={item.marketplace} />
      <ReviewAssessmentBadge audit={item.reviewAssessment ?? item.metadata?.reviewAssessment}
        itemReviews={item.itemReviews} cartLowerBound={item.cartLowerBound}
        inCarts={item.inCarts} />
    </div>
    </td>
    <td data-etsy-col="metrics" className="etsy-demand-cell">
      <dl className="etsy-demand-metrics">
        {isAmazon ? ([
          { id: "boughtPastMonth", label: "Bought", period: "30d",
            raw: item.boughtPastMonth, display: item.boughtPastMonth != null ? item.boughtPastMonth.toLocaleString("en-US") + "+" : "—" },
          { id: "bsrClothing", label: "BSR", period: "",
            raw: item.bsrClothing, display: item.bsrClothing != null ? "#" + item.bsrClothing.toLocaleString("en-US") : "—" },
          { id: "itemReviews", label: "Reviews", period: "",
            raw: item.itemReviews, display: item.itemReviews != null ? item.itemReviews.toLocaleString("en-US") : "—" },
        ] as const).map(metric => (
          <div key={metric.id} data-etsy-metric={metric.id} className={metric.raw == null ? "is-missing" : ""}>
            <dt>{metric.label}{metric.period && <span className="etsy-demand-period"> {metric.period}</span>}</dt>
            <dd title={metric.raw == null ? "No observed value" : metric.display}>{metric.display}</dd>
          </div>
        )) : DEMAND_METRICS.map(metric => {
          const value = item[metric.id];
          const display = metric.id === "inCarts" && value === 20 ? "20+" : value ?? "—";
          return <div key={metric.id} data-etsy-metric={metric.id} className={value == null ? "is-missing" : ""}>
            <dt>{metric.label}{metric.period && <span className="etsy-demand-period"> {metric.period}</span>}</dt>
            <dd title={value == null ? "No observed value" : String(display)}>{display}</dd>
          </div>;
        })}
      </dl>
    </td>
    <td data-etsy-col="observedAt" className="etsy-time"><ObservedAge value={item.observedAt} /></td>
    <td className="etsy-listing-ideas-cell" data-etsy-col="listingIdeas">
      <SmsListingIdeasStatus ideas={item.smsListingIdeas} />
    </td>
    <td className="etsy-action-cell" data-etsy-col="action">
      <div className="etsy-row-actions">
        <button type="button"
          className={"etsy-pick-button" + (item.picked ? " is-picked" : "")}
          aria-label={(item.picked ? "Unpick " : "Pick ") + item.pageTitle}
          title={canPick ? (item.picked ? "Unpick · return to Eligible listings" : "Pick · move to Picked") : "Manage permission required"}
          aria-pressed={Boolean(item.picked)} disabled={!canPick || busy}
          aria-busy={pending === "pick"} onClick={() => onPick(item)}>
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="none"
            stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M5 12.5 10 17l9-10" />
          </svg>
          <span>{pending === "pick" ? "…" : item.picked ? "Picked" : "Pick"}</span>
        </button>
        <button type="button"
          className={"etsy-later-button" + (item.later ? " is-later" : "")}
          aria-label={(item.laterAutoKeyword ? "Automatic Later "
            : item.later
            ? (item.laterManual ? "Remove Later seed " : "Dismiss Later suggestion ")
            : "Later ") + item.pageTitle}
          title={!canPick ? "Manage permission required"
            // Seasonal routing is a server rule; PUT later=false always returns 409.
            : item.laterAutoKeyword
              ? "Tự động Later theo mùa (" + item.laterAutoKeyword + ") · không thể ẩn hoặc bỏ"
            : item.picked ? "Unpick first to move to Later"
            : item.later ? (item.laterManual
                ? "Remove this Later topic and recompute related products"
                : "Hide this suggestion; future sync will not bring it back")
              : "Later · save as design theme and group related future products"}
          aria-pressed={Boolean(item.later)}
          disabled={!canPick || busy || item.picked || Boolean(item.laterAutoKeyword)}
          aria-busy={pending === "later"} onClick={() => onLater(item)}>
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="none"
            stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="9"/>
            <path d="M12 7v5l3 2"/>
          </svg>
          <span>{pending === "later" ? "…" : "Later"}</span>
        </button>
      </div>
    </td>
    </tr>
    {imagePreview && previewSource && createPortal(
      <div className="etsy-product-hover-preview" role="tooltip"
        style={{left: imagePreview.left, bottom: imagePreview.bottom,
          width: imagePreview.width, maxHeight: imagePreview.maxHeight}}
        data-listing-key={item.listingKey}>
        <span className="etsy-product-preview-label">{isAmazon ? "Ảnh sản phẩm Amazon" : "Ảnh sản phẩm Etsy"}</span>
        <img src={previewSource} alt={item.pageTitle} decoding="async" referrerPolicy="no-referrer"
          style={{width: imagePreview.width, maxHeight: imagePreview.imageMaxHeight}}
          onError={() => {
            if (!fullImageFailed && previewThumb && previewFull !== previewThumb) {
              setFullImageFailed(true);
            } else {
              setImagePreview(null);
            }
          }} />
        <span className="etsy-product-preview-title">
          <span className="etsy-product-preview-title-text">{item.pageTitle}</span>
        </span>
      </div>, document.body,
    )}
  </>;
});

function LogRow({ item }: { item: SpyLog }) {
  const [expanded, setExpanded] = useState(false);
  return <tr>
    <td className="etsy-time">{readableTime(item.at)}</td>
    <td><span className={"etsy-pill log-" + (item.level || "info")}>{item.level || "info"}</span></td>
    <td>{item.source || "—"}</td><td>{item.phase || "—"}</td>
    <td>{item.keyword || "—"}</td>
    <td className="etsy-title"><strong>{item.message || "—"}</strong>
      <small>{item.category || "—"} · {item.action || "—"}</small>
      {item.stack && <><button className="etsy-details-trigger" onClick={() => setExpanded(!expanded)}>
        {expanded ? "Hide" : "Show"} stack
      </button>{expanded && <pre className="etsy-evidence">{item.stack}</pre>}</>}
    </td>
  </tr>;
}

function EtsyTableViewport({ children, scope, fillViewport = false }: {
  children: ReactNode; scope: string; fillViewport?: boolean;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!fillViewport) return;
    const el = viewportRef.current;
    if (!el) return;
    const card = el.closest<HTMLElement>(".etsy-table-card");
    const pager = card?.querySelector<HTMLElement>(".etsy-pager");
    let frame = 0;
    const fit = () => {
      // Mobile uses the existing page-scrolling card layout, not a nested scroller.
      if (window.matchMedia?.("(max-width: 680px)")?.matches) {
        el.style.removeProperty("--etsy-picked-table-available-height");
        return;
      }
      // Reserve space for the pager and the stage card's lower padding.
      // Measuring the real table top works when the header, day filters or
      // horizontal-scroll controls change height at different viewport sizes.
      const available = (window.visualViewport?.height ?? window.innerHeight) -
        el.getBoundingClientRect().top - (pager?.getBoundingClientRect().height ?? 56) - 28;
      const height = Math.max(320, Math.floor(available)) + "px";
      if (el.style.getPropertyValue("--etsy-picked-table-available-height") !== height) {
        el.style.setProperty("--etsy-picked-table-available-height", height);
      }
    };
    const schedule = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(fit);
    };
    const observer = typeof ResizeObserver !== "undefined" ?
      new ResizeObserver(schedule) : null;
    if (card) observer?.observe(card);
    if (pager) observer?.observe(pager);
    window.addEventListener("resize", schedule);
    window.visualViewport?.addEventListener("resize", schedule);
    schedule();
    return () => {
      window.cancelAnimationFrame(frame);
      observer?.disconnect();
      window.removeEventListener("resize", schedule);
      window.visualViewport?.removeEventListener("resize", schedule);
      el.style.removeProperty("--etsy-picked-table-available-height");
    };
  }, [scope, fillViewport]);
  return <div className={"etsy-table-wrap" + (fillViewport ? " is-viewport-fit" : "")}
    ref={viewportRef}>{children}</div>;
}

type ObservedDayScrollEdges = {overflow: boolean; atStart: boolean; atEnd: boolean};

function ObservedDayCarousel({children}: {children: ReactNode}) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState<ObservedDayScrollEdges>({
    overflow: false, atStart: true, atEnd: true,
  });
  const syncEdges = useCallback(() => {
    const node = scrollerRef.current;
    if (!node) return;
    const limit = Math.max(0, node.scrollWidth - node.clientWidth);
    const position = Math.max(0, Math.min(limit, node.scrollLeft));
    const next = {
      overflow: limit > 2,
      atStart: position <= 2,
      atEnd: position >= limit - 2,
    };
    setEdges(prev => prev.overflow === next.overflow && prev.atStart === next.atStart
      && prev.atEnd === next.atEnd ? prev : next);
  }, []);

  useEffect(() => {
    const node = scrollerRef.current;
    if (!node) return;
    syncEdges();
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(syncEdges) : null;
    observer?.observe(node);
    // Changes to card counts, fonts, or loaded days also change scrollWidth.
    for (const card of Array.from(node.children)) observer?.observe(card);
    window.addEventListener("resize", syncEdges);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", syncEdges);
    };
  }, [children, syncEdges]);

  const move = (direction: -1 | 1) => {
    const node = scrollerRef.current;
    if (!node) return;
    const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    node.scrollBy({left: direction * Math.max(240, Math.round(node.clientWidth * 0.75)),
      behavior: reducedMotion ? "auto" : "smooth"});
    syncEdges();
  };

  return <div className="etsy-observed-day-carousel">
    <div className="etsy-observed-day-grid" ref={scrollerRef} onScroll={syncEdges}
      role="region" aria-label="Ngày quan sát, cuộn ngang để xem các ngày khác"
      tabIndex={edges.overflow ? 0 : -1}>
      {children}
    </div>
    {edges.overflow && !edges.atStart && <button type="button"
      className="etsy-observed-day-nav is-prev"
      aria-label="Cuộn danh sách ngày sang trái" title="Xem ngày ở bên trái"
      onClick={() => move(-1)}>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4"
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M14.5 5 7.5 12l7 7" />
      </svg>
    </button>}
    {edges.overflow && !edges.atEnd && <button type="button"
      className="etsy-observed-day-nav is-next"
      aria-label="Cuộn danh sách ngày sang phải" title="Xem ngày ở bên phải"
      onClick={() => move(1)}>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4"
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="m9.5 5 7 7-7 7" />
      </svg>
    </button>}
  </div>;
}

function EtsyPageJump({ page, totalPages, loading, onJump }: {
  page: number; totalPages: number; loading: boolean; onJump: (nextPage: number) => void;
}) {
  const [draft, setDraft] = useState(String(page));
  // Navigation, filtering, and changes to the page count all have one source of truth.
  useEffect(() => setDraft(String(page)), [page, totalPages]);
  const target = Number(draft);
  const valid = /^\d+$/.test(draft) && Number.isSafeInteger(target) &&
    target >= 1 && target <= totalPages;
  if (totalPages <= 1) return <strong>Trang {page} / {totalPages}</strong>;
  return <form className="etsy-page-jump" onSubmit={event => {
    event.preventDefault();
    if (valid && !loading && target !== page) onJump(target);
  }}>
    <label htmlFor="etsy-page-number">Trang</label>
    <input id="etsy-page-number" type="number" inputMode="numeric"
      title="Nhập số trang, nhấn Enter để chuyển"
      aria-label="Nhập số trang muốn đến" min={1} max={totalPages} step={1}
      value={draft} disabled={loading} onChange={event => setDraft(event.target.value)} />
    <span>/ {totalPages}</span>
    <button type="submit" aria-label="Đi đến trang đã nhập" title="Đi đến trang"
      disabled={loading || !valid || target === page}>↵</button>
  </form>;
}

/** Keep one set of fields mounted so resizing never clears a draft or search. */
function SpyTools({ searching, children }: { searching: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    panel.current?.querySelector<HTMLInputElement>("input[type=search]")?.focus();
    const dismiss = (event: Event) => {
      const target = event.target;
      if (target instanceof Element && !target.closest("dialog") &&
        !toggle.current?.contains(target) && !panel.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("click", dismiss, true);
    document.addEventListener("focusin", dismiss);
    return () => {
      document.removeEventListener("click", dismiss, true);
      document.removeEventListener("focusin", dismiss);
    };
  }, [open]);
  return <>
    <button type="button" className="etsy-tools-toggle" ref={toggle}
      aria-label="Tìm kiếm và công cụ" aria-controls="etsy-spy-tools"
      aria-expanded={open} data-searching={searching} onClick={() => setOpen(!open)}>
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
        stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        {open ? <path d="M6 6l12 12M18 6 6 18" /> :
          <><circle cx="10" cy="10" r="6" /><path d="m15 15 5 5" /></>}
      </svg>
    </button>
    <div id="etsy-spy-tools" className="etsy-stage-heading-actions" ref={panel}
      onKeyDown={event => {
        if (open && event.key === "Escape" && !event.defaultPrevented &&
          !event.nativeEvent.isComposing && !document.querySelector("dialog[open]")) {
          event.preventDefault();
          setOpen(false);
          toggle.current?.focus();
        }
      }}>
      {children}
    </div>
  </>;
}

export function EtsySpyPage() {
  const [options, setOptions] = useState<Options>(fromLocation);
  const [typedSearch, setTypedSearch] = useState(options.q);
  // Small screens start in an overview-first mode; the chosen expansion stays
  // mounted through Scout polls so open filters never disappear on refresh.
  const [facetsExpanded, setFacetsExpanded] = useState(false);
  const [inspectedKey, setInspectedKey] = useState<string | null>(null);
  useEffect(() => {
    if (!inspectedKey) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setInspectedKey(null);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [inspectedKey]);
  const searchDebounceRef = useRef<number | null>(null);
  const [blacklistInput, setBlacklistInput] = useState("");
  const [blacklist, setBlacklist] = useState<string[]>([]);
  const [blacklistBusy, setBlacklistBusy] = useState(false);
  const [blacklistError, setBlacklistError] = useState("");
  const [winKeywordInput, setWinKeywordInput] = useState("");
  const [winKeywords, setWinKeywords] = useState<string[]>([]);
  const [winKeywordBusy, setWinKeywordBusy] = useState(false);
  const [winKeywordError, setWinKeywordError] = useState("");
  // Both the row and Quick Inspect can submit a decision for one listing.
  const inFlight = useRef(new Map<string, "pick" | "later">());
  const [pending, setPending] = useState(() => new Map(inFlight.current));
  const decisionVersion = useRef(0);
  const [decisionRefresh, setDecisionRefresh] = useState(0);
  const [savedVersion, setSavedVersion] = useState(0);
  useEffect(() => {
    if (savedVersion === decisionRefresh) return;
    // One server reconciliation after a burst, including related Later matches.
    const timer = window.setTimeout(() => setDecisionRefresh(savedVersion), 450);
    return () => window.clearTimeout(timer);
  }, [savedVersion, decisionRefresh]);
  const [pickError, setPickError] = useState("");
  const [pickModal, setPickModal] = useState<
    | { mode: "single"; item: Listing }
    | { mode: "bulk"; listingKeys: string[] }
    | { mode: "append"; item: Listing }
    | null
  >(null);
  const [bundleActionBusy, setBundleActionBusy] = useState(false);
  const [bundleModalError, setBundleModalError] = useState("");
  const [advancingListingKey, setAdvancingListingKey] = useState<string | null>(null);
  const [extractionBackfillBusy, setExtractionBackfillBusy] = useState(false);
  const [extractionBackfillMessage, setExtractionBackfillMessage] = useState("");
  const [laterError, setLaterError] = useState("");
  const [selectedListings, setSelectedListings] = useState<Set<string>>(() => new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkMessage, setBulkMessage] = useState("");
  const [bulkError, setBulkError] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [extraction, setExtraction] = useState<ExtractionOverview | null>(null);
  const [tiktokOverview, setTiktokOverview] = useState<TikTokListingOverview | null>(null);
  const [tiktokBackfillBusy, setTiktokBackfillBusy] = useState(false);
  const [tiktokBackfillMessage, setTiktokBackfillMessage] = useState("");
  const [tiktokSelectedBusy, setTiktokSelectedBusy] = useState(false);
  const [tiktokSelectedProgress, setTiktokSelectedProgress] = useState("");
  const [clockDay, setClockDay] = useState(vietnamCalendarDay);
  const [observedDays, setObservedDays] = useState<ObservedDaysSummary | null>(null);
  const [dayGroups, setDayGroups] = useState<DayGroupsSummary | null>(null);
  const [dayGroupError, setDayGroupError] = useState(false);
  const [agents, setAgents] = useState<AgentStatus[]>([]);
  const [imageAgents, setImageAgents] = useState<ImageAgentStatus[]>([]);
  const [imagePairName, setImagePairName] = useState("DESKTOP-3FR0LF0");
  const [imagePairOpen, setImagePairOpen] = useState(false);
  const [imagePairBusy, setImagePairBusy] = useState(false);
  const [imagePairError, setImagePairError] = useState("");
  const [imagePairSecret, setImagePairSecret] = useState<{
    agent_id: string; token: string; tenant_id: string;
  } | null>(null);
  const [canManage, setCanManage] = useState(false);
  const [tableResult, setTableResult] = useState<{
    requestKey: string; selectionScope: string;
    data: Page<Listing | Keyword | SpyLog> | null;
  } | null>(null);
  const [fetching, setFetching] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  // Preserve an internal, non-visual refresh entry point for CAM operations and
  // tests. Automatic Scout/day/Picked polling remains the default UI behavior.
  useEffect(() => {
    const refreshOnSignal = () => setRefresh(current => current + 1);
    window.addEventListener("cam:etsy-spy:refresh", refreshOnSignal);
    return () => window.removeEventListener("cam:etsy-spy:refresh", refreshOnSignal);
  }, []);
  const [pairing, setPairing] = useState<{ agent_id: string; token: string } | null>(null);
  const [windowsPairRequested] = useState(() => new URLSearchParams(window.location.search).get("pair_windows_agent") === "1");
  const [pairName, setPairName] = useState("");
  const [pairError, setPairError] = useState("");
  const [pairOpen, setPairOpen] = useState(false);
  const [pairBusy, setPairBusy] = useState(false);
  // Never render a page for one tab/filter using rows from another request.
  // useEffect runs after render, so merely setting loading=true in the effect
  // cannot prevent an intermediate render with the previous tab's row shape.
  const selectionScope = options.tab + (options.blacklistView ? ":blacklist"
    : options.winKeywordsView ? ":win-keywords" : ":records") +
    "?" + apiQuery(options).toString();
  const productRefresh = refresh + ":" + decisionRefresh;
  const requestKey = selectionScope + "#" + (options.tab === "products" ? productRefresh : refresh);
  // Preserve mounted rows and their modals during background refreshes.
  // Only a real tab/filter/page change invalidates the visible dataset.
  const rows = tableResult?.selectionScope === selectionScope ? tableResult.data : null;
  useEffect(() => setInspectedKey(null), [selectionScope]);
  const loading = !rows && (fetching || tableResult?.selectionScope !== selectionScope);
  const isPickedSelection = options.tab === "products" && options.pickState === "picked" &&
    !options.blacklistView && !options.winKeywordsView && !options.galleryMode;
  const selectable = options.tab === "products" &&
    (options.pickState === "eligible" || isPickedSelection) &&
    !options.blacklistView && !options.winKeywordsView;
  const [garmentMode, setGarmentMode] = useState<GarmentMode>("overview");
  const [garmentFilter, setGarmentFilter] = useState(allGarments);
  const [chosen, setChosen] = useState(() => new Map<string, GarmentCode>());
  const selectGarment = useCallback((key: string, code: GarmentCode) => {
    setChosen(prev => prev.get(key) === code ? prev : new Map(prev).set(key, code));
  }, []);
  const changeGarmentFilter = (next: typeof allGarments) => {
    setGarmentFilter(next);
    setSelectedListings(new Set());
    setInspectedKey(null);
  };
  const page = useMemo(() => isPickedSelection && rows
    ? pickedPage(rows.items as Listing[], garmentFilter) : null, [rows, isPickedSelection, garmentFilter]);
  const visibleListings = page ? page.rows.map(row => row.item) : (rows?.items ?? []) as Listing[];
  const visibleSets = new Map(page?.rows.map(({item,sets}) => [item.listingKey, sets] as const));
  const rowGarment = (item: Listing) => {
    const sets = visibleSets.get(item.listingKey);
    const selected = chosen.get(item.listingKey);
    if (selected && sets?.some(s => s.code === selected)) return selected;
    const code = resolveActiveGarment(item, selected);
    return sets?.length && !sets.some(s => s.code === code) ? sets[0].code : code;
  };
  const activeRowTikTokStatus = (item: Listing) => {
    const sku = rowGarment(item);
    if (!resolveTargetGarments(item).includes(sku)) return "outside_targets";
    return (item.tiktokListingByGarment?.[sku] ?? (sku === "C1717" ? item.tiktokListing : undefined))?.status;
  };
  const pageListingKeys = selectable && rows ? Array.from(new Set(
    visibleListings.filter(item => !isPickedSelection ||
      (item.picked && canQueueTikTokDraft(activeRowTikTokStatus(item))))
      .map(item => item.listingKey))) : [];
  const selectedOnPage = pageListingKeys.filter(key => selectedListings.has(key));
  const selectionLimit = isPickedSelection ? Math.min(5, pageListingKeys.length) : pageListingKeys.length;
  const allSelectedOnPage = selectionLimit > 0 &&
    pageListingKeys.slice(0, selectionLimit).every(key => selectedListings.has(key));
  const updateSelection = useCallback((listingKey: string, checked: boolean) => {
    if (checked && isPickedSelection && selectedOnPage.length >= 5 &&
      !selectedListings.has(listingKey)) {
      setBulkError("Tối đa 5 sản phẩm Picked mỗi lần. Hãy bỏ chọn bớt sản phẩm.");
      return;
    }
    setSelectedListings(current => {
      const next = new Set(current);
      if (checked) next.add(listingKey); else next.delete(listingKey);
      return next;
    });
    setBulkError(""); setBulkMessage("");
  }, [isPickedSelection, selectedOnPage.length, selectedListings]);
  const inspectProduct = useCallback((item: Listing) => {
    setInspectedKey(previous => previous === item.listingKey ? null : item.listingKey);
  }, []);
  const listingQueued = useCallback(() => setRefresh(value => value + 1), []);
  const updatePageSelection = (checked: boolean) => {
    setSelectedListings(checked ? new Set(pageListingKeys.slice(0, selectionLimit)) : new Set());
    setBulkError(""); setBulkMessage("");
  };
  useEffect(() => {
    // Selection follows the visible filter/page, but must survive 15-second
    // worker polling while the user chooses exact Picked products.
    setSelectedListings(new Set());
    setInspectedKey(null);
    setChosen(new Map());
    setGarmentFilter(allGarments);
  }, [selectionScope]);
  const update = useCallback((changes: Partial<Options>) => {
    setOptions(old => ({ ...old, ...changes, page: changes.page ?? 1 }));
  }, []);
  useEffect(() => {
    // Keep a handle so an explicit tab/filter reset can cancel a stale search
    // immediately, even before React runs the previous effect cleanup.
    const timer = window.setTimeout(() => {
      searchDebounceRef.current = null;
      setOptions(current => current.q === typedSearch
        ? current : { ...current, q: typedSearch, page: 1 });
    }, 360);
    searchDebounceRef.current = timer;
    return () => {
      window.clearTimeout(timer);
      if (searchDebounceRef.current === timer) searchDebounceRef.current = null;
    };
  }, [typedSearch]);
  const cancelPendingSearch = () => {
    if (searchDebounceRef.current !== null) {
      window.clearTimeout(searchDebounceRef.current);
      searchDebounceRef.current = null;
    }
  };
  useEffect(() => {
    const query = queryFor(options);
    query.set("tab", options.tab);
    window.history.replaceState(window.history.state, "", "/etsy-spy?" + query.toString());
  }, [options]);
  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    // Keep each header widget independent. A slow Google Drive overview must
    // not hold the product summary, permissions, or table in a Promise.all
    // waterfall. Abort obsolete reads when filters refresh/unmount.
    const load = <T,>(path: string, apply: (data: T) => void, critical = false) => {
      void spyFetch<T>(path, { signal: controller.signal })
        .then(data => { if (alive) apply(data); })
        .catch(error => {
          if (!alive || controller.signal.aborted || !critical) return;
          setError(error instanceof Error ? error.message : "Cannot load overview");
        });
    };
    load<ExtractionOverview>("/image-agents/overview", setExtraction);
    load<TikTokListingOverview>("/tiktok-listings/overview", setTiktokOverview);
    load<{ items: ImageAgentStatus[] }>("/image-agents", value => setImageAgents(value.items));
    load<{ items: AgentStatus[] }>("/agents", value => setAgents(value.items));
    load<{ phrases: string[] }>("/blacklist", value =>
      setBlacklist(Array.isArray(value.phrases) ? value.phrases : []));
    load<{ keywords: string[] }>("/win-keywords", value =>
      setWinKeywords(Array.isArray(value.keywords) ? value.keywords : []));
    void fetchAccessIdentity()
      .then(identity => { if (alive) setCanManage(identity.permissions.includes("etsy_spy.manage")); })
      .catch(() => { if (alive) setCanManage(false); });
    return () => { alive = false; controller.abort(); };
  }, [refresh]);
  const mktQuery = options.marketplace !== "all" ? "&marketplace=" + options.marketplace : "";
  useEffect(() => {
    const controller = new AbortController();
    const version = decisionVersion.current;
    const summaryUrl = options.marketplace !== "all" ? "/summary?marketplace=" + options.marketplace : "/summary";
    void spyFetch<Summary>(summaryUrl, {signal: controller.signal})
      .then(data => {
        if (!controller.signal.aborted && version === decisionVersion.current) setSummary(data);
      })
      .catch(error => {
        if (!controller.signal.aborted && version === decisionVersion.current) {
          setError(error instanceof Error ? error.message : "Cannot load overview");
        }
      });
    return () => controller.abort();
  }, [productRefresh, options.marketplace]);
  // The existing Picked-only background poll adapts to active job status.
  // Do not trigger a full-page refresh for active jobs: that duplicates data
  // requests and unnecessarily rerenders the summary, filters and open viewers.
  const pickedPollDelay = options.pickState === "picked" && (options.galleryMode || isMediaSort(options.sort))
    ? 15_000 : (isPickedSelection || options.pickState === "eligible") && rows
      ? pickedPollInterval(rows.items as Listing[]) : 30_000;

  // Date and theme counts must belong to the currently selected product
  // parent, never to a stale Eligible fetch after switching to Picked/Later.
  const facetScope = options.pickState;
  const showProductFacets = options.tab === "products" &&
    !options.blacklistView && !options.winKeywordsView && !options.galleryMode;
  const facetDay = options.observedDay;
  const facetIdeas = facetScope === "picked" ? options.listingIdeas : "";
  const groupQuery = "/listings/observed-day-groups?day=" + encodeURIComponent(facetDay) +
    "&pick_state=" + facetScope + (facetIdeas ? "&listing_ideas=" + facetIdeas : "") + mktQuery;
  const facetPollReady = Boolean(showProductFacets && observedDays &&
    observedDays.pick_state === facetScope && dayGroups &&
    dayGroups.pick_state === facetScope && dayGroups.day === facetDay &&
    (dayGroups.listing_ideas ?? "") === facetIdeas);
  useEffect(() => {
    if (!showProductFacets) return;
    let alive = true;
    const controller = new AbortController();
    spyFetch<ObservedDaysSummary>("/listings/observed-days?pick_state=" + facetScope + "&day_count=28" + mktQuery, { signal: controller.signal })
      .then(response => { if (alive) setObservedDays(response); })
      .catch(() => { if (alive) setObservedDays(null); });
    return () => { alive = false; controller.abort(); };
  }, [facetScope, mktQuery, showProductFacets, productRefresh]);
  useEffect(() => {
    if (!showProductFacets) return;
    let alive = true;
    const controller = new AbortController();
    setDayGroupError(false);
    spyFetch<DayGroupsSummary>(groupQuery, { signal: controller.signal })
      .then(result => { if (alive) setDayGroups(result); })
      .catch(() => { if (alive) { setDayGroups(null); setDayGroupError(true); } });
    return () => { alive = false; controller.abort(); };
  }, [groupQuery, showProductFacets, productRefresh]);
  useEffect(() => {
    // Classification is computed from every new Windows Spy sync in SQLite/PG.
    // While this dashboard stays open, check lightweight day aggregates once
    // per minute; refresh the table and badges only if the data has changed.
    // Hidden tabs do no polling; focusing the page checks immediately.
    if (!showProductFacets || !observedDays ||
        observedDays.pick_state !== facetScope || !dayGroups ||
        dayGroups.pick_state !== facetScope || dayGroups.day !== facetDay || (dayGroups.listing_ideas ?? "") !== facetIdeas) return;
    let disposed = false;
    const controller = new AbortController();
    let checking = false;
    const daySignature = (items: ObservedDayBucket[]) =>
      items.map(item => item.day + ":" + item.count + ":" + item.pickedCount).join("|");
    const groupSignature = (item: DayGroupsSummary) =>
      item.day + ":" + item.total + "|" +
      item.items.map(group => group.key + ":" + group.count).join("|");
    const baselineDays = daySignature(observedDays.items);
    const baselineGroups = groupSignature(dayGroups);
    const poll = async () => {
      if (disposed || checking || document.visibilityState === "hidden") return;
      checking = true;
      try {
        const [latestDays, latestGroups] = await Promise.all([
          spyFetch<ObservedDaysSummary>("/listings/observed-days?pick_state=" + facetScope + "&day_count=28" + mktQuery, { signal: controller.signal }),
          spyFetch<DayGroupsSummary>(groupQuery, { signal: controller.signal }),
        ]);
        if (!disposed && (daySignature(latestDays.items) !== baselineDays ||
          groupSignature(latestGroups) !== baselineGroups)) {
          setRefresh(value => value + 1);
        }
      } catch {
        // Transient Scout/backend outages must not interrupt the active table
        // or discard its last good counts; the next tick will retry.
      } finally {
        checking = false;
      }
    };
    const interval = window.setInterval(poll, 60_000);
    window.addEventListener("focus", poll);
    return () => {
      disposed = true;
      controller.abort();
      window.clearInterval(interval);
      window.removeEventListener("focus", poll);
    };
  }, [observedDays, dayGroups, facetDay, facetScope, facetIdeas, mktQuery, groupQuery, showProductFacets]);
  useEffect(() => {
    // Keep Today in Vietnam synchronized if the dashboard stays open overnight.
    const interval = window.setInterval(() => {
      const next = vietnamCalendarDay();
      if (next === clockDay) return;
      setOptions(current => current.observedDay === clockDay
        ? { ...current, observedDay: next, page: 1 } : current);
      setClockDay(next);
      setRefresh(current => current + 1);
    }, 60_000);
    return () => window.clearInterval(interval);
  }, [clockDay]);
  useEffect(() => {
    // Keyword Tree loads all source pages in its own panel, not a single paged slice.
    if (options.tab === "keywords" ||
      (options.tab === "products" && (options.blacklistView || options.winKeywordsView))) return;
    let alive = true;
    const controller = new AbortController();
    const version = decisionVersion.current;
    setFetching(true); setError("");
    const endpoint = { products: "/listings", keywords: "/keywords", logs: "/logs" }[options.tab];
    spyFetch<Page<Listing | Keyword | SpyLog>>(endpoint + "?" + apiQuery(options).toString(), { signal: controller.signal })
      .then(value => { if (alive) {
        if (options.tab === "products" && version !== decisionVersion.current) return;
        if (options.tab === "products" && !value.items.length &&
            options.page > Math.max(1, value.pages) && decisionRefresh) {
          update({page: Math.max(1, value.pages)});
          return;
        }
        setTableResult(current => {
          const previous = current?.selectionScope === selectionScope ? current.data : null;
          const data = options.tab === "products" && previous
            ? reconcilePickedPage(previous as Page<Listing>, value as Page<Listing>) : value;
          return {requestKey, selectionScope, data};
        });
        setFetching(false);
        setError("");
      } })
      .catch(e => { if (alive) {
        // A transient 503 or timeout must not erase the last good rows.
        // This keeps Design galleries, Listing Optimizer dialogs and scroll alive.
        setTableResult(current => current?.selectionScope === selectionScope && current.data
          ? current : { requestKey, selectionScope, data: null });
        setError(e instanceof Error ? e.message : "Request failed");
        setFetching(false);
      } });
    return () => { alive = false; controller.abort(); };
  }, [requestKey]);
  useEffect(() => {
    // SMS receipts change without changing Scout inventory/day counts.
    // Refresh only the visible Picked page, without clearing rows or scroll.
    if (options.tab !== "products" || options.pickState === "later" ||
        options.blacklistView || options.winKeywordsView) return;
    let disposed = false;
    const controller = new AbortController();
    let polling = false;
    const cadence = pickedBackoff(pickedPollDelay);
    const poll = async (event?: Event) => {
      if (disposed || polling || document.visibilityState === "hidden" || !cadence.due(Boolean(event))) return;
      polling = true;
      const version = decisionVersion.current;
      try {
        const latest = await spyFetch<Page<Listing>>("/listings?" + apiQuery(options).toString(), { signal: controller.signal });
        if (disposed || version !== decisionVersion.current) return;
        const previous = rows as Page<Listing> | null;
        const next = previous ? reconcilePickedPage(previous, latest) : latest;
        const active = pickedPollInterval(latest.items) === 15_000 ||
          latest.items.some(item => Boolean(item.videoUgc?.regeneratingAspectRatios?.length) ||
            ["pending", "processing", "retry", "running"].includes(item.videoUgc?.status || ""));
        cadence.record(next === previous ? "same" : "changed", active);
        if (next !== previous) setTableResult(current => {
          if (current?.requestKey !== requestKey || current.data !== previous) return current;
          return { ...current, data: next };
        });
      } catch {
        cadence.record("failed", false);
        // Preserve the last confirmed receipt on transient sync/API failures.
      } finally { polling = false; }
    };
    const interval = window.setInterval(poll, pickedPollDelay);
    // Eligible day views already check the lightweight Scout aggregates on
    // focus. Keep their timer for Design progress, but avoid a duplicate
    // table request whenever focus fires. Picked and all-day views need
    // the immediate receipt/media refresh independently.
    // Eligible day views use their lightweight focus poll when both facets
    // are current. Fall back to the table when facets are unavailable.
    const refreshOnFocus = options.pickState === "picked" || options.observedDay === "all" ||
      !facetPollReady;
    if (refreshOnFocus) {
      window.addEventListener("focus", poll);
      document.addEventListener("visibilitychange", poll);
    }
    return () => {
      disposed = true;
      controller.abort();
      window.clearInterval(interval);
      if (refreshOnFocus) {
        window.removeEventListener("focus", poll);
        document.removeEventListener("visibilitychange", poll);
      }
    };
  }, [requestKey, selectionScope, options, pickedPollDelay, facetPollReady, rows]);
  const refreshProductsOnly = useCallback(() => {
    const nextVersion = ++decisionVersion.current;
    setSavedVersion(nextVersion);
    setDecisionRefresh(nextVersion);
  }, []);
  const addBlacklist = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canManage || blacklistBusy) return;
    const phrases = blacklistInput.split(/[;,\n]+/).map(x => x.trim()).filter(Boolean);
    if (!phrases.length) return;
    setBlacklistBusy(true); setBlacklistError("");
    try {
      const result = await spyFetch<{ phrases: string[] }>("/blacklist", {
        method: "POST", body: JSON.stringify({ phrases }),
      });
      setBlacklist(result.phrases); setBlacklistInput("");
      selectTab("products", { blacklistView: true });
      refreshProductsOnly();
    } catch(e) {
      setBlacklistError(e instanceof Error ? e.message : "Cannot save blacklist");
      selectTab("products", { blacklistView: true });
    } finally {setBlacklistBusy(false);}
  };
  const removeBlacklist = async (phrase: string) => {
    if (!canManage || blacklistBusy) return;
    setBlacklistBusy(true); setBlacklistError("");
    try {
      const result = await spyFetch<{ phrases: string[] }>(
        "/blacklist/" + encodeURIComponent(phrase), { method: "DELETE" });
      setBlacklist(result.phrases); update({ page: 1 }); refreshProductsOnly();
    } catch(e) {
      setBlacklistError(e instanceof Error ? e.message : "Cannot remove phrase");
    } finally {setBlacklistBusy(false);}
  };
  const addWinKeywords = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canManage || winKeywordBusy) return;
    const keywords = winKeywordInput.split(/[;,\n]+/).map(value => value.trim()).filter(Boolean);
    if (!keywords.length) return;
    setWinKeywordBusy(true); setWinKeywordError("");
    try {
      const response = await spyFetch<{ keywords: string[] }>("/win-keywords", {
        method: "POST", body: JSON.stringify({ keywords }),
      });
      setWinKeywords(response.keywords); setWinKeywordInput("");
    } catch (err) {
      setWinKeywordError(err instanceof Error ? err.message : "Cannot save Win Keyword");
    } finally { setWinKeywordBusy(false); }
  };
  const removeWinKeyword = async (keyword: string) => {
    if (!canManage || winKeywordBusy) return;
    setWinKeywordBusy(true); setWinKeywordError("");
    try {
      const response = await spyFetch<{ keywords: string[] }>("/win-keywords", {
        method: "DELETE", body: JSON.stringify({ keyword }),
      });
      setWinKeywords(response.keywords);
    } catch (err) {
      setWinKeywordError(err instanceof Error ? err.message : "Cannot remove Win Keyword");
    } finally { setWinKeywordBusy(false); }
  };
  const queuePreviouslyPicked = async () => {
    if (!canManage || extractionBackfillBusy || !extraction?.enabled) return;
    setExtractionBackfillBusy(true);
    setExtractionBackfillMessage("");
    try {
      const batchSize = 200; // queue-only, never changes the worker's daily claim cap
      const result = await spyFetch<{
        created: number; ready: number; blocked?: string;
        skipped_no_source: number;
      }>("/extractions/backfill", {
        method: "POST", body: JSON.stringify({ limit: batchSize, dry_run: false, queue_only: true }),
      });
      setExtractionBackfillMessage("Đã bổ sung " + result.created + " job Picked chưa có vào hàng đợi · " +
        result.skipped_no_source + " ảnh thiếu nguồn. Hạn mức xử lý/ngày không đổi.");
      setRefresh(previous => previous + 1);
    } catch (err) {
      setExtractionBackfillMessage(err instanceof Error ? err.message : "Cannot queue Picked designs");
    } finally {
      setExtractionBackfillBusy(false);
    }
  };
  const backfillTikTokListings = async () => {
    if (!canManage || tiktokBackfillBusy || !tiktokOverview?.enabled) return;
    setTiktokBackfillBusy(true); setTiktokBackfillMessage("");
    try {
      const out = await spyFetch<{created: number; ready: number; missing_image: number}>(
        "/tiktok-listings/backfill", {
          method: "POST", body: JSON.stringify({limit: 5, dry_run: false}),
        });
      setTiktokBackfillMessage("Đã tạo " + out.created + " job TikTok Listing · " +
        out.missing_image + " sản phẩm thiếu ảnh nguồn. Nội dung chỉ là bản nháp.");
      setRefresh(old => old + 1);
    } catch (e) {
      setTiktokBackfillMessage(e instanceof Error ? e.message : "Cannot queue TikTok listings");
    } finally {
      setTiktokBackfillBusy(false);
    }
  };
  const confirmDecision = useCallback((ids: string[]) => {
    // Remove only acknowledged rows, in their original view. Do not change
    // the current page, tab, search or filters when a slow PUT completes.
    const removed = new Set(ids);
    setTableResult(current => {
      if (current?.selectionScope !== selectionScope || !current.data) return current;
      const page = current.data as Page<Listing>;
      const items = page.items.filter(item => !removed.has(item.listingKey));
      const count = page.items.length - items.length;
      if (!count) return current;
      return {...current, data: {...page, items, total: Math.max(0, page.total - count)}};
    });
    setSavedVersion(++decisionVersion.current);
  }, [selectionScope]);
  const decide = useCallback(async (item: Listing, action: "pick" | "later", garments?: GarmentCode[]) => {
    const key = item.listingKey;
    if (!canManage || bulkBusy || tiktokSelectedBusy || inFlight.current.has(key) ||
        (action === "later" && (item.picked || item.laterAutoKeyword))) return;
    inFlight.current.set(key, action);
    setPending(new Map(inFlight.current));
    const report = action === "pick" ? setPickError : setLaterError;
    report("");
    const field = action === "pick" ? "picked" : "later";
    const desired = !item[field];
    const bodyPayload: Record<string, unknown> = { [field]: desired };
    if (action === "pick" && desired && garments?.length) {
      bodyPayload.garments = garments;
    }
    try {
      const result = await spyFetch<{listingKey: string; picked?: boolean; later?: boolean}>(
        "/listings/" + encodeURIComponent(key) + "/" + action, {
          method: "PUT", body: JSON.stringify(bodyPayload),
        });
      if (result.listingKey !== key || result[field] !== desired) {
        throw new Error("CAM chưa xác nhận thay đổi");
      }
      confirmDecision([key]);
    } catch (error) {
      report("#" + key + " · " + (error instanceof Error ? error.message : "Không thể lưu"));
    } finally {
      inFlight.current.delete(key);
      setPending(new Map(inFlight.current));
    }
  }, [canManage, bulkBusy, tiktokSelectedBusy, confirmDecision]);
  const togglePicked = useCallback((item: Listing) => {
    if (!canManage || bulkBusy || tiktokSelectedBusy || inFlight.current.has(item.listingKey)) return;
    if (!item.picked) {
      setBundleModalError("");
      setPickModal({ mode: "single", item });
      return;
    }
    void decide(item, "pick");
  }, [canManage, bulkBusy, tiktokSelectedBusy, decide]);
  const toggleLater = useCallback((item: Listing) => decide(item, "later"), [decide]);
  const openAppendGarmentModal = useCallback((item: Listing) => {
    if (!canManage || !item.picked) return;
    setBundleModalError("");
    setPickModal({ mode: "append", item });
  }, [canManage]);
  const handleAdvanceBundle = useCallback(async (item: Listing, sku: GarmentCode) => {
    if (!canManage || advancingListingKey) return;
    setAdvancingListingKey(item.listingKey);
    setPickError("");
    try {
      await advancePickedGarmentBundle(item.listingKey, sku);
      setRefresh(v => v + 1);
    } catch (err) {
      setPickError("#" + item.listingKey + " · " + (err instanceof Error ? err.message : "Không thể mở khóa bộ kế tiếp"));
    } finally {
      setAdvancingListingKey(null);
    }
  }, [canManage, advancingListingKey]);
  const executeBulkDecision = async (action: "pick" | "later", ids: string[], garments?: GarmentCode[]) => {
    if (!selectable || options.pickState !== "eligible" || !canManage || bulkBusy ||
      inFlight.current.size || !ids.length) return;
    setBulkBusy(true); setBulkError(""); setBulkMessage("");
    try {
      const payload: Record<string, unknown> = { action, listingKeys: ids };
      if (action === "pick" && garments?.length) payload.garments = garments;
      const result = await spyFetch<{
        requested: number; applied: number; appliedListingKeys: string[]; skippedCount: number;
        skipped: Array<{listingKey: string; reason: string}>;
      }>("/listings/bulk", {
        method: "POST", body: JSON.stringify(payload),
      });
      const label = action === "pick"
        ? ("Picked" + (garments?.length ? ` (${garments.join(" → ")})` : ""))
        : "Later";
      let skipDetail = "";
      if (result.skippedCount > 0) {
        const counts = new Map<string, number>();
        for (const entry of result.skipped || []) {
          counts.set(entry.reason, (counts.get(entry.reason) ?? 0) + 1);
        }
        const reasonLabels: Record<string, string> = {
          later_limit_reached: "đạt giới hạn Later mẫu",
          already_later: "đã ở Later",
          already_picked: "đã Picked",
          must_unpick_first: "cần bỏ Pick trước",
          automatic_later: "tự động Later theo mùa",
          not_eligible: "không đủ điều kiện",
        };
        const breakdown = Array.from(counts.entries())
          .map(([code, cnt]) => `${cnt} ${reasonLabels[code] || code}`)
          .join(", ");
        skipDetail = breakdown
          ? ` · Bỏ qua ${result.skippedCount} (${breakdown}).`
          : ` · Bỏ qua ${result.skippedCount} không đủ điều kiện.`;
      } else {
        skipDetail = ".";
      }
      setBulkMessage("Đã chuyển " + result.applied + "/" + result.requested +
        " sản phẩm sang " + label + skipDetail);
      setSelectedListings(new Set());
      confirmDecision(result.appliedListingKeys);
    } catch (error) {
      setBulkError(error instanceof Error ? error.message : "Cannot update selected listings");
    } finally {
      setBulkBusy(false);
    }
  };
  const applyBulk = async (action: "pick" | "later") => {
    const ids = pageListingKeys.filter(key => selectedListings.has(key));
    if (!selectable || options.pickState !== "eligible" || !canManage || bulkBusy ||
      inFlight.current.size || !ids.length) return;
    if (action === "pick") {
      setBundleModalError("");
      setPickModal({ mode: "bulk", listingKeys: ids });
      return;
    }
    await executeBulkDecision("later", ids);
  };
  const confirmGarmentModal = async (garments: GarmentCode[]) => {
    if (!pickModal || !garments.length) return;
    if (pickModal.mode === "single") {
      const targetItem = pickModal.item;
      setPickModal(null);
      await decide(targetItem, "pick", garments);
      return;
    }
    if (pickModal.mode === "bulk") {
      const ids = pickModal.listingKeys;
      setPickModal(null);
      await executeBulkDecision("pick", ids, garments);
      return;
    }
    setBundleActionBusy(true);
    setBundleModalError("");
    try {
      await updatePickedListingGarments(pickModal.item.listingKey, garments, "append");
      setPickModal(null);
      setRefresh(v => v + 1);
    } catch (err) {
      setBundleModalError(err instanceof Error ? err.message : "Không thể thêm bộ mẫu áo");
    } finally {
      setBundleActionBusy(false);
    }
  };
  const queueSelectedTikTok = async () => {
    if (!isPickedSelection || !canManage || !tiktokOverview?.enabled || tiktokSelectedBusy || inFlight.current.size ||
      !rows || selectedOnPage.length === 0 || selectedOnPage.length > 5) return;
    const currentRows = rows.items as Listing[];
    const candidates = selectedOnPage.map(key => currentRows.find(item =>
      item.listingKey === key && item.picked && canQueueTikTokDraft(activeRowTikTokStatus(item))))
      .filter((item): item is Listing => Boolean(item));
    if (!candidates.length) return;
    setTiktokSelectedBusy(true); setBulkMessage(""); setBulkError("");
    let created = 0;
    const failures: string[] = [];
    try {
      // Shared Gemini quota and retry limits remain enforced server-side.
      // Sequential requests avoid spikes and preserve an auditable result per row.
      for (const [index, item] of candidates.entries()) {
        setTiktokSelectedProgress("Đang tạo job " + (index + 1) + "/" + candidates.length);
        try {
          const rowSku = rowGarment(item);
          const rowStatus = activeRowTikTokStatus(item);
          await spyFetch("/listings/" + encodeURIComponent(item.listingKey) +
            (rowStatus === "failed"
              ? "/tiktok-listing/retry" : "/tiktok-listing/queue") + garmentQuerySuffix(rowSku), {method: "POST"});
          created++;
        } catch (error) {
          failures.push("#" + item.listingKey + ": " +
            (error instanceof Error ? error.message : "Không thể tạo job"));
        }
      }
      setBulkMessage("TikTok SEO: đã gửi " + created + "/" + candidates.length +
        " sản phẩm vào hàng đợi. Nội dung vẫn là bản nháp.");
      if (failures.length) setBulkError("Không xử lý được: " + failures.slice(0, 2).join(" · ") +
        (failures.length > 2 ? " và " + (failures.length - 2) + " sản phẩm khác." : ""));
      setSelectedListings(new Set());
      setRefresh(value => value + 1);
    } finally {
      setTiktokSelectedProgress(""); setTiktokSelectedBusy(false);
    }
  };
  const columns = useMemo(() => {
    if (options.tab === "products") return options.pickState === "picked"
      ? [SORTS.products[0], { id: "trademark", text: "TM" }, { id: "design", text: "Design" },
         { id: "redesign", text: "Redesign" }, { id: "listingImage", text: "Media" },
         { id: "tiktokListing", text: "TikTok SEO" },
         { id: "videoUgc", text: "Video UGC" }, ...SORTS.products.slice(1)]
      : options.pickState === "eligible"
        ? [SORTS.products[0], { id: "trademark", text: "Trademark" },
           { id: "design", text: "Design" }, { id: "redesign", text: "Redesign" }, ...SORTS.products.slice(1)]
        : SORTS.products;
    if (options.tab === "keywords") return SORTS.keywords;
    return SORTS.logs;
  }, [options.tab, options.pickState]);
  const inspectedListing = options.tab === "products" && rows?.items && inspectedKey
    ? (rows.items as Listing[]).find(item => item.listingKey === inspectedKey) ?? null : null;
  // Keep pagination shape stable while the next page is being fetched. Controls
  // stay disabled until the current request returns, so stale counts cannot navigate.
  const totalPages = Math.max(1, rows?.pages ||
    (loading ? tableResult?.data?.pages : null) || 1);
  const sortColumn = (id: string) => {
    const firstDirection = ["pageTitle", "keywordSms", "badge", "keyword", "source"].includes(id)
      ? "asc" : "desc";
    update({
      sort: id, dir: options.sort === id
        ? (options.dir === "desc" ? "asc" : "desc") : firstDirection,
    });
  };
  const activeTab = options.tab;
  const isBlacklistView = activeTab === "products" && options.blacklistView;
  const isWinKeywordsView = activeTab === "products" && options.winKeywordsView;
  // Show actual server-side product filters, not the sort or current page.
  // Keep the Picked/Later scope when clearing a narrow search or day selection.
  const activeProductFilters: string[] = [];
  if (activeTab === "products" && !isBlacklistView && !isWinKeywordsView) {
    if (options.marketplace !== "all") {
      activeProductFilters.push("Sàn: " + (options.marketplace === "amazon" ? "Amazon" : "Etsy"));
    }
    if (options.observedDay !== "all") {
      const date = options.observedDay;
      const dayLabel = date === clockDay ? "Hôm nay"
        : date === recentObservedDays(clockDay)[1] ? "Hôm qua"
          : date.split("-").reverse().join("/");
      activeProductFilters.push("Ngày: " + dayLabel);
    }
    if (options.group) {
      const groupName = dayGroups?.day === options.observedDay &&
        dayGroups.pick_state === options.pickState
        ? dayGroups.items.find(item => item.key === options.group)?.label
        : undefined;
      activeProductFilters.push("Nhóm: " + (groupName || options.group));
    }
    if (options.q.trim()) activeProductFilters.push("Tìm: " + options.q.trim());
    if (options.tm) activeProductFilters.push("TM: " + (options.tm === "hide_live" ? "Ẩn TM đỏ" : options.tm));
    if (options.badge) activeProductFilters.push("Badge: " + options.badge);
    if (options.source) activeProductFilters.push("Nguồn: " + options.source);
    if (options.sessionId) activeProductFilters.push("Session: " + options.sessionId);
    // "active" is the default Picked view, including after clearing filters.
    // Do not trap an empty default view in a repeated Clear filters action.
    if (isPickedSelection && options.listingIdeas !== "all" && options.listingIdeas !== "active")
      activeProductFilters.push("Listing Ideas: " + LISTING_IDEA_VIEWS.find(item => item.id === options.listingIdeas)?.label);
  }
  const facetDayLabel = options.observedDay === "all" ? "Tất cả ngày"
    : options.observedDay === clockDay ? "Hôm nay"
    : options.observedDay === recentObservedDays(clockDay)[1] ? "Hôm qua"
    : options.observedDay.split("-").reverse().join("/");
  const facetGroupLabel = options.group
    ? (dayGroups?.day === options.observedDay &&
        dayGroups.pick_state === options.pickState
        ? dayGroups.items.find(item => item.key === options.group)?.label
        : null) || options.group
    : "Tất cả nhóm";
  const clearProductFilters = () => {
    cancelPendingSearch();
    setTypedSearch("");
    update({ q: "", marketplace: "all", observedDay: "all", group: "", tm: "", badge: "",
      source: "", sessionId: "", listingIdeas: "active" });
  };
  // Render only buckets actually returned while upgrading 10-, 14-, and
  // 28-day API releases. Never show fabricated unloaded days.
  const visibleDayCount = observedDays?.pick_state === facetScope
    ? Math.min(28, observedDays.items.length) : 10;
  const dailyCards = recentObservedDays(clockDay).slice(0, visibleDayCount).map((day, index) => {
    const bucket = observedDays?.pick_state === facetScope
      ? observedDays.items.find(item => item.day === day) : undefined;
    return {
      day, index, count: bucket?.count ?? null,
      pickedCount: bucket?.pickedCount ?? null,
    };
  });
  const filteredBlacklist = blacklist.filter(phrase =>
    phrase.toLowerCase().includes(typedSearch.trim().toLowerCase()));
  const filteredWinKeywords = winKeywords.filter(keyword =>
    keyword.toLocaleLowerCase().includes(typedSearch.trim().toLocaleLowerCase()));
  const selectTab = (tab: VisibleSpyTab, filters: Partial<Options> = {}) => {
    cancelPendingSearch();
    setTypedSearch("");
    update({
      tab, q: "", sessionId: "", source: "", badge: "", group: "", tm: "",
      status: "", level: "", phase: "", pickState: "eligible", listingIdeas: "active",
      blacklistView: false, winKeywordsView: false, galleryMode: false,
      // Each product KPI card starts at Today + All groups, not the previous date/theme.
      observedDay: clockDay,
      sort: tab === "products" ? "observedAt" : tab === "logs" ? "at" : "updatedAt",
      dir: "desc", page: 1, ...filters,
    });
  };
  const pickedCardTooltip = [
    extraction ? (extraction.enabled
      ? `Extract ${extraction.claimed_today}/${extraction.daily_cap} · Queue ${extraction.queued} · PNG ${extraction.needs_review_today} · AI ${extraction.needs_ai_today}`
      : "Image Agent off") : "Image Agent status unavailable",
    summary?.picked_images
      ? `URL ảnh: ${summary.picked_images.missing.toLocaleString("vi-VN")} thiếu · ${summary.picked_images.complete.toLocaleString("vi-VN")} đủ`
      : null,
  ].filter(Boolean).join(" · ");
  const overviewCards: {
    title: string; value: number | string | null | undefined;
    tone: string; tab: VisibleSpyTab; filters?: Partial<Options>; selected: boolean;
  }[] = [
    { title: "Eligible listings", value: summary?.listings,
      tone: "total", tab: "products", filters: { observedDay: clockDay },
      selected: activeTab === "products" && !isBlacklistView && !isWinKeywordsView &&
        options.pickState === "eligible" && !options.source },
    { title: "Picked", value: summary?.picked ?? 0,
      tone: "picked", tab: "products", filters: { pickState: "picked", observedDay: "all" },
      selected: activeTab === "products" && !isBlacklistView && !isWinKeywordsView &&
        options.pickState === "picked" && !options.galleryMode },
    { title: "Later", value: summary?.later ?? 0,
      tone: "later", tab: "products", filters: { pickState: "later" },
      selected: activeTab === "products" && !isBlacklistView && !isWinKeywordsView &&
        options.pickState === "later" },
    { title: "Blacklist", value: blacklist.length,
      tone: "blacklist", tab: "products", filters: { blacklistView: true },
      selected: isBlacklistView },
    { title: "Win Keyword", value: winKeywords.length,
      tone: "win-keyword", tab: "products", filters: { winKeywordsView: true },
      selected: isWinKeywordsView },
  ];
  const formatCount = (value: number | string | null | undefined) =>
    typeof value === "number" ? value.toLocaleString("vi-VN") : value ?? "—";
  const activeCard = overviewCards.find(card => card.selected);
  const viewLabel = options.galleryMode ? "Gallery" : "Danh sách";
  const listedCount = formatCount(summary?.picked_ideas?.listed);
  const discardedCount = formatCount(summary?.picked_ideas?.discarded);
  const smsCounts = `SMS Opening ${listedCount} · SMS Discard ${discardedCount}`;
  const markets = ([
    { id: "all", label: "Tất cả" },
    { id: "etsy", label: "Etsy" },
    { id: "amazon", label: "Amazon" },
  ] as const).map(market => ({
    ...market,
    count: options.pickState === "eligible"
      ? summary?.marketplace_counts?.[market.id]?.toLocaleString("vi-VN") : undefined,
  }));
  const selectMarket = (marketplace: MarketplaceScope) => {
    if (marketplace !== options.marketplace) update({ marketplace });
  };
  const fitProductViewport = activeTab === "products" && !isBlacklistView && !isWinKeywordsView;
  return <main className={"etsy-spy-page" + (fitProductViewport ? " etsy-product-viewport" : "")}>
    <section id="etsy-spy-workspace"
      className="etsy-stage-canvas" aria-label="Tiktok Spy workspace">
        <WorkspacePageHeader route="etsy-spy" title="TikTok Spy" className="etsy-spy-topbar"
          eyebrow="MARKET INTELLIGENCE"
          description={activeTab === "products" ? "" : activeTab === "keywords"
            ? "Follow discovered keyword branches, priorities and source evidence."
              : "Monitor Windows Scout synchronization, warnings and processing errors."}
          titleAddon={<h2 className="etsy-spy-context">
            {activeTab === "products" ? "Product Intelligence" : TABS.find(tab => tab.id === activeTab)?.title}
          </h2>}
          center={<>
            <section className="etsy-stats" aria-label="Tiktok Spy overview filters">
              {overviewCards.map((card, index) => <button type="button"
                className={`etsy-stat etsy-stat-${card.tone}${card.selected ? " active" : ""}`}
                key={card.title} aria-pressed={card.selected}
                title={card.title === "Picked"
                  ? `View picked records · ${smsCounts} · ${pickedCardTooltip}`
                  : `View ${card.title.toLowerCase()} records`}
                onClick={() => selectTab(card.tab, card.filters)}>
                <span className="etsy-stat-primary">
                  <span className="etsy-stat-heading">
                    <span className="etsy-stat-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={SUMMARY_ICONS[index] || SUMMARY_ICONS[0]} /></svg></span>
                    <span>{card.title}</span>
                  </span>
                  <strong>{formatCount(card.value)}</strong>
                </span>
                {card.tone === "picked" && <span className="etsy-picked-idea-counts">
                  <span className="etsy-picked-idea-count is-listed" title="SMS Opening · Sản phẩm Picked đã có Idea (không thuộc nhóm Discard / Deleted)">
                    <span className="etsy-picked-idea-label">SMS Opening</span>
                    <b data-picked-idea-count="listed">{listedCount}</b>
                  </span>
                  <span className="etsy-picked-idea-count is-discarded" title="SMS Discard · Sản phẩm Picked thuộc nhóm Discard / Deleted">
                    <span className="etsy-picked-idea-label">SMS Discard</span>
                    <b data-picked-idea-count="discarded">{discardedCount}</b>
                  </span>
                </span>}
              </button>)}
            </section>
            <div className="etsy-compact-view-field">
              <span aria-hidden="true">{activeCard
                ? (activeCard.tone === "total" ? "Eligible" : activeCard.title) + " · " + formatCount(activeCard.value)
                : viewLabel}</span>
              <select className="etsy-compact-view" aria-label="Chọn danh sách"
                value={activeCard?.tone ?? ""}
                onChange={event => {
                  const card = overviewCards.find(item => item.tone === event.target.value);
                  if (card) selectTab(card.tab, card.filters);
                }}>
                <option value="" disabled>{viewLabel}</option>
                {overviewCards.map(card => <option key={card.tone} value={card.tone}>
                  {card.title} · {formatCount(card.value)}{card.tone === "picked" ? " · " + smsCounts : ""}
                </option>)}
              </select>
            </div>
            {showProductFacets && <>
              <div className="etsy-marketplace-bar" role="group" aria-label="Lọc sàn thương mại">
                {markets.map(mkt => {
                  const active = options.marketplace === mkt.id;
                  return <button type="button" key={mkt.id}
                    className={"etsy-marketplace-pill is-" + mkt.id + (active ? " active" : "")}
                    data-marketplace-filter={mkt.id} aria-pressed={active}
                    onClick={() => selectMarket(mkt.id)}>
                    <span className="etsy-marketplace-pill-name">{mkt.label}</span>
                    {mkt.count && <strong className="etsy-marketplace-pill-count">{mkt.count}</strong>}
                  </button>;
                })}
              </div>
              <select className="etsy-compact-market" aria-label="Lọc sàn thương mại"
                value={options.marketplace} onChange={event => selectMarket(event.target.value as MarketplaceScope)}>
                {markets.map(mkt => <option key={mkt.id} value={mkt.id}>
                  {mkt.label}{mkt.count && " · " + mkt.count}
                </option>)}
              </select>
            </>}
          </>}
          actions={<SpyTools searching={Boolean(typedSearch)}>
            <ScoutMonitor />
            <MuseMonitor />
            <a className="etsy-btn etsy-mcp-trigger" href="/settings/mcp"
              title="MCP Connection & API Keys (Antigravity, Cursor, Claude, Codex)">MCP</a>
            {activeTab === "products" && !isWinKeywordsView && <form className="etsy-blacklist-form"
              onSubmit={addBlacklist} aria-label="Blacklist product title phrases">
              <span className="etsy-blacklist-icon" aria-hidden="true">⊘</span>
              <input type="text" aria-label="Add blacklist phrases" value={blacklistInput}
                onChange={event => setBlacklistInput(event.target.value)}
                placeholder={canManage ? "Blacklist" : "Blacklist (read only)"}
                title="Enter to blacklist phrases; separate multiple phrases with commas"
                disabled={!canManage || blacklistBusy} maxLength={400}/>
            </form>}
            {isWinKeywordsView && <form className="etsy-blacklist-form etsy-win-keyword-form"
              onSubmit={addWinKeywords} aria-label="Win Keyword list">
              <span className="etsy-blacklist-icon" aria-hidden="true">☆</span>
              <input type="text" aria-label="Add Win Keyword" value={winKeywordInput}
                onChange={event => setWinKeywordInput(event.target.value)}
                placeholder={canManage ? "Win Keyword" : "Win Keyword (read only)"}
                title="Press Enter to save phrases; separate multiple phrases with commas"
                disabled={!canManage || winKeywordBusy} maxLength={400} />
            </form>}
            <div className="etsy-search-box">
              <svg className="etsy-search-svg" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></svg>
              <input type="search" aria-label="Search Spy records"
                title={isBlacklistView ? "Tìm cụm từ bị chặn" : isWinKeywordsView ? "Tìm Win Keyword" :
                  activeTab === "logs" ? "Tìm trong nhật ký" : "Tìm từ khóa, sản phẩm hoặc Listing ID"}
                placeholder={isBlacklistView ? "Search blocked phrases…" :
                  isWinKeywordsView ? "Search saved Win Keywords…" :
                  activeTab === "logs" ? "Search message or stack…" : "Tìm kiếm"}
                value={typedSearch} onChange={event => setTypedSearch(event.target.value)} />
            </div>
          </SpyTools>}
        />
        {activeTab === "products" && !showProductFacets && <div className="etsy-facet-context">
          {options.galleryMode
            ? "Gallery ảnh đã lưu · tất cả ngày · gồm sản phẩm Later · tự cập nhật 15 giây · chỉ xem."
            : isBlacklistView
            ? "Blacklist · quản lý cụm từ bị chặn, không sử dụng phân nhóm sản phẩm theo ngày."
            : "Win Keyword · danh sách ghi chú keyword, không sử dụng phân nhóm sản phẩm theo ngày."}
        </div>}
        {isBlacklistView ? <section className="etsy-blacklist-panel"
          aria-label="Blacklist keyword management" aria-labelledby="etsy-blacklist-heading">
          <div className="etsy-blacklist-panel-header">
            <div>
              <h2 id="etsy-blacklist-heading">Blacklist <span>({blacklist.length})</span></h2>
              <p>Products containing these phrases are excluded from Eligible listings and future Scout searches.
                Add phrases using the Blacklist field beside Search, then press Enter.</p>
            </div>
            <span className="etsy-blacklist-panel-counter">{blacklist.length} blocked</span>
          </div>
          {blacklistError && <p className="etsy-blacklist-error" role="alert">{blacklistError}</p>}
          {filteredBlacklist.length > 0 ?
            <div className="etsy-blacklist-chips" aria-label="Active blacklist phrases">
              {filteredBlacklist.map(phrase => <span className="etsy-blacklist-chip" key={phrase}>
                {phrase}{canManage && <button type="button"
                  aria-label={"Remove blacklist " + phrase}
                  disabled={blacklistBusy} onClick={() => removeBlacklist(phrase)}>×</button>}
              </span>)}
            </div> :
            <p className="etsy-blacklist-empty">{blacklist.length
              ? "No blocked phrases match your search."
              : "Blacklist is empty. Enter a keyword phrase above and press Enter."}</p>}
        </section> : isWinKeywordsView ? <section className="etsy-blacklist-panel etsy-win-keyword-panel"
          aria-label="Win Keyword management" aria-labelledby="etsy-win-keyword-heading">
          <div className="etsy-blacklist-panel-header">
            <div>
              <h2 id="etsy-win-keyword-heading">Win Keyword <span>({winKeywords.length})</span></h2>
              <p>Save keywords for reference. These entries do not affect Scout or product filtering.
                Add keywords using the Win Keyword field above and press Enter.</p>
            </div>
            <span className="etsy-blacklist-panel-counter">{winKeywords.length} saved</span>
          </div>
          {winKeywordError && <p className="etsy-blacklist-error" role="alert">{winKeywordError}</p>}
          {filteredWinKeywords.length > 0 ?
            <div className="etsy-blacklist-chips" aria-label="Saved Win Keywords">
              {filteredWinKeywords.map(keyword => <span className="etsy-blacklist-chip" key={keyword}>
                {keyword}{canManage && <button type="button"
                  aria-label={"Remove Win Keyword " + keyword}
                  disabled={winKeywordBusy} onClick={() => removeWinKeyword(keyword)}>×</button>}
              </span>)}
            </div> :
            <p className="etsy-blacklist-empty">{winKeywords.length
              ? "No Win Keywords match your search."
              : "No Win Keywords yet. Enter a keyword phrase above and press Enter."}</p>}
        </section> : <>
    {SHOW_ETSY_OPERATIONS_PANELS && activeTab === "products" && options.pickState === "picked" && !options.galleryMode &&
      !isBlacklistView && !isWinKeywordsView && <section className="etsy-extraction-backfill"
        aria-label="Picked design extraction queue">
        <div>
          <strong>Picked → Transparent PNG</strong>
          <small>Fast Extraction trước · AI khi ảnh khó · xác minh quyền sử dụng trước khi in.</small>
        </div>
        <button type="button" disabled={!canManage || !extraction?.enabled ||
          extractionBackfillBusy || extraction.storage?.ready !== true}
          onClick={queuePreviouslyPicked}>
          {extractionBackfillBusy ? "Đang tạo hàng đợi…" :
            "Backfill Picked chưa có job"}
        </button>
        {extractionBackfillMessage && <span role="status">{extractionBackfillMessage}</span>}
      </section>}
    {SHOW_ETSY_OPERATIONS_PANELS && activeTab === "products" && options.pickState === "picked" && !options.galleryMode &&
      !isBlacklistView && !isWinKeywordsView && <section className="etsy-extraction-backfill"
        aria-label="Picked TikTok listing skill queue">
        <div>
          <strong>TikTok Shop Listing Optimizer</strong>
          <small>Chọn tối đa 5 dòng bên dưới để tạo đúng sản phẩm, hoặc backfill 5 Picked
            chưa có job. Bản nháp cần duyệt, không tự đăng.
            {tiktokOverview?.ytrends_enabled
              ? " YTrends cung cấp dữ liệu nghiên cứu Etsy; không phải số liệu TikTok Shop."
              : " Nghiên cứu YTrends hiện tắt."}</small>
        </div>
        <button type="button" disabled={!canManage || !tiktokOverview?.enabled || tiktokBackfillBusy}
          onClick={backfillTikTokListings}>
          {tiktokBackfillBusy ? "Đang tạo job…" : "Backfill 5 chưa chạy"}
        </button>
        {tiktokOverview && <span className="etsy-tiktok-status-summary">
          {!tiktokOverview.enabled ? "Worker · OFF" : tiktokOverview.auto_on_pick
            ? "Auto on Pick · ON" : "Pilot mode · Manual only"}
          {" · " + (tiktokOverview.counts?.completed || 0) + " đã tạo" +
            " · " + (tiktokOverview.counts?.pending || 0) + " đang chờ" +
            " · " + (tiktokOverview.counts?.processing || 0) + " đang chạy" +
            " · " + (tiktokOverview.counts?.failed || 0) + " lỗi"}
        </span>}
        {tiktokBackfillMessage && <span role="status">{tiktokBackfillMessage}</span>}
      </section>}
    {pickError && <div role="alert" className="etsy-error">Cannot update Pick: {pickError}</div>}
    {laterError && <div role="alert" className="etsy-error">Cannot update Later: {laterError}</div>}
    {bulkError && <div role="alert" className="etsy-error">Không thể cập nhật sản phẩm đã chọn: {bulkError}</div>}
    {bulkMessage && <div role="status" className="etsy-bulk-feedback">{bulkMessage}</div>}
    {selectable && !loading && selectedOnPage.length > 0 && <section
      className="etsy-bulk-bar has-selection"
      aria-label={isPickedSelection ? "Tạo TikTok SEO cho Picked đã chọn" :
        "Thao tác hàng loạt cho sản phẩm Etsy"}>
      <div className="etsy-bulk-indicator" aria-live="polite">
        <strong>{selectedOnPage.length + " đã chọn"}</strong>
      </div>
      <div className="etsy-bulk-actions">
        {isPickedSelection ? <button type="button" className="etsy-btn etsy-primary"
          onClick={() => void queueSelectedTikTok()}
          disabled={!canManage || !tiktokOverview?.enabled || tiktokSelectedBusy || bulkBusy || pending.size > 0}>
          {tiktokSelectedBusy ? "Đang gửi…" :
            "Tạo TikTok SEO (" + selectedOnPage.length + "/5)"}
        </button> : <>
          <button type="button" className="etsy-btn etsy-primary" onClick={() => applyBulk("pick")}
            disabled={!canManage || bulkBusy || pending.size > 0}>
            <span aria-hidden="true">✓</span> Pick ({selectedOnPage.length})
          </button>
          <button type="button" className="etsy-btn etsy-bulk-later" onClick={() => applyBulk("later")}
            disabled={!canManage || bulkBusy || pending.size > 0}>
            <span aria-hidden="true">◷</span> Later ({selectedOnPage.length})
          </button>
        </>}
        <button type="button" className="etsy-bulk-clear"
          disabled={bulkBusy || tiktokSelectedBusy}
          onClick={() => updatePageSelection(false)}>Bỏ chọn</button>
      </div>
      {isPickedSelection && tiktokSelectedProgress &&
        <span role="status" className="etsy-tiktok-batch-progress">{tiktokSelectedProgress}</span>}
    </section>}
        {showProductFacets && <section className="etsy-facet-explorer"
          aria-label="Bộ lọc ngày và nhóm sản phẩm">
          <div className="etsy-adaptive-controls">
            <button type="button" id="etsy-facet-toggle"
              className="etsy-facet-toggle" aria-controls="etsy-facet-details"
              aria-expanded={facetsExpanded} onClick={() => setFacetsExpanded(open => !open)}>
              <span className="etsy-facet-toggle-copy">
                <strong>Ngày và nhóm sản phẩm</strong>
                <small title={facetDayLabel + " · " + facetGroupLabel}>
                  {facetDayLabel} · {facetGroupLabel}
                </small>
              </span>
              <span aria-hidden="true" className="etsy-facet-chevron">{facetsExpanded ? "⌃" : "⌄"}</span>
            </button>
            <div className="etsy-adaptive-quick-actions">
              {(options.pickState === "eligible" || options.pickState === "picked") && (
                <button
                  type="button"
                  className={"etsy-tm-quick-filter" + (options.tm === "hide_live" ? " active" : "")}
                  aria-pressed={options.tm === "hide_live"}
                  title="Ẩn các mẫu dính Trademark hoặc Bản quyền đỏ trên Title / PNG Design đã tách"
                  onClick={() => update({ tm: options.tm === "hide_live" ? "" : "hide_live" })}
                >
                  Ẩn TM đỏ
                </button>
              )}
              <label htmlFor="etsy-quick-sort">Sắp xếp</label>
              <select id="etsy-quick-sort" aria-label="Sắp xếp sản phẩm"
                value={columns.some(column => column.id === options.sort) || (options.pickState === "picked" && isMediaSort(options.sort)) ? options.sort : "observedAt"}
                onChange={event => update({ sort: event.target.value, dir: "desc" })}>
                <option value="observedAt">Mới quan sát</option>
                <option value="views24h">Views / 24h</option>
                <option value="bought24h">Bought / 24h</option>
                <option value="inCarts">Carts</option>
                <option value="badge">Badge Etsy</option>
                <option value="pageTitle">Tên sản phẩm</option>
                <option value="keywordSms">Keyword SMS · A–Z</option>
                <option value="listingIdeas">Listing Ideas · mã Idea</option>
                {options.pickState !== "later" && <option value="design">Design · job hoàn tất</option>}
                {options.pickState === "picked" && <>
                  <option value="tiktokListing">TikTok SEO · trạng thái</option>
                  <option value="listingImage">Media · tổng số ảnh</option>
                  <option value="listingImageMuse">Media · số ảnh Muse</option>
                  <option value="listingImageRecent">Media · ảnh mới lưu gần nhất</option>
                  <option value="listingImageExtension">Media · số ảnh Extension</option>
                  <option value="videoUgc">Video UGC · số video đã lưu</option>
                </>}
              </select>
              <button type="button" className="etsy-adaptive-sort-direction"
                aria-label={options.dir === "desc" ? "Sắp xếp tăng dần" : "Sắp xếp giảm dần"}
                title={options.dir === "desc" ? "Đổi sang tăng dần" : "Đổi sang giảm dần"}
                onClick={() => update({ dir: options.dir === "desc" ? "asc" : "desc" })}>
                <span aria-hidden="true">{options.dir === "desc" ? "↓" : "↑"}</span>
              </button>
              <button type="button" className="etsy-adaptive-jump"
                onClick={() => document.getElementById("etsy-product-results")?.scrollIntoView?.({
                  behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
                    ? "auto" : "smooth", block: "start",
                })}>
                Đến danh sách <span aria-hidden="true">↓</span>
              </button>
            </div>
          </div>
          <div id="etsy-facet-details"
            className={"etsy-facet-details" + (facetsExpanded ? " is-open" : "")}>
          <section className="etsy-observed-days"
            aria-label={"Phân loại " + facetScope + " theo ngày, 06:00 đến 06:00 giờ Việt Nam"}>
            <ObservedDayCarousel>
              {dailyCards.map(({ day, index, count, pickedCount }) => {
                const label = index === 0 ? "Hôm nay" : index === 1 ? "Hôm qua"
                  : day.slice(8, 10) + "/" + day.slice(5, 7);
                const selected = options.observedDay === day;
                // A genuinely empty day is muted, but a loading day is not.
                // Eligible has two activity counters: either one can be useful.
                const dayLoaded = count !== null &&
                  (facetScope !== "eligible" || pickedCount !== null);
                const hasActivity = dayLoaded &&
                  (count > 0 || (facetScope === "eligible" && (pickedCount ?? 0) > 0));
                const activityState = !dayLoaded ? "loading"
                  : hasActivity ? "nonempty" : "empty";
                const statusLabel = facetScope === "eligible" ? "Khả dụng"
                  : facetScope === "picked" ? "Picked" : "Later";
                const dateBasis = facetScope === "picked" ? "ngày Pick"
                  : facetScope === "later" ? "ngày phân loại Later" : "ngày quan sát";
                const dateRange = "06:00 ngày " + day + " đến trước 06:00 ngày tiếp theo (GMT+7)";
                return <button type="button" key={day}
                  className={"etsy-observed-day" + (selected ? " active" : "") +
                    (activityState === "empty" ? " is-empty" :
                      activityState === "nonempty" ? " has-activity" : " is-loading")}
                  data-observed-day={day} data-pick-state={facetScope}
                  data-day-activity={activityState} aria-pressed={selected}
                  aria-label={label + ": " + (count ?? "Chưa tải") + " " + statusLabel +
                    (facetScope === "eligible" ? ", " + (pickedCount ?? "Chưa tải") + " sản phẩm đã Pick" : "") +
                    "; " + dateRange + ". Nhấn để lọc theo " + dateBasis}
                  title={"Ngày " + day + " · " + dateBasis + " · " + dateRange}
                  onClick={() => update({ observedDay: selected ? "all" : day, group: "" })}>
                  <span className="etsy-observed-day-label">{label}</span>
                  <span className="etsy-observed-day-metrics">
                    <span className="etsy-observed-day-eligible">
                      <strong>{count === null ? "—" : count.toLocaleString("vi-VN")}</strong>
                      <small>{statusLabel}</small>
                    </span>
                    {facetScope === "eligible" && <span className={"etsy-observed-day-pick" + (pickedCount ? " has-picks" : "")}>
                      <strong>{pickedCount === null ? "—" : pickedCount.toLocaleString("vi-VN")}</strong>
                      <small>Picked</small>
                    </span>}
                  </span>
                </button>;
              })}
            </ObservedDayCarousel>
          </section>
          </div>
        </section>}
    {activeTab === "products" && options.pickState === "later" && !isBlacklistView && !isWinKeywordsView &&
      <p className="etsy-later-help">Later groups similar design themes from your saved examples.
        Automatically matched products include a reason. Remove a seed to update its group,
        or dismiss one suggestion without affecting Scout.</p>}
    {error && <div role="alert" className="etsy-error">Cannot load Tiktok Spy data: {error}
      <button onClick={() => setRefresh(n => n + 1)}>Retry</button></div>}
    {activeTab !== "products" && <div className="etsy-table-section-header">
      <h2>{TABS.find(x => x.id === activeTab)?.title} <span>({activeTab === "keywords"
        ? (options.sessionId ? "Session" : summary?.keywords?.toLocaleString() ?? "—")
        : rows ? rows.total.toLocaleString() : "—"})</span></h2>
      <span className="etsy-table-count">{activeTab === "keywords"
        ? "Interactive Mindmap · grouped keywords · original Scout history preserved"
        : "Sorted and filtered from synchronized Windows data"}</span>
    </div>}
    {activeTab === "keywords" ?
      <KeywordTreeView sessionId={options.sessionId} search={options.q} status={options.status}
        sort={options.sort} direction={options.dir} refresh={refresh}
        canManage={canManage} onSort={sortColumn} />
      : <div className={"etsy-v2-results-layout" + (showProductFacets ? " has-occasion-sidebar" : "") + (inspectedListing ? " has-inspector" : "")}>
        {showProductFacets && (
          <section className="etsy-day-groups etsy-occasion-sidebar" aria-label={"Nhóm " + facetScope + " ngày " + (facetDay ?? "tất cả")}>
            <div className="etsy-occasion-heading"><strong>Occasion</strong><span>{
              facetDay === "all" ? "Tất cả ngày" :
              facetDay === clockDay ? "Hôm nay" :
              facetDay === recentObservedDays(clockDay)[1] ? "Hôm qua" :
              facetDay.slice(8, 10) + "/" + facetDay.slice(5, 7)
            }</span></div>
            {dayGroups?.day === facetDay && dayGroups.pick_state === facetScope && (dayGroups.listing_ideas ?? "") === facetIdeas ? (
              dayGroups.total > 0 ? <div className="etsy-day-groups-list" role="group" aria-label="Lọc Occasion">
                {[{key: "", label: "Tất cả", count: dayGroups.total}, ...dayGroups.items]
                  .map(item => {
                    const pressed = options.observedDay === facetDay && options.group === item.key;
                    return <button type="button" key={item.key || "all"}
                      className={"etsy-day-group" + (pressed ? " active" : "")}
                      aria-pressed={pressed}
                      title={"Lọc " + facetScope + " · " + item.label + (facetDay === "all" ? " · Tất cả ngày" : " trong ngày " + facetDay)}
                      onClick={() => update({
                        group: item.key === options.group && pressed ? "" : item.key,
                      })}>
                      <OccasionIcon group={item.key}/><span className="etsy-occasion-label">{item.label}</span><strong className="etsy-occasion-count">{item.count.toLocaleString("vi-VN")}</strong>
                    </button>;
                  })}
              </div> : <span className="etsy-day-groups-empty">Không có sản phẩm {facetScope} {facetDay === "all" ? "" : "trong ngày này"}</span>
            ) : <span className="etsy-day-groups-empty">
              {dayGroupError ? "Chưa tải được nhóm" : "Đang tải nhóm…"}
            </span>}
          </section>
        )}
      <div className="etsy-table-card" id="etsy-product-results">
      {page && !!rows?.items.length && <GarmentToolbar mode={garmentMode} setMode={setGarmentMode}
        counts={page.counts} filter={garmentFilter} onFilter={changeGarmentFilter}/>}
      {loading ? (fitProductViewport && (options.pickState === "eligible" || options.pickState === "picked")
        ? <EtsyTableViewport scope={selectionScope} fillViewport={fitProductViewport}>
            <EtsyProductTableSkeleton columns={columns} scope={options.pickState} selectable={selectable} />
          </EtsyTableViewport>
        : <div role="status" className="etsy-skeleton">Loading synchronized records…</div>)
        : !rows?.items.length ? <div className="etsy-empty etsy-empty-guided" aria-live="polite">
          {activeTab === "products" && !isBlacklistView && !isWinKeywordsView ? <>
            {isPickedSelection && <ListingIdeasFilter value={options.listingIdeas}
              onChange={listingIdeas => update({listingIdeas})} />}
            {!error && rows && summary?.source_status !== "never_synced" &&
              !(rows.total > 0 && options.page > 1) && activeProductFilters.length > 0 &&
              <EtsyNoResultsArtwork />}
            <strong className="etsy-empty-title">
              {summary?.source_status === "never_synced" ? "Chưa có dữ liệu Scout"
                : rows && rows.total > 0 && options.page > 1 ? "Trang này không còn sản phẩm"
                : activeProductFilters.length > 0 ? "Không tìm thấy sản phẩm phù hợp"
                : options.galleryMode ? "Chưa có ảnh đã lưu"
                : options.pickState === "picked" ? "Chưa có sản phẩm Picked"
                : options.pickState === "later" ? "Chưa có sản phẩm Later"
                : "Chưa có sản phẩm khả dụng"}
            </strong>
            <p className="etsy-empty-description">
              {summary?.source_status === "never_synced"
                ? "Chưa có bản ghi được đồng bộ từ Windows Scout."
                : rows && rows.total > 0 && options.page > 1
                  ? "Danh sách có thể đã thay đổi. Quay về trang đầu để xem các bản ghi còn lại."
                : activeProductFilters.length > 0
                  ? "Bộ lọc hiện tại chưa có kết quả trong " +
                    (options.pickState === "picked" ? "Picked" :
                      options.pickState === "later" ? "Later" : "Eligible") + "."
                : options.pickState === "picked"
                  ? "Chọn sản phẩm bằng Pick tại Eligible để thêm vào danh sách này."
                : options.pickState === "later"
                  ? "Chuyển sản phẩm sang Later tại Eligible để lưu chủ đề xem sau."
                : "Không có sản phẩm phù hợp với điều kiện khả dụng hiện tại."}
            </p>
            {options.pickState === "eligible" && rows?.visibilityDiagnostic && (
              <p className="etsy-empty-description" role="status">
                {rows.visibilityDiagnostic.listingKey}: {({
                  not_in_cam_projection: "Chưa có trong dữ liệu CAM. Kiểm tra đồng bộ hoặc điều kiện lưu tại Scout.",
                  inactive_inventory: "Bản ghi lịch sử không còn trong inventory hiện hành.",
                  automatic_later: "Được chuyển Later theo quy tắc occasion.",
                  picked: "Sản phẩm đã được Pick.",
                  later: "Sản phẩm đang ở Later.",
                  custom_title: "Title chứa Custom.",
                  blacklist: "Title thuộc blacklist.",
                  qualification_or_source_evidence: "Chưa đạt bộ điều kiện hoặc thiếu bằng chứng nguồn.",
                  different_observed_day: "Sản phẩm thuộc ngày khác. Chọn tất cả ngày.",
                  page_or_filter: "Sản phẩm đủ điều kiện; kiểm tra trang hoặc bộ lọc.",
                  eligible_other_filter: "Sản phẩm đủ điều kiện; kiểm tra bộ lọc đang chọn.",
                } as Record<string, string>)[rows.visibilityDiagnostic.reason] || rows.visibilityDiagnostic.reason}
              </p>
            )}
            {options.pickState === "eligible" && rows?.visibilityDiagnostic && (
              <p className="etsy-empty-description" role="status">
                {rows.visibilityDiagnostic.listingKey}: {({
                  not_in_cam_projection: "Chưa có trong dữ liệu CAM. Kiểm tra đồng bộ hoặc điều kiện lưu tại Scout.",
                  inactive_inventory: "Bản ghi lịch sử không còn trong inventory hiện hành.",
                  automatic_later: "Được chuyển Later theo quy tắc occasion.",
                  picked: "Sản phẩm đã được Pick.",
                  later: "Sản phẩm đang ở Later.",
                  custom_title: "Title chứa Custom.",
                  blacklist: "Title thuộc blacklist.",
                  qualification_or_source_evidence: "Chưa đạt bộ điều kiện hoặc thiếu bằng chứng nguồn.",
                  different_observed_day: "Sản phẩm thuộc ngày khác. Chọn tất cả ngày.",
                  page_or_filter: "Sản phẩm đủ điều kiện; kiểm tra trang hoặc bộ lọc.",
                  eligible_other_filter: "Sản phẩm đủ điều kiện; kiểm tra bộ lọc đang chọn.",
                } as Record<string, string>)[rows.visibilityDiagnostic.reason] || rows.visibilityDiagnostic.reason}
              </p>
            )}
            {summary?.source_status !== "never_synced" &&
              (rows && rows.total > 0 && options.page > 1
                ? <button type="button" className="etsy-btn etsy-empty-action"
                    onClick={() => update({ page: 1 })}>
                    Về trang đầu
                  </button>
                : activeProductFilters.length > 0
                  ? <button type="button" className="etsy-btn etsy-empty-action"
                      onClick={clearProductFilters}
                      aria-label="Xóa bộ lọc và giữ nguyên danh mục sản phẩm đang xem">
                      Xóa lọc · xem tất cả ngày
                    </button>
                  : options.pickState !== "eligible"
                    ? <button type="button" className="etsy-btn etsy-empty-action"
                        onClick={() => selectTab("products", { pickState: "eligible" })}>
                        Xem Eligible listings
                      </button> : null)}
          </> : <>
            <strong className="etsy-empty-title">Không có bản ghi phù hợp</strong>
            <p className="etsy-empty-description">Thử điều chỉnh bộ lọc hoặc từ khóa tìm kiếm.</p>
          </>}
        </div>
        : page && !page.rows.length ? <div className="etsy-empty" role="status">
            Không có bộ áo phù hợp trên trang này.
            <button type="button" className="etsy-btn" onClick={() => changeGarmentFilter(allGarments)}>Xóa bộ lọc áo</button>
          </div>
        : <EtsyTableViewport scope={selectionScope}
            fillViewport={fitProductViewport}>
          <table className={"etsy-data-table is-" + activeTab +
            (selectable ? " is-selectable" : "") +
            (isPickedSelection ? " is-picked-listings" : "")}
            data-garment-mode={isPickedSelection ? garmentMode : undefined}
            data-etsy-layout={activeTab === "products" ? options.pickState : undefined}>
          {activeTab === "products" && <colgroup>
            {selectable && <col className="etsy-col-select" />}
            {columns.map(col => <col key={col.id} className={"etsy-col-" + col.id} />)}
            <col className="etsy-col-action" />
          </colgroup>}
          <thead><tr>
            {selectable && <th className="etsy-select-header">
              <input type="checkbox" aria-label={isPickedSelection
                  ? "Chọn tối đa 5 Picked để tạo TikTok SEO" :
                    "Chọn tất cả sản phẩm trên trang hiện tại"}
                checked={allSelectedOnPage} disabled={!canManage || bulkBusy ||
                  tiktokSelectedBusy || (isPickedSelection && !tiktokOverview?.enabled)}
                ref={node => { if (node) node.indeterminate = selectedOnPage.length > 0 && !allSelectedOnPage; }}
                onChange={event => updatePageSelection(event.target.checked)} />
            </th>}
            {columns.map(col => col.id === "metrics" ? <th key={col.id} data-etsy-col="metrics"
              className={DEMAND_METRICS.some(metric => metric.id === options.sort) ? "etsy-header-sorted" : undefined}
              aria-sort={DEMAND_METRICS.some(metric => metric.id === options.sort) ? (options.dir === "asc" ? "ascending" : "descending") : undefined}>
              <select className="etsy-demand-sort" aria-label="Sort demand metrics"
                title="Sort by Bought / 24h, Views / 24h or Carts"
                value={DEMAND_METRICS.some(metric => metric.id === options.sort) ? options.sort + ":" + options.dir : ""}
                onChange={event => {
                  const [sort, dir] = event.target.value.split(":");
                  if (DEMAND_METRICS.some(metric => metric.id === sort) && (dir === "asc" || dir === "desc")) update({ sort, dir });
                }}>
                <option value="" disabled>Demand</option>
                {DEMAND_METRICS.flatMap(metric => (["desc", "asc"] as const).map(dir =>
                  <option key={metric.id + ":" + dir} value={metric.id + ":" + dir}>{metric.label} {dir === "desc" ? "↓" : "↑"}</option>
                ))}
              </select>
            </th> : col.id === "listingImage" ? <th key={col.id} data-etsy-col={col.id}
              className={isMediaSort(options.sort) ? "etsy-header-sorted" : undefined}
              aria-sort={isMediaSort(options.sort) ? (options.dir === "asc" ? "ascending" : "descending") : undefined}>
              <div className="etsy-media-sort">
                <button type="button" className="etsy-column-sort" aria-label="Sort by Media"
                  title="Media: đảo chiều sắp xếp ảnh theo chế độ đã chọn"
                  onClick={() => sortColumn(isMediaSort(options.sort) ? options.sort : "listingImage")}>
                  <span className="etsy-column-sort-label">Media</span>
                  <span className={"etsy-column-sort-icon" + (isMediaSort(options.sort) ? " active" : "")}
                    aria-hidden="true">{isMediaSort(options.sort) ? (options.dir === "asc" ? "↑" : "↓") : "↕"}</span>
                </button>
                <select className="etsy-media-sort-source" aria-label="Sắp xếp Media theo nguồn"
                  title="Sắp xếp theo tổng ảnh, nguồn Muse/Extension hoặc lần lưu gần nhất"
                  value={isMediaSort(options.sort) ? options.sort : "listingImage"}
                  onChange={event => {
                    if (isMediaSort(event.target.value)) update({ sort: event.target.value, dir: "desc" });
                  }}>
                  {MEDIA_SORTS.map(mode => <option key={mode.id} value={mode.id}>{mode.label}</option>)}
                </select>
              </div>
            </th> : col.id === "trademark" || col.id === "redesign" || col.id === "occasion" ? <th scope="col" key={col.id} data-etsy-col={col.id}>{col.text}</th> : <th key={col.id}
              data-etsy-col={col.id}
              className={options.sort === col.id ? "etsy-header-sorted" : undefined}
              aria-sort={options.sort === col.id ? (options.dir === "asc" ? "ascending" : "descending") : undefined}>
              <div className={col.id === "listingIdeas" && isPickedSelection
                ? "etsy-listing-ideas-header" : "etsy-column-header"}>
              <button type="button" className="etsy-column-sort" onClick={() => sortColumn(col.id)}
                aria-label={"Sort by " + col.text}
                title={col.id === "design" ? "Sắp xếp theo số job Design hoàn tất"
                  : col.id === "tiktokListing" ? "Sắp xếp theo trạng thái TikTok SEO mới nhất"
                  : col.id === "listingImage" ? "Media: sắp xếp theo số ảnh Listing Image đã lưu"
                  : col.id === "videoUgc" ? "Video UGC: sắp xếp theo số video đã xác minh và lưu (0–2)"
                  : col.id === "keywordSms" ? "Sắp xếp theo keyword SMS đầu tiên (A–Z/Z–A)"
                  : col.id === "listingIdeas" ? "Sắp xếp theo mã Idea lớn nhất; sản phẩm chưa có Idea luôn ở cuối"
                  : "Bấm để sắp xếp tăng dần hoặc giảm dần"}>
                <span className="etsy-column-sort-label">{col.text}</span>
                <span className={"etsy-column-sort-icon" + (options.sort === col.id ? " active" : "")}
                  aria-hidden="true">{options.sort === col.id
                    ? (options.dir === "asc" ? "↑" : "↓") : "↕"}</span>
              </button>
              {col.id === "listingIdeas" && isPickedSelection &&
                <ListingIdeasFilter compact value={options.listingIdeas} onChange={listingIdeas => update({listingIdeas})} />}
              </div>
            </th>)}
            {activeTab === "logs" && <th>Message / Stack</th>}
            {activeTab === "products" && <th className="etsy-action-header" data-etsy-col="action">Action</th>}
          </tr></thead><tbody>
            {activeTab === "products" ? <ObservedClock>{visibleListings.map(item =>
              <ProductRow key={item.listingKey} activeGarment={rowGarment(item)} selectGarment={selectGarment}
                sets={visibleSets.get(item.listingKey)} garmentMode={garmentMode} showTrademark={options.pickState !== "later"}
                item={item} canPick={canManage && !options.galleryMode} showDesign={options.pickState !== "later"}
                mediaSort={options.sort === "listingImageMuse" ? "muse" : options.sort === "listingImageExtension" ? "extension" : options.sort === "listingImageRecent" ? "recent" : undefined}
                pending={pending.get(item.listingKey)}
                busy={pending.has(item.listingKey) || bulkBusy || tiktokSelectedBusy}
                selectable={selectable}
                selectDisabled={isPickedSelection && (!tiktokOverview?.enabled ||
                  !canQueueTikTokDraft(activeRowTikTokStatus(item)))}
                selected={selectedListings.has(item.listingKey)}
                onSelect={updateSelection}
                onInspect={inspectProduct}
                isInspected={inspectedKey === item.listingKey && !!inspectedListing}
                onPick={togglePicked} onLater={toggleLater}
                onAddGarment={openAppendGarmentModal}
                onAdvanceBundle={handleAdvanceBundle}
                advancingBundle={advancingListingKey === item.listingKey}
                optimizerEnabled={Boolean(tiktokOverview?.enabled)}
                onListingQueued={listingQueued} />)}</ObservedClock>
              : (rows.items as SpyLog[]).map(item => <LogRow key={item.eventId} item={item} />)}
          </tbody></table>
        </EtsyTableViewport>}
      <div className="etsy-pager" aria-label="Phân trang dữ liệu">
        <div className="etsy-pager-right">
        <span className="etsy-page-range">{rows?.items.length
          ? ((options.page - 1) * options.pageSize + 1).toLocaleString("vi-VN") : 0}–{rows?.items.length
          ? Math.min((options.page - 1) * options.pageSize + rows.items.length, rows.total).toLocaleString("vi-VN")
          : rows ? "0" : "—"} / {rows?.total.toLocaleString("vi-VN") ?? "—"}</span>
        <div className="etsy-page-controls">
          <button type="button" aria-label="Previous page" title="Trang trước" disabled={loading || options.page <= 1} onClick={() => update({ page: options.page - 1 })}>‹</button>
          <EtsyPageJump page={options.page} totalPages={totalPages} loading={loading}
            onJump={page => update({ page })} />
          <button type="button" aria-label="Next page" title="Trang sau" disabled={loading || options.page >= totalPages} onClick={() => update({ page: options.page + 1 })}>›</button>
        </div>
        <label className="etsy-page-size">Dòng
          <select aria-label="Rows per page" value={options.pageSize} disabled={loading}
            onChange={event => update({ pageSize: Number(event.target.value) })}>
            {[200, 400, 1000].map(n => <option value={n} key={n}>{n}</option>)}
          </select>
        </label>
        </div>
      </div>
        </div>
        {inspectedListing && <div className="etsy-v2-inspector-layer">
          <button type="button" className="etsy-v2-inspector-scrim" aria-label="Đóng Quick Inspect"
            onClick={() => setInspectedKey(null)} />
          <EtsySpyQuickInspect listing={inspectedListing} canManage={canManage}
            busy={pending.has(inspectedListing.listingKey) || bulkBusy || tiktokSelectedBusy}
            onClose={() => setInspectedKey(null)} onPicked={togglePicked} onLater={toggleLater} />
        </div>}
        <GarmentPickModal
          open={pickModal !== null}
          mode={pickModal?.mode || "single"}
          listing={pickModal && pickModal.mode !== "bulk" ? pickModal.item : null}
          bulkCount={pickModal?.mode === "bulk" ? pickModal.listingKeys.length : 0}
          lockedGarments={pickModal?.mode === "append" ? resolveTargetGarments(pickModal.item) : []}
          busy={bundleActionBusy || bulkBusy}
          error={bundleModalError}
          onClose={() => { if (!bundleActionBusy && !bulkBusy) setPickModal(null); }}
          onConfirm={garments => void confirmGarmentModal(garments)}
        />
    </div>}
        </>}
    {canManage && windowsPairRequested && <details open className="etsy-agents" aria-label="Windows synchronization agents">
      <summary><span>Windows Sync Agent</span><small>{agents.length} registered · Data remains available while the PC is offline</small></summary>
      <div className="etsy-agent-content">
      <div className="etsy-agent-rows">
        {agents.map(agent => <div key={agent.id}>
          <strong>{agent.name}</strong><span>{agent.active ? "Active" : "Revoked"}</span>
          <small>{agent.machine_label || "Unreported"} · API {agent.local_api_version || "—"} ·
            Seen {readableTime(agent.last_seen_at)} · Sync {readableTime(agent.last_synced_at)}</small>
        </div>)}
        {!agents.length && <span className="etsy-muted">No Windows agent paired yet.</span>}
      </div>
      {canManage && <div className="etsy-pair">
        <button onClick={() => setPairOpen(o => !o)} className="etsy-btn">Pair Windows agent</button>
        {pairOpen && <>
          <div className="etsy-pair-line"><input aria-label="Agent name" maxLength={100} value={pairName} onChange={e => setPairName(e.target.value)} />
            <button disabled={pairBusy || !pairName.trim()} className="etsy-btn etsy-primary" onClick={async () => {
              setPairBusy(true); setPairError(""); setPairing(null);
              try {
                const response = await spyFetch<{ agent_id: string; token: string }>("/agents", {
                  method: "POST", body: JSON.stringify({ name: pairName.trim() }),
                });
                setPairing(response); setRefresh(n => n + 1);
              } catch (e) { setPairError(e instanceof Error ? e.message : "Pairing failed"); }
              finally { setPairBusy(false); }
            }}>Create agent</button>
          </div>
          {pairError && <p role="alert" className="etsy-error">{pairError}</p>}
          {pairing && <div className="etsy-pair-secret">
            <strong>Copy once into Windows sync config. This secret will not be shown again.</strong>
            <code>Agent ID: {pairing.agent_id}</code>
            <code>Token: {pairing.token}</code>
            <button className="etsy-btn" onClick={() => void navigator.clipboard?.writeText(
              "CAM_ETSY_SYNC_AGENT_ID=" + pairing.agent_id + "\nCAM_ETSY_SYNC_TOKEN=" + pairing.token,
            )}>Copy credentials</button>
            <small>Store these credentials only on the Windows PC you are pairing.</small>
          </div>}
        </>}
      </div>}
      </div>
    </details>}
    {SHOW_ETSY_OPERATIONS_PANELS && <details className="etsy-agents" aria-label="Windows image extraction agents">
      <summary><span>Windows Image Agent</span>
        <small>{imageAgents.filter(agent => agent.active).length} paired · {extraction?.enabled
          ? `Fast Extraction ${extraction.claimed_today}/${extraction.daily_cap} claims today`
          : "Extraction disabled until pilot is approved"}</small>
      </summary>
      <div className="etsy-agent-content">
        <p className="etsy-muted" role="status">
          Storage: {extraction?.storage
            ? extraction.storage.ready
              ? `Ready · ${Math.round(extraction.storage.used_bytes / 1048576)} MB / ${Math.round(extraction.storage.quota_bytes / 1048576)} MB`
              : `Paused · ${extraction.storage.reason.replaceAll("_", " ")}`
            : "Not configured"}
          {" · "}Daily cap: {extraction?.daily_cap ?? "—"} new claims (GMT+7)
        </p>
        <div className="etsy-agent-rows">
          {imageAgents.map(agent => <div key={agent.id}>
            <strong>{agent.name}</strong><span>{agent.active ? "Paired" : "Revoked"}</span>
            <small>Seen {readableTime(agent.last_seen_at)}</small>
          </div>)}
          {!imageAgents.length && <span className="etsy-muted">No dedicated Image Agent paired yet.</span>}
        </div>
        {canManage && <div className="etsy-pair">
          <button type="button" className="etsy-btn" onClick={() => {
            setImagePairOpen(current => !current);
            setImagePairSecret(null); setImagePairError("");
          }}>Pair Image Agent</button>
          {imagePairOpen && <>
            <div className="etsy-pair-line">
              <input aria-label="Image Agent name" value={imagePairName}
                maxLength={64} onChange={event => setImagePairName(event.target.value)} />
              <button type="button" className="etsy-btn etsy-primary"
                disabled={imagePairBusy || !imagePairName.trim()} onClick={async () => {
                  setImagePairBusy(true); setImagePairError(""); setImagePairSecret(null);
                  try {
                    const paired = await spyFetch<{
                      agent_id: string; token: string; tenant_id: string;
                    }>("/image-agents", {
                      method: "POST", body: JSON.stringify({ name: imagePairName.trim() }),
                    });
                    setImagePairSecret(paired);
                    setRefresh(value => value + 1);
                  } catch (error) {
                    setImagePairError(error instanceof Error ? error.message : "Pair Image Agent failed");
                  } finally {
                    setImagePairBusy(false);
                  }
                }}>Create Image Agent</button>
            </div>
            {imagePairError && <p className="etsy-error" role="alert">{imagePairError}</p>}
            {imagePairSecret && <div className="etsy-pair-secret">
              <strong>Credentials appear once. Copy to the Windows D: configuration, not Git.</strong>
              <code>Agent ID: {imagePairSecret.agent_id}</code>
              <code>Token: {imagePairSecret.token}</code>
              <button type="button" className="etsy-btn" onClick={() => {
                const config = {
                  enabled: false,
                  cam_origin: window.location.origin,
                  agent_id: imagePairSecret.agent_id,
                  tenant_id: imagePairSecret.tenant_id,
                  token: imagePairSecret.token,
                };
                void navigator.clipboard?.writeText(JSON.stringify(config, null, 2));
              }}>Copy disabled Windows config</button>
              <small>Save to D:\CAM Image Extension\.runtime\extraction\cam-config.json.
                The relay remains OFF until the storage and one-listing pilot are verified.</small>
              <button type="button" className="etsy-btn"
                onClick={() => setImagePairSecret(null)}>Hide token</button>
            </div>}
          </>}
        </div>}
      </div>
    </details>}
    </section>
  </main>;
}
