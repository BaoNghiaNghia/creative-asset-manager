// @vitest-environment jsdom
import {act, useState} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import type {GarmentCode, Listing} from "./api";
import {allGarments, garmentSets, pickedPage, PickedGarmentCells, type GarmentMode} from "./PickedGarments";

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
function TestRow({mode}:{mode:GarmentMode}) {
  const [active,onSelect] = useState<GarmentCode>("C1717");
  return <table><tbody><tr><PickedGarmentCells item={item} mode={mode} sets={garmentSets(item)}
    active={active} onSelect={onSelect} canManage={false} optimizerEnabled
    onChanged={() => {}} onPreviewStart={() => {}}/></tr></tbody></table>;
}
function render(mode: GarmentMode) {
  const el = document.createElement("div");
  document.body.append(el);
  root = createRoot(el);
  act(() => root!.render(<TestRow mode={mode}/>));
  return el;
}

describe("Picked garment row", () => {
  it("keeps target order, deduplicates, includes empty and legacy sets, and scopes fallback to C1717", () => {
    const sets = garmentSets(item);
    expect(sets.map(s=>s.code)).toEqual(["C1717","G180","G500","G185"]);
    expect(sets.map(s=>s.badge.count)).toEqual([10,10,4,0]);
    expect(sets.map(s=>s.video.tone)).toEqual(["ok","wait","wait","wait"]);
    expect(sets.map(s=>s.seo.tone)).toEqual(["ok","ok","idle","idle"]);
    expect(garmentSets({...item,targetGarments:["G180"]}).map(s=>s.code)).toEqual(["G180","C1717","G500"]);
  });
  it("counts matching sets, not designs, and returns no row for a conflicting filter", () => {
    const result = pickedPage([item],{...allGarments,status:"images"});
    expect(result.counts.map(c=>c.count)).toEqual([4,2,1,0]);
    expect(result.rows).toHaveLength(1);
    expect(result.rows[0].sets.map(s=>s.code)).toEqual(["G500","G185"]);
    expect(pickedPage([item],{status:"review",sku:"G180"}).rows).toHaveLength(0);
  });
  it("approves complete copy per garment without requiring photos or a video", () => {
    const listing = {...item, listingImages:[], videoUgc:undefined, videoUgcByGarment:{}};
    const [tee, crew] = garmentSets(listing);
    expect([tee.seo.label, crew.seo.label]).toEqual(["Đã duyệt","Đã duyệt"]);
    expect(pickedPage([listing],{sku:"",status:"review"}).rows).toHaveLength(0);
    const held = {...item,videoUgc:{status:"saved",count:1,
      videos:[{qaStatus:"pending_review" as const,aspectRatio:"9:16" as const,url:"/1"}]}};
    const [set] = pickedPage([held],{sku:"",status:"review"}).rows[0].sets;
    expect(set.seo.label).toBe("Đã duyệt");
    expect(set.video.label).toBe("Cần duyệt");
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
    expect(pickedPage([held],{sku:"C1717",status:"video"}).rows).toHaveLength(0);
  });
  it("does not mark horizontal-only, held or pending vertical videos as passed", () => {
    for (const qaStatus of ["hold","pending_review"] as const) {
      const [s] = garmentSets({...item,videoUgc:{status:"saved",count:1,videos:[{qaStatus,aspectRatio:"9:16",url:"/1"}]}});
      expect(s.video.tone).toBe("review");
    }
    const [s] = garmentSets({...item,videoUgc:{status:"saved",count:1,videos:[{qaStatus:"pass",aspectRatio:"16:9",url:"/1"}]}});
    expect(s.video.tone).toBe("wait");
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
    expect(el.querySelectorAll(".picked-signal")).toHaveLength(8);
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
