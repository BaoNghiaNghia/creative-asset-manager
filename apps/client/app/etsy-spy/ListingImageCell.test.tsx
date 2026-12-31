// @vitest-environment jsdom
import {afterEach,describe,expect,it,vi} from "vitest";
import {act} from "react";
import {createRoot,type Root} from "react-dom/client";
import {ListingImageCell} from "./ListingImageCell";
import type {GarmentCode,Listing,ListingImageGallery,TikTokListingView} from "./api";

vi.mock("./api", async original => {
  const rest=await original<typeof import("./api")>();
  return {...rest,spyFetch:vi.fn()};
});
import {spyFetch} from "./api";
const spy=vi.mocked(spyFetch);
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT:boolean }).IS_REACT_ACT_ENVIRONMENT=true;
const pack="sp-"+"a".repeat(40);
const item={listingKey:"1234567890",pageTitle:"Cat Mom Shirt",picked:true,
  listingImages:[{garmentCode:"C1717",count:10},{garmentCode:"G500",count:4}]} as Listing;
const gallery:ListingImageGallery={
  listingKey:"1234567890",total:2,groups:[
    {garmentCode:"C1717",count:2,images:[
      {packId:pack,slot:1,sha256:"a".repeat(64),designSha256:"b".repeat(64),
       placement:"front_center",manifestReady:false,width:2000,height:2000,
       savedAt:"2026-11-17T01:00:00Z",
       thumbnailUrl:"/api/v1/etsy-spy/listing-images/"+pack+"/1/thumbnail",
       previewUrl:"/api/v1/etsy-spy/listing-images/"+pack+"/1/preview",
       originalUrl:"/api/v1/etsy-spy/listing-images/"+pack+"/1/original"},
      {packId:pack,slot:2,sha256:"b".repeat(64),designSha256:"b".repeat(64),
       placement:"front_center",manifestReady:false,width:2000,height:2000,
       savedAt:"2026-11-17T01:01:00Z",
       thumbnailUrl:"/api/v1/etsy-spy/listing-images/"+pack+"/2/thumbnail",
       previewUrl:"/api/v1/etsy-spy/listing-images/"+pack+"/2/preview",
       originalUrl:"/api/v1/etsy-spy/listing-images/"+pack+"/2/original"}
    ]}
  ],
};
let root:Root,container:HTMLDivElement;
function mount(record:Listing=item, options:{
  garmentCode?: GarmentCode; onSelectGarment?: (code: GarmentCode) => void;
  canDelete?: boolean; onImageDeleted?: () => void; sourceSort?: "muse" | "extension" | "recent";
}={}) {
  container=document.createElement("div");document.body.append(container);
  root=createRoot(container);
  act(()=>root.render(<table><tbody><tr><ListingImageCell item={record} garmentCode={options.garmentCode} onSelectGarment={options.onSelectGarment}
    canDelete={options.canDelete} onImageDeleted={options.onImageDeleted} sourceSort={options.sourceSort}/></tr></tbody></table>));
}
afterEach(()=>{act(()=>root?.unmount());container?.remove();
  document.querySelectorAll(".etsy-listing-image-overlay").forEach(node=>node.remove());spy.mockReset();});
describe("Listing Image saved output badges",()=>{
  it("shows a compact corner color badge that follows the selected preview",async()=>{
    const ivory={status:"candidate" as const,candidate_name:"Ivory",candidate_hex:"#E7D7BA",
      observed_hex:"#E4DCCB",confidence:.82,input_source:"thumbnail" as const,
      reason:"bilateral_fabric_consensus",sms_verified:false as const};
    const purple={...ivory,status:"review" as const,candidate_name:null,candidate_hex:null,
      observed_hex:"#60425E",confidence:.58,reason:"ambiguous_catalogue_shade",
      alternatives:[{name:"Berry",hex:"#8A486A",distance:10.63},{name:"Dusk",hex:"#6B5771",distance:10.82}]};
    spy.mockResolvedValue({...gallery,groups:gallery.groups.map(group=>({...group,
      images:group.images.map((image,index)=>({...image,colorObservation:index===0?ivory:purple}))}))});
    mount({...item,listingImages:[{garmentCode:"C1717",count:2,
      mainThumbnailUrl:"/main.png",mainColorObservation:ivory}]});
    expect(container.querySelector(".etsy-listing-image-main .etsy-garment-color")?.textContent).toBe("≈");
    await act(async()=>{container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!.click();});
    const dialog=document.querySelector('[role="dialog"]')!;
    const preview=()=>dialog.querySelector(".etsy-listing-image-review-frame > .etsy-garment-color");
    expect(preview()?.textContent).toBe("≈ Ivory");
    expect(preview()?.getAttribute("data-observed-hex")).toBe("#E4DCCB");
    const tiles=Array.from(dialog.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile"));
    expect(tiles.map(tile=>tile.querySelector(".etsy-listing-image-thumbnail-frame .etsy-garment-color")?.textContent)).toEqual(["≈","?"]);
    await act(async()=>{tiles[1].click();});
    expect(preview()?.textContent).toBe("? Berry");
    expect(preview()?.getAttribute("title")).toContain("Dusk");
    expect(preview()?.getAttribute("title")).toContain("Chưa xác minh màu SKU SMS");
    expect(dialog.querySelector(".etsy-listing-color-detail")).toBeNull();
    expect(dialog.querySelector(".etsy-listing-image-open-icon")).not.toBeNull();
  });
  it("shows a known planned color even when CV abstains and saves exact SMS choice",async()=>{
    const display={name:"Black",hex:"#25282A",status:"planned" as const,revision:"c".repeat(64),suggestions:[]};
    const updated={...display,name:"Pepper",hex:"#4E4B48",status:"verified" as const,revision:"d".repeat(64)};
    spy.mockImplementation(async (path,init)=>{
      if(path==="/listing-image-colors/C1717")return {colors:[{name:"Black",hex:"#25282A"},{name:"Pepper",hex:"#4E4B48"}]} as never;
      if(init?.method==="POST")return {colorDisplay:updated} as never;
      return {...gallery,groups:gallery.groups.map(g=>({...g,images:g.images.map(i=>({...i,colorDisplay:display}))}))} as never;
    });
    mount({...item,listingImages:[{garmentCode:"C1717",count:2,mainThumbnailUrl:"/main.png",mainColorDisplay:display}]},{canDelete:true});
    expect(container.querySelector(".etsy-garment-color")?.getAttribute("title")).toContain("Black");
    await act(async()=>{container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!.click();});
    expect(document.querySelector(".etsy-listing-image-review-frame > .etsy-garment-color")?.textContent).toBe("Black");
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-image-color-edit-button")!.click();});
    const select=document.querySelector<HTMLSelectElement>('[aria-label="Màu áo SMS"]')!;
    await act(async()=>{select.value="Pepper";select.dispatchEvent(new Event("change",{bubbles:true}));});
    await act(async()=>{Array.from(document.querySelectorAll<HTMLButtonElement>(".etsy-image-color-editor button")).find(b=>b.textContent==="Lưu")!.click();});
    const call=spy.mock.calls.find(([,init])=>init?.method==="POST");
    expect(call?.[0]).toContain("/1/color");
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({confirm:true,color_name:"Pepper",output_sha256:"a".repeat(64),expected_color_revision:"c".repeat(64)});
    expect(document.querySelector(".etsy-listing-image-review-frame > .etsy-garment-color")?.textContent).toBe("Pepper ✓");
  });
  it("keeps all saved covers visible and opens the clicked garment, including on a cached reopen",async()=>{
    const select = vi.fn();
    const second = {...gallery.groups[0].images[0],packId:"sp-"+"c".repeat(40),
      slot:3,previewUrl:"/g180-3.webp",thumbnailUrl:"/g180-3-thumb.webp"};
    spy.mockResolvedValue({...gallery,total:3,groups:[
      gallery.groups[0],{garmentCode:"G180",count:1,images:[second]},
    ]});
    mount({...item,targetGarments:["C1717","G180"],listingImages:[
      {garmentCode:"G180",count:1,previewThumbnailUrl:second.thumbnailUrl,previewSlot:3,
       previewGenerationSource:"muse",previewColorDisplay:{status:"planned",name:"Sand",hex:"#eeddbb",suggestions:[],revision:"1"}},
      {garmentCode:"C1717",count:2,mainThumbnailUrl:"/main.png",mainGenerationSource:"extension",previewThumbnailUrl:"/other.png"},
    ]},{garmentCode:"C1717",onSelectGarment:select});
    const covers=Array.from(container.querySelectorAll<HTMLButtonElement>("[data-media-garment]"));
    expect(covers.map(b=>b.querySelector("img")?.getAttribute("src"))).toEqual(["/main.png",second.thumbnailUrl]);
    expect(covers.map(b=>b.querySelector(".etsy-listing-image-garment")?.textContent)).toEqual(["C1717","G180"]);
    expect(covers.map(b=>b.querySelector(".etsy-listing-image-count")?.textContent)).toEqual(["2 ảnh","1 ảnh"]);
    expect(covers[0].getAttribute("aria-label")).toContain("Main C1717");
    expect(covers[1].querySelector(".etsy-garment-color")?.getAttribute("data-observed-hex")).toBe("#EEDDBB");
    expect(container.textContent).not.toMatch(/EXT|MUSE|mẫu khác/);
    expect(spy).not.toHaveBeenCalled();
    await act(async()=>covers[1].click());
    expect(select).toHaveBeenCalledWith("G180");
    expect(document.querySelector('[data-modal-bundle-pill="G180"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(1);
    expect(document.querySelector(".etsy-listing-image-review-frame img")?.getAttribute("src")).toBe(second.previewUrl);
    await act(async()=>document.querySelector<HTMLButtonElement>(".etsy-listing-image-close")!.click());
    await act(async()=>covers[0].click());
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
    expect(document.querySelector(".etsy-listing-image-review-frame img")?.getAttribute("src")).toContain("/1/preview");
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("keeps Main on duplicate summaries and falls back to the same garment if it fails", () => {
    mount({...item, listingImages: [
      {garmentCode:"G180", count:2, mainThumbnailUrl:"/sand.png", previewThumbnailUrl:"/sand-alt.png"},
      {garmentCode:"G180", count:2, previewThumbnailUrl:"/other.png"},
      {garmentCode:"C1717", count:1, mainThumbnailUrl:"/tee.png"},
    ]});
    const covers = container.querySelectorAll("[data-media-garment]");
    expect(covers).toHaveLength(2);
    const image = (sku:string) => container.querySelector('[data-media-garment="'+sku+'"] img')!;
    expect(image("G180").getAttribute("src")).toBe("/sand.png");
    act(()=>{ image("G180").dispatchEvent(new Event("error")); });
    expect(image("G180").getAttribute("src")).toBe("/sand-alt.png");
    expect(image("C1717").getAttribute("src")).toBe("/tee.png");
    expect(spy).not.toHaveBeenCalled();
  });
  it("keeps each saved set accessible when thumbnails are missing and skips invalid badges",()=>{
    mount({...item,listingImages:[
      {garmentCode:"G185",count:2},{garmentCode:"G500",count:3},
      {garmentCode:"G180",count:6},{garmentCode:"C1717",count:10},
      {garmentCode:"G180",count:0},{garmentCode:"bad",count:10},
    ]});
    const buttons=Array.from(container.querySelectorAll<HTMLButtonElement>("[data-media-garment]"));
    expect(buttons).toHaveLength(4);
    expect(buttons.every(b=>b.title.includes("Chưa có preview"))).toBe(true);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector('[data-media-garment="G500"]')?.textContent).toContain("3 ảnh");
    expect(spy).not.toHaveBeenCalled();
  });
  it("shows a small honest empty image indicator without an inactive gallery button",()=>{
    mount({...item, listingImages:[]});
    const layout=container.querySelector(".etsy-listing-image-layout");
    expect(layout?.classList.contains("is-empty")).toBe(true);
    expect(layout?.querySelector(".etsy-listing-image-pending-label")?.textContent)
      .toBe("Chưa có ảnh");
    expect(layout?.querySelector(".etsy-listing-image-main")).toBeNull();
    expect(layout?.querySelector(".etsy-listing-image-badge")).toBeNull();
    expect(spy).not.toHaveBeenCalled();
  });
  it("shows a single available C1717 preview without a Muse tag before Main exists",async()=>{
    const images = [2,4,7].map(slot=>({...gallery.groups[0].images[0],slot,
      previewOnly:true,thumbnailUrl:"/slot-"+slot+".png"}));
    spy.mockResolvedValue({...gallery,total:3,groups:[{garmentCode:"C1717",count:3,images}]});
    const partial={...item,listingImages:[{
      garmentCode:"C1717",count:3,reviewCount:3,
      previewThumbnailUrl:"/saved-c1717-slot02.png",
      previewPackId:pack,previewSlot:2,previewGenerationSource:"muse",
    }]} as Listing;
    mount(partial);
    expect(container.querySelector("img")?.getAttribute("src")).toBe("/saved-c1717-slot02.png");
    expect(container.textContent).not.toContain("Chưa có preview");
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(container.querySelector(".etsy-listing-image-source")).toBeNull();
    expect(spy).not.toHaveBeenCalled();
    await act(async()=>container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!.click());
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(3);
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("shows saved G500 Main if C1717 still has no published preview",async()=>{
    spy.mockResolvedValue({...gallery,groups:[{...gallery.groups[0],garmentCode:"G500"}]});
    mount({...item,listingImages:[
      {garmentCode:"C1717",count:3},
      {garmentCode:"G500",count:4,
       mainThumbnailUrl:"/saved-g500-main.png",mainPackId:pack},
    ]});
    const trigger=container.querySelector<HTMLButtonElement>(".etsy-listing-image-main");
    expect(trigger?.querySelector("img")?.getAttribute("src"))
      .toBe("/saved-g500-main.png");
    expect(trigger?.getAttribute("aria-label")).toContain("Main G500");
    expect(spy).not.toHaveBeenCalled();
    await act(async()=>trigger!.click());
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("uses garment badges throughout the gallery and keeps the source in the accessible name",async()=>{
    spy.mockResolvedValue({
      ...gallery,groups:gallery.groups.map(group=>({...group,images:group.images.map((image,index)=>({
        ...image,generationSource:index===0?"extension":"muse",
      }))})),
    } as ListingImageGallery);
    mount({...item,listingImages:[{garmentCode:"C1717",count:2,
      mainThumbnailUrl:"/main.png",mainGenerationSource:"extension",
      previewThumbnailUrl:"/latest.png",previewGenerationSource:"muse",
    }]});
    const main=container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!;
    expect(main.querySelector(".etsy-listing-image-garment")?.textContent).toBe("C1717");
    expect(spy).not.toHaveBeenCalled();
    await act(async()=>{main.click();});
    const dialog=document.querySelector('[role="dialog"]')!;
    const tiles=Array.from(dialog.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile"));
    expect(tiles.map(tile=>tile.querySelector(".etsy-listing-image-garment")?.textContent)).toEqual(["C1717","C1717"]);
    expect(dialog.querySelector(".etsy-listing-image-review-frame .etsy-listing-image-garment")?.textContent).toBe("C1717");
    expect(dialog.querySelector(".etsy-listing-image-fullsize")?.getAttribute("aria-label")).toContain("Extension");
    await act(async()=>{tiles[1].click();});
    expect(dialog.querySelector(".etsy-listing-image-review-frame .etsy-listing-image-garment")?.textContent).toBe("C1717");
    expect(dialog.querySelector(".etsy-listing-image-fullsize")?.getAttribute("aria-label")).toContain("Muse");
  });
  it("keeps the garment count without source totals when sorting by Muse",()=>{
    mount({...item,listingImages:[
      {garmentCode:"C1717",count:10,mainThumbnailUrl:"/main.png",mainGenerationSource:"extension",
       generationCounts:{extension:7,muse:2,unknown:1}},
      {garmentCode:"G500",count:4,generationCounts:{extension:1,muse:3,unknown:0}},
    ]},{sourceSort:"muse"});
    expect(container.querySelector(".etsy-media-source-count")).toBeNull();
    expect(container.textContent).not.toContain("MUSE");
    expect(container.querySelector(".etsy-listing-image-main .etsy-listing-image-garment")?.textContent).toBe("C1717");
    expect(container.querySelector(".etsy-listing-image-count")?.textContent).toBe("10 ảnh");
    expect(spy).not.toHaveBeenCalled();
  });
  it("displays counts by garment without polling all listings",()=>{
    mount();
    expect(document.querySelectorAll(".etsy-listing-image-badge")).toHaveLength(2);
    expect(document.querySelector(".etsy-listing-image-count")?.textContent).toBe("10 ảnh");
    expect(document.querySelector(".etsy-listing-image-garment")?.textContent).toBe("C1717");
    expect(container.querySelector('[data-media-garment="G500"] .etsy-listing-image-count')?.textContent).toBe("4 ảnh");
    expect(spy).not.toHaveBeenCalled();
  });
  it("keeps 1254px preview selection working without rendering QA labels",async()=>{
    const lowResGallery:ListingImageGallery={
      ...gallery,groups:gallery.groups.map(group=>({
        ...group,images:group.images.map((image,i)=>i===0
          ?{...image,width:1254,height:1254,previewOnly:true,manifestReady:false}
          :{...image,previewOnly:false}),
      })),
    };
    spy.mockResolvedValue(lowResGallery);
    mount({...item,listingImages:[{
      garmentCode:"C1717",count:2,reviewCount:1,
      mainThumbnailUrl:"/main-preview.png",
    }]});
    const badge=container.querySelector<HTMLButtonElement>(".etsy-listing-image-badge");
    expect(badge?.textContent).not.toContain("QA");
    expect(badge?.title).not.toContain("QA");
    await act(async()=>{badge?.click();});
    const dialog=document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog?.querySelector(".etsy-listing-image-review-notice")).toBeNull();
    expect(dialog?.querySelectorAll(".etsy-listing-image-tile-review")).toHaveLength(0);
    expect(dialog?.textContent).not.toContain("QA");
    expect(dialog?.querySelector(".etsy-listing-image-review-frame img")
      ?.getAttribute("src")).toContain("/1/preview");
    await act(async()=>{
      dialog?.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile")[1]?.click();
    });
    expect(dialog?.querySelector(".etsy-listing-image-review-notice")).toBeNull();
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("renders Etsy-style filmstrip, main preview and TikTok SEO in three columns",async()=>{
    spy.mockResolvedValue(gallery);
    mount();
    await act(async()=>{(document.querySelector(".etsy-listing-image-badge") as HTMLButtonElement).click();});
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0][0]).toBe("/listings/1234567890/listing-images");
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog).not.toBeNull();
    const workspace = dialog?.querySelector(".etsy-listing-image-workspace");
    expect(workspace?.children).toHaveLength(3);
    expect(workspace?.firstElementChild?.classList.contains("etsy-listing-image-library")).toBe(true);
    expect(workspace?.children[1]?.classList.contains("etsy-listing-image-preview")).toBe(true);
    expect(workspace?.lastElementChild?.classList.contains("etsy-listing-image-seo")).toBe(true);
    expect(dialog?.querySelector(".etsy-listing-image-dialog-head h2")?.textContent).toBe("Listing Image");
    expect(dialog?.textContent).not.toContain("Ảnh xem trước");
    expect(dialog?.textContent).not.toContain("Ảnh theo sản phẩm");
    expect(dialog?.textContent).not.toContain("ảnh đã lưu");
    expect(dialog?.textContent).not.toContain("Design");
    expect(dialog?.textContent).not.toContain(item.pageTitle);
    expect(dialog?.querySelector(".etsy-listing-image-seo-empty")?.textContent)
      .toContain("Chưa có bản nháp TikTok SEO");
    expect(dialog?.querySelector(".etsy-listing-image-foot")).toBeNull();
    expect(dialog?.querySelector(".etsy-listing-image-design-title")).toBeNull();
    expect(dialog?.querySelectorAll(".etsy-listing-image-group")).toHaveLength(1);
    expect(dialog?.querySelector(".etsy-listing-image-group-heading")?.textContent).toContain("C1717");
    const tiles = Array.from(dialog?.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile") || []);
    expect(tiles).toHaveLength(2);
    expect(tiles[0]?.getAttribute("aria-pressed")).toBe("true");
    const previewImage = () => dialog?.querySelector<HTMLImageElement>(".etsy-listing-image-review-frame img");
    expect(previewImage()?.getAttribute("src")).toContain("/1/preview");
    expect(previewImage()?.getAttribute("src")).not.toContain("/original");
    expect(previewImage()?.getAttribute("data-review-quality")).toBe("webp");
    const frame=dialog?.querySelector<HTMLElement>(".etsy-listing-image-review-frame");
    // Preview always fits its card; there is no cover/contain toggle.
    expect(frame?.dataset.fitMode).toBeUndefined();
    expect(frame?.querySelector(".etsy-listing-image-fit-toggle")).toBeNull();
    expect(previewImage()?.getAttribute("src")).toContain("/1/preview");
    const next=document.querySelector<HTMLButtonElement>(".etsy-listing-image-nav.is-next");
    const previous=document.querySelector<HTMLButtonElement>(".etsy-listing-image-nav.is-prev");
    expect(next?.getAttribute("aria-label")).toBe("Ảnh tiếp theo");
    await act(async()=>{next?.click();});
    expect(previewImage()?.getAttribute("src")).toContain("/2/preview");
    await act(async()=>{previous?.click();});
    expect(previewImage()?.getAttribute("src")).toContain("/1/preview");
    expect(dialog?.querySelectorAll(".etsy-listing-image-review-frame img")).toHaveLength(1);
    await act(async()=>{tiles[1]?.click();});
    expect(previewImage()?.getAttribute("src")).toContain("/2/preview");
    expect(tiles[1]?.getAttribute("aria-pressed")).toBe("true");
    expect(tiles[0]?.getAttribute("aria-pressed")).toBe("false");
    expect(dialog?.querySelector<HTMLAnchorElement>(".etsy-listing-image-fullsize")?.href)
      .toContain("/2/original");
    expect(dialog?.querySelector<HTMLAnchorElement>(".etsy-listing-image-fullsize")?.getAttribute("title"))
      .toBe("Mở PNG gốc");
    expect(dialog?.querySelectorAll('img[src*="/original"]')).toHaveLength(0);
    expect(spy).toHaveBeenCalledTimes(1);
    act(()=>window.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true})));
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });
  it("navigates with arrow keys, wraps and leaves color input and delete mode alone",async()=>{
    spy.mockResolvedValue(gallery);
    mount(item,{canDelete:true});
    await act(async()=>container.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")!.click());
    const dialog=document.querySelector<HTMLElement>(".etsy-listing-image-dialog")!;
    const position=()=>dialog.querySelector(".etsy-listing-image-position")?.textContent;
    const key=(target:HTMLElement,value:string)=>act(()=>{
      target.dispatchEvent(new KeyboardEvent("keydown",{key:value,bubbles:true}));
    });
    expect(document.activeElement).toBe(dialog);
    expect(position()).toBe("01/2");
    key(dialog,"ArrowLeft");
    expect(position()).toBe("02/2");
    expect(dialog.querySelector(".etsy-listing-image-fullsize img")?.getAttribute("src")).toContain("/2/preview");
    const select=dialog.appendChild(document.createElement("select"));
    key(select,"ArrowRight");
    expect(position()).toBe("02/2");
    select.remove();
    key(dialog,"ArrowRight");
    expect(position()).toBe("01/2");
    act(()=>dialog.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger")!.click());
    key(dialog,"ArrowRight");
    expect(position()).toBe("01/2");
  });
  it("loads a genuine TikTok SEO draft only after opening the image viewer",async()=>{
    const seo: TikTokListingView={
      status:"needs_fact_check",draft_only:true,
      result:{
        title:"Ohio Varsity Graphic Tee",
        description:"Vintage varsity styling with soft everyday fit. ",
        highlights:["Distressed print", "Everyday outfit"],
        search_terms:["ohio varsity shirt","college lettering tee"],
        qa_status:"needs_fact_check",keyword_source:"codex",
        ytrends_status:"unavailable",warnings:[],published:false,
        metrics:{title_characters:24,description_characters:49,
          description_words:8,highlights_count:2,
          highlights_characters_total:34,search_terms_count:2,
          search_terms_characters_total:37,search_terms_joined_characters:39},
      },
    };
    spy.mockResolvedValueOnce(gallery).mockResolvedValueOnce(seo);
    mount({...item,tiktokListing:{
      status:"needs_fact_check",draft_only:true,
      title_preview:"Ohio Varsity Graphic",
      search_terms_preview:["ohio varsity shirt"],
    }});
    expect(spy).not.toHaveBeenCalled();
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();
    });
    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls.map(call=>call[0])).toEqual([
      "/listings/1234567890/listing-images",
      "/listings/1234567890/tiktok-listing",
    ]);
    const seoPanel=document.querySelector<HTMLElement>(".etsy-listing-image-seo")!;
    expect(seoPanel.querySelector("h3")?.textContent).toBe("Ohio Varsity Graphic Tee");
    expect(seoPanel.querySelector(".etsy-listing-image-seo-state")).toBeNull();
    expect(seoPanel.textContent).not.toContain("QA");
    expect(seoPanel.textContent).not.toContain("Cần kiểm duyệt");
    expect(seoPanel.querySelectorAll(".etsy-listing-image-seo-terms span")).toHaveLength(2);
    expect(seoPanel.querySelectorAll(".etsy-listing-image-seo-section li")).toHaveLength(2);
    expect(seoPanel.textContent).toContain("Chỉ là bản nháp · chưa xuất bản");
    expect(seoPanel.querySelector<HTMLButtonElement>(".etsy-listing-image-seo-actions button")?.disabled)
      .toBe(false);
    const writeText=vi.fn().mockResolvedValue(undefined);
    const previous=Object.getOwnPropertyDescriptor(navigator,"clipboard");
    Object.defineProperty(navigator,"clipboard",{configurable:true,value:{writeText}});
    try {
      const buttons=seoPanel.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-copy-field");
      await act(async()=>buttons[0].click());
      expect(writeText).toHaveBeenLastCalledWith("Ohio Varsity Graphic Tee");
      await act(async()=>buttons[1].click());
      expect(writeText).toHaveBeenLastCalledWith("ohio varsity shirt, college lettering tee");
      await act(async()=>seoPanel.querySelector<HTMLButtonElement>(".etsy-listing-image-seo-actions button")!.click());
      expect(writeText).toHaveBeenLastCalledWith(expect.stringContaining("Vintage varsity styling"));
    } finally {
      if (previous) Object.defineProperty(navigator,"clipboard",previous);
      else Reflect.deleteProperty(navigator,"clipboard");
    }
    // No separate TikTok SEO modal is opened over the image viewer.
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1);
  });
  it("groups C1717 and G180 in the right library, orders slots and previews selected garment",async()=>{
    const otherPack = "sp-" + "c".repeat(40);
    const otherImages = [10, 3].map(slot=>({
      ...gallery.groups[0].images[0],
      slot, packId:otherPack, sha256:String(slot).repeat(64),
      thumbnailUrl:"/g180/" + slot + "/thumbnail",
      previewUrl:"/g180/" + slot + "/preview",
      originalUrl:"/g180/" + slot + "/original",
    }));
    spy.mockResolvedValue({
      ...gallery, total:4,
      groups:[gallery.groups[0], {garmentCode:"G180",count:2,images:otherImages}],
    });
    mount();
    await act(async()=>{
      (document.querySelector(".etsy-listing-image-badge") as HTMLButtonElement).click();
    });
    const dialog=document.querySelector('[role="dialog"]');
    const groups=Array.from(dialog?.querySelectorAll(".etsy-listing-image-group") || []);
    expect(groups).toHaveLength(2);
    expect(groups.map(node=>node.querySelector("h3")?.textContent)).toEqual(["C1717","G180"]);
    const garmentTiles=Array.from(groups[1].querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile"));
    expect(garmentTiles.map(tile=>tile.querySelector(".etsy-listing-image-slot")?.textContent?.trim())).toEqual(["03","10"]);
    await act(async()=>{garmentTiles[1].click();});
    expect(dialog?.querySelector<HTMLImageElement>(".etsy-listing-image-review-frame img")?.getAttribute("src"))
      .toBe("/g180/10/preview");
    expect(dialog?.querySelector(".etsy-listing-image-fullsize")?.getAttribute("aria-label"))
      .toContain("G180");
    expect(garmentTiles[1].getAttribute("aria-pressed")).toBe("true");
    expect(groups[0].querySelector(".etsy-listing-image-tile.is-selected")).toBeNull();
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("opens the newest Muse pack and refreshes saved roles without moving selection",async()=>{
    vi.useFakeTimers();
    const visibility=vi.spyOn(document,"visibilityState","get").mockReturnValue("visible");
    try {
      const oldMuse="sp-"+"c".repeat(40),newMuse="sp-"+"d".repeat(40);
      const base=gallery.groups[0].images[0];
      const make=(packId:string,slot:number,source:"extension"|"muse",savedAt:string)=>({
        ...base,packId,slot,generationSource:source,savedAt,
        sha256:(packId.slice(-1)).repeat(63)+String(slot),
        width:1600,height:1600,nativeMuseOutput:source==="muse",
        originalUrl:"/"+packId+"/"+slot+"/original",
      });
      const extension=make(pack,1,"extension","2026-12-02T10:00:00Z");
      const older=make(oldMuse,1,"muse","2026-12-01T10:00:00Z");
      const newest=make(newMuse,1,"muse","2026-12-02T09:00:00Z");
      const newest2=make(newMuse,2,"muse","2026-12-02T09:01:00Z");
      const images=[extension,older,newest];
      const result=(rows:typeof images)=>({...gallery,total:rows.length,
        groups:[{garmentCode:"C1717",count:rows.length,images:rows}]});
      spy.mockResolvedValue(result(images));
      mount({...item,listingImages:[{garmentCode:"C1717",count:3,
        mainThumbnailUrl:"/extension.png",mainGenerationSource:"extension",
        generationCounts:{muse:2,extension:1,unknown:0}}]},{sourceSort:"muse"});
      expect(container.querySelector(".etsy-media-source-count")).toBeNull();
      await act(async()=>{container.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")!.click();});
      expect(document.querySelector(".etsy-listing-image-fullsize")?.getAttribute("href")).toBe(newest.originalUrl);
      expect(document.querySelector(".etsy-native-muse-note")?.textContent).toContain("1600");
      spy.mockResolvedValue(result([...images,newest2]));
      await act(async()=>{await vi.advanceTimersByTimeAsync(15_000);});
      expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(4);
      expect(document.querySelector(".etsy-listing-image-fullsize")?.getAttribute("href")).toBe(newest.originalUrl);
    } finally {visibility.mockRestore();vi.useRealTimers();}
  });
  it("reuses gallery metadata on quick reopen but refreshes on badge changes",async()=>{
    spy.mockResolvedValue(gallery);
    mount();
    const trigger=document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")!;
    await act(async()=>{trigger.click();});
    expect(spy).toHaveBeenCalledTimes(1);
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-close")?.click();
    });
    await act(async()=>{trigger.click();});
    expect(spy).toHaveBeenCalledTimes(1);
    expect(document.querySelector(".etsy-listing-image-review-frame")).not.toBeNull();
  });
  it("falls back to a small thumbnail instead of downloading full PNG when WebP fails",async()=>{
    spy.mockResolvedValue(gallery);
    mount();
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();
    });
    const review=document.querySelector<HTMLImageElement>(".etsy-listing-image-review-frame img")!;
    expect(review.src).toContain("/preview");
    await act(async()=>{review.dispatchEvent(new Event("error", {bubbles:true}));});
    expect(review.src).toContain("/thumbnail");
    expect(review.src).not.toContain("/original");
  });
  it("zooms at the wheel cursor and resets on middle click instead of opening the PNG", async()=>{
    spy.mockResolvedValue(gallery);
    mount();
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();
    });
    const frame=document.querySelector<HTMLElement>(".etsy-listing-image-review-frame")!;
    const link=frame.querySelector<HTMLAnchorElement>(".etsy-listing-image-fullsize")!;
    const preview=frame.querySelector<HTMLImageElement>("img")!;
    vi.spyOn(frame,"getBoundingClientRect").mockReturnValue({
      x:50,y:70,left:50,top:70,right:550,bottom:570,width:500,height:500,
      toJSON:()=>({}),
    });
    const wheel=new WheelEvent("wheel",{
      bubbles:true,cancelable:true,deltaY:-200,clientX:430,clientY:160,
    });
    await act(async()=>{frame.dispatchEvent(wheel);});
    expect(wheel.defaultPrevented).toBe(true);
    expect(Number(frame.dataset.zoomScale)).toBeGreaterThan(1);
    const match=preview.style.transform.match(/translate\(([-\d.]+)px, ([-\d.]+)px\) scale\(([-\d.]+)\)/);
    expect(match).not.toBeNull();
    const scale=Number(match?.[3]);
    // The pixel at the pointer remains at the same screen position.
    expect(Number(match?.[1])).toBeCloseTo(130*(1-scale),5);
    expect(Number(match?.[2])).toBeCloseTo(-160*(1-scale),5);
    expect(preview.src).toContain("/preview");
    expect(preview.src).not.toContain("/original");

    const down=new MouseEvent("mousedown",{bubbles:true,cancelable:true,button:1});
    const middle=new MouseEvent("auxclick",{bubbles:true,cancelable:true,button:1});
    await act(async()=>{link.dispatchEvent(down);link.dispatchEvent(middle);});
    expect(down.defaultPrevented).toBe(true);
    expect(middle.defaultPrevented).toBe(true);
    expect(frame.dataset.zoomScale).toBe("1.000");
    expect(preview.style.transform).toBe("translate(0px, 0px) scale(1)");
    // No cover/contain switch: the preview always fits its square card.
    expect(frame.querySelector(".etsy-listing-image-fit-toggle")).toBeNull();
    expect(frame.dataset.fitMode).toBeUndefined();
    expect(link.getAttribute("href")).toContain("/original");
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("keeps product list wheel independent and fits each newly selected image", async()=>{
    spy.mockResolvedValue(gallery);
    mount();
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();
    });
    const firstFrame=document.querySelector<HTMLElement>(".etsy-listing-image-review-frame")!;
    vi.spyOn(firstFrame,"getBoundingClientRect").mockReturnValue({
      x:0,y:0,left:0,top:0,right:400,bottom:400,width:400,height:400,
      toJSON:()=>({}),
    });
    await act(async()=>{
      firstFrame.dispatchEvent(new WheelEvent("wheel",{
        bubbles:true,cancelable:true,deltaY:-240,clientX:290,clientY:220,
      }));
    });
    expect(Number(firstFrame.dataset.zoomScale)).toBeGreaterThan(1);
    const side=document.querySelector<HTMLElement>(".etsy-listing-image-library")!;
    const sideWheel=new WheelEvent("wheel",{bubbles:true,cancelable:true,deltaY:200});
    await act(async()=>{side.dispatchEvent(sideWheel);});
    expect(sideWheel.defaultPrevented).toBe(false);
    expect(Number(firstFrame.dataset.zoomScale)).toBeGreaterThan(1);
    await act(async()=>{
      document.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile")[1]?.click();
    });
    const newFrame=document.querySelector<HTMLElement>(".etsy-listing-image-review-frame")!;
    expect(newFrame).not.toBe(firstFrame);
    expect(newFrame.dataset.zoomScale).toBe("1.000");
    expect(newFrame.querySelector<HTMLImageElement>("img")?.src).toContain("/2/preview");
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("pans an enlarged preview by dragging without following the original link", async()=>{
    spy.mockResolvedValue(gallery);
    mount();
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();
    });
    const frame=document.querySelector<HTMLElement>(".etsy-listing-image-review-frame")!;
    const link=frame.querySelector<HTMLAnchorElement>("a")!;
    vi.spyOn(frame,"getBoundingClientRect").mockReturnValue({
      x:0,y:0,left:0,top:0,right:400,bottom:400,width:400,height:400,
      toJSON:()=>({}),
    });
    await act(async()=>{
      frame.dispatchEvent(new WheelEvent("wheel",{
        bubbles:true,cancelable:true,deltaY:-300,clientX:250,clientY:200,
      }));
    });
    const before=frame.querySelector<HTMLImageElement>("img")!.style.transform;
    await act(async()=>{
      link.dispatchEvent(new MouseEvent("pointerdown",{
        bubbles:true,cancelable:true,button:0,clientX:250,clientY:200,
      }));
      link.dispatchEvent(new MouseEvent("pointermove",{
        bubbles:true,cancelable:true,button:0,clientX:280,clientY:230,
      }));
      link.dispatchEvent(new MouseEvent("pointerup",{
        bubbles:true,cancelable:true,button:0,clientX:280,clientY:230,
      }));
    });
    const after=frame.querySelector<HTMLImageElement>("img")!.style.transform;
    expect(after).not.toBe(before);
    const click=new MouseEvent("click",{bubbles:true,cancelable:true,button:0});
    act(()=>{link.dispatchEvent(click);});
    expect(click.defaultPrevented).toBe(true);
  });
  it("never exposes deletion selection to users without manage permission",async()=>{
    spy.mockResolvedValueOnce(gallery);
    mount();
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();});
    expect(document.querySelector(".etsy-listing-image-delete-trigger")).toBeNull();
    expect(document.querySelector(".etsy-listing-image-select-all")).toBeNull();
  });
  it("selects, deselects and deletes exactly one chosen image with SHA guard",async()=>{
    const changed=vi.fn();
    const image=gallery.groups[0].images[0];
    spy.mockResolvedValueOnce(gallery).mockResolvedValueOnce({
      ok:true,deleted:true,drive_deleted:true,
      packId:image.packId,slot:image.slot,sha256:image.sha256,
    });
    mount(item,{canDelete:true,onImageDeleted:changed});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();});
    const trigger=document.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger")!;
    expect(trigger.textContent).toContain("Chọn ảnh để xóa");
    await act(async()=>{trigger.click();});
    const tiles=Array.from(document.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile"));
    expect(tiles[0].getAttribute("aria-pressed")).toBe("false");
    await act(async()=>{tiles[0].click();});
    expect(tiles[0].getAttribute("aria-pressed")).toBe("true");
    await act(async()=>{tiles[0].click();});
    expect(tiles[0].getAttribute("aria-pressed")).toBe("false");
    await act(async()=>{tiles[0].click();});
    expect(document.querySelector(".etsy-listing-image-selected-count")?.textContent)
      .toContain("1/2 ảnh");
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger.is-danger")?.click();});
    expect(document.querySelector("#etsy-listing-image-delete-title")?.textContent)
      .toContain("Xóa 1 ảnh đã chọn?");
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-confirm-actions .is-danger")?.click();
    });
    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[1][0]).toContain("/listings/1234567890/listing-images/"+pack+"/1?sha256="+image.sha256);
    expect(spy.mock.calls[1][1]).toEqual({method:"DELETE"});
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(1);
    expect(document.querySelector(".etsy-listing-image-delete-notice")?.textContent).toContain("Đã xóa 1 ảnh");
    expect(changed).toHaveBeenCalledTimes(1);
  });
  it("select all deletes only Listing Images of this opened design across garments",async()=>{
    const otherPack="sp-"+"c".repeat(40);
    const other={...gallery.groups[0].images[0],packId:otherPack,
      sha256:"c".repeat(64),thumbnailUrl:"/g500/thumb",previewUrl:"/g500/preview",
      originalUrl:"/g500/original"};
    const multi={...gallery,total:3,groups:[
      gallery.groups[0],{garmentCode:"G500",count:1,images:[other]},
    ]};
    spy.mockResolvedValueOnce(multi);
    for(const image of [...gallery.groups[0].images,other]){
      spy.mockResolvedValueOnce({ok:true,deleted:true,drive_deleted:true,
        packId:image.packId,slot:image.slot,sha256:image.sha256});
    }
    mount(item,{canDelete:true});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger")?.click();});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-select-all")?.click();});
    expect(document.querySelectorAll(".etsy-listing-image-tile.is-marked")).toHaveLength(3);
    expect(document.querySelector(".etsy-listing-image-selected-count")?.textContent).toContain("3/3 ảnh");
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger.is-danger")?.click();});
    expect(document.querySelector("#etsy-listing-image-delete-title")?.textContent)
      .toContain("Xóa toàn bộ 3 ảnh của design này?");
    expect(document.querySelector(".etsy-listing-image-confirm-selection")?.textContent)
      .toContain("G500: 1 ảnh");
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-confirm-actions .is-danger")?.click();
    });
    expect(spy).toHaveBeenCalledTimes(4);
    const deletes=spy.mock.calls.slice(1);
    expect(deletes.every(call=>call[1]?.method==="DELETE" &&
      String(call[0]).startsWith("/listings/1234567890/listing-images/"))).toBe(true);
    expect(deletes[2][0]).toContain(otherPack);
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(0);
    expect(document.querySelector(".etsy-listing-image-delete-notice")?.textContent)
      .toContain("Đã xóa toàn bộ 3 ảnh");
  });
  it("stops a multi-delete after a Drive failure, preserving the remaining selected images",async()=>{
    const first=gallery.groups[0].images[0];
    const third={...first,slot:3,sha256:"c".repeat(64)};
    spy.mockResolvedValueOnce({
      ...gallery,total:3,groups:[{...gallery.groups[0],count:3,
        images:[...gallery.groups[0].images,third]}],
    }).mockResolvedValueOnce({ok:true,deleted:true,drive_deleted:true,
      packId:first.packId,slot:first.slot,sha256:first.sha256})
      .mockRejectedValueOnce(new Error("Drive tạm lỗi"));
    const changed=vi.fn();
    mount(item,{canDelete:true,onImageDeleted:changed});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-badge")?.click();});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger")?.click();});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-select-all")?.click();});
    await act(async()=>{document.querySelector<HTMLButtonElement>(".etsy-listing-image-delete-trigger.is-danger")?.click();});
    await act(async()=>{
      document.querySelector<HTMLButtonElement>(".etsy-listing-image-confirm-actions .is-danger")?.click();
    });
    expect(spy).toHaveBeenCalledTimes(3); // GET, slot 1 success, slot 2 failure; slot 3 untouched
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
    expect(document.querySelectorAll(".etsy-listing-image-tile.is-marked")).toHaveLength(2);
    expect(document.querySelector(".etsy-listing-image-confirm-error")?.textContent)
      .toContain("Đã xóa 1/3 ảnh");
    expect(changed).toHaveBeenCalledTimes(1);
  });
  it("shows neutral empty value when no saved output exists",()=>{
    mount({...item,listingImages:[]});
    expect(document.querySelector(".etsy-listing-image-badge")).toBeNull();
    expect(spy).not.toHaveBeenCalled();
  });
});

it("requests only the selected image with its exact SHA and does not delete old output",async()=>{
  spy.mockImplementation(async (path,init)=>{
    if(init?.method==="POST")return {jobId:"rerun-1",listingKey:item.listingKey,packId:pack,slot:2,
      outputSha256:"b".repeat(64),protocol:"CAM_MUSE_IMAGE_SLOT_RERUN_V1",priority:"highest",
      status:"pending",state:"waiting_worker_contract",workerContractReady:false} as never;
    return gallery as never;
  });
  mount({...item,listingImages:[{garmentCode:"C1717",count:2,mainThumbnailUrl:"/main.png"}]},{canDelete:true});
  await act(async()=>{container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!.click();});
  const dialog=document.querySelector('[role="dialog"]')!;
  const tiles=dialog.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile");
  await act(async()=>{tiles[1].click();});
  const trigger=()=>dialog.querySelector<HTMLButtonElement>(".etsy-listing-image-rerun-trigger")!;
  expect(trigger().textContent).toBe("Tạo lại ảnh");
  await act(async()=>{trigger().click();});
  const writes=spy.mock.calls.filter(([,init])=>init?.method==="POST"||init?.method==="DELETE");
  expect(writes).toHaveLength(1);
  expect(writes[0][0]).toBe("/listings/"+item.listingKey+"/listing-images/"+pack+"/2/rerun");
  expect(JSON.parse(String(writes[0][1]?.body))).toEqual({confirm:true,output_sha256:"b".repeat(64)});
  expect(trigger().disabled).toBe(true);
  expect(trigger().textContent).toContain("Chờ Muse");
  expect(dialog.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
});

describe("Compact Picked Media", () => {
  const reviews = [10,9,8,7,6,5,4,3,2].map(slot => ({
    id: "private-" + slot, kind: "picked_preview" as const,
    label: (slot === 2 ? "Picked" : "Bộ 10") + " · C1717 · Ảnh " + slot,
    width: 1254, height: 1254, print_ready: false as const,
  }));
  const single = {garmentCode:"C1717",count:1,mainThumbnailUrl:"main.png",mainPackId:pack};
  const cover = () => container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!;
  const pending = () => container.querySelector<HTMLButtonElement>("button.etsy-listing-image-reviews")!;
  it("uses one Main and a separate link to nine private photos in slot order", async () => {
    mount({...item, listingImages:[single], internalReview:[
      ...reviews, {...reviews[0], id:"art", kind:"held_design"}, {...reviews[0], id:"m", kind:"muse_preview"},
    ]}, {canDelete:true});
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(cover().querySelector("img")?.getAttribute("src")).toBe("main.png");
    expect(pending().textContent).toBe("9 chờ duyệt");
    expect(container.querySelector('img[src$="original"]')).toBeNull();
    const dlg = container.querySelector("dialog")!;
    dlg.showModal = vi.fn();
    await act(async()=>pending().click());
    expect(dlg.showModal).toHaveBeenCalledOnce();
    expect(dlg.querySelector("img")?.src).toContain("private-2/original");
    expect(dlg.textContent).toContain("Chỉ xem nội bộ");
    expect(dlg.textContent).not.toContain("Xóa");
    expect(spy).not.toHaveBeenCalled();
    await act(async()=>{dlg.dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowLeft",bubbles:true}));});
    expect(dlg.querySelector("img")?.src).toContain("private-10/original");
  });
  it("shows a pending-only row without synthesizing a Main or exposing saved actions",()=>{
    mount({...item, listingImages:[], internalReview:reviews.slice(0,1)});
    expect(cover().querySelector("img")?.getAttribute("src")).toContain("private-10/thumbnail");
    expect(container.textContent).not.toContain("Chưa có ảnh");
    expect(container.querySelectorAll("button")).toHaveLength(1);
    expect(spy).not.toHaveBeenCalled();
  });
  it("retains separate access to saved G500 images and private C1717 previews", async()=>{
    spy.mockResolvedValue({...gallery,groups:[{...gallery.groups[0],garmentCode:"G500"}]});
    mount({...item,listingImages:[{...single,garmentCode:"G500"}],internalReview:reviews});
    expect(pending().textContent).toBe("9 chờ duyệt");
    await act(async()=>cover().click());
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
  });
  it("opens a mixed pack without adding private files to the saved gallery",async()=>{
    spy.mockResolvedValue(gallery);
    mount({...item,listingImages:[{...single,count:2}],internalReview:reviews.slice(0,-1)});
    expect(spy).not.toHaveBeenCalled();
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(pending().textContent).toBe("8 chờ duyệt");
    await act(async()=>cover().click());
    expect(spy).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
    expect(document.querySelector('.etsy-listing-image-overlay [src*="internal-review"]')).toBeNull();
  });
  it("opens all ten saved images on demand from one thumbnail",async()=>{
    const images=Array.from({length:10},(_,i)=>({...gallery.groups[0].images[0],
      slot:i+1,thumbnailUrl:"/slot-"+(i+1)+".png",previewUrl:"/preview-"+(i+1)+".png"}));
    spy.mockResolvedValue({...gallery,total:10,groups:[{garmentCode:"C1717",count:10,images}]});
    mount({...item,listingImages:[{...single,count:10,generationCounts:{extension:10,muse:0,unknown:0}}]});
    expect(spy).not.toHaveBeenCalled();
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(container.textContent).toContain("10 ảnh");
    expect(container.textContent).not.toContain("MUSE");
    await act(async()=>cover().click());
    const tiles=document.querySelectorAll<HTMLButtonElement>(".etsy-listing-image-tile");
    expect(tiles).toHaveLength(10);
    await act(async()=>tiles[9].click());
    expect(document.querySelector(".etsy-listing-image-review-frame img")?.getAttribute("src")).toBe("/preview-10.png");
    expect(spy).toHaveBeenCalledTimes(1);
  });
  it("deduplicates private receipts and the saved Main without loading the gallery",()=>{
    mount({...item,listingImages:[{...single,mainGenerationSource:"muse"}],internalReview:[
      {...reviews[0],id:"private-1",label:"Picked · C1717 · Ảnh 01"},
      ...reviews,{...reviews[0],id:"another-10"},
    ]});
    expect(pending().textContent).toBe("9 chờ duyệt");
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(container.querySelector(".etsy-listing-image-source")).toBeNull();
    expect(spy).not.toHaveBeenCalled();
  });
  it("previews ten private photos from one cover without saved management actions",async()=>{
    mount({...item,listingImages:[],internalReview:[...reviews,
      {...reviews[0],id:"private-1",label:"Picked · C1717 · Ảnh 01"}]}, {canDelete:true});
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(cover().querySelector("img")?.src).toContain("private-1/thumbnail");
    expect(container.querySelectorAll("button")).toHaveLength(1);
    const dlg=container.querySelector("dialog")!;
    dlg.showModal=vi.fn();
    await act(async()=>cover().click());
    expect(dlg.textContent).toContain("1/10");
    expect(dlg.textContent).not.toContain("Xóa");
    expect(spy).not.toHaveBeenCalled();
  });
  it("keeps private thumbnails available and retries a failed saved gallery",async()=>{
    spy.mockRejectedValueOnce(new Error("unavailable")).mockResolvedValueOnce(gallery);
    mount({...item,listingImages:[{...single,count:2}],internalReview:reviews.slice(0,-1)});
    await act(async()=>cover().click());
    expect(pending().textContent).toBe("8 chờ duyệt");
    await act(async()=>document.querySelector<HTMLButtonElement>(".etsy-listing-image-notice.is-error button")!.click());
    expect(document.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
    expect(spy).toHaveBeenCalledTimes(2);
  });
  it("keeps an open review on the same file across polls and closes it after approval",async()=>{
    mount({...item,listingImages:[single],internalReview:reviews});
    const dlg=container.querySelector("dialog")!;
    dlg.showModal=vi.fn();
    dlg.close=vi.fn();
    await act(async()=>pending().click());
    await act(async()=>{dlg.dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowRight",bubbles:true}));});
    expect(dlg.querySelector("img")?.src).toContain("private-3/original");
    const refresh=(internalReview:Listing["internalReview"])=>act(()=>root.render(
      <table><tbody><tr><ListingImageCell item={{...item,listingImages:[single],internalReview}}/></tr></tbody></table>
    ));
    refresh(reviews.slice(0,-1));
    expect(dlg.querySelector("img")?.src).toContain("private-3/original");
    refresh(reviews.slice(0,-2));
    expect(dlg.close).toHaveBeenCalledOnce();
    expect(dlg.querySelector("img")).toBeNull();
  });

  it("keeps modal tab on empty G500 bundle instead of snapping back to C1717 images",async()=>{
    spy.mockResolvedValue(gallery);
    mount({
      ...item,
      targetGarments:["C1717","G500"],
      activeBundleGarment:"C1717",
      garmentBundles:[
        {garmentCode:"C1717",label:"Comfort Colors 1717",shortLabel:"C1717",category:"tshirt",order:1,state:"completed",isActive:false,isCompleted:true,imageCount:2,imageTarget:10,videoStatus:"saved",videoReady:true,videoCount:1,videoTarget:1,videoAspect:"9:16",tiktokStatus:"needs_fact_check"},
        {garmentCode:"G500",label:"Gildan 5000 Classic Tee",shortLabel:"G500",category:"tshirt",order:2,state:"queued",isActive:true,isCompleted:false,imageCount:0,imageTarget:10,videoStatus:"not_queued",videoReady:false,videoCount:0,videoTarget:1,videoAspect:"9:16",tiktokStatus:"processing"},
      ],
      listingImages:[{garmentCode:"C1717",count:2,mainThumbnailUrl:"/main.png"}],
    });
    await act(async()=>{container.querySelector<HTMLButtonElement>(".etsy-listing-image-main")!.click();});
    const dialog=document.querySelector('[role="dialog"]')!;
    expect(dialog.querySelector('[data-modal-bundle-pill="C1717"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(dialog.querySelector('.etsy-listing-image-dialog-head [data-modal-bundle-pill="C1717"] small')?.textContent).toBe("2/10");
    expect(dialog.querySelector('[data-modal-bundle-pill="G500"] small')?.textContent).toBe("0/10");
    expect(dialog.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(2);
    await act(async()=>{dialog.querySelector<HTMLButtonElement>('[data-modal-bundle-pill="G500"]')!.click();});
    expect(dialog.querySelector('[data-modal-bundle-pill="G500"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(dialog.querySelectorAll(".etsy-listing-image-tile")).toHaveLength(0);
    expect(dialog.textContent).toContain("Chưa có ảnh đã lưu cho mẫu G500.");
  });
});
