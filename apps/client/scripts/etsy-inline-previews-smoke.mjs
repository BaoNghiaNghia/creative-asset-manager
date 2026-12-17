import {build} from 'esbuild';
import {chromium} from 'playwright';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const bundle = await build({
  stdin: {contents:`
    import {createRoot} from 'react-dom/client';
    import {ImageProgress} from './app/etsy-spy/ImageProgress';
    const design = (id,kind) => ({id,kind,label:'front '+id,width:1086,height:1448,print_ready:false});
    const item={listingKey:'1234567890',designs:[],extraction:{status:'needs_ai',extension_progress:{state:'qa_hold',captured:2}},
      internalReview:[design('a','held_design'),design('b','opaque_design')]};
    createRoot(document.getElementById('picked')).render(<ImageProgress inGallery item={{...item,
      designs:[{id:'asset'}], internalReview:[design('m','muse_preview'),design('p','picked_preview')]}}/>);
    createRoot(document.getElementById('cell')).render(<ImageProgress item={item}/>);
    createRoot(document.getElementById('missing')).render(<ImageProgress item={{...item,
      extraction:{status:'needs_ai',extension_progress:{state:'qa_hold',captured:0}},internalReview:[]}}/>);
  `,resolveDir:process.cwd(),loader:'tsx'},
  jsx:'automatic',bundle:true,write:false,outdir:'out',format:'iife'
});
const script=bundle.outputFiles.find(f=>f.path.endsWith('.js')).text;
const css=['EtsySpyPage.css','EtsySpyImages.css','ImageProgress.css']
  .map(n=>readFileSync('app/etsy-spy/'+n,'utf8').replace(/@import[^;]*;/g,'')).join('\n');
const browser=await chromium.launch();
try{
 for(const [width,height,deviceScaleFactor,hasTouch] of [[320,720,2,true],[390,844,3,true],[768,1024,2,true],[1440,900,1,false]]){
  const page=await browser.newPage({viewport:{width,height},deviceScaleFactor,hasTouch});
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  const images=[];
  await page.route('https://fixture.invalid/**',route=>{
    const url=route.request().url();
    if(url.endsWith('fixture.invalid/'))return route.fulfill({contentType:'text/html',body:'<!doctype html><meta name="viewport" content="width=device-width"><main class="etsy-spy-page"><div id="cell" class="etsy-design-cell"></div><div id="missing"></div><div id="picked"></div></main>'});
    if(!url.includes('internal-review/'))return route.abort();
    images.push(url);
    return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1086" height="1448"><rect x="0" y="0" width="1086" height="1448" fill="#346688"/></svg>'});
  });
  await page.goto('https://fixture.invalid/');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await page.waitForFunction(()=>[...document.querySelectorAll('#cell img')].filter(x=>x.naturalWidth>0).length===1,null,{timeout:6500});
  assert.ok(images.length===1&&images.every(x=>x.endsWith('thumbnail')));
  assert.equal((await page.locator('#cell').innerText()).trim(),'');
  assert.match(await page.locator('#missing').innerText(),new RegExp('Chưa có PNG'));
  const thumb=page.locator('.etsy-design-thumb').first();
  const box=await thumb.boundingBox();assert.ok(box.width>=44&&box.height>=44&&box.x+box.width<=width);
  if(hasTouch)await thumb.tap();else{await thumb.focus();await page.keyboard.press('Enter')}
  const dlg=page.locator('dialog[open]');
  await dlg.waitFor({timeout:3000});
  assert.ok((await dlg.locator('img').getAttribute('src')).endsWith('a/original'));
  const bounds=await dlg.boundingBox();
  assert.ok(bounds.x>=0&&bounds.y>=0&&bounds.width<=width&&bounds.height<=height);
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(()=>document.querySelector('dialog img').src.endsWith('b/original'),null,{timeout:2000});
  await page.keyboard.press('Escape');
  await dlg.waitFor({state:'hidden',timeout:2000});
  const button=page.getByRole('button',{name:'Ảnh listing chờ duyệt (1)'});
  const pos=await button.boundingBox();assert.ok(pos.height>=44&&pos.x+pos.width<=width);
  if(hasTouch)await button.tap();else{await button.focus();await page.keyboard.press('Enter')}
  await dlg.waitFor({timeout:3000});
  assert.ok((await dlg.locator('img').getAttribute('src')).endsWith('p/original'));
  assert.match(await dlg.innerText(),new RegExp('Chỉ xem nội bộ'));
  const rect=await dlg.boundingBox();
  assert.ok(rect.x>=0&&rect.y>=0&&rect.width<=width&&rect.height<=height);
  await page.keyboard.press('Escape');
  await dlg.waitFor({state:'hidden',timeout:2000});
  assert.deepEqual(errors,[]);
  console.log('PASS',width,height,'DPR',deviceScaleFactor,hasTouch?'touch':'keyboard',box.width,box.height);
  await page.close();
 }
}finally{await browser.close()}
