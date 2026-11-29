const fs = require('fs');
const path = require('path');
const assert = require('assert');
const root = path.resolve(__dirname, '..');
const output = path.join(root, '.runtime/project-retrieval-redesign-20261121/browser');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: path.join(root, '.runtime/browsers/chromium-1234/chrome-win64/chrome.exe') });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1050 }, locale: 'zh-CN' });
  page.setDefaultTimeout(20000);
  const errors = [], failures = [], checks = [];
  let paid = 0;
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', response => { if (response.url().includes('/api/') && response.status() >= 500) failures.push(response.status() + ' ' + new URL(response.url()).pathname); });
  page.on('request', request => {
    if (request.method() === 'POST' && /\/(?:generate|probe-generation|writing-start|paper-writing\/start|chat\/completions)(?:\?|$)/.test(request.url())) paid++;
  });
  await page.addInitScript(pid => localStorage.setItem('paper_project', pid), fixture.project_id);
  const base = `http://127.0.0.1:${fixture.port}`;
  try {
    await page.goto(base + '/#token=' + fixture.bootstrap_token, { waitUntil: 'networkidle' });
    if (!(await page.getByRole('button', { name: /有据写作/ }).count())) {
      await page.getByRole('button', { name: /提纲与写作/ }).first().click();
    }
    await page.getByRole('button', { name: /有据写作/ }).first().click();
    await page.getByRole('heading', { name: '有据写作', exact: true }).waitFor();
    await page.getByRole('button', { name: '项目代码与证据', exact: true }).click();
    const panel = page.getByRole('region', { name: '项目检索与证据预检' });
    await panel.getByText('冻结副本', { exact: true }).waitFor();
    await panel.getByText('第二章 相关技术与研究现状', { exact: true }).waitFor();
    await panel.getByText(/没有统一的最低代码数量要求/).first().waitFor();
    await panel.getByText(/尚无足够等级的实际执行记录/).waitFor();
    checks.push('source_identity_and_chapter_specific_preflight');
    await page.getByLabel('代码检索', { exact: true }).fill('管理员审批');
    await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
    await page.locator('.wa-source').filter({ hasText: 'src/credentials.ts' }).first().waitFor();
    assert(await page.locator('.wa-source').filter({ hasText: '管理员审批' }).count());
    checks.push('chinese_deep_source_search');
    await page.getByRole('button', { name: '登记为本项目依据', exact: true }).first().click();
    await page.getByRole('heading', { name: '已有证据', exact: true }).waitFor();
    checks.push('register_exact_source_reading');
    await page.getByLabel('代码检索', { exact: true }).fill('largeDefinition');
    await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
    await page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).first().waitFor();
    await page.getByText(/部分行，精确字符范围/).first().waitFor();
    await page.getByRole('button', { name: '继续补读并登记', exact: true }).first().click();
    await page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).nth(1).waitFor();
    assert((await page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).count()) >= 2);
    checks.push('long_unicode_line_continuation');
    await page.getByLabel('代码检索', { exact: true }).fill('zzxq719absentmechanism');
    await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
    await page.getByText(/本次没有命中/).waitFor();
    checks.push('no_hit_has_actionable_explanation');
    await page.setViewportSize({ width: 1440, height: 1050 });
    const snapshots = page.getByLabel('来源快照', { exact: true });
    async function delayedSearch(marker, change, rejected = false) {
      await snapshots.selectOption(fixture.snapshot_id);
      let release, started;
      const held = new Promise(resolve => { release = resolve; });
      const intercepted = new Promise(resolve => { started = resolve; });
      const pattern = '**/snapshots/*/search?*';
      const handler = async route => {
        if (new URL(route.request().url()).searchParams.get('q') !== marker) return route.continue();
        started(); await held;
        await route.fulfill({ status: rejected ? 422 : 200, contentType: 'application/json', body: JSON.stringify(rejected ? { detail: 'STALE_ERROR_' + marker } : [{
          snapshot_id: fixture.snapshot_id, path: 'src/stale-response.ts', line_start: 1, line_end: 1,
          char_start: 0, char_end: marker.length, text: 'STALE_RESPONSE_' + marker, complete_lines: true,
        }]) });
      };
      await page.route(pattern, handler);
      await page.getByLabel('代码检索', { exact: true }).fill(marker);
      await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
      await intercepted;
      await change();
      const received = page.waitForResponse(response => new URL(response.url()).searchParams.get('q') === marker);
      release(); await received;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await page.getByText('STALE_RESPONSE_' + marker, { exact: true }).count(), 0);
      assert(!(await page.locator('body').innerText()).includes('STALE_ERROR_' + marker));
      await page.unroute(pattern, handler);
    }
    await delayedSearch('oldSnapshotQuery', async () => {
      await snapshots.selectOption(fixture.alternate_snapshot_id);
      await page.getByLabel('代码检索', { exact: true }).fill('alternateSnapshotOnly');
      await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
      await page.locator('.wa-source pre').filter({ hasText: 'alternateSnapshotOnly' }).first().waitFor();
    });
    checks.push('late_search_cannot_cross_snapshots');
    await delayedSearch('oldSnapshotABA', async () => {
      await snapshots.selectOption(fixture.alternate_snapshot_id);
      await snapshots.selectOption(fixture.snapshot_id);
    });
    checks.push('late_search_is_discarded_after_snapshot_ABA');
    await delayedSearch('oldQueryText', async () => {
      await page.getByLabel('代码检索', { exact: true }).fill('approveCredential');
      await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
      await page.locator('.wa-source pre').filter({ hasText: 'approveCredential' }).first().waitFor();
    });
    checks.push('late_search_cannot_replace_a_new_query');
    await delayedSearch('oldQueryFailure', async () => {
      await snapshots.selectOption(fixture.alternate_snapshot_id);
    }, true);
    checks.push('late_search_error_cannot_cross_snapshots');
    await page.getByLabel('代码检索', { exact: true }).fill('largeDefinition');
    await page.getByRole('button', { name: '检索冻结代码', exact: true }).click();
    const firstChunk = page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).first();
    await firstChunk.getByRole('button', { name: '继续补读并登记', exact: true }).click();
    await page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).nth(1).waitFor();
    assert.equal(await firstChunk.getByRole('button', { name: '继续补读并登记', exact: true }).count(), 0);
    const beforeChunks = await page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).count();
    await page.locator('.wa-source').filter({ hasText: 'src/large.ts' }).last().getByRole('button', { name: '继续补读并登记', exact: true }).click();
    await page.waitForFunction(n => document.querySelectorAll('.wa-source').length > n, beforeChunks);
    const spans = await page.locator('.wa-source > p').filter({ hasText: '精确字符范围' }).allTextContents();
    assert.equal(new Set(spans).size, spans.length);
    checks.push('continuation_advances_without_duplicate_ranges');
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(output, 'desktop.png') });
    await page.setViewportSize({ width: 390, height: 844 });
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(output, 'mobile.png') });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2), false, 'mobile horizontal overflow');
    checks.push('mobile_layout_without_horizontal_overflow');
    assert.deepEqual(errors, []); assert.deepEqual(failures, []); assert.equal(paid, 0);
    const report = { passed: true, checks, errors, api_server_errors: failures, model_requests: paid, synthetic_fixture: true, created_at: new Date().toISOString() };
    fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report));
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true });
    fs.writeFileSync(path.join(output, 'failure.json'), JSON.stringify({ error: error.message, checks, errors, failures,
      buttons: await page.getByRole('button').allTextContents(), headings: await page.getByRole('heading').allTextContents() }, null, 2));
    console.error(error.message); process.exitCode = 1;
  } finally { await browser.close(); }
})();
