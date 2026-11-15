// Run serve_project_brief_fixture.py after building. All generated text is synthetic.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..'), output = path.join(root, '.runtime/project-brief');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const session = JSON.parse(fs.readFileSync(path.join(output, `session-${fixture.port}.json`), 'utf8'));
const { chromium } = require(path.join(root, '.runtime/browser/node_modules/playwright'));

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: path.join(root, '.runtime/browsers/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe') });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1050 }, locale: 'zh-CN' });
  page.setDefaultTimeout(20000);
  const errors = [], submissions = [], saves = [], checks = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/brief-generation')) submissions.push(request.postDataJSON());
    if (request.method() === 'PATCH' && request.url().endsWith('/projects/' + fixture.pid)) saves.push(request.postDataJSON());
  });
  const dialog = page.getByRole('dialog', { name: '研究简报与项目信息' });
  const field = name => dialog.getByLabel(name, { exact: true });
  const generate = () => dialog.getByRole('button', { name: 'AI 生成并填写', exact: true }).click();
  const completed = () => dialog.getByText(/核对后点击“保存简报”生效。/).waitFor();
  try {
    const auth = await page.request.post(`http://127.0.0.1:${fixture.port}/api/v1/session`, { data: { token: session.bootstrap_token } });
    const { csrf } = await auth.json();
    const reset = await page.request.patch(`http://127.0.0.1:${fixture.port}/api/v1/projects/${fixture.pid}`, {
      headers: { 'X-CSRF-Token': csrf }, data: { title: '校园费用管理系统的设计与实现', brief: { question: '手动研究问题' }, target_words: 8000, budget: 5 },
    });
    assert.equal(reset.status(), 200);
    await page.goto(`http://127.0.0.1:${fixture.port}/#token=${session.bootstrap_token}`, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: '编辑研究简报', exact: true }).click();
    await dialog.getByText(/选择生成依据 · 1 份资料/).waitFor();
    await field('作者').fill('手动作者');
    await field('目标字数').fill('12345');
    await field('API 项目预算').fill('9.99');
    await dialog.locator('summary').first().click();
    assert.equal(await dialog.getByLabel(/机密开发文档/).isDisabled(), true);
    assert.equal(await dialog.getByLabel(/开题报告/).isChecked(), true);
    await generate();
    await dialog.getByRole('button', { name: '正在生成…', exact: true }).waitFor();
    await field('采用的方法').fill('生成过程中手动输入的方法');
    await completed();
    assert.equal(await field('研究问题').inputValue(), '手动研究问题');
    assert.match(await field('研究目标').inputValue(), /^AI 研究目标/);
    assert.equal(await field('采用的方法').inputValue(), '生成过程中手动输入的方法');
    assert.equal(await field('作者').inputValue(), '手动作者');
    assert.equal(await field('目标字数').inputValue(), '12345');
    assert.equal(await field('API 项目预算').inputValue(), '9.99');
    assert.equal(saves.length, 0);
    assert.equal(submissions[0].file_ids.length, 1);
    assert.ok(submissions[0].snapshot_id);
    checks.push('默认补齐空白；保护现有内容、生成期间手动输入、个人信息、字数和预算；生成不自动保存');
    await dialog.getByText('查看生成依据', { exact: true }).click();
    assert.ok(await dialog.locator('blockquote').count() >= 4);
    await dialog.getByLabel(/重新整理已有研究内容/).check();
    await generate();
    await completed();
    assert.match(await field('研究问题').inputValue(), /^AI 研究问题/);
    assert.match(await field('采用的方法').inputValue(), /^AI 方法/);
    assert.equal(await field('作者').inputValue(), '手动作者');
    checks.push('重新整理研究内容且保留人工填写的作者；可展开原文依据');

    // A running command survives closing/reopening its dialog and keeps edited draft fields.
    await generate();
    await dialog.getByRole('button', { name: '取消生成', exact: true }).waitFor();
    await field('研究目标').fill('运行期间保存到草稿的目标');
    await dialog.getByRole('button', { name: '关闭窗口', exact: true }).click();
    await page.getByRole('button', { name: '编辑研究简报', exact: true }).click();
    await completed();
    assert.equal(await field('研究目标').inputValue(), '运行期间保存到草稿的目标');
    checks.push('生成期间关闭并重新打开，恢复任务和编辑中的草稿');

    await generate();
    await page.waitForFunction(key => !!JSON.parse(sessionStorage.getItem(key) || 'null')?.taskId, 'paper-brief-draft:' + fixture.pid);
    await dialog.getByRole('button', { name: '关闭窗口', exact: true }).click();
    await page.waitForFunction(scope => !JSON.parse(sessionStorage.getItem('paper-task-observers-v1') || '{}')[scope], 'brief-ai:' + fixture.pid);
    await page.getByRole('button', { name: '编辑研究简报', exact: true }).click();
    await completed();
    checks.push('任务在窗口关闭期间完成后，重新打开仍可取回结果');
    await field('研究目标').fill('运行期间保存到草稿的目标');
    await page.route('**/brief-generation', route => route.fulfill({ status: 422, json: { detail: '模拟资料已变化，请重新选择资料' } }), { times: 1 });
    await generate();
    await dialog.getByRole('alert').filter({ hasText: '模拟资料已变化' }).waitFor();
    assert.equal(await field('研究目标').inputValue(), '运行期间保存到草稿的目标');
    assert.equal(await dialog.getByRole('button', { name: '保存简报', exact: true }).isEnabled(), true);
    checks.push('提交失败时保留当前表单并恢复保存操作');

    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1), false);
    const box = await dialog.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= 391);
    await page.screenshot({ path: path.join(output, 'brief-mobile.png'), fullPage: true });
    await page.setViewportSize({ width: 1440, height: 1050 });
    await page.screenshot({ path: path.join(output, 'brief-desktop.png'), fullPage: true });
    checks.push('390px 手机宽度无横向溢出');
    await dialog.getByRole('button', { name: '保存简报', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(saves.length, 1);
    assert.equal(saves[0].budget, 9.99);
    assert.equal(saves[0].target_words, 12345);
    assert.equal(saves[0].brief.objective, '运行期间保存到草稿的目标');
    checks.push('手动保存统一提交生成内容、人工修改、目标字数和预算');
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({ checks, errors, generations: submissions.length, saves: saves.length, paid_calls: 0 }, null, 2));
    console.log(JSON.stringify({ checks, errors, generations: submissions.length, saves: saves.length, paid_calls: 0 }));
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'brief-failure.png'), fullPage: true });
    fs.writeFileSync(path.join(output, 'brief-failure.txt'), await page.locator('body').innerText());
    fs.writeFileSync(path.join(output, 'brief-failure-labels.json'), JSON.stringify(await dialog.locator('label').evaluateAll(nodes => nodes.map(n => ({text: n.textContent, html: n.outerHTML}))), null, 2));
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
