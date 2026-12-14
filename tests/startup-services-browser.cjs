const fs=require('fs'),path=require('path'),assert=require('assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=path.resolve(__dirname,'..'),port=process.env.PAPER_TEST_PORT||8765,origin=`http://127.0.0.1:${port}`;
(async()=>{
 const session=JSON.parse(fs.readFileSync(path.join(root,`.runtime/session-${port}.json`),'utf8'));
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 try{
  const context=await browser.newContext({viewport:{width:1440,height:1080},locale:'zh-CN'});
  assert.equal((await context.request.post(origin+'/api/v1/session',{data:{token:session.bootstrap_token}})).status(),200);
  const page=await context.newPage(),errors=[],writes=[];page.setDefaultTimeout(25000);page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/v*/**',async route=>{const req=route.request();if(!['GET','HEAD','OPTIONS'].includes(req.method())&&!req.url().endsWith('/session')){writes.push(new URL(req.url()).pathname);return route.abort();}return route.continue();});
  await page.goto(origin,{waitUntil:'domcontentloaded'});
  await page.getByRole('button',{name:'设置',exact:true}).click();
  await page.getByText('关于与诊断',{exact:true}).click();
  const title=page.getByText('本机服务自动启动 · 全部就绪',{exact:true});await title.waitFor();await title.click();
  const details=title.locator('..');
  for(const name of ['读取缓存','Surya 文档解析','Docker 引擎','本机协作网关','隔离绘图与执行'])await details.getByRole('cell',{name,exact:true}).waitFor();
  assert.equal(await details.getByRole('cell',{name:'已就绪',exact:true}).count(),5);
  const out=path.join(root,'.runtime/autopilot-stream-20261204');await details.screenshot({path:path.join(out,'all-services-desktop.png')});
  await page.setViewportSize({width:390,height:844});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await details.screenshot({path:path.join(out,'all-services-mobile.png')});
  assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
  const result={passed:true,live_service_status:true,service_count:5,page_errors:errors,business_writes:0};fs.writeFileSync(path.join(out,'all-services-browser.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
 }finally{await browser.close();}
})().catch(e=>{console.error(e.stack||String(e));process.exitCode=1;});
