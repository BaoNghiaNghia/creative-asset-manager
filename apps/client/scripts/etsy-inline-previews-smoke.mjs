import {build} from 'esbuild';
import {chromium} from 'playwright';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const bundle = await build({
  stdin: {contents:`
    import {createRoot} from 'react-dom/client';
    import {ListingImageCell} from './app/etsy-spy/ListingImageCell';
    import {DesignCell} from './app/etsy-spy/DesignCell';
    import {ImageProgress} from './app/etsy-spy/ImageProgress';
    const design = (id,kind) => ({id,kind,label:'front '+id,width:1086,height:1448,print_ready:false});
    const item={listingKey:'1234567890',designs:[],extraction:{status:'needs_ai',extension_progress:{state:'qa_hold',captured:2}},
      internalReview:[design('a','held_design'),design('b','opaque_design')]};
    const mapped = Array.from({length: 9}, (_,i) => ({
      id:'d'+i, job_id:'job', position:'front', variant:i+1, output_sha256:'a'.repeat(64),
      thumbnail_url:'/designs/'+i+'/thumbnail', original_url:'/designs/'+i+'/original'
    }));
    const ids = ['4421186722','4625972711','4637313528'];
    createRoot(document.getElementById('listing')).render(
      <table className="etsy-data-table is-products is-picked-listings is-selectable" data-etsy-layout="picked">
        <colgroup>
          <col className="etsy-col-select"/><col className="etsy-col-pageTitle"/><col className="etsy-col-design"/>
          <col className="etsy-col-redesign"/><col className="etsy-col-tiktokListing"/>
          <col className="etsy-col-listingImage"/><col className="etsy-col-videoUgc"/>
          {['keywordSms','occasion','badge','metrics','observedAt','listingIdeas','action']
            .map(id=><col key={id} className={'etsy-col-'+id}/>)}
        </colgroup>
        <tbody>{ids.map(listingKey => <tr className="etsy-product-row" key={listingKey}>
          <td className="etsy-select-cell"><input type="checkbox"/></td>
          <td className="etsy-title" data-etsy-col="pageTitle">C1717 · {listingKey}</td>
          <td className="etsy-design-cell" data-etsy-col="design">
            <DesignCell item={{listingKey,picked:true,pageTitle:'C1717',designs:mapped}}/>
          </td>
          <td className="etsy-redesign-cell">—</td>
          <td className="etsy-tiktok-listing-cell">TikTok</td>
          <ListingImageCell item={{listingKey,picked:true,pageTitle:'C1717',designs:[{id:'mapped'}],
            listingImages:[{garmentCode:'C1717',count:1,mainPackId:'sp-test',mainThumbnailUrl:'main/thumbnail',
              mainGenerationSource:"muse",generationCounts:{muse:1,extension:0,unknown:0}}],
            internalReview:[10,2,3,4,5,6,7,8,9].map(n=>({...design(listingKey+'-'+n,'picked_preview'),
              label:(n===2?'Picked':'Bộ 10')+' · C1717 · Ảnh '+n}))}}/>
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
    if(!url.includes('/designs/') && !url.includes('internal-review/') && !url.includes('main/thumbnail'))return route.abort();
    images.push(url);
    return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1086" height="1448"><rect x="0" y="0" width="1086" height="1448" fill="#346688"/></svg>'});
  });
  await page.goto('https://fixture.invalid/');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await page.waitForFunction(()=>[...document.querySelectorAll('#cell img')].filter(x=>x.naturalWidth>0).length===2,null,{timeout:6500});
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
  const rail=page.locator('td.etsy-design-cell .etsy-design-thumbnails').first();
  await rail.evaluate(el=>el.scrollIntoView({block:'center',inline:'center'}));
  const buttons=rail.locator('button.etsy-design-thumb');
  assert.equal(await buttons.count(),9);
  assert.ok(await rail.evaluate(el=>el.scrollWidth>el.clientWidth && el.scrollLeft===0 &&
    el.clientWidth<=el.closest('td').clientWidth && getComputedStyle(el).overflowX==='auto'));
  await rail.evaluate(el=>{el.scrollLeft=el.scrollWidth});
  const last=buttons.last();
  await last.locator('img[data-image-state="ready"]').waitFor({timeout:5000});
  assert.ok(await rail.evaluate(el=>el.scrollLeft>0));
  if(hasTouch)await last.tap();else{await last.focus();await page.keyboard.press('Enter')}
  const gallery=page.locator('.etsy-design-gallery');
  await gallery.waitFor({timeout:2500});
  assert.equal(await gallery.locator('.etsy-design-gallery-artwork-original').getAttribute('src'),'/designs/8/original');
  await page.keyboard.press('Escape');
  await gallery.waitFor({state:'hidden',timeout:2000});
  await rail.evaluate(el=>{el.scrollLeft=0});
  await buttons.first().locator('img[data-image-state="ready"]').waitFor({timeout:5000});
  const cells=page.locator('.etsy-tiktok-listing-cell + .etsy-listing-image-cell');
  assert.equal(await cells.count(),3);
  assert.equal(await cells.locator('img').count(),3);
  assert.equal(await cells.locator('.etsy-media-source-count,.etsy-listing-image-source.is-muse').count(),0);
  const cell=cells.first();
  await cell.evaluate(el=>el.scrollIntoView({block:'nearest',inline:'center'}));
  const cover=cell.locator('.etsy-listing-image-main');
  const pending=cell.locator('button.etsy-listing-image-reviews');
  assert.equal(await pending.innerText(),'9 chờ duyệt');
  await cover.locator('img[data-image-state="ready"]').waitFor({timeout:6000});
  assert.ok(!images.some(url=>url.includes('4421186722-')));
  assert.ok(await cover.evaluate(el=>{
    const r=el.getBoundingClientRect(),p=el.closest('td').getBoundingClientRect();
    return r.width>=43.9 && r.height>=43.9 && r.x>=p.x-1 && r.right<=p.right+1 &&
      el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
  }), 'cover must remain reachable between sticky columns at '+width);
  assert.ok(await cell.evaluate(el=>{
    const r=el.getBoundingClientRect(),next=el.closest('tr').nextElementSibling.getBoundingClientRect();
    return r.bottom<=next.top+1 && document.documentElement.scrollWidth<=innerWidth+1;
  }));
  if(process.env.CAM_MEDIA_SCREENSHOTS)await cell.screenshot({path:'.ui-qa/media-'+width+'.png'});
  if(hasTouch)await pending.tap({timeout:4000});else{await pending.focus();await page.keyboard.press('Enter')}
  await dlg.waitFor({timeout:3000});
  assert.ok((await dlg.locator('img').getAttribute('src')).endsWith('4421186722-2/original'));
  const modal=await dlg.boundingBox();
  assert.ok(modal.x>=0&&modal.y>=0&&modal.width<=width&&modal.height<=height);
  await page.keyboard.press('ArrowLeft');
  await page.waitForFunction(()=>document.querySelector('dialog[open] img').src.endsWith('-10/original'),null,{timeout:2000});
  await page.keyboard.press('Escape');
  await dlg.waitFor({state:'hidden',timeout:2000});
  assert.deepEqual(errors,[]);
  console.log('PASS',width,height,'DPR',deviceScaleFactor,hasTouch?'touch':'keyboard',box.width,box.height);
  await page.close();
 }
}finally{await browser.close()}
