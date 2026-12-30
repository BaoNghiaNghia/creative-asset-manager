// @vitest-environment jsdom
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchAccessIdentity } from "../../features/access_management";
import { AmazonSpyPage } from "./AmazonSpyPage";

vi.mock("../components/WorkspacePageHeader", () => ({
  WorkspacePageHeader: ({
    actions,
    center,
    className,
    eyebrow,
    titleAddon,
    description,
    meta,
  }: {
    actions?: ReactNode;
    center?: ReactNode;
    className?: string;
    eyebrow?: ReactNode;
    titleAddon?: ReactNode;
    description?: ReactNode;
    meta?: ReactNode;
  }) => (
    <header className={"workspace-page-header " + (className || "")}>
      <div className="workspace-page-header-copy">
        <small className="workspace-page-header-eyebrow">{eyebrow || "Amazon market intelligence"}</small>
        <div className="workspace-page-header-title-row">
          <h1>Amazon Spy</h1>
          {titleAddon}
        </div>
        {description && <p className="workspace-page-header-description">{description}</p>}
        {meta && <div className="workspace-page-header-meta">{meta}</div>}
      </div>
      {center && <div className="workspace-page-header-center">{center}</div>}
      <div className="workspace-page-header-actions">{actions}</div>
    </header>
  ),
}));

vi.mock("../../features/access_management", () => ({
  fetchAccessIdentity: vi.fn(async () => ({
    permissions: ["etsy_spy.read", "etsy_spy.manage"],
  })),
}));

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const MOCK_SUMMARY = {
  marketplace: "amazon",
  source_status: "online",
  active_agents: 1,
  last_seen_at: "2026-12-27T14:00:00Z",
  last_synced_at: "2026-12-27T14:00:00Z",
  last_inventory_at: "2026-12-27T14:00:00Z",
  eligible: 134,
  listings: 134,
  picked: 1,
  later: 4,
  blacklist: 1,
  keywords: 48,
  sessions: 2,
  merch_count: 92,
  pod_3p_count: 42,
  occasions: [
    { key: "evergreen", count: 110 },
    { key: "fathers_day", count: 24 },
  ],
};

const MOCK_ELIGIBLE_ITEM = {
  marketplace: "amazon",
  listingKey: "B0B9ZFL74C",
  representativeAsin: "B0B9ZLDRKS",
  sessionId: "amz-sess-1",
  keyword: "funny dad shirt",
  sourceKind: "search",
  pageTitle: "Awesome Like My Daughter Funny Dad T-Shirt",
  designPhrase: "Awesome Like My Daughter",
  apparelType: "T-Shirt",
  fulfillmentClass: "MERCH_ON_DEMAND",
  brandName: "Funny Dad Tees",
  sellerName: null,
  merchantId: null,
  url: "https://www.amazon.com/dp/B0B9ZLDRKS",
  sourceShopUrl: null,
  fullImageUrl: "https://m.media-amazon.com/images/I/71+daughter._AC_SL1500_.jpg",
  thumbnailUrl: "https://m.media-amazon.com/images/I/71+daughter._AC_UL480_.jpg",
  searchBadge: "Best Seller",
  bestseller: true,
  priceUsd: 19.99,
  boughtPastMonth: 6000,
  bsrClothing: 313,
  bsrSub: 12,
  bsrSubCategory: "Men's Novelty T-Shirts",
  dateFirstAvailable: "2026-08-29",
  daysOnMarket: 120,
  rating: 4.8,
  itemReviews: 215,
  demandScore: 96,
  qualificationBucket: "eligible",
  eligibilityGate: "eligible_search_velocity",
  eligibilityLabel: "Search: Doanh số tháng / BSR đạt chuẩn Eligible",
  occasionLane: "evergreen",
  tmRisk: "clear",
  occurrences: 2,
  keywordCount: 2,
  variationCount: 5,
  scoreReasons: ["6,000+ bought/mo", "BSR #313"],
  keywordAliases: ["funny dad shirt"],
  keywordSms: ["awesome like my daughter shirt", "girl dad tee"],
  picked: false,
  pickedAt: null,
  later: false,
  laterManual: false,
  laterReason: null,
  observedAt: "2026-12-27T14:00:00Z",
  updatedAt: "2026-12-27T14:00:00Z",
};

const MOCK_PICKED_ITEM = {
  ...MOCK_ELIGIBLE_ITEM,
  picked: true,
  pickedAt: "2026-12-27T14:10:00Z",
  redesignListingKey: "980397856144363500",
  extraction: {
    job_id: "job-123",
    status: "ready",
    job_status: "completed",
    design_count: 1,
    manual_qa_required: true,
  },
  designs: [
    {
      job_id: "job-123",
      position: "front",
      thumbnail_url: "/api/v1/etsy-spy/extractions/job-123/thumbnail",
      original_url: "/api/v1/etsy-spy/extractions/job-123/design",
    },
  ],
  listingImageSlots: [
    {
      packId: "pack-c1717",
      slot: 1,
      garmentCode: "C1717",
      thumbnailUrl: "/api/v1/etsy-spy/listing-images/pack-c1717/1/thumbnail",
      originalUrl: "/api/v1/etsy-spy/listing-images/pack-c1717/1/original",
    },
  ],
};

let root: Root | null = null;
let container: HTMLDivElement | null = null;

async function flush(ms = 40): Promise<void> {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, ms));
  });
}

async function mountPage(): Promise<HTMLDivElement> {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(<AmazonSpyPage />);
    await new Promise(resolve => setTimeout(resolve, 45));
  });
  return container;
}

function findButton(host: HTMLElement, label: string | RegExp): HTMLButtonElement {
  const buttons = Array.from(host.querySelectorAll("button"));
  const found = buttons.find(btn => {
    const text = (btn.textContent || "").trim();
    const aria = (btn.getAttribute("aria-label") || "").trim();
    return typeof label === "string"
      ? text === label || aria === label
      : label.test(text) || label.test(aria);
  });
  if (!found) {
    throw new Error(`Button not found: ${String(label)}`);
  }
  return found;
}

describe("AmazonSpyPage", () => {
  beforeEach(() => {
    vi.mocked(fetchAccessIdentity).mockResolvedValue({
      permissions: ["etsy_spy.read", "etsy_spy.manage"],
    } as never);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method || "GET";
        if (url.includes("/api/v1/amazon-spy/summary")) {
          return new Response(JSON.stringify(MOCK_SUMMARY), { status: 200 });
        }
        if (url.includes("/api/v1/amazon-spy/listings/B0B9ZFL74C/pick") && method === "PUT") {
          return new Response(
            JSON.stringify({ listingKey: "B0B9ZFL74C", picked: true, redesignQueued: true }),
            { status: 200 },
          );
        }
        if (url.includes("/api/v1/amazon-spy/listings?") && url.includes("state=picked")) {
          return new Response(
            JSON.stringify({
              items: [MOCK_PICKED_ITEM],
              total: 1,
              page: 1,
              page_size: 50,
              source_status: "online",
              active_agents: 1,
              last_seen_at: MOCK_SUMMARY.last_seen_at,
              last_synced_at: MOCK_SUMMARY.last_synced_at,
            }),
            { status: 200 },
          );
        }
        if (url.includes("/api/v1/amazon-spy/listings?")) {
          return new Response(
            JSON.stringify({
              items: [MOCK_ELIGIBLE_ITEM],
              total: 1,
              page: 1,
              page_size: 50,
              source_status: "online",
              active_agents: 1,
              last_seen_at: MOCK_SUMMARY.last_seen_at,
              last_synced_at: MOCK_SUMMARY.last_synced_at,
            }),
            { status: 200 },
          );
        }
        if (url.includes("/api/v1/amazon-spy/agents") && method === "POST") {
          return new Response(
            JSON.stringify({
              agent_id: "11111111-2222-3333-4444-555555555555",
              name: "DESKTOP-DV7AHB9 Amazon Scout",
              token: "amz_test_token_abcdefghijklmnopqrstuvwxyz123456",
              tenant_id: "creative-assets-prod",
              route_prefix: "/api/v1/amazon-spy/agents",
            }),
            { status: 201 },
          );
        }
        if (url.includes("/api/v1/amazon-spy/agents")) {
          return new Response(JSON.stringify({ items: [] }), { status: 200 });
        }
        return new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 });
      }),
    );
  });

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
    });
    container?.remove();
    container = null;
    root = null;
    vi.unstubAllGlobals();
  });

  it("renders Eligible Amazon metrics, Merch badge, and triggers Picked-only AI Redesign on Pick", async () => {
    const host = await mountPage();

    expect(host.textContent).toContain("Awesome Like My Daughter Funny Dad T-Shirt");
    expect(host.textContent).toContain("Windows Scout Online");
    expect(host.textContent).toContain("6,000+/mo");
    expect(host.textContent).toContain("#313");
    expect(host.textContent).toContain("“Awesome Like My Daughter”");
    expect(host.textContent).toContain("Merch on Demand");
    expect(host.textContent).toContain("View on Amazon");

    const pickBtn = findButton(host, "Pick & Redesign");
    await act(async () => {
      pickBtn.click();
    });
    await flush();

    expect(host.textContent).toMatch(/queued for AI Redesign/i);

    const pickedTab = findButton(host, /^Picked/i);
    await act(async () => {
      pickedTab.click();
    });
    await flush();

    expect(host.textContent).toContain("Redesign 1/10 saved");
    expect(host.querySelector('img[alt="Separated Design PNG"]')).not.toBeNull();
    expect(host.querySelector('img[alt="Slot 1"]')).not.toBeNull();
  });

  it("opens Pair Windows Scout modal, generates cam-sync-config.json snippet, and closes on Escape", async () => {
    const host = await mountPage();

    const pairBtn = findButton(host, "Pair Windows Scout");
    await act(async () => {
      pairBtn.click();
    });
    await flush(20);

    const dialog = host.querySelector('[role="dialog"][aria-label="Pair Windows Amazon Scout"]');
    expect(dialog).not.toBeNull();

    const issueBtn = findButton(host, "Issue Pairing Token");
    await act(async () => {
      issueBtn.click();
    });
    await flush();

    expect(host.textContent).toContain("11111111-2222-3333-4444-555555555555");

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    await flush(20);

    expect(host.querySelector('[role="dialog"][aria-label="Pair Windows Amazon Scout"]')).toBeNull();
  });
});
