// Offline fixture, no session, SMS, generation or real product files.
import {build} from "esbuild";
import {firefox} from "playwright";
import assert from "node:assert/strict";
import {mkdir} from "node:fs/promises";

const code = await build({stdin:{contents:`
  import {createRoot} from "react-dom/client";
  import {PrintReview} from "./app/etsy-spy/PrintReview";
  const status={count:2,state:"review",ready:false,placement:"front"};
  createRoot(document.getElementById("root")).render(
    <PrintReview status={status} code="C1717" listing="1234567"
      manage={!location.search} changed={()=>{}} start={()=>{}}/>);
`,loader:"tsx",resolveDir:process.cwd()},jsx:"automatic",bundle:true,write:false,
  outdir:"out",define:{"process.env.NODE_ENV":'"production"'}});
const script = code.outputFiles.find(f=>f.path.endsWith(".js")).text;
const styles = code.outputFiles.find(f=>f.path.endsWith(".css")).text;
const stub = {count:2,placement:"front",state:"review",ready:false,shade:"Pepper",
  pack:"test",main:"a".repeat(64),selected:["a"],reasons:["multiple_positions"],
  version:"b".repeat(64),photos:{},views:["front","back"].map((position,i)=>({
    position,primary:i===0,group:"G01",set:null,variant:1,id:i?"b":"a",original:"/img/"+i}))};
const browser=await firefox.launch();
try {
  await mkdir(".ui-qa/print-review",{recursive:true});
  for(const width of [390,768,820,1440]){
    const page=await browser.newPage({viewport:{width,height:width===390?844:width===768?1024:900},
      hasTouch:width<=820,deviceScaleFactor:width<=820?2:1});
    const failures=[];let submissions=0;
    page.on("pageerror",e=>failures.push(e.message));
    await page.route("**/*",async route=>{
      const req=route.request(), url=new URL(req.url());
      assert.equal(url.hostname,"fixture.invalid");
      if(req.resourceType()==="document")return route.fulfill({contentType:"text/html",
        body:'<meta name="viewport" content="width=device-width"><style>'+styles+
        '</style><div class="picked-pack" style="position:relative;width:100px" id="root"></div>'});
      if(url.pathname.includes("/print-review/")){
        if(req.method()==="POST"){
          const body = req.postDataJSON();
          assert.equal(body.choice,submissions ? "confirm" : "hold");
          if(submissions) {
            assert.deepEqual(body.positions,["a","b"]);
            assert.deepEqual(Object.keys(body.photos),["front","back"]);
            assert.equal(new Set(Object.values(body.photos)).size,2);
            assert(Object.values(body.photos).every(sha=>/^[a-f0-9]{64}$/.test(sha)));
            assert.equal(body.checked,true);
          }
          submissions++;
        }
        return route.fulfill({json:stub});
      }
      return route.fulfill({contentType:"image/svg+xml",
        body:'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="800"><rect width="800" height="800" fill="#264653"/></svg>'});
    });
    const open=async(suffix="")=>{
      await page.goto("https://fixture.invalid/"+suffix);
      await page.addScriptTag({content:script});
      const btn=page.getByRole("button",{name:/Đối chiếu hình in/});
      await btn.press("Enter");
      await page.getByText(/Mặt lưng ·|Mặt lưng G01/).first().waitFor({timeout:6000});
    };
    await open();
    const accept=page.getByRole("button",{name:"Xác nhận bản bán"});
    await page.locator("figcaption input").nth(1).check();
    assert.equal(await page.locator('input[type=file]').count(),2);
    assert(await accept.isDisabled());
    assert(await page.locator("dialog").evaluate(n=>n.scrollWidth<=n.clientWidth+1));
    await page.screenshot({path:".ui-qa/print-review/"+width+".png"});
    await page.keyboard.press("Escape");
    await page.locator("dialog").waitFor({state:"detached"});
    await page.locator(".print-trigger").click();
    await page.getByRole("button",{name:"Tạm giữ bộ ảnh"}).click();
    await page.locator("dialog").waitFor({state:"detached"});
    assert.equal(submissions,1);
    await open();
    await page.locator("figcaption input").nth(1).check();
    const photo=async color=>({name:"fixture.png",mimeType:"image/png",buffer:Buffer.from(
      await page.evaluate(color=>{
        const canvas=document.createElement("canvas");
        canvas.width=canvas.height=640;
        const ctx=canvas.getContext("2d");
        ctx.fillStyle=color;ctx.fillRect(0,0,640,640);
        return canvas.toDataURL().split(",")[1];
      },color),"base64")});
    const files=page.locator("input[type=file]");
    const front=await photo("red");
    await files.nth(0).setInputFiles(front);
    await page.locator(".print-proof a").first().waitFor({timeout:5000});
    await files.nth(1).setInputFiles(front);
    await page.getByText("Các mặt cần ảnh khác nhau.").waitFor({timeout:5000});
    assert(await accept.isDisabled());
    await files.nth(1).setInputFiles(await photo("blue"));
    await page.locator(".print-agree input").check({timeout:5000});
    assert.equal(await page.locator(".print-proof a").count(),2);
    await accept.click();
    await page.locator("dialog").waitFor({state:"detached",timeout:5000});
    assert.equal(submissions,2);
    await open("?readonly");
    assert.equal(await accept.count(),0);
    assert.equal(await page.locator("footer button").count(),0);
    assert.deepEqual(failures,[]);
    console.log("PASS",width,"px, read-only, manage, keyboard, proof, overflow, hold");
    await page.close();
  }
} finally {await browser.close()}
