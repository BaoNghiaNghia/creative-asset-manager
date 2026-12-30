// Isolated browser QA: synthetic inputs, no live API or customer data.
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createServer, preview } from "vite";
import { chromium } from "playwright";
import { PNG } from "pngjs";
const dir=".ui-qa/pod-production";
const built=process.env.POD_QA_USE_BUILD==="1";
const server=built?await preview({preview:{host:"127.0.0.1",port:0,strictPort:true},logLevel:"error"}):await createServer({server:{host:"127.0.0.1",port:0,strictPort:true},logLevel:"error"});
let browser;
function rgbaPng(opaque=false){
 const png=new PNG({width:60,height:40});
 for(let y=0;y<40;y++)for(let x=0;x<60;x++){
   const i=(y*60+x)*4;
   if(opaque||x>=10&&x<50&&y>=10&&y<30){png.data[i]=230;png.data[i+1]=20;png.data[i+2]=30;png.data[i+3]=255;}
 }
 return PNG.sync.write(png);
}
function verifyPng(bytes,width,height,transparent){
 const png=PNG.sync.read(bytes);assert.equal(png.width,width);assert.equal(png.height,height);
 let density=0;
 for(let i=8;i<bytes.length;){
  const n=bytes.readUInt32BE(i),type=bytes.toString("ascii",i+4,i+8);
  if(type==="pHYs"){density++;assert.equal(bytes.readUInt32BE(i+8),11811);assert.equal(bytes.readUInt32BE(i+12),11811);assert.equal(bytes[i+16],1);}
  i+=n+12;
 }
 assert.equal(density,1);
 if(transparent){assert.equal(png.data[3],0);const center=(Math.floor(height/2)*width+Math.floor(width/2))*4;assert.equal(png.data[center+3],255);assert.ok(png.data[center]>200);}
 return {width,height,dpi:300,transparent};
}
try{
 if(!built)await server.listen();
 const info=server.httpServer.address(), base="http://127.0.0.1:"+info.port;
 browser=await chromium.launch({headless:true,args:["--no-sandbox"]});
 const context=await browser.newContext({viewport:{width:1440,height:1000},acceptDownloads:true});
 const page=await context.newPage();
 const errors=[];page.on("pageerror",error=>errors.push(String(error)));
 await page.route("**/api/**",route=>{
  if(route.request().url().endsWith("/api/v1/auth/identity"))return route.fulfill({json:{permissions:["pod_production.read","pod_production.run","etsy_spy.read","ai_operations.read","realistic_review_ugc.read"],navigation_modules:null,display_name:"Synthetic QA",active_tenant_id:"qa-only"}});
  return route.fulfill({status:404,json:{detail:"Synthetic QA route only"}});
 });
 await page.route("**/ready",r=>r.fulfill({json:{status:"ready"}}));
 await mkdir(dir,{recursive:true});
 const nav=page.locator(".inventory-desktop-sidebar .workspace-navigation");
 async function verifyExpandedTree(scope){
  await scope.getByRole("link",{name:"Upscale 4K",exact:true}).waitFor();
  for(const name of ["AI Operations","Shopify Assets","nowzent","GatorHats","Embroly","Tiktokshop","POD Production"]){
   assert.equal(await scope.getByRole("button",{name:"Collapse "+name+" navigation",exact:true}).getAttribute("aria-expanded"),"true",name+" should be expanded");
  }
  assert.equal(await scope.locator('[aria-expanded="false"]').count(),0);
 }
 await page.goto(base+"/etsy-spy");
 await verifyExpandedTree(nav);
 await page.screenshot({path:dir+"/expanded-etsy-spy-sidebar.png",fullPage:true});
 // Mobile opens the same fully expanded tree, not an always-open overlay.
 await page.setViewportSize({width:390,height:844});
 await page.getByRole("button",{name:"Open workspace navigation"}).click();
 const etsyDrawer=page.getByRole("dialog",{name:"Workspace navigation"});
 await verifyExpandedTree(etsyDrawer);
 await page.keyboard.press("Escape"); await etsyDrawer.waitFor({state:"detached"});
 await page.setViewportSize({width:1440,height:1000});
 await page.goto(base+"/pod-production/upscale");
 await page.getByRole("heading",{name:"Batch raster upscale"}).waitFor();
 await verifyExpandedTree(nav);
 assert.ok((await nav.innerText()).indexOf("Tiktok Spy")<(await nav.innerText()).indexOf("POD Production"));
 await page.getByRole("button",{name:"Collapse POD Production navigation"}).first().click();
 assert.equal(await nav.getByRole("link",{name:"Upscale 4K",exact:true}).count(),0);
 await page.getByRole("button",{name:"Expand POD Production navigation"}).first().click();
 assert.equal(await nav.getByRole("link",{name:"Upscale 4K",exact:true}).count(),1);
 await page.getByLabel("Select artwork files").setInputFiles([{name:"synthetic-front.png",mimeType:"image/png",buffer:rgbaPng()}]);
 await page.getByRole("button",{name:"Run all / retry errors"}).click();
 await page.getByRole("button",{name:"Download PNG"}).waitFor();
 await page.waitForFunction(()=>!document.querySelector("button.pod-primary")?.textContent?.includes("Processing"));
 const download1=page.waitForEvent("download");
 await page.getByRole("button",{name:"Download PNG"}).click();
 const d1=await download1, path1=dir+"/upscale-4k.png";await d1.saveAs(path1);
 const result1=verifyPng(await readFile(path1),4096,2731,true);
 await page.screenshot({path:dir+"/upscale-desktop.png",fullPage:true});
 await page.goto(base+"/pod-production/orders");
 await page.getByRole("heading",{name:"Order preparation"}).waitFor();
 await page.getByLabel("Order ID").fill("QA-001");
 await page.getByLabel("Artwork instructions / personalization").fill("Synthetic front/back QA only");
 await page.getByLabel("Select artwork files").setInputFiles([{name:"front.png",mimeType:"image/png",buffer:rgbaPng()},{name:"back-opaque.png",mimeType:"image/png",buffer:rgbaPng(true)}]);
 await page.getByRole("button",{name:"Run all / retry errors"}).click();
 await page.waitForFunction(()=>!document.querySelector("button.pod-primary")?.textContent?.includes("Processing"));
 assert.ok((await page.locator(".pod-table").innerText()).includes("No transparent source pixels"));
 const approvedRow=page.locator(".pod-table tbody tr").first();
 assert.equal(await approvedRow.getByRole("button",{name:"Download PNG"}).isDisabled(),true);
 assert.equal(await page.getByRole("button",{name:"Export reviewed manifest"}).isDisabled(),true);
 await approvedRow.getByRole("checkbox",{name:"Reviewed visually"}).check();
 const download2=page.waitForEvent("download");
 await approvedRow.getByRole("button",{name:"Download PNG"}).click();
 const d2=await download2,path2=dir+"/order-print.png";await d2.saveAs(path2);
 const result2=verifyPng(await readFile(path2),4500,5400,true);
 await page.locator(".pod-table tbody tr").nth(1).getByRole("button",{name:"Remove"}).click();
 const download3=page.waitForEvent("download");
 await page.getByRole("button",{name:"Export reviewed manifest"}).click();
 const d3=await download3,path3=dir+"/manifest.json";await d3.saveAs(path3);
 const manifest=JSON.parse(await readFile(path3,"utf8"));assert.equal(manifest.order_id,"QA-001");assert.equal(manifest.items.length,1);assert.equal(manifest.items[0].reviewed,true);
 await page.screenshot({path:dir+"/orders-desktop.png",fullPage:true});
 await page.setViewportSize({width:390,height:844});await page.reload();
 await page.getByRole("heading",{name:"Order preparation"}).waitFor();
 await page.getByRole("button",{name:"Open workspace navigation"}).click();
 const drawer=page.getByRole("dialog",{name:"Workspace navigation"});
 assert.equal(await drawer.getByRole("link",{name:"Upscale 4K"}).count(),1);
 await page.screenshot({path:dir+"/mobile-navbar.png"});
 await page.keyboard.press("Escape"); await drawer.waitFor({state:"detached"});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
 await page.setViewportSize({width:1440,height:1000});
 await page.goto(base+"/pod-production/overview");
 await page.getByRole("heading",{name:"From source artwork to print ready"}).waitFor();
 assert.equal(await page.locator(".pod-grid .pod-tool-card").count(),8);
 await page.screenshot({path:dir+"/studio-overview.png",fullPage:true});
 await page.goto(base+"/pod-production/extract");
 await page.getByRole("heading",{name:"Source gallery"}).waitFor();
 await page.getByLabel("Select artwork files").setInputFiles([{name:"source.png",mimeType:"image/png",buffer:rgbaPng()}]);
 await page.getByRole("button",{name:"Use fidelity prompt"}).click();
 const requestDownload=page.waitForEvent("download");
 await page.getByRole("button",{name:"Export request"}).click();
 const requestFile=await requestDownload;
 await requestFile.saveAs(dir+"/extract-request.json");
 const request=JSON.parse(await readFile(dir+"/extract-request.json","utf8"));
 assert.equal(request.status,"draft_not_submitted");
 assert.equal(request.sources[0].name,"source.png");
 assert.equal(request.dpi,300);
 await page.screenshot({path:dir+"/studio-extract.png",fullPage:true});
 for(const section of ["restore","personalization","library","configuration"]){
  await page.goto(base+"/pod-production/"+section);
  await page.locator(".pod-studio").waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
 }
 await page.setViewportSize({width:390,height:844});
 await page.goto(base+"/pod-production/extract");
 await page.getByRole("heading",{name:"Source gallery"}).waitFor();
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
 await page.screenshot({path:dir+"/studio-extract-mobile.png",fullPage:true});
 await context.close();
 assert.deepEqual(errors,[]);
 const result={ok:true,upscale:result1,print:result2,opaqueRejected:true,orderReviewRequired:true,manifestVerified:true,mobileNavigation:true,allGroupsExpandedOnEtsySpy:true,jsErrors:errors};
 await writeFile(dir+"/result.json",JSON.stringify(result,null,2));console.log(JSON.stringify(result));
}finally{if(browser)await browser.close();if(built)await new Promise(resolve=>server.httpServer.close(resolve));else await server.close();}
