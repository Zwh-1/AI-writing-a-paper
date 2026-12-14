const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root = path.resolve(__dirname, '..');
const origin = process.env.MATERIAL_TEST_ORIGIN || 'http://127.0.0.1:5184';
const output = path.join(root, '.runtime/material-folder-import');
const fixture = path.join(output, '资料文件夹');
const checks = [];
const check = message => { checks.push(message); console.log('PASS', message); };
const html = `<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><body class="workbench"><div id="root"></div><script type="module">
import '/@vite/client';
import React from '/node_modules/.vite/deps/react.js';
import ReactDOM from '/node_modules/.vite/deps/react-dom_client.js';
import '/src/styles.css';
import '/src/ui/workbench.css';
import '/src/workspace/workspace.css';
import '/src/materials/materialsWorkspace.css';
import RefreshRuntime from '/@react-refresh';
RefreshRuntime.injectIntoGlobalHook(window);
window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => type => type;
window.__vite_plugin_react_preamble_installed__ = true;
const { default: MaterialUploadDialog } = await import('/src/materials/MaterialUploadDialog.tsx');
window.closedCount = 0; window.refreshCount = 0;
const root = ReactDOM.createRoot(document.getElementById('root'));
window.mountDialog = () => root.render(React.createElement(MaterialUploadDialog, {
  key: crypto.randomUUID(), pid: 'folder-import-test',
  act: async work => { try { const result = await work(); window.refreshCount++; return result; } catch { return null; } },
  onClose: () => { window.closedCount++; root.render(React.createElement('p', null, '已关闭')); }
}));
window.mountDialog();
</script></body></html>`;
(async () => {
  fs.mkdirSync(path.join(fixture, '子目录'), { recursive: true });
  fs.writeFileSync(path.join(fixture, '学校规范.TXT'), '学校规范测试');
  fs.writeFileSync(path.join(fixture, '子目录', '学校规范.TXT'), '子目录内另一份规范');
  fs.writeFileSync(path.join(fixture, '子目录', '数据.csv'), 'value\n1\n2');
  fs.writeFileSync(path.join(fixture, '子目录', '空文档.md'), '');
  fs.writeFileSync(path.join(fixture, '安装程序.exe'), 'not a document');
  const browser = await chromium.launch({ headless: true, executablePath: path.join(root, '.runtime/browsers/chromium-1234/chrome-win64/chrome.exe') });
  const page = await browser.newPage({ viewport: { width: 1360, height: 1000 } });
  const errors = [], uploads = [];
  page.on('pageerror', error => { errors.push(error.message); console.error('PAGE', error.message); });
  page.on('console', message => { if (message.type() === 'error') console.error('CONSOLE', message.text()); });
  page.on('requestfailed', request => console.error('REQUEST', request.url(), request.failure()));
  let inFlight = 0, maxInFlight = 0, failCsv = true;
  await page.route('**/__material-import-test', route => route.fulfill({ contentType: 'text/html', body: html }));
  await page.route('**/api/v2/**', async route => {
    assert.equal(route.request().method(), 'POST');
    const body = route.request().postDataBuffer().toString('utf8');
    uploads.push(body); inFlight++; maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise(resolve => setTimeout(resolve, 80));
    const failure = failCsv && body.includes('数据.csv');
    if (failure) failCsv = false;
    inFlight--;
    await route.fulfill({ status: failure ? 500 : 200, json: failure ? { detail: '测试导入失败' } : { file: { id: String(uploads.length) }, task: { id: 'parse-test' } } });
  });
  try {
    await page.goto(origin + '/__material-import-test');
    const dialog = page.getByRole('dialog', { name: '添加项目资料' });
    await dialog.waitFor();
    assert.equal(await page.getByLabel('选择文件夹', { exact: true }).getAttribute('webkitdirectory'), '');
    assert.equal(await page.getByLabel('选择文件', { exact: true }).getAttribute('multiple'), '');
    await page.getByRole('button', { name: '选择文件夹', exact: true }).click();
    // Use the directory input to exercise the browser's actual recursive FileList.
    await page.getByLabel('选择文件夹', { exact: true }).setInputFiles(fixture);
    await page.getByText('已选择 5 个文件，可导入 3 个，将跳过 2 个。', { exact: true }).waitFor();
    await page.getByText('查看待导入文件（3）', { exact: true }).click();
    await page.getByText('资料文件夹/子目录/学校规范.TXT', { exact: true }).waitFor();
    await page.getByText('查看跳过原因（2）', { exact: true }).click();
    await page.getByText(/安装程序.exe：不支持的文件格式/).waitFor();
    await page.getByText(/空文档.md：文件为空/).waitFor();
    check('文件夹及子目录、同名文件、大小写后缀识别正确；空文件与不支持格式被跳过');
    await page.screenshot({ path: path.join(output, 'folder-selection.png') });
    await dialog.getByText('用途与使用权限', { exact: true }).click();
    await dialog.locator('select[name=role]').selectOption('research');
    await dialog.locator('select[name=egress]').selectOption('local_only');
    await page.getByRole('button', { name: '导入并解析（3）', exact: true }).click();
    await page.getByRole('button', { name: '重试失败文件（1）', exact: true }).waitFor();
    assert.equal(uploads.length, 3);
    assert.equal(maxInFlight, 1);
    assert(uploads.every(body => body.includes('name="role"\r\n\r\nresearch') && body.includes('name="egress"\r\n\r\nlocal_only') && body.includes('name="advanced_parsing"\r\n\r\nfalse')));
    assert(uploads.every(body => !body.includes('安装程序.exe') && !body.includes('空文档.md')));
    await page.getByText(/本次导入成功 2 个，失败 1 个，跳过 2 个/).waitFor();
    check('逐个上传，失败不阻断后续文件；每个文件均携带正确用途与权限');
    await page.screenshot({ path: path.join(output, 'partial-failure.png') });
    await page.getByRole('button', { name: '重试失败文件（1）', exact: true }).click();
    await page.getByText(/本次导入成功 1 个，失败 0 个，跳过 0 个/).waitFor();
    assert.equal(uploads.length, 4); assert(uploads[3].includes('数据.csv'));
    assert.equal(await page.evaluate(() => window.refreshCount), 2);
    check('重试仅上传失败项；批次结束刷新资料列表');
    await page.getByRole('button', { name: '完成', exact: true }).click();
    assert.equal(await page.evaluate(() => window.closedCount), 1);
    await page.evaluate(() => window.mountDialog());
    await page.getByLabel('选择文件', { exact: true }).setInputFiles([
      { name: '论文.PDF', mimeType: 'application/pdf', buffer: Buffer.from('pdf fixture') },
      { name: '记录.txt', mimeType: 'text/plain', buffer: Buffer.from('record') },
    ]);
    await page.getByLabel('原件识别方式').selectOption('true');
    await page.getByText('已选择 2 个文件，可导入 1 个，将跳过 1 个。', { exact: true }).waitFor();
    await page.getByLabel('原件识别方式').selectOption('false');
    await page.getByText('已选择 2 个文件，可导入 2 个。', { exact: true }).waitFor();
    await page.getByLabel('原件识别方式').selectOption('true');
    await page.getByRole('button', { name: '导入并解析', exact: true }).click();
    await page.getByText(/本次导入成功 1 个，失败 0 个，跳过 1 个/).waitFor();
    assert(uploads.at(-1).includes('name="advanced_parsing"\r\n\r\ntrue'));
    check('文件多选和高级解析格式筛选正确，切换标准解析可恢复文本文件');
    await page.evaluate(() => window.mountDialog());
    await page.getByLabel('选择文件', { exact: true }).setInputFiles({ name: '单份.txt', mimeType: 'text/plain', buffer: Buffer.from('one') });
    await page.getByRole('button', { name: '导入并解析', exact: true }).click();
    await page.getByText('已关闭', { exact: true }).waitFor();
    check('单文件导入成功后关闭，原有操作保持可用');
    await page.evaluate(() => window.mountDialog());
    await page.getByLabel('选择文件夹', { exact: true }).setInputFiles(fixture);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByText('查看待导入文件（3）', { exact: true }).click();
    assert(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth + 1));
    await page.screenshot({ path: path.join(output, 'folder-mobile.png'), fullPage: true });
    check('390px 窄屏弹窗无横向溢出');
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify({ passed: true, checks, uploads: uploads.length, errors, mocked_upload_api: true, real_project_writes: 0 }, null, 2));
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true });
    fs.writeFileSync(path.join(output, 'failure.txt'), await page.locator('body').innerText());
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });



