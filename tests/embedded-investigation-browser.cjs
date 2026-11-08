// Shared session features embedded in existing pages; no dedicated hub route.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const output = path.join(root, process.env.PAPER_INVESTIGATION_FIXTURE_OUTPUT || '.runtime/embedded-investigation-browser-20261108');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const session = JSON.parse(fs.readFileSync(path.join(output, `session-${fixture.port}.json`), 'utf8'));
const {chromium} = require(path.join(root, '.runtime/browser/node_modules/playwright'));
const report = {checks: [], errors: [], apiErrors: [], responsive: []};
const topic = '围绕权限检查的适用条件整理依据，连续完成章节、整篇和研究对话。';
const unwrap = value => value?.meta?.api_version === 'v2' ? value.data?.task || value.data : value;

async function main() {
  const executablePath = fs.readdirSync(path.join(root, '.runtime/browsers')).filter(name => name.startsWith('chromium'))
    .flatMap(name => ['chrome-win64/chrome.exe','chrome-headless-shell-win64/chrome-headless-shell.exe'].map(tail => path.join(root,'.runtime/browsers',name,tail))).find(file => fs.existsSync(file));
  const browser = await chromium.launch({headless:true,executablePath});
  const context = await browser.newContext({viewport:{width:1440,height:1000},locale:'zh-CN'});
  await context.addInitScript(({pid,sid}) => { if(!localStorage.getItem('paper_project'))localStorage.setItem('paper_project',pid);localStorage.setItem('paper_section',sid); },{pid:fixture.project_id,sid:fixture.section_id});
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  page.on('pageerror',error=>report.errors.push(error.message));
  page.on('response',response=>{if(response.url().includes('/api/')&&response.status()>=400)report.apiErrors.push({path:new URL(response.url()).pathname,status:response.status()});});
  const check = label => {report.checks.push(label);console.log(label);};
  const panel = page.locator('.investigation-panel');
  const sidebar = page.locator('aside.sidebar nav');
  const card = title => page.locator('main .workspace-navigation-destinations').getByRole('button',{name:new RegExp('^'+title)});
  const expand = async () => {if(!(await panel.evaluate(element=>element.open)))await panel.locator(':scope > summary').click();};
  let investigationId;
  async function waitTask(id,goal) {
    assert.ok(id);
    const deadline=Date.now()+120000;
    while(Date.now()<deadline){
      const response=await context.request.get(`http://127.0.0.1:${fixture.port}/api/v1/tasks/${id}`);assert.equal(response.status(),200);
      const task=await response.json();
      assert.equal(task.payload.investigation_id,investigationId);
      assert.equal(task.payload.investigation_context.topic,topic);
      assert.equal(task.payload.investigation_context.goal,goal);
      if(['failed','budget_blocked','outcome_unknown'].includes(task.status))throw new Error(task.error||task.status);
      if(task.status==='succeeded')return;
      await new Promise(resolve=>setTimeout(resolve,500));
    }
    throw new Error(`Task ${id} did not complete`);
  }
  try {
    await page.goto(`http://127.0.0.1:${fixture.port}/#token=${encodeURIComponent(session.bootstrap_token)}`);
    await sidebar.getByRole('button',{name:/^提纲与写作/}).click();
    await page.getByRole('heading',{name:'第一章 绪论',exact:true}).waitFor();
    assert.equal(await sidebar.getByRole('button').count(),5);
    assert.equal(await page.getByRole('button',{name:'统一调查入口',exact:true}).count(),0);
    await expand();
    await page.getByLabel('共享调查主题',{exact:true}).fill(topic);
    await page.getByLabel('共享调查关联章节',{exact:true}).selectOption(fixture.section_id);
    await panel.locator('.investigation-panel-materials > summary').click();
    await panel.getByRole('checkbox').check();
    const savedResponse=page.waitForResponse(r=>/\/investigations$/.test(new URL(r.url()).pathname)&&r.request().method()==='POST');
    await panel.getByRole('button',{name:'保存共享内容',exact:true}).click();
    investigationId=unwrap(await(await savedResponse).json()).id;
    await page.waitForFunction(id=>document.querySelector('select[aria-label="继续调查会话"]')?.value===id,investigationId);
    check('existing_outline_contains_shared_topic_section_sources_and_session_without_new_page');

    await panel.getByRole('button',{name:'普通写作',exact:true}).click();
    await page.locator('.tiptap').waitFor();
    await page.waitForFunction(topic=>document.querySelector('.writing-center textarea')?.value===topic,topic);
    const writeResponse=page.waitForResponse(r=>r.url().includes('/writing-tasks')&&r.request().method()==='POST');
    await page.getByRole('button',{name:'生成候选稿',exact:true}).click();
    await waitTask(unwrap(await(await writeResponse).json()).id,'quick_write');
    check('ordinary_writing_continues_saved_session');

    await expand();
    await panel.getByRole('button',{name:'整篇论文写作',exact:true}).click();
    await page.getByLabel('整篇写作要求',{exact:true}).waitFor();
    assert.ok((await page.getByLabel('整篇写作要求',{exact:true}).inputValue()).includes(topic));
    const paperResponse=page.waitForResponse(r=>/\/(papers|paper-writing)$/.test(new URL(r.url()).pathname)&&r.request().method()==='POST');
    await page.getByRole('button',{name:'生成整篇候选',exact:true}).click();
    await waitTask(unwrap(await(await paperResponse).json()).id,'full_article');
    await page.getByRole('button',{name:'关闭整篇写作',exact:true}).click();
    check('full_paper_continues_same_session');

    await panel.getByRole('button',{name:'研究助手',exact:true}).click();
    await page.getByLabel('学术对话消息',{exact:true}).waitFor();
    await page.waitForFunction(topic=>document.querySelector('textarea[aria-label="学术对话消息"]')?.value===topic,topic);
    const chatResponse=page.waitForResponse(r=>/\/conversations\/[^/]+\/messages$/.test(new URL(r.url()).pathname)&&r.request().method()==='POST');
    await page.getByRole('button',{name:'发送（计费）',exact:true}).click();
    await waitTask(unwrap(await(await chatResponse).json()).id,'research');
    check('assistant_continues_topic_sources_and_session');

    await expand();
    await panel.getByRole('button',{name:'刷新任务历史',exact:true}).click();
    await page.waitForFunction(()=>document.querySelectorAll('.investigation-history-task').length===3);
    for(const kind of ['普通写作','整篇写作','研究助手'])assert.equal(await panel.locator('.investigation-history-task').getByText(kind,{exact:true}).count(),1);
    await panel.locator('.investigation-history-task').filter({hasText:'普通写作'}).click();
    await page.getByRole('dialog').waitFor();
    await page.getByRole('dialog').getByRole('button',{name:'关闭窗口',exact:true}).click();
    check('one_history_lists_three_modes_and_opens_results');

    await page.reload();
    await page.getByLabel('切换论文项目',{exact:true}).waitFor();
    await sidebar.getByRole('button',{name:/^提纲与写作/}).click();
    await panel.waitFor();await expand();
    await page.waitForFunction(topic=>document.querySelector('textarea[aria-label="共享调查主题"]')?.value===topic,topic);
    await page.waitForFunction(sid=>document.querySelector('select[aria-label="共享调查关联章节"]')?.value===sid,fixture.section_id);
    assert.equal(await page.getByLabel('共享调查关联章节',{exact:true}).inputValue(),fixture.section_id);
    await panel.locator('.investigation-panel-materials > summary').click();
    assert.equal(await panel.getByRole('checkbox').isChecked(),true);
    await page.getByLabel('切换论文项目',{exact:true}).selectOption(fixture.other_project_id);
    await panel.waitFor();await expand();
    await page.waitForFunction(()=>document.querySelector('textarea[aria-label="共享调查主题"]')?.value==='');
    assert.equal(await page.getByLabel('继续调查会话',{exact:true}).inputValue(),'');
    await page.getByLabel('切换论文项目',{exact:true}).selectOption(fixture.project_id);
    await panel.waitFor();await expand();
    await page.waitForFunction(topic=>document.querySelector('textarea[aria-label="共享调查主题"]')?.value===topic,topic);
    await card('提纲与计划').click();
    await page.getByRole('heading',{name:'第一章 绪论',exact:true}).waitFor();
    await expand();
    check('refresh_and_project_switch_restore_the_same_isolated_session');
    for(const width of [1440,768,390]){
      await page.setViewportSize({width,height:1000});
      const size=await page.evaluate(()=>({width:innerWidth,scrollWidth:document.documentElement.scrollWidth}));report.responsive.push(size);assert.ok(size.scrollWidth<=size.width+1);
      if(width!==768){await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:path.join(output,width===390?'embedded-mobile.png':'embedded-desktop.png'),fullPage:true});}
    }
    check('embedded_panel_and_history_fit_390_768_1440');

    await page.setViewportSize({width:1440,height:1000});
    await panel.getByRole('button',{name:'研究助手',exact:true}).click();
    await page.getByText('调查验收合成回复：已保留适用条件，仍需核对原文。',{exact:true}).waitFor();
    check('returning_to_assistant_restores_the_same_conversation');
    await panel.getByRole('button',{name:'新建调查',exact:true}).click();
    await sidebar.getByRole('button',{name:/^提纲与写作/}).click();
    await card('写作工作台').click();await page.locator('.tiptap').waitFor();
    await page.waitForFunction(()=>document.querySelector('.writing-center textarea')?.value==='');
    await page.locator('.writing-center textarea').fill('新的独立章节任务');
    const autoResponse=page.waitForResponse(r=>r.url().includes('/writing-tasks')&&r.request().method()==='POST');
    await page.getByRole('button',{name:'生成候选稿',exact:true}).click();
    const autoTask=unwrap(await(await autoResponse).json());
    const auto=await(await context.request.get(`http://127.0.0.1:${fixture.port}/api/v1/tasks/${autoTask.id}`)).json();
    assert.ok(auto.payload.investigation_id&&auto.payload.investigation_id!==investigationId);
    assert.equal(auto.payload.investigation_context.topic,'新的独立章节任务');
    check('original_generate_action_starts_a_new_shared_session_automatically');

    const inputs=JSON.parse(fs.readFileSync(path.join(output,'model-inputs.json'),'utf8'));
    for(const goal of ['quick_write','full_article','research']){
      const requests=inputs.filter(input=>input.investigation?.goal===goal&&input.investigation?.id===investigationId);
      assert.ok(requests.length);assert.ok(requests.every(input=>input.investigation.topic===topic));
      assert.ok(requests.some(input=>JSON.stringify(input).includes('线上效果尚未验证')));
    }
    assert.deepEqual(report.errors,[]);assert.deepEqual(report.apiErrors,[]);
    check('all_real_model_pipelines_receive_same_session_and_originals');
  }catch(error){report.failure=error.stack;await page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});throw error;}
  finally{fs.writeFileSync(path.join(output,'browser-report.json'),JSON.stringify(report,null,2));await browser.close();}
}
main().catch(error=>{console.error(error.stack);process.exitCode=1;});
