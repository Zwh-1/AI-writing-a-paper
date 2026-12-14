const path=require('path'),assert=require('assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const [port,pid,sid,secret,csrf]=JSON.parse(process.env.LIVE_FIXTURE);
const origin=`http://127.0.0.1:${port}`;
const build=require('../frontend/node_modules/esbuild').buildSync({stdin:{contents:`
import {createRoot} from 'react-dom/client';
import {setCsrf} from './src/client';
import {submitWriting} from './src/writing/submission';
import {RecentWriting} from './src/writing/WritingPreview';
const {pid,sid,csrf}=window.config;setCsrf(csrf);
const submit=()=>submitWriting(pid,sid,{operation:'generate',base_revision_id:null,instruction:'测试预览'});
createRoot(document.querySelector('main')).render(<><button id="start" onClick={async()=>{window.started=performance.now(); const [t]=await Promise.all([submit(),submit()]); window.receipt=t.id;}}>生成</button><RecentWriting pid={pid} sid={sid}/></>);
`,resolveDir:path.resolve('frontend'),loader:'tsx'},jsx:'automatic',bundle:true,write:false,outdir:'out',define:{'process.env.NODE_ENV':'"production"'}});
const js=build.outputFiles.find(f=>f.path.endsWith('.js')).text,css=build.outputFiles.find(f=>f.path.endsWith('.css')).text;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:path.resolve('.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 try{
  const context=await browser.newContext({viewport:{width:1366,height:800}}),errors=[];
  await context.addCookies([{name:'paper_session',value:csrf,url:origin}]);
  await context.addInitScript(v=>window.config=v,{pid,sid,csrf});
  await context.route(origin+'/fixture-ui',r=>r.fulfill({contentType:'text/html',body:'<meta charset=utf-8><style>'+css+'</style><main></main><script src="/app.js"></script>'}));
  await context.route(origin+'/app.js',r=>r.fulfill({contentType:'text/javascript',body:js}));
  context.on('page',p=>{p.on('pageerror',e=>errors.push(e.message));p.on('response',r=>{if(r.status()>=400)console.error(r.status(),new URL(r.url()).pathname)});p.setDefaultTimeout(8000)});
  const emit=async i=>{const r=await context.request.post(origin+'/fixture/'+i,{headers:{'X-Fixture':secret}});assert.equal(r.status(),200);return r.json()};
  const page=await context.newPage();await page.goto(origin+'/fixture-ui');await page.click('#start');
  await page.waitForFunction(()=>window.receipt && document.querySelector('[role=status]')?.textContent==='已排队');
  const receipt=await page.evaluate(()=>performance.now()-window.started);
  const times=[];
  const draft='.writing-live-text';
  for(let i=1;i<=30;i++){
    const {commit}=await emit(i);
    await page.waitForFunction(i=>document.querySelector('.writing-live-text')?.textContent.endsWith('片段'+i+'。'),i);
    times.push(await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>r(Date.now()))))-commit);
  }
  assert(!((await page.locator('.writing-live').innerText()).includes('等待工作进程领取任务')));
  assert.equal(await page.locator('[role=status]').innerText(),'正在接收内容');
  assert.equal(await page.evaluate(()=>performance.getEntriesByName('writing:submit-to-receipt').length),1);
  const full=await page.textContent(draft);await page.locator('summary').first().click();assert.equal(await page.isVisible(draft),false);
  await page.reload();await page.waitForSelector(draft);assert.equal(await page.textContent(draft),full);
  const other=await context.newPage();await other.setViewportSize({width:375,height:760});await other.goto(origin+'/fixture-ui');await other.waitForSelector(draft);
  await context.setOffline(true);await page.waitForTimeout(350);await emit(31);await context.setOffline(false);
  for(const p of [page,other]){
   await p.waitForFunction(()=>document.querySelector('.writing-live-text')?.textContent==='片段31。');
   await p.locator('select').selectOption({index:1});assert.equal(await p.textContent(draft),full);
   assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  }
  const cancelled=page.waitForResponse(r=>r.url().endsWith('/cancel')&&r.request().method()==='POST');
  await page.getByText('停止生成',{exact:true}).click();assert.equal((await cancelled).status(),200);
  await other.getByText('正在停止',{exact:true}).waitFor();
  await emit(-1);
  for (const p of [page,other]){await p.getByText('已停止',{exact:true}).waitFor();await p.getByText(/2 次费用待核对/).waitFor()}
  times.sort((a,b)=>a-b);console.log(JSON.stringify({receipt_ms:receipt,n:times.length,p50:times[14],p95:times[28],max:times[29],errors}));
  assert.deepEqual(errors,[]);assert(receipt<=1000 && times[28]<=500);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
