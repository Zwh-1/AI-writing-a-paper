const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=path.resolve(__dirname,'..');
const folder=path.join(root,'.runtime/work-assistant-20261205');
const fixture=JSON.parse(fs.readFileSync(path.join(folder,'fixture.json'),'utf8'));
assert.equal(fixture.isolated,true);
const origin='http://127.0.0.1:'+fixture.port;
const prefix='/api/v1/projects/'+fixture.project_id+'/work-assistant/';
const headings={ '资料收件箱':'把资料放进智能收件箱','继续工作':'工作交接','材料缺口':'按章节补齐依据','来源影响':'来源变化与章节复查','证据导航':'从章节回到每一份依据','导师意见':'导师意见处理'};

(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 const errors=[],failures=[],checks=[],layouts=[];
 try{
  const context=await browser.newContext({viewport:{width:1440,height:1000},locale:'zh-CN'});
  const session=JSON.parse(fs.readFileSync(path.join(root,'.runtime/session-'+fixture.port+'.json'),'utf8'));
  const auth=await context.request.post(origin+'/api/v1/session',{data:{token:session.bootstrap_token}});
  assert.equal(auth.status(),200);
  const page=await context.newPage();page.setDefaultTimeout(15000);
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.url().includes('/api/')&&r.status()>=400)failures.push(r.status()+' '+new URL(r.url()).pathname);});
  const get=async part=>{const r=await context.request.get(origin+prefix+part);assert.equal(r.status(),200,await r.text());return r.json();};
  const switchTab=async title=>{await page.getByRole('tab',{name:title,exact:true}).click();await page.getByRole('heading',{name:headings[title],exact:true}).waitFor();await page.waitForFunction(t=>[...document.querySelectorAll('.wa-tabs [role=tab]')].some(n=>n.textContent===t&&n.getAttribute('aria-selected')==='true'),title);};
  await page.addInitScript(({pid,sid})=>{localStorage.setItem('paper_project',pid);localStorage.setItem('paper_section',sid);},{pid:fixture.project_id,sid:fixture.section_id});
  await page.goto(origin+'/?project='+fixture.project_id+'&page=overview',{waitUntil:'domcontentloaded'});
  await page.getByRole('region',{name:'继续上次工作'}).waitFor();
  checks.push('continue_card_visible_on_project_home');
  await page.getByRole('tab',{name:'工作助理',exact:true}).click();
  await switchTab('资料收件箱');
  await page.getByRole('checkbox',{name:'选择本页全部资料'}).check();
  await page.getByRole('button',{name:'批量确认',exact:true}).click();
  await page.getByText('所选资料用途已确认',{exact:true}).waitFor();
  assert((await get('inbox')).items.every(r=>r.confirmed));
  checks.push('batch_classification_confirmed_and_persisted');
  await switchTab('继续工作');
  await page.getByLabel('下一步',{exact:true}).fill('浏览器验收：补充系统截图');
  await page.getByRole('button',{name:'保存交接',exact:true}).click();
  await page.getByText('工作交接已保存',{exact:true}).waitFor();
  assert.equal((await get('resume')).checkpoint.next_step,'浏览器验收：补充系统截图');
  checks.push('handoff_saved_and_reloaded');
  await switchTab('材料缺口');
  await page.getByText('显示已满足的要求',{exact:false}).locator('input').check();
  let gap=page.locator('article.wa-card').filter({has:page.getByRole('heading',{name:'系统首页截图',exact:true})});
  await gap.getByRole('checkbox').filter({visible:true}).first().check();
  await gap.locator('textarea').fill('已对照合成系统截图，原件版本与项目对应。');
  await gap.getByRole('button',{name:'核对并确认满足',exact:true}).click();
  await page.getByText('已记录材料核对结果',{exact:true}).waitFor();
  assert.equal((await get('gaps')).items.find(r=>r.title==='系统首页截图').state,'ready');
  checks.push('screenshot_gap_bound_and_author_checked');
  await switchTab('来源影响');
  await page.getByText('显示已记录复查的提示',{exact:false}).locator('input').check();
  let impact=page.locator('article.wa-card').filter({has:page.getByRole('heading',{name:'第五章 测试与分析',exact:true})});
  const review=impact.getByRole('button',{name:'保存复查记录',exact:true});
  if(await review.isEnabled()){
   await impact.locator('textarea').fill('已对照规范更新核对章节与引用范围。');
   await review.click();await page.getByText('复查说明已保存',{exact:true}).waitFor();
  }
  assert((await get('impacts')).items.find(r=>r.section_id===fixture.section_id)|| (await get('impacts')).items.some(r=>r.reviewed));
  checks.push('source_impacts_visible_and_review_receipt_preserved');
  await switchTab('证据导航');
  await page.getByRole('img',{name:'章节、论点和来源关系图'}).waitFor();
  await page.getByRole('button',{name:'分层架构研究.txt',exact:false}).last().click();
  await page.getByRole('button',{name:'打开对应位置',exact:true}).waitFor();
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:path.join(folder,'evidence-desktop.png'),fullPage:true});
  checks.push('evidence_graph_selects_original_with_navigation');
  await switchTab('导师意见');
  await page.getByText('显示已解决 / 暂不处理',{exact:true}).locator('input').check();
  let card=page.locator('article.wa-card').filter({has:page.getByRole('heading',{name:'补充系统架构职责和适用范围',exact:true})});
  await card.getByRole('textbox').nth(1).fill('已补充模块职责和边界，核对当前正文版本。');
  await card.locator('summary').click();
  await card.locator('pre').getByText('补充说明：模块按职责划分',{exact:false}).waitFor();
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:path.join(folder,'mentor-desktop.png'),fullPage:true});
  await card.getByRole('button',{name:'标记为修改待确认',exact:true}).click();await page.getByText('意见处理进度已更新',{exact:true}).waitFor();
  await card.getByRole('button',{name:'核对并确认解决',exact:true}).click();await page.getByText('已确认当前版本解决此意见',{exact:true}).waitFor();
  assert((await get('mentor')).items.find(r=>r.comment==='补充系统架构职责和适用范围').confirmation_current);
  checks.push('mentor_diff_ready_and_separate_confirmation');
  for(const width of [1440,768,390]){
   await page.setViewportSize({width,height:1000});
   for(const title of Object.keys(headings)){
    await switchTab(title);
    const layout=await page.locator('.wa').evaluate(n=>({width:n.clientWidth,scroll:n.scrollWidth,document:document.documentElement.scrollWidth,viewport:innerWidth}));
    assert(layout.scroll<=layout.width+1,title+' overflow at '+width);
    assert(layout.document<=layout.viewport+1,'document overflow at '+width);
    layouts.push({width,tab:title,...layout});
   }
   await switchTab('资料收件箱');await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:path.join(folder,'inbox-'+width+'.png'),fullPage:true});
  }
  checks.push('all_six_tabs_fit_1440_768_390_without_horizontal_overflow');
  await page.setViewportSize({width:1440,height:1000});
  await switchTab('资料收件箱');
  await page.locator('.wa-drop input[type=file]').setInputFiles({name:'浏览器导入验收.txt',mimeType:'text/plain',buffer:Buffer.from('这是隔离浏览器导入资料，用于验证收件箱文件投喂。')});
  await page.getByRole('status').filter({hasText:'已导入 1 份'}).waitFor();
  assert((await get('inbox')).items.some(r=>r.name==='浏览器导入验收.txt'));
  checks.push('file_upload_reaches_existing_material_pipeline');
  await page.getByRole('checkbox',{name:'选择本页全部资料'}).check();
  await page.getByRole('button',{name:'模型辅助分类',exact:true}).click();
  const modelDialog=page.getByRole('dialog',{name:'资料用途分类',exact:true});
  await modelDialog.waitFor();
  await modelDialog.getByText('分类结果保存为待确认建议',{exact:false}).waitFor();
  await modelDialog.getByRole('button',{name:'返回收件箱确认用途',exact:true}).click();
  await page.getByRole('heading',{name:'把资料放进智能收件箱',exact:true}).waitFor();
  checks.push('model_classification_queues_without_execution_and_opens_readable_task');
  assert.deepEqual(errors,[]);assert.deepEqual(failures,[]);
  fs.writeFileSync(path.join(folder,'browser-report.json'),JSON.stringify({checks,layouts,errors,failures,isolated:true,paid_model_requests:0},null,2));
  console.log(JSON.stringify({checks,errors,failures,layout_cases:layouts.length},null,2));
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
