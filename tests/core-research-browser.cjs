// Uses synthetic originals served by serve_core_research_fixture.py.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),output=path.join(root,'.runtime/core-research-browser');
const fixture=JSON.parse(fs.readFileSync(path.join(output,'fixture.json'),'utf8'));
const session=JSON.parse(fs.readFileSync(path.join(output,`session-${fixture.port}.json`),'utf8'));
const {chromium}=require(path.join(root,'.runtime/browser/node_modules/playwright'));
(async()=>{
  const candidates=fs.readdirSync(path.join(root,'.runtime/browsers')).filter(n=>n.startsWith('chromium')).flatMap(n=>['chrome-win64/chrome.exe','chrome-headless-shell-win64/chrome-headless-shell.exe'].map(t=>path.join(root,'.runtime/browsers',n,t)));
  const browser=await chromium.launch({headless:true,executablePath:candidates.find(f=>fs.existsSync(f))});
  const page=await browser.newPage({viewport:{width:1480,height:1000},locale:'zh-CN'});
  const errors=[],checks=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(15000);
  const record=name=>{checks.push(name);console.log('PASS '+name);};
  try{
    await page.goto(`http://127.0.0.1:${fixture.port}/#token=${session.bootstrap_token}`,{waitUntil:'networkidle'});
    await page.getByRole('button',{name:/^文献资料与规则/}).click();
    await page.getByRole('button',{name:/^文献与知识/}).click();
    const matrix=page.getByLabel('文献证据矩阵',{exact:true});
    await matrix.locator(':scope > summary').click();
    await matrix.getByText('3 条原文卡片',{exact:true}).waitFor();
    await matrix.getByRole('cell').filter({hasText:'第 1 页 · 查看原文'}).first().locator('summary').first().click();
    await matrix.getByText('采用案例分析方法。',{exact:true}).waitFor();
    await page.screenshot({path:path.join(output,'matrix-desktop.png'),fullPage:true});
    record('文献矩阵按原文页显示方法、数据和局限卡片');
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+2),true);
    await page.screenshot({path:path.join(output,'matrix-mobile.png'),fullPage:true});
    await page.setViewportSize({width:1480,height:1000});record('390像素文献矩阵在容器内滚动');
    await page.getByRole('button',{name:/^论文规则/}).click();
    await page.getByRole('tab',{name:/重复与冲突/}).click();
    const policy=page.getByLabel('规则来源优先级',{exact:true});await policy.locator(':scope > summary').click();
    const official=policy.getByRole('group',{name:'学校正式规范.txt'}),old=policy.getByRole('group',{name:'历史课程指导.txt'});
    // Make a real edit even when this isolated fixture has already been exercised.
    const savedPriority=(await official.getByRole('spinbutton').inputValue())==='90'?'91':'90';
    await official.getByRole('spinbutton').fill(savedPriority);await official.getByRole('textbox').fill('2026年度学校正式要求');
    await old.getByRole('spinbutton').fill('30');await old.getByRole('textbox').fill('历史课程参考指导要求');
    await policy.getByRole('button',{name:'保存来源优先级'}).click();
    await policy.getByText(/按来源优先级由/).waitFor();
    await page.screenshot({path:path.join(output,'rules-desktop.png'),fullPage:true});
    record('规则来源优先级保存并显示可追溯覆盖关系');
    await official.getByRole('spinbutton').fill('80');
    await policy.getByRole('button',{name:'放弃修改',exact:true}).click();
    assert.equal(await official.getByRole('spinbutton').inputValue(),savedPriority);record('未保存的优先级修改可以放弃');
    await page.getByRole('button',{name:/^提纲与写作/}).click();
    await page.getByRole('button',{name:/^有据写作/}).click();
    const readiness=page.getByLabel('章节证据准备',{exact:true});await readiness.locator(':scope > summary').click();
    await readiness.locator('details').filter({hasText:'文献综述'}).locator(':scope > summary').click();
    await readiness.getByRole('button',{name:'准备本章证据'}).first().click();
    await readiness.getByLabel('本次章节证据').waitFor();
    await readiness.getByText(/尚缺结构化原文定位/).first().waitFor();
    record('章节问题、证据准备与未覆盖信息通过真实接口连接');
    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:path.join(output,'writing-mobile.png'),fullPage:true});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+2),true);
    record('390像素写作准备页面无横向溢出');
    assert.deepEqual(errors,[]);
    fs.writeFileSync(path.join(output,'browser-report.json'),JSON.stringify({checks,errors,model_calls:0},null,2));
  }catch(error){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true});fs.writeFileSync(path.join(output,'failure.txt'),String(error)+'\n'+await page.locator('body').innerText());throw error;}
  finally{await browser.close();}
})();
