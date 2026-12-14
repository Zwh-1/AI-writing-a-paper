const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root = path.resolve(__dirname, '..');
const fixture = JSON.parse(fs.readFileSync(path.join(root, '.runtime/paper-failure-reasons-20261130/fixture.json'), 'utf8'));
assert.equal(fixture.synthetic_model, true, 'The browser must use an isolated synthetic project');
const origin = `http://127.0.0.1:${fixture.port}`;
const prefix = `/api/v1/projects/${fixture.project_id}`;
const output = path.join(root, '.runtime/paper-recovery-hang-20261201/browser');
fs.mkdirSync(output, { recursive: true });

(async () => {
  const session = JSON.parse(fs.readFileSync(path.join(root, `.runtime/session-${fixture.port}.json`), 'utf8'));
  const browser = await chromium.launch({ headless: true, executablePath: path.join(root, '.runtime/browsers/chromium-1234/chrome-win64/chrome.exe') });
  const errors = [], failures = [], checks = [];
  let mutations = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale: 'zh-CN' });
    const authenticated = await context.request.post(origin + '/api/v1/session', { data: { token: session.bootstrap_token } });
    assert.equal(authenticated.status(), 200);
    const get = async url => { const response = await context.request.get(origin + url); assert.equal(response.status(), 200, await response.text()); return response.json(); };
    const page = await context.newPage();
    page.setDefaultTimeout(Number(process.env.PAPER_BROWSER_TIMEOUT || 45000));
    page.on('pageerror', error => errors.push(error.message));
    page.on('response', response => { if (response.url().includes('/api/') && response.status() >= 400) failures.push(response.status() + ' ' + new URL(response.url()).pathname); });
    await page.addInitScript(({ pid, sid }) => { localStorage.setItem('paper_project', pid); localStorage.setItem('paper_section', sid); }, { pid: fixture.project_id, sid: fixture.section_id });
    page.on('request', request => {
      if (!['GET','HEAD','OPTIONS'].includes(request.method()) && !request.url().endsWith('/session'))
        mutations.push(request.method() + ' ' + request.url());
    });
    // Transport deliberately ignores abort and never completes. Only the
    // workspace's independent deadline can leave the checking state.
    await page.addInitScript(() => {
      const timer = window.setTimeout.bind(window);
      window.setTimeout = (handler, delay, ...args) => timer(handler, delay === 30000 ? 150 : delay, ...args);
      const fetch = window.fetch.bind(window);
      let intercepted = false;
      window.fetch = (...args) => {
        const url = String(args[0]);
        if (url.includes('resume-preflight') && !intercepted) {
          intercepted = true;
          return new Promise(resolve => { window.__lateRecoveryResponse = resolve; });
        }
        return fetch(...args);
      };
    });
    let mode = 'timeout';
    await page.route('**/*resume-preflight*', async route => {
      if (mode === 'timeout') {
        await new Promise(resolve => setTimeout(resolve, 500));
        await route.abort().catch(() => {});
      } else if (mode === 'busy') {
        await route.fulfill({status:503,headers:{'X-Request-Id':'req_recovery_busy_fixture'},
          json:{data:null,error:{code:'DATABASE_BUSY',message:'数据库写入繁忙，恢复检查未能完成。'},
            meta:{api_version:'v2',request_id:'req_recovery_busy_fixture'}}});
      } else await route.continue();
    });
    await page.goto(origin, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: '进入正文编辑', exact: true }).click();
    await page.getByRole('button', { name: '整篇论文写作', exact: true }).click();
    let dialog = page.getByRole('dialog', { name: '整篇论文写作', exact: true });


    const visibleReason = dialog.getByText('数据库写入繁忙，等待其他操作释放写入锁后仍未成功。', {exact:false});
    await visibleReason.waitFor();
    await dialog.getByText('停止环节：正在起草：第三章 需求分析', {exact:true}).waitFor();
    await dialog.getByText(/恢复检查在 30 秒内未返回结果/).first().waitFor();
    assert(await dialog.getByRole('button',{name:'继续完成整篇',exact:true}).isDisabled());
    assert.equal(await dialog.locator('details[open]').filter({hasText:'database is locked'}).count(),0);
    checks.push('readable_stop_reason_and_stage_visible_without_expanding_raw_error',
      'hung_transport_ignoring_abort_hits_independent_deadline_and_blocks_resume');
    for (const width of [1440,768,390]) {
      await page.setViewportSize({width,height:1000});
      await visibleReason.scrollIntoViewIfNeeded();
      assert(await dialog.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
      await page.screenshot({path:path.join(output,'reason-'+width+'.png')});
    }
    checks.push('responsive_reason_1440_768_390');
    mode='busy';
    await dialog.getByRole('button',{name:'重新检查能否继续',exact:true}).click();
    await dialog.getByText(/req_recovery_busy_fixture/).first().waitFor();
    assert(await dialog.getByRole('button',{name:'继续完成整篇',exact:true}).isDisabled());
    checks.push('busy_response_keeps_request_id_and_disables_unchecked_resume');
    mode='ready';
    await dialog.getByRole('button',{name:'重新检查能否继续',exact:true}).click();
    await dialog.getByText('当前恢复检查通过，可继续任务',{exact:true}).waitFor();
    await dialog.getByRole('button',{name:'继续完成整篇',exact:true}).waitFor();
    assert(await dialog.getByRole('button',{name:'继续完成整篇',exact:true}).isEnabled());
    await visibleReason.waitFor();
    checks.push('successful_recheck_retains_historical_reason_and_allows_manual_resume');
    await page.evaluate(async () => {
      window.__lateRecoveryResponse(new Response(JSON.stringify({data:{can_resume:false,blockers:[{message:'obsolete check'}]},meta:{api_version:'v2'}}),{status:200,headers:{'Content-Type':'application/json'}}));
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
    assert(await dialog.getByRole('button',{name:'继续完成整篇',exact:true}).isEnabled());
    assert.equal(await dialog.getByText('obsolete check',{exact:false}).count(),0);
    checks.push('late_timed_out_response_cannot_replace_new_successful_check');
    assert.deepEqual(errors,[]);
    assert.deepEqual(mutations,[]);
    assert(failures.every(failure=>failure.startsWith('503 ') && failure.includes('resume-preflight')));
    fs.writeFileSync(path.join(output,'report.json'),JSON.stringify({checks,errors,
      expected_failures:failures,mutations,synthetic_model:true},null,2));
    console.log(JSON.stringify({checks,errors,expected_failures:failures,mutations},null,2));
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
