// Start serve_frontmatter_fixture.py after building. All data is synthetic.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..'), output = path.join(root, '.runtime/frontmatter');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const session = JSON.parse(fs.readFileSync(path.join(output, `session-${fixture.port}.json`), 'utf8'));
const { chromium } = require(path.join(root, '.runtime/browser/node_modules/playwright'));

(async () => {
  const candidates = fs.readdirSync(path.join(root, '.runtime/browsers')).filter(n => n.startsWith('chromium')).flatMap(n => ['chrome-win64/chrome.exe', 'chrome-headless-shell-win64/chrome-headless-shell.exe'].map(t => path.join(root, '.runtime/browsers', n, t)));
  const browser = await chromium.launch({headless: true, executablePath: candidates.find(n => fs.existsSync(n))});
  const page = await browser.newPage({viewport: {width: 1440, height: 1050}, locale: 'zh-CN'});
  page.setDefaultTimeout(15000);
  const errors = [], checks = [];
  page.on('pageerror', e => errors.push(e.message));
  const home = () => page.getByRole('region', {name: '封面与声明上传'});
  const settings = () => page.getByRole('region', {name: '封面与声明设置'});
  try {
    const auth = await page.request.post(`http://127.0.0.1:${fixture.port}/api/v1/session`, {data: {token: session.bootstrap_token}});
    const {csrf} = await auth.json();
    const base = `http://127.0.0.1:${fixture.port}/api/v1/projects/${fixture.pid}/frontmatter`;
    for (const kind of ['cover', 'declaration']) assert.equal((await page.request.delete(`${base}/${kind}`, {headers: {'X-CSRF-Token': csrf}})).status(), 200);
    assert.equal((await page.request.patch(base, {headers: {'X-CSRF-Token': csrf}, data: {cover_enabled: true, declaration_enabled: false}})).status(), 200);
    await page.goto(`http://127.0.0.1:${fixture.port}/#token=${session.bootstrap_token}`, {waitUntil: 'domcontentloaded'});
    await home().getByText('使用研究简报自动生成封面').waitFor();
    for (const [kind, name] of [['cover', '封面'], ['declaration', '声明']]) {
      await home().getByLabel(`上传${name} DOCX`).setInputFiles(path.join(output, kind + '.docx'));
      await home().getByText(kind + '.docx', {exact: true}).waitFor();
      await home().getByRole('link', {name: `下载${name}原件`}).waitFor();
    }
    assert.equal(await home().getByText('导出包含', {exact: true}).count(), 2);
    await home().screenshot({path: path.join(output, 'uploads-desktop.png')});
    checks.push('首页独立上传封面、声明并保存原件');
    await page.getByRole('button', {name: '设置', exact: true}).click();
    await page.getByRole('navigation', {name: '设置分类'}).getByRole('button', {name: /^封面与声明/}).click();
    for (const name of ['封面', '声明']) {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'PATCH' && r.url().endsWith('/frontmatter')),
        settings().getByLabel(`导出时包含${name}`, {exact: true}).uncheck(),
      ]);
      assert.equal(response.status(), 200, await response.text());
      const saved = await response.json(), policy = saved.data || saved;
      assert.equal(policy.cover_enabled, false, JSON.stringify(policy));
      if (name === '声明') assert.equal(policy.declaration_enabled, false);
    }
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.getByRole('button', {name: '设置', exact: true}).click();
    await page.getByRole('navigation', {name: '设置分类'}).getByRole('button', {name: /^封面与声明/}).click();
    assert.equal(await settings().getByLabel('导出时包含封面', {exact: true}).isChecked(), false);
    assert.equal(await settings().getByLabel('导出时包含声明', {exact: true}).isChecked(), false);
    assert.equal(await settings().getByText('原件已保留，重新启用后参与导出。').count(), 2);
    await settings().screenshot({path: path.join(output, 'settings-desktop.png')});
    checks.push('两个开关分别保存，刷新后仍关闭且原件保留');
    const patchUrl = `**/projects/${fixture.pid}/frontmatter`;
    await page.route(patchUrl, async route => {
      if (route.request().method() === 'PATCH') await route.fulfill({status: 503, json: {error: '测试保存失败，请重试'}});
      else await route.continue();
    });
    await settings().getByLabel('导出时包含封面', {exact: true}).check();
    await settings().getByRole('alert').getByText('测试保存失败，请重试', {exact: false}).waitFor();
    assert.equal(await settings().getByLabel('导出时包含封面', {exact: true}).isChecked(), false);
    await page.unroute(patchUrl);
    checks.push('保存失败显示错误并恢复已保存的开关状态');
    await page.setViewportSize({width: 390, height: 844});
    await settings().screenshot({path: path.join(output, 'settings-mobile.png')});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1), false);
    checks.push('390px 窄屏无横向溢出');
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({checks, errors}, null, 2));
  } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode = 1;});
