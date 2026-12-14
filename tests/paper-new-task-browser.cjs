const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root = path.resolve(__dirname, '..');
const fixture = JSON.parse(fs.readFileSync(path.join(root, '.runtime/whole-paper-browser-fixture.json'), 'utf8'));
assert.equal(fixture.synthetic_model, true, 'The browser must use an isolated synthetic project');
const origin = `http://127.0.0.1:${fixture.port}`;
const prefix = `/api/v1/projects/${fixture.project_id}`;
const output = path.join(root, '.runtime/paper-new-task-20261130/browser');
fs.mkdirSync(output, { recursive: true });

(async () => {
  const session = JSON.parse(fs.readFileSync(path.join(root, `.runtime/session-${fixture.port}.json`), 'utf8'));
  const browser = await chromium.launch({ headless: true, executablePath: path.join(root, '.runtime/browsers/chromium-1234/chrome-win64/chrome.exe') });
  const errors = [], failures = [], checks = [];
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
    await page.goto(origin, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: '进入正文编辑', exact: true }).click();
    await page.getByRole('button', { name: '整篇论文写作', exact: true }).click();
    let dialog = page.getByRole('dialog', { name: '整篇论文写作', exact: true });

    const instruction = '预算中断样例：检查停止后明确新建相同要求的独立任务。';
    await dialog.getByRole('heading', { name: '一次发起，完成整篇候选。', exact: true }).waitFor();
    await dialog.getByLabel('整篇写作要求', { exact: true }).fill(instruction);
    const firstResponse = page.waitForResponse(r => r.request().method() === 'POST' && r.url() === origin + `/api/v2/projects/${fixture.project_id}/writing/papers`);
    await dialog.getByRole('button', { name: '生成整篇候选', exact: true }).click();
    const first = await firstResponse;
    assert.equal(first.status(), 200, await first.text());
    const oldId = (await first.json()).data.task.id;
    await dialog.getByRole('heading', { name: '整篇进度已保留', exact: true }).waitFor();
    const old = await get('/api/v1/tasks/' + oldId);
    assert.equal(old.status, 'budget_blocked');
    assert.equal(old.result.total_sections, 5);
    assert.equal(old.result.complete, false);
    await dialog.getByRole('button', { name: '新建整篇任务', exact: true }).click();
    await dialog.getByText('本次将新建独立任务，重新生成全部章节并按实际请求计费；原任务和已保存候选保留。', { exact: true }).waitFor();
    await dialog.getByLabel('整篇写作要求', { exact: true }).fill(instruction);
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      assert(await dialog.evaluate(n => n.scrollWidth <= n.clientWidth + 1));
      await page.screenshot({path:path.join(output, 'new-task-' + width + '.png')});
    }
    const newResponse = page.waitForResponse(r => r.request().method() === 'POST' && r.url() === origin + `/api/v2/projects/${fixture.project_id}/writing/papers`);
    await dialog.getByRole('button', { name: '生成整篇候选', exact: true }).click();
    const next = await newResponse;
    assert.equal(next.status(), 200, await next.text());
    assert.equal(next.request().postDataJSON().force_new_generation, true);
    assert.equal(next.request().postDataJSON().delivery_mode, 'one_day');
    const newTask = (await next.json()).data.task;
    assert.notEqual(newTask.id, oldId);
    assert.equal(newTask.payload.force_new_generation, true);
    await dialog.getByRole('heading', { name: /^(整篇候选已完成|整篇进度已保留)$/ }).waitFor();
    const generated = await get('/api/v1/tasks/' + newTask.id);
    const oldAfter = await get('/api/v1/tasks/' + oldId);
    assert.equal(oldAfter.status, old.status);
    assert.deepEqual(oldAfter.result, old.result);
    assert.deepEqual(oldAfter.payload, old.payload);
    checks.push('stopped_task_explicit_new_same_instruction_creates_distinct_task',
      'original_status_payload_and_checkpoint_preserved', 'explicit_new_flag_and_delivery_mode_sent',
      'responsive_1440_768_390');
    // A task may start elsewhere while the stopped task is still on screen.
    // Intercept only the read-only preflight to verify early admission feedback.
    await page.route('**/writing/papers/preflight?**', async route => {
      const response = await route.fetch();
      const data = await response.json();
      await route.fulfill({response,json:{...data,data:{...data.data,active_task_id:oldId}}});
    });
    await dialog.getByRole('button', { name: '新建整篇任务', exact: true }).click();
    await dialog.getByRole('button', { name: '查看正在执行的任务', exact: true }).waitFor();
    assert.equal(await dialog.getByLabel('整篇写作要求', { exact: true }).count(), 0);
    await dialog.getByRole('heading', { name: /^(整篇候选已完成|整篇进度已保留)$/ }).waitFor();
    checks.push('active_task_blocks_new_form_immediately_and_offers_navigation_mocked_preflight');
    assert.deepEqual(errors, []);
    assert.deepEqual(failures, []);
    fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify({checks,errors,failures,
      old_task_id:oldId,new_task_id:newTask.id,new_task_status:generated.status,new_task_error:generated.error,synthetic_model:true},null,2));
    console.log(JSON.stringify({checks,errors,failures},null,2));
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1;});
