const fs=require('fs'),path=require('path'),assert=require('assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=path.resolve(__dirname,'..'),origin='http://127.0.0.1:8765',pid='54fc8d3812c147989b60f67ffcd0e9d7',out=path.join(root,'.runtime/autopilot-terminal-20261204');
(async()=>{
 const session=JSON.parse(fs.readFileSync(path.join(root,'.runtime/session-8765.json'),'utf8'));
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 try {
  const context=await browser.newContext({viewport:{width:1440,height:1080},locale:'zh-CN'});
  assert.equal((await context.request.post(origin+'/api/v1/session',{data:{token:session.bootstrap_token}})).status(),200);
  await context.addInitScript(pid=>{
   localStorage.setItem('paper_project',pid);window.__liveFrames=[];
   const Native=window.EventSource;
   window.EventSource=class extends Native{constructor(url,opts){super(url,opts);if(String(url).includes('/automation/tasks/'))for(const type of ['snapshot','progress','delta','done'])this.addEventListener(type,event=>{const data=JSON.parse(event.data);window.__liveFrames.push({type,phase:data.phase||data.task?.phase,status:data.task?.status,workers:data.material_workers||data.detail?.material_workers});});}};
  },pid);
  const page=await context.newPage(),errors=[],consoleErrors=[],writes=[];page.setDefaultTimeout(30000);
  page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error')consoleErrors.push(m.text());});
  await page.route('**/api/v*/**',async route=>{const req=route.request();if(!['GET','HEAD','OPTIONS'].includes(req.method())&&!req.url().endsWith('/session')){writes.push(new URL(req.url()).pathname);return route.abort();}return route.continue();});
  await page.goto(origin,{waitUntil:'domcontentloaded'});await page.getByRole('button',{name:'资料库',exact:true}).click();await page.getByRole('tab',{name:'AI 处理',exact:true}).click();
  const panel=page.getByRole('region',{name:'AI 托管实时输出'});await panel.waitFor();
  await page.waitForFunction(()=>window.__liveFrames.some(frame=>frame.type==='snapshot'&&frame.status==='running'));
  await page.waitForFunction(()=>new Set(window.__liveFrames.filter(frame=>frame.type==='progress').map(frame=>frame.phase)).size>=2,{timeout:30000});
  await page.waitForFunction(()=>window.__liveFrames.some(frame=>frame.workers?.active?.length===3));
  await panel.getByLabel('资料并发状态').waitFor();
  await panel.screenshot({path:path.join(out,'actual-running-desktop.png')});
  const frames=await page.evaluate(()=>window.__liveFrames);
  await page.setViewportSize({width:390,height:844});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));await panel.screenshot({path:path.join(out,'actual-running-mobile.png')});
  assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
  const result={passed:true,actual_task:true,task_id:'eba3e6dc3dae418e8cef32f8ba4fe3f8',frames:frames.slice(-12),frame_count:frames.length,peak_file_workers:Math.max(0,...frames.map(frame=>frame.workers?.active?.length||0)),worker_samples:frames.filter(frame=>frame.workers).slice(-3),page_errors:errors,console_errors:consoleErrors,business_writes:0};
  fs.writeFileSync(path.join(out,'actual-browser-report.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
 }finally{await browser.close();}
})().catch(e=>{console.error(e.stack||String(e));process.exitCode=1;});
