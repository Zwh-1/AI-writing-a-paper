// Synthetic local fixture only: run serve_page_loading_fixture.py after building.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const output = path.join(root, '.runtime/page-loading');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const session = JSON.parse(fs.readFileSync(path.join(output, `session-${fixture.port}.json`), 'utf8'));
const { chromium } = require(path.join(root, '.runtime/browser/node_modules/playwright'));

(async () => {
  const executablePath = path.join(root, '.runtime/browsers/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe');
  const browser = await chromium.launch({ headless: true, executablePath });
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, locale: 'zh-CN' });
  page.setDefaultTimeout(15000);
  const errors = [], expenseRequests = [], checks = [];
  let paid = 0;
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (/\/billing\/entries\?/.test(request.url())) expenseRequests.push(request.url());
    if (/probe-generation|probe-image|writing-tasks|\/gpt-fallback\/probe/.test(request.url())) paid++;
  });
  const ledger = page.getByRole('region', { name: '费用依据账本', exact: true });
  const settled = () => ledger.locator('.section-heading').first().getByText('600 次调用 · 240 笔待补依据', { exact: true }).waitFor();
  try {
    await page.goto(`http://127.0.0.1:${fixture.port}/#token=${session.bootstrap_token}`, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: '设置', exact: true }).click();
    await page.getByRole('navigation', { name: '设置分类' }).getByRole('button', { name: /^费用与账单/ }).click();
    await settled();
    assert.equal(await ledger.locator('.expense-runs tbody tr').count(), 40);
    assert.equal(await ledger.locator('.expense-closure-row').count(), 200);
    assert.ok(expenseRequests.length > 0 && expenseRequests.every(url => new URL(url).searchParams.get('limit') === '40'));
    const nextPage = page.waitForResponse(response => response.url().includes('/billing/entries?') && new URL(response.url()).searchParams.get('offset') === '40');
    await ledger.getByRole('button', { name: '下一页', exact: true }).click();
    await nextPage;
    await page.locator('section.expense-ledger[aria-busy="false"]').waitFor();
    await settled();
    await ledger.getByText('第 2 / 6 页', { exact: true }).waitFor();
    assert.ok(expenseRequests.some(url => new URL(url).searchParams.get('offset') === '40'));
    const filtered = page.waitForResponse(response => response.url().includes('/billing/entries?') && new URL(response.url()).searchParams.get('filter') === 'excluded');
    await ledger.getByLabel('费用记录筛选').selectOption('excluded');
    await filtered;
    await page.locator('section.expense-ledger[aria-busy="false"]').waitFor();
    await settled();
    await ledger.getByText('第 1 / 9 页', { exact: true }).waitFor();
    assert.equal(await ledger.locator('.expense-runs tbody tr').count(), 40);
    checks.push('费用按页读取、切页、筛选重置页码、汇总完整、结转最多 200 笔');

    let release;
    const hold = new Promise(resolve => { release = resolve; });
    let entered;
    const waiting = new Promise(resolve => { entered = resolve; });
    await page.route('**/billing/entries?*', async route => { entered(); await hold; await route.continue(); }, { times: 1 });
    // Task status changes trigger the same project refresh as a completed job.
    let polls = 0;
    await page.route('**/tasks?*', route => route.fulfill({ json: polls++ === 0 ? [{ id: 'ui-refresh', status: 'running', kind: 'fixture', project_id: fixture.pid }] : [] }));
    await waiting;
    assert.equal(await ledger.locator('.expense-runs tbody tr').count(), 40);
    assert.equal(await ledger.getByText('读取中', { exact: true }).count(), 0);
    await ledger.getByText(/600 次调用 · 240 笔待补依据 · 更新中/).waitFor();
    release();
    await settled();
    await page.unroute('**/tasks?*');
    checks.push('后台刷新期间已有费用表格持续可见');

    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(output, 'expenses-mobile.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1), false);
    checks.push('390px 窄屏无页面横向溢出');
    await page.setViewportSize({ width: 1480, height: 1000 });
    await page.screenshot({ path: path.join(output, 'expenses-desktop.png'), fullPage: true });
    assert.deepEqual(errors, []);
    assert.equal(paid, 0);
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({ checks, errors, paid, expenseRequests: expenseRequests.length }, null, 2));
    console.log(JSON.stringify({ checks, errors, paid }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
