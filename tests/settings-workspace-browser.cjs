// Run serve_settings_fixture.py after building. Uses only synthetic local data.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const output = path.join(root, '.runtime/settings-redesign');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const session = JSON.parse(fs.readFileSync(path.join(output, `session-${fixture.port}.json`), 'utf8'));
const { chromium } = require(path.join(root, '.runtime/browser/node_modules/playwright'));

(async () => {
  const candidates = fs.readdirSync(path.join(root, '.runtime/browsers')).filter(name => name.startsWith('chromium')).flatMap(name => ['chrome-win64/chrome.exe', 'chrome-headless-shell-win64/chrome-headless-shell.exe'].map(tail => path.join(root, '.runtime/browsers', name, tail)));
  const browser = await chromium.launch({ headless: true, executablePath: candidates.find(file => fs.existsSync(file)) });
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, locale: 'zh-CN' });
  page.setDefaultTimeout(12000);
  const checks = [], errors = [];
  let paid = 0;
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => { if (/probe-generation|probe-image|writing-tasks|\/gpt-fallback\/probe/.test(request.url())) paid++; });
  const record = text => { checks.push(text); console.log(text); };
  const choose = label => page.getByRole('navigation', { name: '设置分类' }).getByRole('button', { name: new RegExp('^' + label) }).click();
  const visiblePanel = () => page.locator('.preferences-section:visible');
  try {
    await page.route('**/parsing/providers/health', route => route.fulfill({ json: { available: false, provider: 'Surya 本地服务', message: '尚未启动解析服务，请检查服务地址。' } }));
    await page.goto(`http://127.0.0.1:${fixture.port}/#token=${session.bootstrap_token}`, { waitUntil: 'networkidle' });
    await page.getByRole('button', { name: '模型接口', exact: true }).click();
    await page.getByRole('region', { name: 'DeepSeek 接口管理' }).waitFor();
    assert.equal(await page.getByRole('heading', { name: 'GPT 备选', exact: true }).count(), 0);
    await page.getByRole('navigation', { name: '接口类型' }).getByRole('button', { name: /^GPT 备选/ }).click();
    await visiblePanel().getByLabel('GPT 模型 ID').waitFor();
    await visiblePanel().getByLabel('GPT 模型 ID').fill('draft-preserved-model');
    await page.getByRole('navigation', { name: '接口类型' }).getByRole('button', { name: /^图片生成/ }).click();
    await page.getByRole('region', { name: 'GPT 生图专用设置' }).waitFor();
    await page.getByRole('navigation', { name: '接口类型' }).getByRole('button', { name: /^GPT 备选/ }).click();
    assert.equal(await visiblePanel().getByLabel('GPT 模型 ID').inputValue(), 'draft-preserved-model');
    record('独立接口入口、三类接口切换与未保存内容保留');
    await page.getByRole('navigation', { name: '接口类型' }).getByRole('button', { name: /^DeepSeek 写作/ }).click();
    await page.screenshot({ path: path.join(output, 'models-desktop.png'), fullPage: true });

    await page.getByRole('button', { name: '设置', exact: true }).click();
    await page.getByLabel('新任务的执行方式').waitFor();
    assert.equal(await page.getByRole('navigation', { name: '设置分类' }).getByRole('button').count(), 7);
    assert.equal(await page.getByRole('region', { name: 'DeepSeek 接口管理' }).count(), 0);
    assert.equal(await page.getByRole('heading', { name: '高级文档解析', exact: true }).count(), 0);
    await page.screenshot({ path: path.join(output, 'settings-desktop.png'), fullPage: true });
    record('七类设置按需加载，接口从设置页独立');
    await page.getByLabel('查找设置分类').fill('缓存');
    assert.equal(await page.getByRole('navigation', { name: '设置分类' }).getByRole('button').count(), 2);
    await page.getByLabel('查找设置分类').fill('不存在的设置');
    await page.getByText('未找到分类，试试“密钥”“缓存”或“文档”。').waitFor();
    await page.getByLabel('查找设置分类').fill('');
    record('分类搜索与无结果反馈');

    await choose('文档与绘图');
    await page.getByLabel('高级解析来源').waitFor();
    assert.equal(await visiblePanel().getByRole('heading', { name: '磁盘缓存与孤立资源' }).count(), 0);
    await visiblePanel().getByRole('button', { name: '检查解析连接', exact: true }).click();
    await visiblePanel().getByRole('heading', { name: '连接状态' }).waitFor();
    assert.equal(await visiblePanel().locator('pre').count(), 0);
    record('文档与绘图按用途显示，连接结果使用可读记录');

    await choose('外部工具');
    await visiblePanel().getByRole('heading', { name: '外部工具与资料', exact: true }).waitFor();
    await visiblePanel().getByRole('button', { name: '添加其他服务', exact: true }).click();
    await visiblePanel().getByLabel('服务名称', { exact: true }).fill('测试服务草稿');
    await choose('数据与协作');
    await visiblePanel().getByRole('heading', { name: '磁盘缓存与孤立资源' }).waitFor();
    assert.equal(await visiblePanel().getByRole('heading', { name: '高级文档解析' }).count(), 0);
    await choose('外部工具');
    assert.equal(await visiblePanel().getByLabel('服务名称', { exact: true }).inputValue(), '测试服务草稿');
    await visiblePanel().getByRole('button', { name: '添加其他服务', exact: true }).click();
    await visiblePanel().getByText('免费能力、提供方与外部客户端授权', { exact: true }).click();
    await visiblePanel().getByLabel('执行方式', { exact: true }).selectOption('api');
    await visiblePanel().getByLabel('服务地址', { exact: true }).last().fill(`http://127.0.0.1:${fixture.port}/service`);
    await visiblePanel().getByLabel('允许访问本机或内网服务', { exact: true }).check();
    await visiblePanel().getByLabel('服务使用条件依据').fill(`http://127.0.0.1:${fixture.port}/terms`);
    await visiblePanel().getByLabel('价格依据', { exact: true }).fill('本地测试报价');
    const origins = visiblePanel().getByRole('group', { name: '允许连接的网址来源', exact: true });
    while (await origins.getByRole('button', { name: /^移除第/ }).count()) await origins.getByRole('button', { name: /^移除第/ }).first().click();
    await visiblePanel().getByRole('button', { name: '添加一项允许连接的网址来源', exact: true }).click();
    await visiblePanel().getByLabel('允许连接的网址来源 · 第 1 项').fill(`http://127.0.0.1:${fixture.port}`);
    const providerSaved = page.waitForResponse(response => response.url().includes('/providers/M01') && response.request().method() === 'PUT');
    await visiblePanel().getByRole('button', { name: '保存提供方配置', exact: true }).click();
    const response = await providerSaved;
    assert.equal(response.status(), 200, await response.text());
    const payload = response.request().postDataJSON();
    assert.equal(payload.config.subscription_required, false);
    assert.equal(payload.config.allow_private, true);
    assert.deepEqual(payload.config.allowed_origins, [`http://127.0.0.1:${fixture.port}`]);
    assert.equal(payload.config.price_per_call, '0');
    assert.equal(await visiblePanel().getByLabel(/JSON/).count(), 0);
    record('工具配置通过表单真实保存，开关、列表和计价类型保持正确');
    await page.route('**/providers/M01', async route => { if (route.request().method() === 'PUT') return route.fulfill({ status: 409, json: { detail: '测试：配置版本已变化，请刷新后重试。' } }); await route.continue(); });
    await visiblePanel().getByRole('button', { name: '保存提供方配置', exact: true }).click();
    await visiblePanel().getByText('ApiError: 测试：配置版本已变化，请刷新后重试。', { exact: true }).waitFor();
    await page.unroute('**/providers/M01');
    record('保存失败时保留表单并显示原因');
    await page.screenshot({ path: path.join(output, 'tools-desktop.png'), fullPage: true });

    await choose('费用与账单');
    await visiblePanel().getByText('导入计价依据', { exact: true }).click();
    await visiblePanel().getByRole('button', { name: '保存报价依据' }).waitFor();
    await visiblePanel().getByLabel('报价或账单来源网址').fill('https://fixture.example/pricing');
    await visiblePanel().getByLabel('每百万输入用量单价').fill('1.25');
    await visiblePanel().getByLabel('每百万输出用量单价').fill('2.50');
    const tariff = page.waitForResponse(response => response.url().includes('/tariffs/primary') && response.request().method() === 'POST');
    await visiblePanel().getByRole('button', { name: '保存报价依据' }).click();
    const rejectedTariff = await tariff;
    assert.equal(rejectedTariff.status(), 422);
    const submitted = rejectedTariff.request().postData();
    assert.ok(submitted.includes('"input_price":1.25') && submitted.includes('"output_price":2.5') && submitted.includes('"unit":"per_million_tokens"'));
    await visiblePanel().getByRole('alert').filter({ hasText: '请先保存该接口的密钥' }).waitFor();
    record('报价表单生成正确凭证，未配置密钥时明确提示');
    assert.equal(await visiblePanel().getByLabel(/JSON/).count(), 0);
    await choose('关于与诊断');
    await visiblePanel().getByRole('heading', { name: '本机环境' }).waitFor();
    assert.equal(await visiblePanel().getByLabel('新任务的执行方式').count(), 0);
    record('费用填写表单、设备诊断与写作偏好分离');

    for (const width of [1024, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      for (const category of ['写作与研究', '文档与绘图', '数据与协作', '外部工具', '费用与账单', '关于与诊断']) {
        await choose(category);
        const sizes = await page.evaluate(() => ({ width: document.documentElement.clientWidth, content: document.documentElement.scrollWidth }));
        assert.ok(sizes.content <= sizes.width + 1, `${category}在${width}px溢出：${JSON.stringify(sizes)}`);
      }
      await choose('写作与研究');
      await page.screenshot({ path: path.join(output, `settings-${width}.png`), fullPage: true });
    }
    record('1024、768、390像素布局无页面横向溢出');
    assert.deepEqual(errors, []);
    assert.equal(paid, 0);
    record('无浏览器脚本错误，未发起计费模型请求');
    fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify({ passed: true, checks, errors, paid }, null, 2));
  } catch (error) { await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true }); console.error((await visiblePanel().innerText()).slice(0, 5000)); throw error; } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
