import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { chromium } from "playwright";
import { fileURLToPath } from "node:url";
import { resolve, dirname } from "node:path";

const assets = resolve(dirname(fileURLToPath(import.meta.url)), "../dist/assets");
const names = await readdir(assets);
const cssNames = [...names.filter(n => /^index-.*\.css$/.test(n)), ...names.filter(n => /^EtsySpyPage-.*\.css$/.test(n))];
assert(cssNames.some(n => n.startsWith("EtsySpyPage-")), "Build frontend before running layout smoke");
const css = (await Promise.all(cssNames.map(n => readFile(resolve(assets,n),"utf8")))).join("\n");
const base = ["keywordSms","occasion","badge","metrics","observedAt","listingIdeas","action"];
const scopeColumns = {
  eligible:["pageTitle","trademark","design","redesign",...base],
  picked:["pageTitle","trademark","design","redesign","tiktokListing","listingImage","videoUgc",...base],
  later:["pageTitle",...base],
};
const labels = {pageTitle:"Product / Etsy",trademark:"Trademark",design:"Design",redesign:"Redesign",tiktokListing:"TikTok SEO",listingImage:"Media",videoUgc:"Video UGC",keywordSms:"Keyword SMS",occasion:"Occasion",badge:"Etsy Badge",metrics:"Demand",observedAt:"Observed",listingIdeas:"Listing Ideas",action:"Action"};
function badge(label) { return '<span class="etsy-occasion-badge"><span class="etsy-occasion-icon">•</span><span>'+label+'</span></span>'; }
function rowContents(id,single) {
  if(id==="pageTitle") return '<div class="etsy-product-identity"><a class="etsy-product-thumbnail-link" style="background:#d9e1ea"></a><div class="etsy-product-copy"><button class="etsy-v2-inspect-trigger etsy-product-title-trigger"><strong>Just a Love Goose Shirt, Cute Valentine Goose Tee, Valentines Day Shirt, Duck Valentine Tee, Valentine Gift, Retro Goose Heart Shirt</strong></button><div class="etsy-title-meta"><small>#4604742957</small><a>View on Etsy ↗</a></div></div></div>';
  if(id==="occasion") return '<div class="etsy-occasion-badges">'+(single?[["Humor & Sarcasm"]]:[["Valentine","Animals"],["Sports","Gaming"]]).map(row=>'<div class="etsy-occasion-badge-row">'+row.map(badge).join("")+'</div>').join("")+'</div>';
  if(id==="badge") return '<div class="etsy-badge-stack"><span class="etsy-pill etsy-demand bestseller">Bestseller</span><span class="etsy-review-proof-waiting">!</span></div>';
  if(id==="select") return '<input type="checkbox">';
  if(id==="listingImage") return '<div class="etsy-listing-image-layout"><div class="etsy-listing-image-primary"><button class="etsy-listing-image-main"></button></div><div class="etsy-listing-image-badges"><span class="etsy-listing-image-count">13 ảnh</span></div></div>';
  if(id==="keywordSms") return '<span class="etsy-sms-list">I Saw You on 8th Avenue Drinking a Smoothie T-shirt</span>';
  if(id==="action") return '<div class="etsy-row-actions"><button class="etsy-pick-button is-picked">Picked</button></div>';
  return labels[id]||"";
}
const cellClass={select:"etsy-select-cell",pageTitle:"etsy-title",design:"etsy-design-cell",redesign:"etsy-redesign-cell",tiktokListing:"etsy-tiktok-listing-cell",listingImage:"etsy-listing-image-cell",videoUgc:"etsy-video-ugc-cell",keywordSms:"etsy-sms-cell",occasion:"etsy-occasion-cell",action:"etsy-action-cell",observedAt:"etsy-time"};
const html=(scope,selectable)=>{
 const cols=[...(selectable?["select"]:[]),...scopeColumns[scope]];
 const days='<div class="etsy-observed-day-carousel"><div class="etsy-observed-day-grid"><button class="etsy-observed-day" data-pick-state="'+scope+'"><span class="etsy-observed-day-label">11/12</span><span class="etsy-observed-day-metrics"><span class="etsy-observed-day-eligible"><strong>24</strong><small>'+(scope==="eligible"?"Khả dụng":"Picked")+'</small></span>'+(scope==="eligible"?'<span class="etsy-observed-day-pick"><strong>11</strong><small>Picked</small></span>':'')+'</span></button></div></div>';
 const rows=[false,true].map(single=>'<tr class="etsy-product-row">'+cols.map(id=>'<td class="'+(cellClass[id]||"")+'" data-etsy-col="'+id+'">'+rowContents(id,single)+'</td>').join("")+'</tr>').join("");
 return '<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>'+css+'\nbody{margin:0}</style></head><body><main class="etsy-spy-page etsy-product-viewport"><section class="etsy-stage-canvas">'+days+'<div class="etsy-v2-results-layout"><div class="etsy-table-card" id="etsy-product-results"><div class="etsy-table-wrap is-viewport-fit"><table class="etsy-data-table is-products '+(selectable?"is-selectable ":"")+(scope==="picked"?"is-picked-listings":"")+'" data-etsy-layout="'+scope+'"><colgroup>'+cols.map(id=>'<col class="etsy-col-'+id+'">').join("")+'</colgroup><thead><tr>'+cols.map(id=>'<th data-etsy-col="'+id+'">'+(labels[id]||"")+'</th>').join("")+'</tr></thead><tbody>'+rows+'</tbody></table></div></div></div></section></main></body></html>';
};
const browser=await chromium.launch({channel:"chrome",headless:true,args:["--no-sandbox","--disable-dev-shm-usage"]});
let count=0;
try {
 for(const scope of ["eligible","picked","later"]) for(const width of [768,1024,1440,1856,1920,2560]){
   const page=await browser.newPage({viewport:{width,height:900}});
   try {
    await page.setContent(html(scope,scope!=="later"));
    const m=await page.evaluate(()=>{
      const table=document.querySelector(".etsy-data-table"), wrap=document.querySelector(".etsy-table-wrap");
      const row=table.tBodies[0].rows[0], header=table.tHead.rows[0], title=row.querySelector('[data-etsy-col="pageTitle"]');
      const rect=e=>e.getBoundingClientRect();
      const tags=[...row.querySelectorAll(".etsy-occasion-badge")].map(e=>({x:rect(e).x,y:rect(e).y,right:rect(e).right}));
      const single=table.tBodies[0].rows[1].querySelector(".etsy-occasion-badge");
      const text=single.lastElementChild;
      const result={table:Math.round(rect(table).width),wrap:wrap.clientWidth,viewport:innerWidth,title:rect(title).width,copy:rect(title.querySelector(".etsy-product-copy")).width,alignment:[...row.cells].every((e,i)=>Math.abs(rect(e).width-rect(header.cells[i]).width)<1.5),tags,grid:getComputedStyle(row.querySelector(".etsy-occasion-badges")).display,singleFits:text.scrollWidth<=text.clientWidth+1,document:document.documentElement.scrollWidth};
      const day=document.querySelector(".etsy-observed-day"), dayLabel=day.querySelector(".etsy-observed-day-label"), dayCount=day.querySelector(".etsy-observed-day-eligible"), pickedCount=day.querySelector(".etsy-observed-day-pick");
      result.dayStacked=getComputedStyle(day).textAlign==="left"&&Math.abs(rect(dayLabel).left-rect(dayCount).left)<1&&rect(dayCount).top>rect(dayLabel).top&&(!pickedCount||(Math.abs(rect(pickedCount).left-rect(dayCount).left)<1&&rect(pickedCount).top>=rect(dayCount).bottom));
      const keyword=row.querySelector(".etsy-sms-list"), productTitle=title.querySelector("strong");
      result.textWrap=[keyword,productTitle].every(el=>getComputedStyle(el).textAlign==="left"&&getComputedStyle(el).whiteSpace==="normal");
      const copy=title.querySelector(".etsy-product-copy"), trigger=title.querySelector(".etsy-product-title-trigger"), meta=title.querySelector(".etsy-title-meta"), thumb=title.querySelector(".etsy-product-thumbnail-link");
      const textRange=document.createRange();textRange.selectNodeContents(productTitle);
      const fragments=[...textRange.getClientRects()].filter(r=>r.width>0&&r.height>0);
      const lineCount=new Set(fragments.map(r=>Math.round(r.top))).size;
      result.trademarkWidth=row.querySelector('[data-etsy-col="trademark"]')?.getBoundingClientRect().width ?? 0;
      result.keywordWidth=rect(row.querySelector('[data-etsy-col="keywordSms"]')).width;
      result.designWidth=row.querySelector('[data-etsy-col="design"]')?rect(row.querySelector('[data-etsy-col="design"]')).width:0;
      result.titleTrailingSpace=rect(title).right-rect(copy).right;
      result.titleGeometry={align:getComputedStyle(productTitle).textAlign,wrap:getComputedStyle(productTitle).whiteSpace,copyWidth:Math.round(rect(copy).width),triggerWidth:Math.round(rect(trigger).width),lines:lineCount,firstTextOffset:fragments.length?Math.round(fragments[0].left-rect(copy).left):null,metaOffset:Math.round(rect(meta).left-rect(copy).left),metaBelow:rect(meta).top>=rect(trigger).bottom-1,thumbGap:Math.round(rect(copy).left-rect(thumb).right)};
      wrap.scrollLeft=wrap.scrollWidth;
      result.stickyTitle=rect(title).left-rect(wrap).left;
      return result;
    });
    const label=scope+" @ "+width;
    assert(m.title>=298,label+" Product width "+m.title);
    assert(m.copy>=180,label+" title text width "+m.copy);
    assert(m.alignment,label+" header/cell mismatch");
    assert(m.wrap<=width+2&&m.document<=width+2,label+" page overflow "+JSON.stringify(m));
    assert(m.grid==="flex"&&m.tags.length===4&&Math.abs(m.tags[0].y-m.tags[1].y)<1&&Math.abs(m.tags[2].y-m.tags[0].y-28)<1&&Math.abs(m.tags[2].y-m.tags[3].y)<1&&Math.abs(m.tags[1].x-m.tags[0].right-6)<1&&Math.abs(m.tags[3].x-m.tags[2].right-6)<1&&Math.abs(m.tags[0].x-m.tags[2].x)<1,label+" compact badge rows "+JSON.stringify(m.tags));
    assert(m.singleFits,label+" single occasion text clipped");
    assert(scope==="later" ? !m.trademarkWidth : m.trademarkWidth>=108 && m.trademarkWidth<=112,label+" trademark width "+m.trademarkWidth);
    if(scope==="eligible") {
      const g=m.titleGeometry;
      assert(m.title<=482&&m.titleTrailingSpace<=14,label+" product column has excess space "+JSON.stringify({title:m.title,gap:m.titleTrailingSpace}));
      assert(m.keywordWidth>=134&&m.designWidth>=102,label+" redistribution shrank a column");
      if(m.wrap>=1850) assert(m.keywordWidth>=190&&m.designWidth>=130,label+" unused width was not redistributed");
      assert(g.align==="left"&&g.wrap==="normal"&&g.copyWidth<=400&&g.lines>=2&&Math.abs(g.firstTextOffset)<=2&&Math.abs(g.metaOffset)<=2&&g.metaBelow&&g.thumbGap>=0&&g.thumbGap<=12,label+" eligible title layout "+JSON.stringify(g));
    }
    if(m.table>m.wrap+2) assert(m.stickyTitle>=-2&&m.stickyTitle<=44,label+" sticky identity "+m.stickyTitle);
    console.log(label+": product "+Math.round(m.title)+"px, text "+Math.round(m.copy)+"px, table "+m.table+"px, wrap "+m.wrap+"px, grid PASS");
    count++;
   }finally{await page.close();}
 }
 console.log("PASS "+count+" viewport/scope combinations");
}finally{await browser.close();}
