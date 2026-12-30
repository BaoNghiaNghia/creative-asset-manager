// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { GarmentPickModal } from "./GarmentPickModal";
import { GarmentBundleBar, GarmentModalTabs, resolveActiveGarment } from "./GarmentBundleBar";
import { TikTokListingCell } from "./TikTokListingCell";
import { ListingImageCell } from "./ListingImageCell";
import { VideoUGCCell } from "./VideoUGCCell";
import type { GarmentCode, Listing } from "./api";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let container: HTMLDivElement;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  document.querySelectorAll(".etsy-garment-pick-backdrop, .etsy-video-ugc-backdrop, .etsy-listing-image-overlay, .etsy-tiktok-dialog-backdrop").forEach(el => el.remove());
  vi.restoreAllMocks();
});

describe("GarmentPickModal multi-select & default C1717", () => {
  it("renders 4 garment options with preview images, preselects C1717, and preserves selection order", () => {
    const onConfirm = vi.fn();
    const onClose = vi.fn();
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);

    act(() => {
      root.render(
        <GarmentPickModal
          open={true}
          mode="single"
          listing={{ listingKey: "123456789", pageTitle: "Vintage Cat Tee" } as Listing}
          onClose={onClose}
          onConfirm={onConfirm}
        />
      );
    });

    const modal = document.querySelector(".etsy-garment-pick-modal")!;
    expect(modal).toBeTruthy();
    const cards = Array.from(modal.querySelectorAll<HTMLButtonElement>("[data-garment-option]"));
    expect(cards.map(c => c.getAttribute("data-garment-option"))).toEqual(["C1717", "G180", "G185", "G500"]);
    expect(cards.map(c => c.querySelector("img")?.getAttribute("src"))).toEqual([
      "/garments/c1717.webp",
      "/garments/g180.webp",
      "/garments/g185.webp",
      "/garments/g500.webp",
    ]);
    expect(cards[0].getAttribute("aria-checked")).toBe("true");
    expect(cards[3].getAttribute("aria-checked")).toBe("false");

    // Cannot uncheck the sole selected garment
    act(() => cards[0].click());
    expect(cards[0].getAttribute("aria-checked")).toBe("true");

    // Select G500 and G185 -> sequence becomes C1717 -> G500 -> G185
    act(() => cards[3].click());
    act(() => cards[2].click());
    expect(cards[3].getAttribute("aria-checked")).toBe("true");
    expect(cards[2].getAttribute("aria-checked")).toBe("true");
    expect(modal.textContent).toContain("1. C1717 (10 ảnh + 1 video 9:16)");
    expect(modal.textContent).toContain("2. G500 (10 ảnh + 1 video 9:16)");
    expect(modal.textContent).toContain("3. G185 (10 ảnh + 1 video 9:16)");

    act(() => modal.querySelector<HTMLButtonElement>("[data-garment-pick-confirm]")!.click());
    expect(onConfirm).toHaveBeenCalledWith(["C1717", "G500", "G185"]);
  });
});

describe("Picked multi-garment bundle bar & synchronized 3-cell views", () => {
  const multiListing: Listing = {
    sessionId: "s1",
    keyword: "cat tee",
    sourceKind: "search",
    listingKey: "99887766",
    picked: true,
    pageTitle: "Retro Cat Graphic Shirt",
    url: "https://www.etsy.com/listing/99887766",
    badge: null,
    searchBadge: null,
    bought24h: 5,
    views24h: 40,
    inCarts: 12,
    demandScore: 80,
    observedAt: "2026-12-28T06:00:00Z",
    tm: "CLEAR",
    tmStatus: "checked",
    tmSource: "uspto",
    tmCheckedAt: "2026-12-28T06:00:00Z",
    tmSourceAsOf: "2026-12-28",
    targetGarments: ["C1717", "G500"],
    activeBundleGarment: "G500",
    garmentBundles: [
      {
        garmentCode: "C1717",
        label: "Comfort Colors 1717",
        shortLabel: "C1717",
        category: "tshirt",
        order: 1,
        state: "completed",
        isActive: false,
        isCompleted: true,
        imageCount: 10,
        imageTarget: 10,
        videoStatus: "saved",
        videoReady: true,
        videoCount: 1,
        videoTarget: 1,
        videoAspect: "9:16",
        tiktokStatus: "needs_fact_check",
      },
      {
        garmentCode: "G500",
        label: "Gildan 5000 Classic Tee",
        shortLabel: "G500",
        category: "tshirt",
        order: 2,
        state: "running_images",
        isActive: true,
        isCompleted: false,
        imageCount: 4,
        imageTarget: 10,
        videoStatus: "not_queued",
        videoReady: false,
        videoCount: 0,
        videoTarget: 1,
        videoAspect: "9:16",
        tiktokStatus: "processing",
      },
    ],
    listingImages: [
      { garmentCode: "C1717", count: 10, mainThumbnailUrl: "/c1717-main.webp" },
      { garmentCode: "G500", count: 4, mainThumbnailUrl: "/g500-main.webp" },
    ],
    videoUgcByGarment: {
      C1717: {
        garmentCode: "C1717",
        status: "saved",
        count: 1,
        targetCount: 1,
        verticalReady: true,
        videos: [
          {
            aspectRatio: "9:16",
            garmentCode: "C1717",
            url: "/api/v1/etsy-spy/video-ugc/99887766/vertical",
            thumbnailUrl: "/c1717-v-thumb.webp",
            qaStatus: "pending_review",
          },
        ],
      },
      G500: {
        garmentCode: "G500",
        status: "not_queued",
        count: 0,
        targetCount: 1,
        verticalReady: false,
        videos: [],
      },
    },
    tiktokListingByGarment: {
      C1717: {
        status: "needs_fact_check",
        draft_only: true,
        garmentCode: "C1717",
        title_preview: "Comfort Colors C1717 Cat Tee",
        search_terms_preview: ["comfort colors cat tee"],
      },
      G500: {
        status: "processing",
        draft_only: true,
        garmentCode: "G500",
      },
    },
  };

  it("defaults to activeBundleGarment (G500) and switches all 3 cells synchronously to C1717 on pill click", () => {
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);

    let selected: GarmentCode | null = null;
    const renderRow = () => {
      const sku = resolveActiveGarment(multiListing, selected);
      root.render(
        <div>
          <GarmentBundleBar
            item={multiListing}
            activeGarment={sku}
            canManage={true}
            onSelectGarment={next => {
              selected = next;
              renderRow();
            }}
          />
          <table>
            <tbody>
              <tr>
                <TikTokListingCell item={multiListing} garmentCode={sku} canManage={true} optimizerEnabled={true} onQueued={() => {}} />
                <ListingImageCell item={multiListing} garmentCode={sku} />
                <VideoUGCCell item={multiListing} garmentCode={sku} />
              </tr>
            </tbody>
          </table>
        </div>
      );
    };

    act(() => renderRow());

    // Media keeps the same order while the active bundle controls SEO and Video.
    expect(container.querySelector('[data-bundle-pill="G500"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(Array.from(container.querySelectorAll("[data-media-garment]"), el=>el.getAttribute("data-media-garment"))).toEqual(["C1717","G500"]);
    expect(container.querySelector('[data-media-garment="G500"][aria-current="true"] .etsy-listing-image-count')?.textContent).toBe("4 ảnh");
    expect(container.querySelector(".etsy-video-ugc-placeholder")?.textContent).toContain("Chờ 10 ảnh G500");
    expect(container.querySelector(".etsy-tiktok-listing-cell")?.textContent).toContain("Đang tạo nội dung SEO");

    // Click C1717 without hiding or rearranging the G500 preview.
    act(() => container.querySelector<HTMLButtonElement>('[data-bundle-pill="C1717"]')!.click());
    expect(container.querySelector('[data-bundle-pill="C1717"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(Array.from(container.querySelectorAll("[data-media-garment]"), el=>el.getAttribute("data-media-garment"))).toEqual(["C1717","G500"]);
    expect(container.querySelector('[data-media-garment="C1717"][aria-current="true"] .etsy-listing-image-count')?.textContent).toBe("10 ảnh");
    expect(container.querySelector(".etsy-video-ugc-badge")?.getAttribute("title")).toContain("1/1 video · 9:16");
    expect(container.querySelector(".etsy-tiktok-listing-cell")?.textContent).toContain("comfort colors cat tee");
  });

  it("uses the matching bundle preview when the listing summary is partial", () => {
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    const partial = {
      ...multiListing,
      listingImages: [multiListing.listingImages![0]],
      garmentBundles: multiListing.garmentBundles!.map(b=>({
        ...b, previewThumbnailUrl: "/" + b.garmentCode + "-preview.webp",
      })),
    };
    act(()=>root.render(<table><tbody><tr>
      <ListingImageCell item={partial} garmentCode="G500" />
    </tr></tbody></table>));
    const covers = container.querySelectorAll("[data-media-garment] img");
    expect(Array.from(covers, image=>image.getAttribute("src"))).toEqual(["/c1717-main.webp","/G500-preview.webp"]);
    expect(container.querySelector('[data-media-garment="G500"]')?.textContent).toContain("4 ảnh");
  });

  it("renders GarmentModalTabs header for single non-C1717 bundle (G500) while omitting it for single default C1717", () => {
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);

    const singleG500: Listing = {
      ...multiListing,
      targetGarments: ["G500"],
      activeBundleGarment: "G500",
      garmentBundles: [multiListing.garmentBundles![1]],
    };
    const singleC1717: Listing = {
      ...multiListing,
      targetGarments: ["C1717"],
      activeBundleGarment: "C1717",
      garmentBundles: [multiListing.garmentBundles![0]],
    };

    act(() => {
      root.render(<GarmentModalTabs item={singleG500} activeGarment="G500" onSelect={vi.fn()} />);
    });
    const g500Tab = container.querySelector('[data-modal-bundle-pill="G500"]');
    expect(g500Tab).not.toBeNull();
    expect(g500Tab?.getAttribute("aria-pressed")).toBe("true");

    act(() => {
      root.render(<GarmentModalTabs item={singleC1717} activeGarment="C1717" onSelect={vi.fn()} />);
    });
    expect(container.querySelector("[data-modal-bundle-pill]")).toBeNull();
  });
});
