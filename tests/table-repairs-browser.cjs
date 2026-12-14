// Disposable browser verification; no model requests are made.
const fs=require('fs'),path=require('path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),out=path.join(root,'.runtime/table-repair-20261130/browser');
const fixture=JSON.parse(fs.readFileSync(path.join(out,'fixture.json'),'utf8'));
assert.equal(fixture.synthetic_ai,true);
const {chromium}=require(path.join(root,'.runtime/embedded-visuals-node/node_modules/playwright'));
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:path.join(root,'.runtime/browsers/chromium-1234/chrome-win64/chrome.exe')});let page;
 try{
  const context=await browser.newContext({viewport:{width:1536,height:1080},locale:'zh-CN'});
  const origin=`http://127.0.0.1:${fixture.port}`;
  const token=JSON.parse(fs.readFileSync(path.join(root,`.runtime/session-${fixture.port}.json`),'utf8')).bootstrap_token;
  const session=await context.request.post(origin+'/api/v1/session',{data:{token}});assert.equal(session.status(),200);
  const headers={'X-CSRF-Token':(await session.json()).csrf};
  const current=await(await context.request.get(origin+`/api/v1/sections/${fixture.section_id}/content`)).json();
  const cell=(text,type='tableCell',attrs={})=>({type,attrs,content:[{type:'paragraph',content:[{type:'text',text}]}]});
  const row=content=>({type:'tableRow',content});
  const document={type:'doc',content:[{type:'paragraph',content:[{type:'text',text:'多行表头、零值与缺失数据编辑器验收。'}]},
   {type:'table',attrs:{caption:'多行表头与实际数据',tableStyle:'three-line'},content:[
    row([cell('记录标识','tableHeader',{rowspan:2}),cell('实际数据','tableHeader',{colspan:2})]),
    row([cell('数值','tableHeader'),cell('说明','tableHeader')]),
    row([cell('record_0'),cell('0'),cell('未提供')]),
    row([cell('record_1'),cell('18'),cell('来自实际材料')]),
    row([cell('record_2'),cell('95%'),cell('保持原值')])]}]};
  const saved=await context.request.put(origin+`/api/v1/sections/${fixture.section_id}/content`,{headers,data:{document,base_revision_id:current.revision.id}});assert.equal(saved.status(),200,await saved.text());
  page=await context.newPage();page.setDefaultTimeout(30000);const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(value=>{localStorage.setItem('paper_project',value.project_id);localStorage.setItem('paper_section',value.section_id);},fixture);
  await page.goto(origin);await page.getByRole('button',{name:'正文编辑',exact:true}).click();
  const table=page.locator('.paper-editor table').first();await table.waitFor();
  const styles=await table.evaluate(el=>({vertical:getComputedStyle(el.querySelector('th')).verticalAlign,top:parseFloat(getComputedStyle(el).borderTopWidth),bottom:parseFloat(getComputedStyle(el).borderBottomWidth),rows:[...el.querySelectorAll('tr')].map(tr=>({header:tr.dataset.headerRow,line:parseFloat(getComputedStyle(tr).borderBottomWidth)}))}));
  assert.equal(styles.vertical,'middle');assert.equal(styles.top,3);assert.equal(styles.bottom,3);
  assert.deepEqual(styles.rows.map(row=>row.header),['true','true','false','false','false']);
  assert.equal(styles.rows[0].line,0);assert(styles.rows[1].line>=1 && styles.rows[1].line<=4/3+.1);
  assert.equal(await table.locator('tr').nth(2).locator('td').nth(1).innerText(),'0');
  assert.equal(await table.locator('tr').nth(2).locator('td').nth(2).innerText(),'未提供');
  await table.locator('td').first().click();
  const breaks=page.getByLabel('续表起始数据行',{exact:true});await breaks.waitFor();assert.equal(await breaks.inputValue(),'');
  assert.match(await breaks.locator('..').getAttribute('title'),/留空由 Word 自动分页/);
  await page.screenshot({path:path.join(out,'editor-multiline-table.png'),fullPage:true});
  assert.deepEqual(errors,[]);
  const result={passed:true,checks:['three-line black rules use physical thickness','separator follows the complete multiline header','zero is retained','missing data is explicit','native pagination is the empty default'],styles,errors,paid_calls:0};
  fs.writeFileSync(path.join(out,'browser-report.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result,null,2));
 }catch(error){if(page)await page.screenshot({path:path.join(out,'failure.png'),fullPage:true});throw error;}finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
