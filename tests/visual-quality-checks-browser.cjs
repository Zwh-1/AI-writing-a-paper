// Isolated current-UI check. The server must use synthetic transports.
const fs=require('fs'),path=require('path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const out=process.env.PAPER_VISUAL_TEST_OUTPUT || path.join(root,'.runtime/visual-checks-20261130/browser');
const fixture=JSON.parse(fs.readFileSync(path.join(out,'fixture.json'),'utf8'));
assert.equal(fixture.synthetic_ai,true);
const {chromium}=require(path.join(root,'.runtime/embedded-visuals-node/node_modules/playwright'));
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 let page;
 try {
  const context=await browser.newContext({viewport:{width:1536,height:1080},locale:'zh-CN'});
  const origin=`http://127.0.0.1:${fixture.port}`;
  const token=JSON.parse(fs.readFileSync(path.join(root,`.runtime/session-${fixture.port}.json`),'utf8')).bootstrap_token;
  const auth=await context.request.post(origin+'/api/v1/session',{data:{token}});
  assert.equal(auth.status(),200);
  page=await context.newPage();page.setDefaultTimeout(30000);const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(value=>{localStorage.setItem('paper_project',value.project_id);localStorage.setItem('paper_section',value.section_id);},fixture);
  await page.goto(origin);
  await page.getByRole('button',{name:'正文编辑',exact:true}).click();
  await page.locator('.paper-editor p').nth(1).click();
  await page.getByRole('button',{name:'为当前段落配图',exact:true}).click();
  const tool=page.getByRole('region',{name:'当前内容的图表工具'});
  const explain=tool.getByLabel('嵌入式图后说明');
  await tool.getByLabel('嵌入式图表标题').fill('打印申请流程');
  await tool.getByLabel('嵌入式绘图要求').fill('只绘制配额校验与打印订单创建。');
  await explain.fill('配额校验充足时创建打印订单，与本段处理顺序对应。');
  await tool.getByRole('button',{name:'预览绘图要求 · 免费',exact:true}).click();
  await tool.getByLabel('生成前提示词检查',{exact:true}).waitFor();
  await tool.getByRole('button',{name:'生成候选（计费）',exact:true}).click();
  await tool.locator('.iv-output-head').waitFor();
  await tool.getByLabel('生成后图表检查',{exact:true}).waitFor();
  assert.match(await tool.getByLabel('生成后图表检查',{exact:true}).innerText(),/待核对/);
  await page.screenshot({path:path.join(out,'generation-checks.png'),fullPage:true});
  await explain.fill('本图列示本节涉及的要素及其约束。');
  await tool.getByRole('button',{name:'保存结构并生成预览 · 本机',exact:true}).click();
  await tool.getByRole('alert').filter({hasText:'候选已保留'}).waitFor();
  await tool.getByRole('checkbox',{name:'已核对当前版本的文字、关系、图后说明及放置位置'}).check();
  assert.equal(await tool.getByRole('button',{name:'插入当前段落之后',exact:true}).isDisabled(),true);
  await page.screenshot({path:path.join(out,'failed-candidate.png'),fullPage:true});
  await explain.fill('配额校验充足时创建打印订单，与本段处理顺序对应。');
  await tool.getByRole('button',{name:'保存结构并生成预览 · 本机',exact:true}).click();
  await tool.getByRole('alert').filter({hasText:'候选已保留'}).waitFor({state:'hidden'});
  await tool.getByRole('checkbox',{name:'已核对当前版本的文字、关系、图后说明及放置位置'}).check();
  await tool.getByRole('button',{name:'插入当前段落之后',exact:true}).click();
  await tool.getByRole('status').filter({hasText:'已插入绑定段落之后'}).waitFor();
  assert.deepEqual(errors,[]);
  const result={passed:true,checks:['prompt checks shown before generation','actual output checks shown with unresolved semantics','failed output cannot be adopted after confirmation','local correction rechecks the new version and allows reviewed adoption'],synthetic_ai:true,paid_calls:0,image_semantics_verified:false,errors};
  fs.writeFileSync(path.join(out,'browser-report.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result,null,2));
 } catch(e){if(page)await page.screenshot({path:path.join(out,'failure-current-ui.png'),fullPage:true});throw e;}
 finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
