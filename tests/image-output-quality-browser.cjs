const fs=require('fs'),path=require('path'),assert=require('node:assert/strict');
const root=process.cwd(),out=path.join(root,'.runtime/image-quality-20261128');
const {chromium}=require('C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const fixture=JSON.parse(fs.readFileSync(path.join(root,'.runtime/embedded-visuals-qa/fixture.json'),'utf8'));
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 let page;
 try{
  const context=await browser.newContext({viewport:{width:1536,height:1050},locale:'zh-CN'});
  const origin=`http://127.0.0.1:${fixture.port}`;
  const token=JSON.parse(fs.readFileSync(path.join(root,`.runtime/session-${fixture.port}.json`),'utf8')).bootstrap_token;
  const session=await(await context.request.post(origin+'/api/v1/session',{data:{token}})).json();
  const headers={'X-CSRF-Token':session.csrf};
  const settings=await context.request.put(origin+'/api/v1/image-generation/settings',{headers,data:{provider:{size:'1152x2048'}}});
  assert.equal(settings.status(),200);
  page=await context.newPage();page.setDefaultTimeout(30000);const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(f=>{localStorage.setItem('paper_project',f.project_id);localStorage.setItem('paper_section',f.section_id);},fixture);
  await page.goto(origin);await page.getByRole('button',{name:'提纲与写作',exact:true}).click();await page.getByRole('button',{name:/写作工作台/}).click();
  await page.locator('.paper-editor p').first().click();await page.getByRole('button',{name:'为当前段落配图',exact:true}).click();
  const tool=page.getByRole('region',{name:'当前内容的图表工具'});
  await tool.getByLabel('嵌入式生成方式').selectOption('image');
  await tool.getByLabel('嵌入式图表标题').fill('尺寸核对验收');
  await tool.getByLabel('嵌入式绘图要求').fill('根据当前段落绘制流程图，保留已提供事实。');
  await tool.getByRole('button',{name:'预览绘图要求 · 免费',exact:true}).click();
  await tool.getByRole('button',{name:'生成候选（计费）',exact:true}).click();
  const warning=tool.getByRole('alert').filter({hasText:'接口请求尺寸为1152x2048'});await warning.waitFor();
  assert((await warning.innerText()).includes('2048x1152'));
  await tool.locator('.iv-image').last().evaluate(img=>img.decode());
  await warning.screenshot({path:path.join(out,'quality-warning.png')});
  await page.setViewportSize({width:390,height:844});await warning.waitFor();
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(out,'quality-warning-browser.json'),JSON.stringify({passed:true,checks:['A returned image remains visible when its dimensions do not meet the request','The actual and requested dimensions appear in an alert','The alert fits a 390 px mobile viewport'],errors,paid_calls:0,synthetic_ai:true},null,2));
  console.log('PASS: visible output, dimension warning, mobile layout; no paid API calls.');
 }catch(e){if(page)await page.screenshot({path:path.join(out,'quality-browser-failure.png'),fullPage:true});throw e;}
 finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
