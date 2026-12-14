const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=path.resolve(__dirname,'..');
const port=Number(process.env.PAPER_BROWSER_PORT||8765);
const origin='http://127.0.0.1:'+port;
const output=path.join(root,'.runtime/editor-crash-20261130');
const pid='bcc2b1c6944946508906ee6e0ecaa80a';
(async()=>{
 const session=JSON.parse(fs.readFileSync(path.join(root,'.runtime/session-'+port+'.json'),'utf8'));
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 try{
  const context=await browser.newContext({viewport:{width:1440,height:1000},locale:'zh-CN'});
  assert.equal((await context.request.post(origin+'/api/v1/session',{data:{token:session.bootstrap_token}})).status(),200);
  const get=async url=>{const r=await context.request.get(origin+'/api/v1'+url);assert.equal(r.status(),200);return r.json();};
  const records=await get('/projects/'+pid+'/investigations');assert(records.length,'This read-only check needs an existing investigation');
  const selected=records[0];const sections=await get('/projects/'+pid+'/sections');const sid=sections[2].id;
  const page=await context.newPage();page.setDefaultTimeout(15000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(({pid,id,sid})=>{localStorage.setItem('paper_project',pid);localStorage.setItem('paper_section',sid);localStorage.setItem('paper-investigation:'+pid,id);},{pid,id:selected.id,sid});
  const checks=[];
  for(const variant of ['actual_legacy_session','missing_optional_fields','null_file_ids','missing_data']){
   const routePattern='**/investigations/'+selected.id;
   await page.unrouteAll({behavior:'wait'});
   let injected=0;
   if(variant!=='actual_legacy_session')await page.route(routePattern,async route=>{
    const response=await route.fetch();const envelope=await response.json();const record=envelope.data;const data={...record.data};
    if(variant==='missing_optional_fields'){delete data.file_ids;delete data.goal;delete data.section_id;}
    if(variant==='null_file_ids')data.file_ids=null;
    const normalized={...record,data,tasks:undefined};if(variant==='missing_data')delete normalized.data;
    try { await route.fulfill({response,json:{...envelope,data:normalized}}); injected+=1; } catch(error) {
     if(!route.request().failure())throw error;
    }
   });
   await page.goto(origin+'/?page=editor&section='+sid,{waitUntil:'domcontentloaded'});
   await page.locator('.investigation-panel > summary small').filter({hasText:variant==='actual_legacy_session'?/份资料/:/0 份资料 · 0 个任务/}).waitFor();
   await page.locator('.tiptap').waitFor();
   assert.equal(await page.locator('.page-recovery').count(),0,variant);
   assert.equal(await page.evaluate(pid=>localStorage.getItem('paper-investigation:'+pid),pid),selected.id);
   assert.equal(errors.length,0,errors.join('\n'));
   if(variant!=='actual_legacy_session')assert(injected>0,'No simulated response was delivered: '+variant);
   checks.push({variant,injected,summary:await page.locator('.investigation-panel > summary small').innerText(),crashed:false});
   if(variant==='actual_legacy_session')await page.screenshot({path:path.join(output,'editor-fixed-desktop.png')});
  }
  await page.unrouteAll({behavior:'wait'});
  for(const width of [768,390]){
   await page.setViewportSize({width,height:1000});await page.reload({waitUntil:'domcontentloaded'});await page.locator('.tiptap').waitFor();
   assert.equal(await page.locator('.page-recovery').count(),0);assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   checks.push({width,crashed:false,overflow:false});
   await page.screenshot({path:path.join(output,'editor-fixed-'+width+'.png')});
  }
  fs.writeFileSync(path.join(output,'session-browser-report.json'),JSON.stringify({checks,errors,selected_session_id:selected.id,model_calls:0},null,2));
  console.log(JSON.stringify({checks,errors},null,2));
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
