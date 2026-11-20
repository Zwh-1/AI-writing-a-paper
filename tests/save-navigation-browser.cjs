const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),output=path.resolve(process.env.PAPER_UI_OUTPUT||path.join(root,'.runtime/ui-regression'));
const fixture=JSON.parse(fs.readFileSync(path.join(output,'fixture.json'),'utf8'));
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||path.join(root,'frontend/node_modules/playwright'));
(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE_PATH?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1000},locale:'zh-CN'});page.setDefaultTimeout(15000);
 const errors=[],checks=[];page.on('pageerror',error=>errors.push(error.message));
 const base=`http://127.0.0.1:${fixture.port}`;
 async function editor(){await page.getByRole('button',{name:/^提纲与写作/}).click();await page.getByRole('button',{name:/^写作工作台/}).click();await page.locator('.paper-editor').waitFor();}
 async function stored(){return (await page.request.get(`${base}/api/v1/sections/${fixture.sid}/content`)).json();}
 try{
  await page.goto(`${base}/#token=${fixture.bootstrap_token}`,{waitUntil:'networkidle'});
  await editor();
  const text='输入后立即切页，最后修改必须先完成保存。';
  await page.locator('.paper-editor').fill(text);await page.getByRole('button',{name:'项目概览',exact:true}).click();
  await page.getByRole('heading',{name:'把研究，写成有依据的论文。'}).waitFor();
  assert.ok(JSON.stringify(await stored()).includes(text));checks.push('navigation_waits_for_save');
  await page.evaluate(()=>{const write=Storage.prototype.setItem;Storage.prototype.setItem=function(key,value){if(key.startsWith('paper_emergency_'))throw new DOMException('synthetic quota','QuotaExceededError');return write.call(this,key,value);};});
  await editor();const quota='本机草稿空间不足仍需保存最后修改。';await page.locator('.paper-editor').fill(quota);
  await page.getByRole('alert').getByText(/本机应急草稿/).waitFor();
  await page.getByRole('button',{name:'项目概览',exact:true}).click();await page.getByRole('heading',{name:'把研究，写成有依据的论文。'}).waitFor();
  assert.ok(JSON.stringify(await stored()).includes(quota));checks.push('quota_failure_is_visible_and_saved');
  await editor();const unsaved='保存失败时必须留在编辑页。';
  await page.route('**/sections/*/content',async route=>route.request().method()==='PUT'?route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'synthetic storage failure'})}):route.continue());
  await page.locator('.paper-editor').fill(unsaved);await page.getByRole('button',{name:'项目概览',exact:true}).click();
  await page.getByRole('button',{name:'重试保存',exact:true}).waitFor();assert.ok(await page.locator('.paper-editor').isVisible());
  assert.ok(!JSON.stringify(await stored()).includes(unsaved));
  const download=page.waitForEvent('download');await page.getByRole('button',{name:'下载草稿副本',exact:true}).click();await(await download).saveAs(path.join(output,'recovery-draft.json'));
  assert.ok(fs.readFileSync(path.join(output,'recovery-draft.json'),'utf8').includes(unsaved));checks.push('failed_save_blocks_navigation_and_downloads_draft');
  await page.unroute('**/sections/*/content');await page.getByRole('button',{name:'重试保存',exact:true}).click();
  await page.getByRole('button',{name:'项目概览',exact:true}).click();await page.getByRole('heading',{name:'把研究，写成有依据的论文。'}).waitFor();
  for(const [group,names] of [['文献资料与规则',['资料中心','论文规则','文献与知识']],['提纲与写作',['提纲与计划','写作工作台','有据写作']],['研究与协作',['研究与成果','研究助手','产物与互通','高级研究与协作']],['检查与交付',['修改与检查','排版与交付']]]){
   await page.getByRole('button',{name:new RegExp('^'+group)}).click();
   for(const name of names){await page.getByRole('button',{name:new RegExp('^'+name)}).first().click();await page.waitForTimeout(150);}
  }
  await page.getByRole('button',{name:'模型接口',exact:true}).click();await page.getByRole('heading',{name:'模型接口',exact:true}).waitFor();
  await page.getByRole('button',{name:'设置',exact:true}).click();await page.getByRole('heading',{name:'设置',exact:true}).waitFor();
  await page.setViewportSize({width:390,height:844});await page.screenshot({path:path.join(output,'mobile.png'),fullPage:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);checks.push('workspace_navigation_and_mobile_layout');
  assert.deepEqual(errors,[]);fs.writeFileSync(path.join(output,'browser-result.json'),JSON.stringify({checks,errors},null,2));
 }catch(error){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true});throw error;}
 finally{await browser.close();}
})();
