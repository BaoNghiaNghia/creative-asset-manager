import {build} from 'esbuild';
import {chromium} from 'playwright';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const bundle = await build({
  stdin: {contents:`
    import {createRoot} from 'react-dom/client';
    import {ListingImageCell} from './app/etsy-spy/ListingImageCell';
    import {ImageProgress} from './app/etsy-spy/ImageProgress';
    const design = (id,kind) => ({id,kind,label:'front '+id,width:1086,height:1448,print_ready:false});
    const item={listingKey:'1234567890',designs:[],extraction:{status:'needs_ai',extension_progress:{state:'qa_hold',captured:2}},
      internalReview:[design('a','held_design'),design('b','opaque_design')]};
    const ids = ['4421186722','4625972711','4637313528'];
    createRoot(document.getElementById('listing')).render(
      <table className="etsy-data-table is-products is-picked-listings is-selectable" data-etsy-layout="picked">
        <colgroup>
          <col className="etsy-col-select"/><col className="etsy-col-pageTitle"/><col className="etsy-col-design"/>
          <col className="etsy-col-listingImage"/><col className="etsy-col-redesign"/>
          <col className="etsy-col-tiktokListing"/><col className="etsy-col-videoUgc"/>
          {['keywordSms','occasion','badge','metrics','observedAt','listingIdeas','action']
            .map(id=><col key={id} className={'etsy-col-'+id}/>)}
        </colgroup>
        <tbody>{ids.map(listingKey => <tr className="etsy-product-row" key={listingKey}>
          <td className="etsy-select-cell"><input type="checkbox"/></td>
          <td className="etsy-title" data-etsy-col="pageTitle">C1717 · {listingKey}</td>
          <td className="etsy-design-cell">Design</td><ListingImageCell item={{listingKey,picked:true,pageTitle:'C1717',designs:[{id:'mapped'}],
            listingImages:[{garmentCode:'C1717',count:1,mainPackId:'sp-test',mainThumbnailUrl:'main/thumbnail',
              generationCounts:{muse:0,extension:1,unknown:0}}],
            internalReview:[10,2,3,4,5,6,7,8,9].map(n=>({...design(listingKey+'-'+n,'picked_preview'),
              label:(n===2?'Picked':'Bộ 10')+' · C1717 · Ảnh '+n}))}}/>
          <td className="etsy-redesign-cell">—</td>
          <td className="etsy-tiktok-listing-cell">TikTok</td>
          <td className="etsy-video-ugc-cell">Video</td>
          {['keywordSms','occasion','badge','metrics','observedAt','listingIdeas']
            .map(id=><td key={id} data-etsy-col={id}/>)}
          <td className="etsy-action-cell">Actions</td>
        </tr>)}</tbody>
      </table>);
    createRoot(document.getElementById('picked')).render(<ImageProgress inGallery item={{...item,
      designs:[{id:'asset'}], internalReview:[design('m','muse_preview'),design('p','picked_preview')]}}/>);
    createRoot(document.getElementById('cell')).render(<ImageProgress item={item}/>);
    createRoot(document.getElementById('missing')).render(<ImageProgress item={{...item,
      extraction:{status:'needs_ai',extension_progress:{state:'qa_hold',captured:0}},internalReview:[]}}/>);
  `,resolveDir:process.cwd(),loader:'tsx'},
  jsx:'automatic',bundle:true,write:false,outdir:'out',format:'iife'
});
const script=bundle.outputFiles.find(f=>f.path.endsWith('.js')).text;
const css=['EtsySpyPage.css','EtsySpyEvo.css','EtsySpyImages.css','ImageProgress.css','ListingImageCell.css','EtsySpyWorkspaceV2.css','EtsySpyDesktopFit.css','EtsySpyViewportFit.css','EtsySpyTableLayout.css']
  .map(n=>readFileSync('app/etsy-spy/'+n,'utf8').replace(/@import[^;]*;/g,'')).join('\n');
const browser=await chromium.launch();
try{
 for(const [width,height,deviceScaleFactor,hasTouch] of [[320,700,2,true],[390,844,3,true],[440,956,3,true],[768,1024,2,true],[1024,768,2,true],[1440,900,1,false]]){
  const page=await browser.newPage({viewport:{width,height},deviceScaleFactor,hasTouch});
  const errors=[]; page.on('pageerror',e=>{errors.push(e.message); console.error(e.message)});
  page.on('console',msg=>{if(msg.type()==='error')errors.push(msg.text())});
  page.on('response',r=>{if(r.status()>=400)errors.push(r.status()+' '+r.url())});
  page.on('requestfailed',r=>{if(r.failure()?.errorText!=='net::ERR_ABORTED')errors.push(r.url())});
  const images=[];
  await page.route('https://fixture.invalid/**',route=>{
    const url=route.request().url();
    if(url.endsWith('fixture.invalid/'))return route.fulfill({contentType:'text/html',body:'<!doctype html><meta name="viewport" content="width=device-width"><style>body{margin:0}*{box-sizing:border-box}</style><main class="etsy-spy-page etsy-product-viewport"><div id="cell" class="etsy-design-cell"></div><div id="missing"></div><div id="picked"></div><div class="etsy-v2-results-layout"><div class="etsy-table-wrap" id="listing"></div></div></main>'});
    if(!url.includes('internal-review/') && !url.includes('main/thumbnail'))return route.abort();
    images.push(url);
    return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1086" height="1448"><rect x="0" y="0" width="1086" height="1448" fill="#346688"/></svg>'});
  });
  await page.goto('https://fixture.invalid/');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await page.waitForFunction(()=>[...document.querySelectorAll('#cell img')].filter(x=>x.naturalWidth>0).length===1,null,{timeout:6500});
  assert.ok(images.some(x=>x.endsWith('a/thumbnail'))&&images.every(x=>x.endsWith('thumbnail')));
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
  await page.waitForFunction(()=>document.querySelector('dialog[open] img').src.endsWith('b/original'),null,{timeout:2000});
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
  const cell=page.locator('.has-image-grid').first();
  assert.ok(await cell.evaluate(el=>{
    const row=el.closest('tr'), box=el.querySelector('.etsy-inline-tiles').getBoundingClientRect();
    const table=el.closest('.etsy-table-wrap').getBoundingClientRect();
    const left=row.querySelector('.etsy-title').getBoundingClientRect().right;
    const right=row.lastElementChild.getBoundingClientRect().left;
    return innerWidth<=680 || (box.left>=left && box.right<=Math.min(right,table.right)+1);
  }), 'sticky columns must leave all ten thumbnails visible at '+width);
  await cell.scrollIntoViewIfNeeded();
  const tiles=cell.locator('.etsy-inline-tile');
  assert.equal(await page.locator('.etsy-inline-tile').count(),30);
  assert.equal(await cell.locator('.is-pending').count(),9);
  assert.equal((await cell.innerText()).replace(/\s/g,''),'01020304050607080910');
  assert.equal(await cell.getByRole('button').count(),10);
  await page.waitForFunction(()=>[...document.querySelectorAll('.has-image-grid')][0]
    .querySelectorAll('img[data-image-state="ready"]').length===10,null,{timeout:6000});
  const sizes=await tiles.evaluateAll(nodes=>nodes.map(el=>{
    const r=el.getBoundingClientRect(),p=el.closest('td').getBoundingClientRect();
    return [r.width,r.height,r.x>=p.x-1&&r.right<=p.right+1,r.top];
  }));
  console.log('grid',width,sizes[0],new Set(sizes.map(x=>x[3])).size);
  assert.ok(sizes.every(x=>x[0]>=43.9&&x[1]>=43.9&&x[2]));
  assert.equal(new Set(sizes.map(x=>x[3])).size,2);
  assert.deepEqual(await tiles.allTextContents(),['01','02','03','04','05','06','07','08','09','10']);
  assert.ok(await cell.evaluate(el=>{
    const r=el.getBoundingClientRect(),next=el.closest('tr').nextElementSibling.getBoundingClientRect();
    return r.bottom<=next.top+1 && document.documentElement.scrollWidth<=innerWidth+1;
  }));
  if(process.env.CAM_MEDIA_SCREENSHOTS)await cell.screenshot({path:'.ui-qa/media-'+width+'.png'});
  if(!hasTouch)await tiles.last().hover();
  if(hasTouch)await tiles.last().tap({timeout:4000});else{await tiles.last().focus();await page.keyboard.press('Enter')}
  await dlg.waitFor({timeout:3000});
  assert.match(await dlg.locator('img').getAttribute('src'),/4421186722-10[/]original$/);
  const modal=await dlg.boundingBox();
  assert.ok(modal.x>=0&&modal.y>=0&&modal.width<=width&&modal.height<=height);
  await page.keyboard.press('ArrowLeft');
  await page.waitForFunction(()=>document.querySelector('dialog[open] img').src.endsWith('-9/original'),null,{timeout:2000});
  await page.keyboard.press('Escape');
  await dlg.waitFor({state:'hidden',timeout:2000});
  assert.deepEqual(errors,[]);
  console.log('PASS',width,height,'DPR',deviceScaleFactor,hasTouch?'touch':'keyboard',box.width,box.height);
  await page.close();
 }
}finally{await browser.close()}
