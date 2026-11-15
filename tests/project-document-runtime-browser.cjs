// Run serve_project_document_runtime_fixture.py first; engines are synthetic.
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..'), output = path.join(root, '.runtime/project-document-runtime');
const fixture = JSON.parse(fs.readFileSync(path.join(output, 'fixture.json'), 'utf8'));
const session = JSON.parse(fs.readFileSync(path.join(output, `session-${fixture.port}.json`), 'utf8'));
const { chromium } = require(path.join(root, '.runtime/browser/node_modules/playwright'));

(async () => {
  const candidates = fs.readdirSync(path.join(root, '.runtime/browsers')).filter(name => name.startsWith('chromium')).flatMap(name => ['chrome-win64/chrome.exe', 'chrome-headless-shell-win64/chrome-headless-shell.exe'].map(tail => path.join(root, '.runtime/browsers', name, tail)));
  const browser = await chromium.launch({ headless: true, executablePath: candidates.find(file => fs.existsSync(file)) });
  const page = await browser.newPage({ viewport: { width: 1480, height: 1050 }, locale: 'zh-CN' });
  page.setDefaultTimeout(25000);
  const origin = `http://127.0.0.1:${fixture.port}`, checks = [], errors = [], executions = [];
  const check = text => { checks.push(text); console.log(text); };
  const go = async title => {
    await page.getByRole('button', { name: title === '写作工作台' ? '提纲与写作' : '文献资料与规则', exact: true }).click();
    await page.getByRole('button', { name: new RegExp('^' + title) }).first().click();
  };
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname.endsWith('/execution')) executions.push(request.postDataJSON());
  });
  await page.addInitScript(f => {
    localStorage.setItem('paper_project', f.pid);
    localStorage.setItem('paper_section', f.sid);
  }, fixture);
  try {
    await page.goto(`${origin}/#token=${session.bootstrap_token}`, { waitUntil: 'networkidle' });
    await go('资料中心');
    await page.getByRole('button', { name: '添加资料', exact: true }).first().click();
    const upload = page.getByRole('dialog', { name: '添加项目资料', exact: true });
    await upload.getByLabel('原件识别方式').selectOption('true');
    assert.equal(await upload.getByLabel('原件识别方式').inputValue(), 'true');
    await upload.getByRole('button', { name: '取消', exact: true }).click();
    check('导入资料可选择已配置的高级解析服务');

    await page.getByRole('tab', { name: '原文核对', exact: true }).click();
    await page.getByText('高级解析与流程采用', { exact: true }).click();
    let panel = page.getByRole('region', { name: '项目高级文档解析', exact: true });
    await panel.getByLabel('项目高级解析文件').selectOption(fixture.files.research);
    await panel.getByRole('button', { name: '使用高级解析识别', exact: true }).click();
    await panel.getByText('Zirconium 研究采用十二个样本，结论仅适用于实验室条件。', { exact: true }).waitFor();
    await panel.getByRole('button', { name: '采用并用于项目流程', exact: true }).click();
    await panel.getByRole('button', { name: '已用于项目流程', exact: true }).waitFor();
    const view = await (await page.request.get(`${origin}/api/v1/projects/${fixture.pid}/studio/reader/${fixture.files.research}`)).json();
    assert(view.units.some(unit => unit.text.includes('十二个样本')));
    await page.screenshot({ path: path.join(output, 'materials-adopted.png') });
    check('资料原文核对中真实提交、预览、采用，阅读流程读取采用后的内容');

    await page.getByRole('tab', { name: '资料库', exact: true }).click();
    await page.getByRole('button', { name: 'Research.pdf', exact: true }).first().click();
    const summary = page.getByTestId('material-summary');
    await summary.getByText('高级解析与流程采用', { exact: true }).click();
    await summary.getByRole('button', { name: '预览与采用解析', exact: true }).click();
    await summary.getByRole('button', { name: '已用于项目流程', exact: true }).waitFor();
    await page.getByRole('button', { name: '关闭资料查看', exact: true }).click();
    check('文献归纳面板可查看和采用同一解析版本');

    await go('论文规则');
    await page.getByRole('tab', { name: '整理与审核', exact: true }).click();
    await page.getByText('高级解析与流程采用', { exact: true }).click();
    panel = page.getByRole('region', { name: '项目高级文档解析', exact: true });
    await panel.getByLabel('项目高级解析文件').selectOption(fixture.files.rules);
    assert.equal(await panel.getByLabel('项目高级解析文件').locator('option').count(), 2);
    await panel.getByRole('button', { name: '使用高级解析识别', exact: true }).click();
    await panel.getByText('参考文献必须不少于二十篇。', { exact: true }).waitFor();
    await panel.getByRole('button', { name: '采用并用于项目流程', exact: true }).click();
    await panel.getByRole('button', { name: '已用于项目流程', exact: true }).waitFor();
    await page.screenshot({ path: path.join(output, 'rules-adopted.png') });
    check('规则整理入口仅选择规则材料，并将高级识别结果用于该项目');

    await go('写作工作台');
    await page.getByRole('button', { name: '论文图表', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '论文图表', exact: true });
    await dialog.getByText('Python 数据分析与论文绘图', { exact: true }).click();
    const python = dialog.getByRole('region', { name: '论文 Python 绘图', exact: true });
    await python.getByText(/选择执行输入产物/).click();
    await python.getByRole('checkbox', { name: '原始资料 · measurements.csv', exact: true }).check();
    const code = 'import json, pandas as pd\nimport matplotlib.pyplot as plt\nwith open("/input/products.json", encoding="utf-8") as f:\n    product = json.load(f)["products"][0]\ndata = pd.read_csv("/input/" + product["filename"])\ndata.plot.bar(y="value")\nprint(data["value"].mean())\nplt.show()';
    await python.getByLabel('论文 Python 绘图代码').fill(code);
    await python.getByRole('button', { name: '执行分析并生成论文图片', exact: true }).click();
    await python.getByText('所选 CSV：2 条观测，均值 3（合成引擎验收）', { exact: true }).waitFor();
    await python.getByAltText('project-analysis.png').waitFor();
    await page.waitForFunction(() => { const image = document.querySelector('img[alt="project-analysis.png"]'); return image?.complete && image.naturalWidth > 0; });
    assert.equal(executions.length, 1);
    assert.equal(executions[0].section_id, fixture.sid);
    assert.equal(executions[0].product_refs[0].id, fixture.files.data);
    await python.getByLabel('Python 图片图题').fill('项目真实观测数据分析');
    await page.screenshot({ path: path.join(output, 'python-result.png') });

    let failSave = true;
    await page.route(`**/api/v2/sections/${fixture.sid}/content`, async route => {
      if (route.request().method() === 'PUT' && failSave) {
        failSave = false;
        return route.fulfill({ status: 409, json: { detail: '合成保存冲突，请重试' } });
      }
      return route.continue();
    });
    const insert = python.getByRole('button', { name: '将 Python 图片插入当前章节', exact: true });
    await insert.click();
    await python.getByRole('alert').filter({ hasText: '正文插入未完成' }).waitFor();
    assert.equal(await page.locator('.paper-editor figure').count(), 1);
    await insert.click();
    await python.getByText('Python 图片已插入当前章节。', { exact: true }).waitFor();
    assert.equal(await page.locator('.paper-editor figure').count(), 1);
    check('Python 使用选定项目 CSV 生成图片；保存冲突重试不会重复插图');
    await page.setViewportSize({ width: 390, height: 900 });
    assert(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth + 1));
    await page.screenshot({ path: path.join(output, 'python-mobile.png') });
    await page.setViewportSize({ width: 1480, height: 1050 });
    await dialog.getByRole('button', { name: '关闭窗口', exact: true }).click();
    await page.reload({ waitUntil: 'networkidle' });
    await go('写作工作台');
    await page.locator('.paper-editor figure').waitFor();
    assert.equal(await page.locator('.paper-editor figure').count(), 1);
    await page.waitForFunction(() => { const image = document.querySelector('.paper-editor figure img'); return image?.complete && image.naturalWidth > 0; });
    await page.screenshot({ path: path.join(output, 'python-in-paper.png') });
    check('插图刷新后保留、图片实际加载，窄屏无横向溢出');
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'browser-report.json'), JSON.stringify({ passed: true, checks, errors, synthetic_engines: true, paid_model_calls: 0 }, null, 2));
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true });
    fs.writeFileSync(path.join(output, 'failure.txt'), (await page.locator('body').innerText()).slice(-12000));
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
