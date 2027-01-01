// @vitest-environment jsdom
import {act, useState} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import type {GarmentCode, Listing} from "./api";
import {garmentSets, pickedMediaStyle, PickedGarmentCells, type GarmentMode} from "./PickedGarments";

(globalThis as typeof globalThis & {IS_REACT_ACT_ENVIRONMENT: boolean}).IS_REACT_ACT_ENVIRONMENT = true;
const item: Listing = {
  sessionId:"fixture", keyword:"cat", sourceKind:"etsy", url:null, badge:null,
  searchBadge:null, bought24h:null, views24h:null, inCarts:null, demandScore:null, observedAt:null,
  tm:"", tmStatus:"unknown", tmSource:null, tmCheckedAt:null, tmSourceAsOf:null,
  listingKey: "101", picked: true, pageTitle: "Cat Club",
  targetGarments: ["C1717","G180","G500","G185"],
  listingImages: [
    {garmentCode:"G180", count:10}, {garmentCode:"C1717", count:10},
    {garmentCode:"G500", count:4}, {garmentCode:"G500", count:4},
  ],
  tiktokListing: {status:"needs_fact_check", draft_only:true, title_preview:"Cat tee", search_terms_preview:["cat tee"]},
  tiktokListingByGarment: {G180:{status:"completed", draft_only:true, title_preview:"Cat crewneck", search_terms_preview:["cat crewneck"]}},
  videoUgc: {status:"saved",count:1,videos:[{aspectRatio:"9:16",qaStatus:"pass",url:"/cat-tee.mp4"}]},
  videoUgcByGarment: {G180:{status:"saved",count:1,videos:[]}},
};
let root:Root|undefined;
afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});
function TestRow({mode,item}:{mode:GarmentMode;item:Listing}) {
  const [active,onSelect] = useState<GarmentCode>("C1717");
  return <table><tbody><tr><PickedGarmentCells item={item} mode={mode} sets={garmentSets(item)}
    active={active} onSelect={onSelect} canManage={false} optimizerEnabled
    onChanged={() => {}} onPreviewStart={() => {}}/></tr></tbody></table>;
}
function render(mode: GarmentMode, listing = item) {
  const el = document.createElement("div");
  document.body.append(el);
  root = createRoot(el);
  act(() => root!.render(<TestRow mode={mode} item={listing}/>));
  return el;
}

describe("Picked garment row", () => {
  it("keeps image count separate from print evidence for the selected garment", () => {
    const listing = {...item, garmentBundles:[{garmentCode:"G180", imageTarget:10, printReview:{
      count:2,state:"review",ready:false,placement:"front",selectedCount:1
    }}]} as Listing;
    const el = render("overview",listing);
    expect(el.querySelectorAll(".print-trigger")).toHaveLength(1);
    expect(el.querySelector("[data-code=G180] .print-trigger")?.textContent).toContain("1/2 vị trí");
    const g180=garmentSets(listing).find(set=>set.code==="G180")!;
    expect(g180.badge.count).toBe(10);
    expect(g180.video.label).toBe("Chờ duyệt hình in");
  });
  it("budgets the widest row independently of film count on other rows", () => {
    const sets = garmentSets(item);
    const width = (...rows: typeof sets[]) => Object.values(pickedMediaStyle(rows))[0];
    expect(width(sets.slice(0,1))).toBe("max(360px)");
    expect(width(sets.slice(0,2))).toContain("2 * var(--picked-slot) + 1 *");
    const ready = {...sets[0],files:[...sets[0].files, ...sets[0].files]};
    const triple = [ready,ready,ready];
    expect(width(triple,sets)).toContain("3 * var(--picked-slot) + 3 *");
    expect(width(triple,sets)).toContain("4 * var(--picked-slot) + 1 *");
    expect(width(sets,sets.slice(1))).toContain("3 * var(--picked-slot) + 0 *");
  });
  it.each([1,2,3,4])("shows only the icon and colored SEO or UGC name for %i garments", count => {
    const listing = {...item, targetGarments:item.targetGarments!.slice(0,count),
      listingImages:[], videoUgc:undefined, videoUgcByGarment:{}};
    const el = render("overview", listing);
    const buttons = Array.from(el.querySelectorAll(".picked-signal"));
    expect(buttons).toHaveLength(count * 2);
    for (const button of buttons) {
      expect(button.textContent?.trim()).toBe(button.getAttribute("data-kind") === "seo" ? "SEO" : "UGC");
      expect(button.querySelector("svg")).toBeTruthy();
      expect(button.getAttribute("data-tone")).toBeTruthy();
      expect(button.getAttribute("aria-label")).toEqual(button.getAttribute("title"));
    }
    expect(buttons[0].getAttribute("aria-label")).toContain("Đã duyệt");
    expect(buttons[1].getAttribute("aria-label")).toContain("Chờ ảnh");
  });
  it("keeps target order, deduplicates, includes empty and legacy sets, and scopes fallback to C1717", () => {
    const sets = garmentSets(item);
    expect(sets.map(s=>s.code)).toEqual(["C1717","G180","G500","G185"]);
    expect(sets.map(s=>s.badge.count)).toEqual([10,10,4,0]);
    expect(sets.map(s=>s.video.tone)).toEqual(["ok","wait","wait","wait"]);
    expect(sets.map(s=>s.seo.tone)).toEqual(["ok","ok","idle","idle"]);
    expect(garmentSets({...item,targetGarments:["G180"]}).map(s=>s.code)).toEqual(["G180","C1717","G500"]);
  });
  it("renders all garments together regardless of progress or review status", () => {
    const el = render("overview", {...item, videoUgc:{status:"qa_hold",count:0,videos:[]}});
    expect(Array.from(el.querySelectorAll(".picked-pack"), node => node.getAttribute("data-code")))
      .toEqual(["C1717","G180","G500","G185"]);
    expect(el.querySelector('[data-code="C1717"] [data-kind="video"]')?.getAttribute("data-tone")).toBe("review");
    expect(el.querySelector('[data-media-garment="G500"]')?.textContent).toContain("4/10");
  });
  it("approves complete copy per garment without requiring photos or a video", () => {
    const listing = {...item, listingImages:[], videoUgc:undefined, videoUgcByGarment:{}};
    const [tee, crew] = garmentSets(listing);
    expect([tee.seo.label, crew.seo.label]).toEqual(["Đã duyệt","Đã duyệt"]);
    expect(garmentSets(listing).some(s => s.video.tone === "review")).toBe(false);
    const held = {...item,videoUgc:{status:"saved",count:1,
      videos:[{qaStatus:"pending_review" as const,aspectRatio:"9:16" as const,url:"/1"}]}};
    expect(garmentSets(held).some(s => s.video.tone === "review")).toBe(false);
    expect(garmentSets(held)[0].seo.label).toBe("Đã duyệt");
  });
  it("never approves stale, partial or other garment data", () => {
    const draft = item.tiktokListing!;
    for (const changed of [{title_preview:" "}, {search_terms_preview:[" "]},
      {garmentCode:"G500" as const}, {search_terms_preview:[],ytrends_keywords_preview:[{
        keyword:"research only",status:"connected",listings:1,competition:null,as_of_date:null}]}]) {
      const [s] = garmentSets({...item,tiktokListing:{...draft,...changed}});
      expect(s.seo.tone).toBe("idle");
      expect(s.seo.label).not.toBe("Cần duyệt");
    }
    for (const status of ["failed","processing","pending","retry","cancelled","not_queued"]) {
      const [s] = garmentSets({...item,tiktokListing:{...draft,status}});
      expect(s.seo.tone).not.toBe("ok");
      expect(s.seo.label).not.toBe("Cần duyệt");
    }
  });
  it("separates image QA holds from queued videos", () => {
    const held = {...item, videoUgc:{status:"qa_hold",count:0,videos:[]}};
    const [s] = garmentSets(held);
    expect(s.video).toMatchObject({tone:"review",label:"Chờ QA ảnh"});
    expect(s.files).toHaveLength(0);
  });
  it.each(["pending_review","hold","pass"] as const)("shows and opens the %s video without changing QA", qaStatus => {
    const file = {qaStatus,aspectRatio:"9:16" as const,url:"/1",thumbnailUrl:"/1.webp"};
    const listing = {...item,videoUgc:{status:"partial",count:1,videos:[file]}};
    const el = render("overview",listing);
    const button = el.querySelector<HTMLButtonElement>('[data-code="C1717"] .picked-video-button')!;
    expect(button.querySelector(".etsy-video-ugc-thumb-play")).toBeTruthy();
    expect(button.querySelector("img")?.getAttribute("src")).toBe("/1.webp");
    expect(el.textContent).not.toContain("Cần duyệt");
    expect(el.querySelector("video")).toBeNull();
    expect(garmentSets(listing)[0].video.tone).toBe("ok");
    act(() => button.click());
    expect(document.querySelector("video")?.getAttribute("src")).toBe("/1");
    expect(file.qaStatus).toBe(qaStatus);
  });
  it("shows horizontal files, prefers vertical and rejects missing or cross-garment URLs", () => {
    const horizontal = {qaStatus:"hold" as const,aspectRatio:"16:9" as const,url:"/h",posterUrl:"/h.webp"};
    const vertical = {...horizontal,aspectRatio:"9:16" as const,url:"/v",thumbnailUrl:"/v.webp"};
    const listing: Listing = {...item,videoUgc:{status:"partial",count:1,videos:[horizontal]},
      videoUgcByGarment:{
        G180:{status:"saved",count:2,videos:[horizontal,vertical]},
        G500:{status:"saved",count:1,videos:[{...vertical,url:" "}]},
        G185:{status:"saved",count:1,videos:[{...vertical,garmentCode:"C1717"}]},
      }};
    const el = render("overview",listing);
    expect(el.querySelectorAll(".picked-video-button")).toHaveLength(2);
    expect(el.querySelector('[data-code="C1717"] .picked-video-button img')?.getAttribute("src")).toBe("/h.webp");
    expect(garmentSets(listing).map(s => s.files.length)).toEqual([1,2,0,0]);
    const button = el.querySelector<HTMLButtonElement>('[data-code="G180"] .picked-video-button')!;
    expect(button.querySelector("img")?.getAttribute("src")).toBe("/v.webp");
    expect(button.querySelector(".etsy-video-ugc-thumb-count")?.textContent).toBe("2");
    act(() => button.click());
    expect(document.querySelector("video")?.getAttribute("src")).toBe("/v");
  });
  it("uses a single row, with no eager detail requests and no writes for readers", async () => {
    const calls:string[] = [];
    vi.stubGlobal("fetch",vi.fn(async (url:string,init?:RequestInit) => {
      calls.push((init?.method || "GET")+" "+url);
      return new Response(JSON.stringify({status:"completed",draft_only:true,garmentCode:"G180"}),{status:200});
    }));
    const el = render("overview");
    expect(el.querySelectorAll("tr")).toHaveLength(1);
    expect(el.querySelectorAll(".picked-pack")).toHaveLength(4);
    expect(el.querySelectorAll(".picked-signals button")).toHaveLength(8);
    expect(el.querySelector('[data-media-garment="G185"]')?.textContent).toContain("0/10");
    expect(calls).toHaveLength(0);
    const seo = el.querySelector('[data-code="C1717"] [data-kind="seo"]');
    expect(seo?.getAttribute("aria-label")).toContain("Đã duyệt");
    expect(seo?.getAttribute("title")).toContain("cat tee");
    expect(el.querySelector('[data-kind="seo"][title*="Cần duyệt"]')).toBeNull();
    const btn=el.querySelector<HTMLButtonElement>('[data-code="G180"] [data-kind="seo"]')!;
    await act(async () => btn.click());
    expect(document.querySelector(".etsy-tiktok-dialog")).toBeTruthy();
    expect(calls.some(url=>url.includes("tiktok-listing") && url.includes("G180"))).toBe(true);
    expect(calls.every(url=>url.startsWith("GET "))).toBe(true);
    expect(document.querySelector(".etsy-tiktok-dialog-run")).toBeNull();
    act(() => { window.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape"})); });
    expect(document.querySelector(".etsy-tiktok-dialog")).toBeNull();
    expect(document.body.style.overflow).toBe("");
  });
  it("changes SEO and video together on first press of a different thumbnail", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch",fetch);
    const el = render("keywords");
    expect(el.querySelector(".etsy-tiktok-term")?.textContent).toBe("cat tee");
    expect(el.querySelector(".etsy-video-ugc-badge")).toBeTruthy();
    act(() => el.querySelector<HTMLButtonElement>('[data-media-garment="G180"]')!.click());
    expect(el.querySelector(".etsy-tiktok-term")?.textContent).toBe("cat crewneck");
    expect(el.querySelector(".etsy-video-ugc-badge")).toBeNull();
    expect(el.querySelector(".etsy-video-ugc-placeholder")?.textContent).toContain("Chờ đồng bộ");
    expect(document.querySelector(".etsy-listing-image-overlay")).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });
});
