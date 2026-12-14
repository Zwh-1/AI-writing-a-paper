const fs=require('fs'),path=require('path'),assert=require('assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=path.resolve(__dirname,'..'),port=process.env.PAPER_TEST_PORT||8765,origin=`http://127.0.0.1:${port}`;
const out=path.join(root,'.runtime/autopilot-terminal-20261204');
(async()=>{
 const session=JSON.parse(fs.readFileSync(path.join(root,`.runtime/session-${port}.json`),'utf8'));
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});
 try {
  const context=await browser.newContext({viewport:{width:1440,height:1080},locale:'zh-CN'});
  assert.equal((await context.request.post(origin+'/api/v1/session',{data:{token:session.bootstrap_token}})).status(),200);
  const projects=await(await context.request.get(origin+'/api/v1/projects')).json();
  const pid=projects.find(p=>p.id==='54fc8d3812c147989b60f67ffcd0e9d7')?.id||projects[0].id;
  const rate={total:25,ai_covered:0,automatic_completed:0,ai_percent:0,automatic_percent:0,target_met:false};
  const fixture={policy:{enabled:false,auto_publish:true},materials:rate,rules:{...rate,total:0},tasks:[{id:'stream-fixture',status:'running',phase:'正在整理测试资料',progress:10}],exceptions:[],exception_count:0,budget:{limit:200,available:200,can_call:true,currency:'USD'},model_ready:true,note:'合成流式验收'};
  await context.addInitScript(pid=>{
   localStorage.setItem('paper_project',pid);
   const Native=window.EventSource;
   window.EventSource=class extends EventTarget {
    constructor(url,options){super();if(!String(url).includes('/automation/tasks/stream-fixture/events'))return new Native(url,options);this.url=url;window.__autopilotStream=this;queueMicrotask(()=>this.onopen?.(new Event('open')));}
    close(){this.closed=true;}
    emit(type,value){this.dispatchEvent(new MessageEvent(type,{data:JSON.stringify(value)}));}
   };
  },pid);
  const page=await context.newPage(),errors=[],writes=[];page.setDefaultTimeout(25000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/v*/**',async route=>{
   const request=route.request(),url=new URL(request.url());
   if(url.pathname.includes(`/projects/${pid}/`)&&/\/(?:automation|ai-autopilot)$/.test(url.pathname))return route.fulfill({json:fixture});
   if(!['GET','HEAD','OPTIONS'].includes(request.method())&&!url.pathname.endsWith('/session')){writes.push(url.pathname);return route.abort();}
   return route.continue();
  });
  await page.goto(origin,{waitUntil:'domcontentloaded'});
  try { await page.getByRole('button',{name:'资料库',exact:true}).click(); } catch(error) { console.log((await page.locator('body').innerText()).slice(0,5000)); await page.screenshot({path:path.join(out,'browser-navigation.png')}); throw error; }
  await page.getByRole('tab',{name:'AI 处理',exact:true}).click();
  const panel=page.getByRole('region',{name:'AI 托管实时输出'});await panel.waitFor();
  await page.waitForFunction(()=>!!window.__autopilotStream);
  await page.evaluate(()=>{
   window.__autopilotStream.emit('snapshot',{task:{id:'stream-fixture',status:'queued',phase:'',progress:0},waiting_message:'等待当前任务完成：课程资料.pdf',quiet_seconds:0,queue_wait_seconds:180,blocker:{kind:'parse',phase:'解析服务处理中',last_progress:{created_at:new Date().toISOString()}},inflight:[]});
  });
  await panel.getByText(/等待当前任务完成：课程资料.pdf/).waitFor();
  await panel.getByText('前置任务：解析服务处理中',{exact:true}).waitFor();
  assert.equal(await panel.getByText(/分钟没有新的处理消息/).count(),0);
  await panel.screenshot({path:path.join(out,'queue-with-live-parser.png')});
  await page.evaluate(()=>{
   const source=window.__autopilotStream;
   source.emit('snapshot',{task:{id:'stream-fixture',status:'running',phase:'资料总结',progress:20},waiting_message:'',quiet_seconds:0,inflight:[{id:'run-1'},{id:'run-2'},{id:'run-3'}],material_workers:{limit:3,total:25,checked:4,active:[{file_id:'one',name:'资料一.pdf',phase:'准备原文',progress:20},{file_id:'two',name:'资料二.pptx',phase:'等待模型',progress:40},{file_id:'three',name:'资料三.pdf',phase:'识别页面',progress:30}]}});
   source.emit('progress',{task_id:'stream-fixture',phase:'读取第 1 份资料',progress:20,created_at:new Date().toISOString()});
   source.emit('delta',{run_id:'run-1',phase:'资料总结',text:'第一段：正在归纳资料。'});
  });
  await panel.getByText('第一段：正在归纳资料。',{exact:true}).waitFor();
  const workers=panel.getByLabel('资料并发状态');await workers.getByText(/正在处理 3 份/).waitFor();
  assert.equal(await workers.locator('.autopilot-file-worker').count(),3);
  assert.equal(await panel.getByText(/第二段/).count(),0);
  await page.evaluate(()=>window.__autopilotStream.emit('delta',{run_id:'run-1',phase:'资料总结',text:'第二段：已经收到后续输出。'}));
  await panel.getByText(/第一段：正在归纳资料。第二段：已经收到后续输出。/).waitFor();
  await page.evaluate(()=>window.__autopilotStream.onerror?.(new Event('error')));
  await panel.getByText(/正在自动重连/).waitFor();
  await panel.screenshot({path:path.join(out,'desktop-stream.png')});
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await panel.screenshot({path:path.join(out,'mobile-stream.png')});
  fixture.tasks[0].status='succeeded';fixture.tasks[0].progress=100;
  await page.evaluate(()=>{window.__autopilotStream.emit('snapshot',{task:{id:'stream-fixture',status:'succeeded',phase:'处理完成',progress:100},waiting_message:'',quiet_seconds:0,inflight:[]});window.__autopilotStream.emit('done',{status:'succeeded'});});
  await panel.getByText('本轮已结束，输出已保存',{exact:true}).waitFor();
  await page.evaluate(()=>{
    const source=window.__autopilotStream;
    source.emit('snapshot',{task:{id:'stream-fixture',status:'incomplete',phase:'已保存处理结果',progress:98,pause_kind:'runtime_update',pause_reason:'运行进程尚未加载当前修复'},waiting_message:'',quiet_seconds:0,inflight:[],material_workers:{limit:3,total:25,checked:16,active:[],phase_finished:true,task_finished:true,not_checked:9},run_states:[{id:'empty-rules',status:'completed'}]});
    source.emit('progress',{task_id:'stream-fixture',phase:'旧的正在接收模型输出',progress:30,created_at:new Date().toISOString()});
    source.emit('delta',{run_id:'empty-rules',phase:'第 7/7 批 · 正在接收模型输出',run_status:'completed',text:'{"rules":[]}'});
    source.emit('done',{status:'incomplete'});
  });
  await panel.getByText(/等待运行版本更新/).waitFor();
  await panel.getByText(/本轮有 9 份尚未检查/).waitFor();
  await panel.getByText('第 7/7 批 · 响应已保存',{exact:true}).waitFor();
  await panel.getByText('该批模型未返回规则；是否完成仍以原文校验结果为准。',{exact:true}).waitFor();
  assert.equal(await panel.locator('.autopilot-live-phase').getByText(/旧的正在/).count(),0);
  await panel.screenshot({path:path.join(out,'terminal-mobile.png')});
  await page.setViewportSize({width:1440,height:1080});await panel.screenshot({path:path.join(out,'terminal-desktop.png')});
  assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
  const report={passed:true,synthetic_fixture:true,paid_submissions:0,checks:['queue_reason','three_file_worker_status','live_parser_does_not_trigger_false_stall','incremental_output_before_completion','chunk_append','reconnect_indicator','completion_closes_stream','terminal_replay_cannot_restore_running_status','saved_empty_result_is_explained','accurate_remaining_files','desktop_and_mobile_no_overflow'],page_errors:errors};
  fs.writeFileSync(path.join(out,'browser-report.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));
 }finally{await browser.close();}
})().catch(error=>{console.error(error.stack||String(error));process.exitCode=1;});
