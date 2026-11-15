// Run serve_settings_fixture.py first. All parsing/execution transports are synthetic.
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
  const origin = `http://127.0.0.1:${fixture.port}`;
  const checks = [], errors = [], saves = [];
  let parseReady = false, engineReady = false, parseSubmissions = 0, installs = 0, executions = 0, taskReads = 0, paid = 0;
  const files = [{ id: 'synthetic-pdf', name: '文献.pdf', extension: '.pdf', active: 1, status: 'ready' }, { id: 'synthetic-txt', name: '笔记.txt', extension: '.txt', active: 1, status: 'ready' }];
  let records = [{ id: 'synthetic-result', revision: 1, data: { provider: 'surya-local', status: 'completed', pages: 2, blocks: 3 } }];
  const queued = id => ({ resource_type: 'task', id, project_id: fixture.pid, kind: 'studio', status: 'queued', progress: 0 });
  const check = message => { checks.push(message); console.log(message); };
  const panel = () => page.locator('.preferences-section:visible');
  const chooseDocuments = async () => {
    await page.getByRole('button', { name: '设置', exact: true }).click();
    await page.getByRole('navigation', { name: '设置分类' }).getByRole('button', { name: /^文档与绘图/ }).click();
    await panel().getByLabel('高级解析服务地址').waitFor();
    await panel().getByRole('button', { name: '检查解析连接', exact: true }).waitFor({ state: 'visible' });
  };
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (/probe-generation|probe-image|writing-tasks|\/gpt-fallback\/probe/.test(request.url())) paid++;
    if (request.method() === 'PUT' && /\/parsing\/providers$|\/execution$/.test(new URL(request.url()).pathname)) saves.push(request.postDataJSON());
  });
  await page.route('**/api/v2/**', async route => {
    const request = route.request(), url = new URL(request.url()), method = request.method(), p = url.pathname;
    if (method === 'GET' && p.endsWith('/files')) return route.fulfill({ json: files });
    if (method === 'GET' && p.endsWith('/research-records') && url.searchParams.get('kind') === 'parse_result') return route.fulfill({ json: records });
    if (p.endsWith('/parsing/providers/health')) return route.fulfill({ json: { provider: 'surya-local', ready: parseReady, message: parseReady ? '解析服务已就绪。' : '无法连接解析服务，请先启动 Surya 服务。' } });
    if (p.endsWith('/execution/health')) return route.fulfill({ json: { provider: engineReady ? 'remote-http' : 'local-container', ready: engineReady, docker_engine: engineReady, image_ready: engineReady, message: engineReady ? '远端绘图环境已就绪。' : 'Docker 引擎未启动，请打开 Docker Desktop。' } });
    if (method === 'POST' && p.endsWith('/parsing/providers/synthetic-pdf')) {
      parseSubmissions++;
      records = [{ id: 'new-result', revision: 1, data: { provider: 'surya-local', status: 'completed', pages: 4, blocks: 8 } }];
      return route.fulfill({ json: queued('synthetic-parse-task') });
    }
    if (method === 'POST' && p.endsWith('/execution/install')) { installs++; return route.fulfill({ json: queued('synthetic-install-task') }); }
    if (method === 'POST' && p.endsWith('/execution')) { executions++; return route.fulfill({ json: queued('synthetic-execution-task') }); }
    if (method === 'GET' && p.endsWith('/tasks/synthetic-parse-task')) return route.fulfill({ json: { ...queued('synthetic-parse-task'), status: 'succeeded', progress: 100, result: records[0] } });
    if (method === 'GET' && p.endsWith('/tasks/synthetic-execution-task')) {
      taskReads++;
      return route.fulfill({ json: { ...queued('synthetic-execution-task'), status: taskReads < 3 ? 'running' : 'succeeded', progress: taskReads < 3 ? 30 : 100, result: { exit_code: 0, stdout: '后台绘图结果已恢复', stderr: '', artifacts: [{ artifact_id: 'plot', name: 'plot.png', preview_url: `/projects/${fixture.pid}/studio/assets/plot` }] } } });
    }
    if (p.endsWith('/asset-library/plot')) return route.fulfill({ contentType: 'image/png', body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII=', 'base64') });
    return route.continue();
  });
  try {
    await page.goto(`${origin}/#token=${session.bootstrap_token}`, { waitUntil: 'networkidle' });
    await chooseDocuments();
    await panel().getByText('2 页 · 3 个结构块', { exact: true }).waitFor();
    check('首次打开同时加载设置与已有解析结果');
    await panel().getByLabel('待解析文献').selectOption('synthetic-txt');
    assert.equal(await panel().getByRole('button', { name: '提交高级解析', exact: true }).isDisabled(), true);
    await panel().getByText(/所选文件不支持高级解析/).waitFor();
    await panel().getByLabel('待解析文献').selectOption('synthetic-pdf');
    await panel().getByLabel('高级解析服务地址').fill('http://127.0.0.1:8971');
    await panel().getByRole('button', { name: '检查解析连接', exact: true }).click();
    await panel().getByText('无法连接解析服务，请先启动 Surya 服务。', { exact: true }).waitFor();
    assert.equal(saves.at(-1).providers['surya-local'].url, 'http://127.0.0.1:8971');
    await panel().getByRole('button', { name: '提交高级解析', exact: true }).click();
    await panel().getByRole('alert').filter({ hasText: '无法连接解析服务' }).waitFor();
    assert.equal(parseSubmissions, 0);
    check('检查使用最新解析地址，未就绪时显示原因且不提交任务');
    parseReady = true;
    await panel().getByRole('button', { name: '提交高级解析', exact: true }).click();
    await panel().getByText('4 页 · 8 个结构块', { exact: true }).waitFor();
    assert.equal(parseSubmissions, 1);
    check('解析任务完成后自动显示结果');
    await panel().getByLabel('Python 运行引擎').selectOption('local-container');
    await panel().getByRole('button', { name: '准备隔离绘图镜像', exact: true }).click();
    await panel().getByRole('alert').filter({ hasText: 'Docker 引擎未启动' }).waitFor();
    assert.equal(installs, 0);
    check('Docker 未启动时给出明确提示，不排入无效构建任务');
    await panel().getByLabel('Python 运行引擎').selectOption('remote-http');
    assert.equal(await panel().getByRole('button', { name: '准备隔离绘图镜像', exact: true }).count(), 0);
    await panel().getByLabel('Python 远端执行地址').fill('http://127.0.0.1:8972');
    engineReady = true;
    await panel().getByText('测试 Python 绘图环境', { exact: true }).click();
    await panel().getByLabel('研究助手 Python 代码').fill('print("synthetic")');
    const submitted = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname.endsWith('/execution'));
    await panel().getByRole('button', { name: '运行并收集图片', exact: true }).click();
    await submitted;
    assert.equal(saves.at(-1).provider, 'remote-http');
    assert.equal(saves.at(-1).url, 'http://127.0.0.1:8972');
    await page.reload({ waitUntil: 'networkidle' });
    await chooseDocuments();
    await panel().getByText('后台绘图结果已恢复', { exact: true }).waitFor();
    await panel().getByAltText('plot.png').waitFor();
    await page.waitForFunction(() => {
      const image = document.querySelector('img[alt="plot.png"]');
      return image?.complete && image.naturalWidth > 0;
    });
    assert.equal(executions, 1);
    check('直接运行自动保存远端配置，刷新后恢复任务并显示输出与图片，无重复执行');
    await page.screenshot({ path: path.join(output, 'document-runtime-desktop.png'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 900 });
    const size = await page.evaluate(() => ({ width: document.documentElement.clientWidth, content: document.documentElement.scrollWidth }));
    assert.ok(size.content <= size.width + 1, JSON.stringify(size));
    await page.screenshot({ path: path.join(output, 'document-runtime-mobile.png'), fullPage: true });
    assert.deepEqual(errors, []);
    assert.equal(paid, 0);
    check('窄屏无横向溢出，无脚本错误或计费模型请求');
    fs.writeFileSync(path.join(output, 'document-runtime-report.json'), JSON.stringify({ passed: true, checks, errors, paid }, null, 2));
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'document-runtime-failure.png'), fullPage: true });
    console.error((await page.locator('body').innerText()).slice(-4500));
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
