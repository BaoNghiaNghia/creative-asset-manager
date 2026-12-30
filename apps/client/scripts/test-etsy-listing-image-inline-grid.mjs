import assert from "node:assert/strict";
import { readFile, readdir, mkdir } from "node:fs/promises";
import { build } from "esbuild";
import { firefox } from "playwright";

// Run from apps/client. Mount the actual Media cell with the Picked column
// budget and intercept every request, including the on-demand gallery.
const bundle = await build({
  stdin: { contents: `
    import { createRoot } from "react-dom/client";
    import { ListingImageCell } from "./app/etsy-spy/ListingImageCell";
    const codes = ["C1717", "G180", "G185", "G500"];
    const cols = ["select","pageTitle","trademark","design","redesign","tiktokListing","listingImage",
      "videoUgc","keywordSms","occasion","badge","metrics","observedAt","listingIdeas","action"];
    function listing(n) {
      const targetGarments = codes.slice(0,n);
      return { listingKey:"10000"+n, picked:true, pageTitle:"Sample", targetGarments,
        listingImages:targetGarments.map((garmentCode,i)=>({
          garmentCode, count:10-i, mainGenerationSource:"extension",
          [i===1 ? "previewThumbnailUrl" : "mainThumbnailUrl"]:"/images/"+garmentCode+"/thumbnail",
          mainColorDisplay:{name:"Sand",hex:"#e3d5b4",status:"planned",suggestions:[]}
        }))};
    }
    createRoot(document.getElementById("table")).render(
      <table className="etsy-data-table is-products is-picked-listings is-selectable" data-etsy-layout="picked">
        <colgroup>{cols.map(c=><col key={c} className={"etsy-col-"+c}/>)}</colgroup>
        <tbody>{[2,1,3,4,0].map(n=><tr key={n} className="etsy-product-row" data-sets={n}>
          {cols.map(c=>c==="listingImage"
            ? <ListingImageCell key={c} item={listing(n)} garmentCode="C1717" sourceSort="recent"/>
            : <td key={c} data-etsy-col={c} className={c==="pageTitle"?"etsy-title":c==="videoUgc"?"etsy-video-ugc-cell":""}/>)}
        </tr>)}</tbody>
      </table>);
  `, resolveDir:process.cwd(), loader:"tsx" },
  jsx:"automatic", bundle:true, write:false, outdir:"out", format:"iife",
});
const script = bundle.outputFiles.find(f=>f.path.endsWith(".js")).text;
const assets = await readdir("dist/assets");
const sheets = ["index-", "EtsySpyPage-"].map(prefix=>assets.find(n=>n.startsWith(prefix)&&n.endsWith(".css")));
const css = (await Promise.all(sheets.map(n=>readFile("dist/assets/"+n,"utf8")))).join("\n");
await mkdir(".ui-qa/media", {recursive:true});
const browser = await firefox.launch();
try {
  for (const [width,height,dpr] of [[320,700,2],[390,844,3],[440,956,3],[768,1024,2],[1024,768,2],[1440,900,1]]) {
    const touch = width<=1024;
    const page = await browser.newPage({viewport:{width,height},deviceScaleFactor:dpr,hasTouch:touch});
    page.setDefaultTimeout(6000);
    const failures = [];
    page.on("pageerror", e=>failures.push(e.message));
    page.on("console", m=>{if(m.type()==="error") failures.push(m.text())});
    page.on("response", r=>{if(r.status()>=400) failures.push(r.url())});
    page.on("requestfailed", r=>failures.push(r.url()));
    let reads = 0;
    await page.route("**/*",async route=>{
      const req=route.request(), {pathname,origin}=new URL(req.url());
      if (origin!=="https://fixture.invalid" || req.method()!=="GET") return route.abort();
      if (pathname==="/") return route.fulfill({contentType:"text/html",body:
        '<!doctype html><meta name="viewport" content="width=device-width"><main class="etsy-spy-page etsy-product-viewport">'+
        '<section class="etsy-stage-canvas"><div class="etsy-v2-results-layout"><div class="etsy-table-card" id="etsy-product-results">'+
        '<div class="etsy-table-wrap is-viewport-fit" id="table"></div></div></div></section></main>'});
      if (pathname.endsWith("/100002/listing-images")) {
        reads++;
        return route.fulfill({json:{listingKey:"100002",total:2,groups:["C1717","G180"].map(code=>({
          garmentCode:code,count:1,images:[{slot:1,packId:code,sha256:code,thumbnailUrl:"/images/"+code+"/thumbnail",
            previewUrl:"/images/"+code+"/preview",originalUrl:"/images/"+code+"/original"}]
        }))}});
      }
      const match = pathname.match(/^\/images\/(C1717|G180|G185|G500)\/(thumbnail|preview)$/);
      if (match) return route.fulfill({path:"public/garments/"+match[1].toLowerCase()+".webp"});
      if (/^\/assets\/[\w.-]+\.woff2?$/.test(pathname)) return route.fulfill({path:"dist"+pathname});
      return route.abort();
    });
    await page.goto("https://fixture.invalid/");
    await page.addStyleTag({content:css});
    await page.addScriptTag({content:script});
    const cell=n=>page.locator('[data-sets="'+n+'"] .etsy-listing-image-cell');
    const pair=cell(2);
    await pair.evaluate(el=>el.scrollIntoView({block:"center",inline:"center"}));
    await pair.locator('img[data-image-state="ready"]').nth(1).waitFor();
    await page.evaluate(()=>document.fonts.ready);
    for (const n of [1,2,3,4,0]) {
      const metrics=await cell(n).evaluate(el=>{
        const rect=node=>node.getBoundingClientRect(),td=rect(el);
        return Array.from(el.querySelectorAll("[data-media-garment]"),button=>{
          const r=rect(button),tag=button.querySelector(".etsy-listing-image-garment"),t=rect(tag);
          return {code:tag.textContent,top:r.y,width:r.width,height:r.height,font:parseFloat(getComputedStyle(tag).fontSize),
            inside:r.x>=td.x-1 && r.right<=td.right+1 && t.left>=r.left && t.right<=r.right+1 && r.bottom<=td.bottom+1 &&
              button.scrollHeight<=button.clientHeight+1 && button.scrollWidth<=button.clientWidth+1};
        });
      });
      assert.deepEqual(metrics.map(m=>m.code),["C1717","G180","G185","G500"].slice(0,n));
      assert.ok(metrics.every(m=>m.inside&&m.width>=43.9&&m.height>=44&&m.font<=10),width+" "+JSON.stringify(metrics));
      if (n>=2) assert.equal(metrics[0].top,metrics[1].top,JSON.stringify(metrics));
    }
    assert.equal(await pair.locator(".etsy-listing-image-source").count(),0);
    assert.equal(reads,0);
    await pair.screenshot({path:".ui-qa/media/pair-"+width+".png"});
    await cell(4).evaluate(el=>el.scrollIntoView({block:"center",inline:"center"}));
    await cell(4).locator('img[data-image-state="ready"]').nth(3).waitFor();
    await cell(4).screenshot({path:".ui-qa/media/four-"+width+".png"});
    await pair.evaluate(el=>el.scrollIntoView({block:"center",inline:"center"}));
    for (const code of ["G180","C1717"]) {
      const button=pair.locator('[data-media-garment="'+code+'"]');
      if (touch) await button.tap();
      else { await button.hover(); await button.focus(); await page.keyboard.press("Enter"); }
      const dialog=page.getByRole("dialog");
      await dialog.locator('.etsy-listing-image-review-frame img[src="/images/'+code+'/preview"]').waitFor();
      assert.equal(await dialog.locator(".etsy-listing-image-tile").count(),1);
      assert.equal(await dialog.locator(".etsy-listing-image-review-frame .etsy-listing-image-garment").textContent(),code);
      assert.equal(await dialog.locator(".etsy-listing-image-tile .etsy-listing-image-garment").textContent(),code);
      const box=await dialog.boundingBox();
      assert.ok(box.x>=-1&&box.y>=-1&&box.width<=width+1&&box.height<=height+1,JSON.stringify(box));
      await page.keyboard.press("Escape");
      await dialog.waitFor({state:"hidden"});
    }
    assert.equal(reads,1);
    assert.deepEqual(failures,[]);
    console.log("PASS",width,height,"DPR",dpr,touch?"touch":"keyboard");
    await page.close();
  }
} finally {
  await browser.close();
}
