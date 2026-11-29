// Isolated settings acceptance. No generation/probe request is permitted.
const fs=require('node:fs');const path=require('node:path');const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');const runtimeRoot=process.env.PAPER_BROWSER_RUNTIME_ROOT||root;
const fixtureDir=process.env.PAPER_BROWSER_FIXTURE_DIR||path.join(root,'.runtime/settings-redesign');const fixture=JSON.parse(fs.readFileSync(path.join(fixtureDir,'fixture.json'),'utf8'));
const session=fixture.bootstrap_token?fixture:JSON.parse(fs.readFileSync(path.join(fixtureDir,'session-'+fixture.port+'.json'),'utf8'));
const output=process.env.PAPER_BROWSER_OUTPUT||path.join(root,'.runtime/cooperation-ui');fs.mkdirSync(output,{recursive:true});
const {chromium}=require(path.join(runtimeRoot,'.runtime/browser/node_modules/playwright'));
(async()=>{const paths=fs.readdirSync(path.join(runtimeRoot,'.runtime/browsers')).filter(n=>n.startsWith('chromium')).flatMap(n=>['chrome-win64/chrome.exe','chrome-headless-shell-win64/chrome-headless-shell.exe'].map(t=>path.join(runtimeRoot,'.runtime/browsers',n,t)));
const browser=await chromium.launch({headless:true,executablePath:paths.find(p=>fs.existsSync(p))});const page=await browser.newPage({viewport:{width:1480,height:1000},locale:'zh-CN'});page.setDefaultTimeout(15000);
const base='http://127.0.0.1:'+fixture.port;const checks=[],errors=[];let generationRequests=0;
page.on('pageerror',e=>errors.push(e.message));
page.on('request',r=>{if(/probe-generation|probe-image|writing-tasks|gpt-fallback\/probe|materials\/summarize|parsing-batch/.test(r.url())&&r.method()==='POST')generationRequests++;});
await page.route('**/*',route=>{const url=new URL(route.request().url());return /^https?:$/.test(url.protocol)&&!['127.0.0.1','localhost'].includes(url.hostname)?route.abort():route.continue();});
try{
 await page.goto(base+'/#token='+session.bootstrap_token,{waitUntil:'networkidle'});
 await page.getByRole('button',{name:'设置',exact:true}).click();
 const cooperation=page.getByRole('group',{name:'多模块协同执行',exact:true});await cooperation.waitFor();
 await cooperation.getByLabel('写作独立单元同时执行数').selectOption('2');
 await cooperation.getByLabel('OCR页面同时执行数').selectOption('1');await cooperation.getByRole('button',{name:'保存协同设置',exact:true}).click();
 await cooperation.getByRole('status').filter({hasText:'已保存'}).waitFor();
 const saved=await page.request.get(base+'/api/v1/runtime/cooperation');const configuration=await saved.json();assert.equal(configuration.ocr,1);assert.equal(configuration.writing,2);checks.push('协同容量及写作独立单元上限通过真实API保存并读回');
 await page.screenshot({path:path.join(output,'cooperation-desktop.png'),fullPage:true});
 await page.getByRole('navigation',{name:'设置分类'}).getByRole('button',{name:/^文档与绘图/}).click();
 const section=page.locator('.preferences-section:visible');await section.getByLabel('让已配置服务分担独立原件').check();
 await section.getByRole('button',{name:'保存解析设置',exact:true}).click();
 await page.waitForTimeout(250);
 const parsing=await page.request.get(base+'/api/v1/projects/'+fixture.pid+'/studio/parsing');assert.equal((await parsing.json()).routing,'capacity');checks.push('解析服务分担开关通过真实API保存');
 await section.getByText('批量协同解析',{exact:true}).click();assert.equal(await section.getByRole('button',{name:/提交所选原件/}).isDisabled(),true);checks.push('未选择原件时不提交批量解析');
 await page.setViewportSize({width:390,height:844});await page.screenshot({path:path.join(output,'cooperation-mobile.png'),fullPage:true});
 const width=await page.evaluate(()=>({body:document.documentElement.scrollWidth,viewport:window.innerWidth}));assert.ok(width.body<=width.viewport+1,JSON.stringify(width));checks.push('390像素窄屏无横向溢出');
 if(fixture.task_id){
  if(fixture.writing_frozen!==undefined){const owned=await page.request.get(base+'/api/v1/tasks/'+fixture.task_id);assert.equal((await owned.json()).payload.ai_runtime.cooperation.writing,fixture.writing_frozen);checks.push('保存写作并发设置后既有任务仍保留冻结上限');}
  await page.setViewportSize({width:1480,height:1000});
  await page.getByRole('button',{name:'任务中心',exact:true}).click();
  await page.locator('[data-task-id="'+fixture.task_id+'"]').getByRole('button',{name:'查看',exact:true}).click();
  const progress=page.getByRole('group',{name:'子 agent 执行进度'});
  await progress.locator('summary').click();
  const work=page.getByRole('region',{name:'协同工作进度'});
  await work.getByText('共 202 项，完成 196 项，执行中 1 项，待处理 0 项',{exact:true}).waitFor();
  await work.getByText('以下显示前 200 项，上方统计包含全部 202 项工作。',{exact:true}).waitFor();
  await work.getByText(/失败 1 项，阻塞 1 项，远端待核对 1 项/).waitFor();
  await work.getByText('执行耗时：1.3 秒',{exact:true}).first().waitFor();
  checks.push('202项工作显示全部状态统计、200项列表截断提示与执行耗时');
  assert.ok(!await progress.getByText('开始执行后，将按任务阶段自动分配子 agent。',{exact:true}).count());
  checks.push('已有协同工作时不再显示等待分配提示');
  await page.screenshot({path:path.join(output,'progress-desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  const size=await page.evaluate(()=>({body:document.documentElement.scrollWidth,viewport:innerWidth}));
  assert.ok(size.body<=size.viewport+1,JSON.stringify(size));
  await page.screenshot({path:path.join(output,'progress-mobile.png'),fullPage:true});
  checks.push('协同任务详情在390像素窄屏无横向溢出');
 }
 assert.equal(generationRequests,0);assert.deepEqual(errors,[]);checks.push('无浏览器异常且未提交生成或解析任务');
 fs.writeFileSync(path.join(output,'report.json'),JSON.stringify({checks,errors,generationRequests,scope:'isolated_backend_and_real_frontend_settings'},null,2));console.log(JSON.stringify({checks,errors,generationRequests}));
}catch(e){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true});fs.writeFileSync(path.join(output,'failure.txt'),String(e.stack));throw e;}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
