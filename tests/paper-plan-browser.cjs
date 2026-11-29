const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),out=process.env.PAPER_PLAN_TEST_OUTPUT||path.join(root,'.runtime/full-paper-plan-v2-20261128/browser');
const fixture=JSON.parse(fs.readFileSync(path.join(out,'fixture.json'),'utf8'));
const {chromium}=require(path.join(root,'.runtime/browser/node_modules/playwright'));
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 const checks=[],errors=[],failures=[];const record=name=>{checks.push(name);console.log(name)};let page;
 try{
  const context=await browser.newContext({viewport:{width:1440,height:1000},locale:'zh-CN'});
  const origin=`http://127.0.0.1:${fixture.port}`,base=`/api/v1/projects/${fixture.project_id}`;
  const session=JSON.parse(fs.readFileSync(path.join(root,`.runtime/session-${fixture.port}.json`),'utf8'));
  let response=await context.request.post(origin+'/api/v1/session',{data:{token:session.bootstrap_token}});assert.equal(response.status(),200);
  const get=async suffix=>{const r=await context.request.get(origin+base+suffix,{headers:{'Cache-Control':'no-cache'}});assert.equal(r.status(),200,await r.text());return r.json()};
  const poll=async (predicate,description)=>{const end=Date.now()+60000;while(Date.now()<end){const value=await get('/paper-plans');if(predicate(value))return value;await new Promise(r=>setTimeout(r,150));}throw new Error('状态等待超时：'+description)};
  page=await context.newPage();page.setDefaultTimeout(35000);
  page.on('pageerror',e=>errors.push(e.message));page.on('response',r=>{if(r.url().includes('/api/')&&r.status()>=400)failures.push({path:new URL(r.url()).pathname,status:r.status()})});
  await page.addInitScript(id=>localStorage.setItem('paper_project',id),fixture.project_id);await page.goto(origin);
  const open=async()=>{await page.locator('aside.sidebar nav').getByRole('button',{name:/^提纲与写作/}).click();await page.locator('main .workspace-navigation-destinations').getByRole('button',{name:/^提纲与计划/}).click();await page.locator('#paper-plan-workspace').getByRole('heading',{name:'全文写作方案',exact:true}).waitFor()};
  await open();const plan=page.locator('#paper-plan-workspace');
  if(process.env.PAPER_PLAN_COMPLETION_TEST){await plan.getByLabel('规划步骤与费用估算').waitFor();record('规划前展示步骤、输入规模及配置单价估算');}
  await plan.getByRole('button',{name:'采用此方案',exact:true}).click();
  let state=await poll(d=>d.current?.id===fixture.plan_revision,'初次采用');
  assert.equal((await get('/sections')).find(s=>s.id===fixture.section_id).current_revision_id,fixture.revision_id);record('采用方案建立研究主线和合同，未覆盖已有正文');
  await plan.getByRole('button',{name:'章节与段落',exact:true}).click();
  const q1='模块如何协作，以及有哪些适用限制？',q2='模块如何协作，以及有哪些适用限制和异常边界？';
  await plan.getByLabel('本段回答的问题',{exact:true}).fill(q1);await plan.getByLabel('本次调整原因',{exact:true}).fill('补充跨模块关系和适用边界');
  await plan.getByRole('button',{name:'保存调整为候选',exact:true}).click();
  state=await poll(d=>d.latest?.content.tasks[0].question===q1&&d.latest.id!==d.current.id,'第一次候选保存');const firstCandidate=state.latest.id;
  assert.equal(state.current.id,fixture.plan_revision);record('段落编辑保存为新候选，当前采用版本不被修改');
  await plan.getByLabel('本段回答的问题',{exact:true}).fill(q2);await plan.getByRole('button',{name:'保存调整为候选',exact:true}).click();
  state=await poll(d=>d.latest?.content.tasks[0].question===q2&&d.latest.id!==firstCandidate,'第二次候选保存');const candidate=state.latest.id;record('连续两次编辑保存保留正确基准，不丢失人工调整');
  await plan.getByRole('button',{name:'核对方案与依据',exact:true}).click();
  await poll(d=>d.latest?.id===candidate&&d.latest.state==='validated','后台核对完成');
  await plan.getByRole('button',{name:'采用此方案',exact:true}).click();await poll(d=>d.current?.id===candidate,'第二次采用');record('真实后台队列完成分章和全文核对，新版本可采用');
  assert.equal((await get('/sections')).find(s=>s.id===fixture.section_id).current_revision_id,fixture.revision_id);record('再次采用计划仍不改写论文正文');
  await plan.getByRole('button',{name:'材料准备',exact:true}).click();await plan.getByText('补充角色与模块关系的原始材料',{exact:true}).waitFor();await plan.getByText('获取方式：检索并读取已导入原文',{exact:true}).waitFor();record('材料要求和可执行准备任务均可定位');
  if(process.env.PAPER_PLAN_COMPLETION_TEST){const receipt=plan.locator('article').filter({has:page.getByText('确认合成验收范围',{exact:true})});await receipt.getByLabel('准备产物：确认合成验收范围').fill('确认仅验收工作台静态流程，不声称业务已经运行。');await receipt.getByRole('button',{name:'核对完成标准并登记产物',exact:true}).click();await poll(d=>d.current?.preparation_receipts?.some(r=>r.preparation_id==='decision-ui'&&r.state==='available'),'作者裁决准备登记');record('作者裁决可通过界面登记，保留准备记录且不新增运行事实');}
  await plan.getByRole('button',{name:'图表清单',exact:true}).click();await plan.getByLabel('检查图表：模块职责对照',{exact:true}).selectOption(fixture.table_node_id);await plan.getByRole('button',{name:'已核对图表，记录检查',exact:true}).click();await plan.getByRole('status').filter({hasText:'已记录对所选图表'}).waitFor();record('图表检查绑定真实正文表格，未冒充事实核验');
  await plan.getByRole('button',{name:'审查与版本',exact:true}).click();await plan.getByLabel('比较方案版本',{exact:true}).selectOption(fixture.plan_revision);await plan.getByText(/1 项任务有新增、删除或内容调整/).waitFor();record('历史版本差异可查看，人工修改有原因记录');
  if(process.env.PAPER_PLAN_COMPLETION_TEST){await plan.getByText(/局部改写：/).waitFor();record('计划变更显示处理类型与影响建议');}
  await plan.getByRole('button',{name:'章节与段落',exact:true}).click();await plan.scrollIntoViewIfNeeded();if(process.env.PAPER_PLAN_COMPLETION_TEST){const checkbox=plan.getByRole('checkbox',{name:/选择起草任务：/}).first();await checkbox.check();assert.equal(await checkbox.isChecked(),true);await plan.getByRole('button',{name:'起草选中或就绪任务',exact:true}).waitFor();record('就绪任务可选择，按任务创建候选入口可用');}await page.screenshot({path:path.join(out,'desktop.png'),fullPage:true});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+2),false);record('1440像素桌面布局无横向溢出');
  await page.setViewportSize({width:390,height:844});await plan.scrollIntoViewIfNeeded();assert.ok(await plan.locator('nav[aria-label="方案内容"] button').first().evaluate(e=>parseFloat(getComputedStyle(e).fontSize)>=12));assert.equal(await plan.locator('nav[aria-label="章节计划目录"] button span').first().evaluate(e=>getComputedStyle(e).display),'block');assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+2),false);await page.screenshot({path:path.join(out,'mobile.png'),fullPage:true});record('390像素窄屏可编辑，无横向溢出');
  await page.setViewportSize({width:1440,height:1000});await page.reload();await open();await plan.getByRole('button',{name:'章节与段落',exact:true}).click();await plan.getByLabel('本段回答的问题',{exact:true}).waitFor();assert.equal(await plan.getByLabel('本段回答的问题',{exact:true}).inputValue(),q2);state=await get('/paper-plans');assert.equal(state.current.id,candidate);record('刷新后计划版本和段落修改持久保存');
  const q3='补充作者尚未采用的后续编辑';await plan.getByLabel('本段回答的问题',{exact:true}).fill(q3);await page.locator('aside.sidebar nav').getByRole('button',{name:/^项目概览/}).click();state=await poll(d=>d.latest?.content.tasks[0].question===q3,'离页自动保存');assert.equal(state.current.id,candidate);record('离开页面先保存人工编辑为候选，未擅自采用');
  assert.deepEqual(errors,[]);assert.deepEqual(failures,[]);record('无浏览器异常和失败API请求');
  fs.writeFileSync(path.join(out,'result.json'),JSON.stringify({checks,errors,failures,synthetic_model:true,production_data:false},null,2));
 }catch(e){if(page)await page.screenshot({path:path.join(out,'failure.png'),fullPage:true});fs.writeFileSync(path.join(out,'failure.json'),JSON.stringify({message:e.stack,checks,errors,failures},null,2));throw e}finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
