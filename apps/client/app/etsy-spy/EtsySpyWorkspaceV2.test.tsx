import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { Listing } from "./api";
import { EtsySpyQuickInspect, safeSpyPreview } from "./EtsySpyWorkspaceV2";

const sample: Listing = {
  sessionId:"session", keyword:"dinosaur", sourceKind:"etsy", listingKey:"123456789",
  picked:true, pageTitle:"Dinosaur Didn't Read Shirt", url:"https://www.etsy.com/listing/123456789",
  badge:"Bestseller", searchBadge:null, bought24h:null, views24h:12, inCarts:20,
  demandScore:null, observedAt:"2026-11-22T00:00:00Z",
  tm:"unknown", tmStatus:"unknown", tmSource:null, tmCheckedAt:null, tmSourceAsOf:null,
  thumbnailUrl:"https://i.etsystatic.com/123/il.jpg",
  tiktokListing:{status:"completed", draft_only:true,
    search_terms_preview:["dinosaur shirt","funny dinosaur tee"]},
  listingImages:[{garmentCode:"C1717",count:10,mainThumbnailUrl:"/api/v1/etsy-spy/images/main"}],
  videoUgc:{count:1,status:"ready",videos:[]},
  keywordSms:["dinosaur tee"],
};

describe("Etsy Spy V2 product intelligence", () => {
  it("renders Quick Inspect from existing, read-only listing data", () => {
    const html = renderToStaticMarkup(<EtsySpyQuickInspect listing={sample}
      canManage={false} busy={false} onClose={() => undefined}
      onPicked={() => undefined} onLater={() => undefined} />);
    expect(html).toContain("Quick Inspect");
    expect(html).toContain("Dinosaur Didn");
    expect(html).toContain("dinosaur shirt");
    expect(html).toContain("10");
    expect(html).toContain("Video UGC");
    expect(html).toContain("20+");
    expect(html).toContain("disabled");
  });

  it("rejects non-HTTP previews and protocol-relative URLs", () => {
    expect(safeSpyPreview("javascript:alert(1)")).toBeNull();
    expect(safeSpyPreview("//outside.com/img.jpg")).toBeNull();
    expect(safeSpyPreview("http://outside.com/img.jpg")).toBeNull();
    expect(safeSpyPreview("https://outside.com/img.jpg")).toBeNull();
    expect(safeSpyPreview("/api/v1/image.png")).toBe("/api/v1/image.png");
    expect(safeSpyPreview("https://i.etsystatic.com/image.jpg")).toContain("etsystatic.com");
    expect(safeSpyPreview("https://m.media-amazon.com/images/I/71daughter._AC_SL1500_.jpg")).toContain("m.media-amazon.com");
  });

  it("renders Amazon ASIN, Bought / 30d, BSR and Amazon link in Quick Inspect", () => {
    const amzSample: Listing = {
      ...sample,
      marketplace: "amazon",
      amazonAsin: "B0B9ZFL74C",
      listingKey: "980614933000180908",
      fulfillmentClass: "MERCH_ON_DEMAND",
      boughtPastMonth: 400,
      bsrClothing: 28500,
      itemReviews: 92,
      url: "https://www.amazon.com/dp/B0B9ZLDRKS",
      thumbnailUrl: "https://m.media-amazon.com/images/I/71daughter._AC_UL640_.jpg",
      badge: "Best Seller",
    };
    const html = renderToStaticMarkup(<EtsySpyQuickInspect listing={amzSample}
      canManage={true} busy={false} onClose={() => undefined}
      onPicked={() => undefined} onLater={() => undefined} />);
    expect(html).toContain("ASIN B0B9ZFL74C");
    expect(html).toContain("Bought / 30d");
    expect(html).toContain("400+");
    expect(html).toContain("#28.500");
    expect(html).toContain("View on Amazon");
  });
});