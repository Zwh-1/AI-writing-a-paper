// Fixed browser adapter: no caller JavaScript, isolated cookies and pinned HTTP.
const fs = require('fs'), path = require('path'), dns = require('dns').promises, net = require('net');
const http = require('http'), https = require('https');
const root = path.resolve(__dirname, '..');
const { chromium } = require(path.join(root, '.runtime/browser/node_modules/playwright'));
async function readRequest() {
  let data = '';
  for await (const chunk of process.stdin) { data += chunk; if (data.length > 2000000) throw Error('request limit'); }
  return JSON.parse(data);
}
async function pinned(request, config) {
  const url = new URL(request.url());
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || !config.allowed_origins.includes(url.origin) || !['GET', 'HEAD'].includes(request.method())) throw Error('target denied');
  const addresses = await dns.lookup(url.hostname.replace(/^\[|\]$/g, ''), { all: true });
  for (const { address } of addresses) {
    const blocked = new net.BlockList();
    const family = net.isIP(address) === 6 ? 'ipv6' : 'ipv4';
    const ranges = family === 'ipv4' ? [['0.0.0.0', 8], ['169.254.0.0', 16], ['224.0.0.0', 4], ['240.0.0.0', 4]] : [['::', 96], ['::ffff:0:0', 96], ['fe80::', 10], ['ff00::', 8]];
    for (const [network, prefix] of ranges) blocked.addSubnet(network, prefix, family);
    const local = /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|192\.0\.|198\.(1[89]|51)\.|203\.0\.113\.|::1$|f[cd]|2001:db8:)/i.test(address);
    if ((blocked.check(address, family) && address !== '::1') || (local && !config.allow_private) || (url.protocol === 'http:' && !/^(127\.|::1$)/.test(address))) throw Error('address denied');
  }
  const ip = addresses[0];
  return await new Promise((resolve, reject) => {
    const transport = url.protocol === 'https:' ? https : http;
    const call = transport.request(url, { method: request.method(), lookup: (_, options, callback) => options.all ? callback(null, [ip]) : callback(null, ip.address, ip.family), headers: { 'User-Agent': 'Yantai-free-browser/1' }, timeout: 15000 }, response => {
      let size = 0; const chunks = [];
      response.on('data', chunk => { size += chunk.length; if (size > 5 * 1024 * 1024) { call.destroy(Error('body limit')); return; } chunks.push(chunk); });
      response.on('end', () => resolve({ status: response.statusCode, headers: { 'content-type': response.headers['content-type'] || 'application/octet-stream' }, body: Buffer.concat(chunks) }));
      response.on('error', reject);
    });
    call.on('timeout', () => call.destroy(Error('timeout'))); call.on('error', reject); call.end();
  });
}
(async () => {
  const config = await readRequest();
  const folders = fs.readdirSync(path.join(root, '.runtime/browsers'));
  const folder = folders.find(n => n.startsWith('chromium_headless_shell-'));
  const executablePath = path.join(root, '.runtime/browsers', folder, 'chrome-headless-shell-win64/chrome-headless-shell.exe');
  const browser = await chromium.launch({ executablePath, headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block', acceptDownloads: false });
    let count = 0;
    await context.route('**/*', async route => {
      try { if (++count > 100) throw Error('request limit'); await route.fulfill(await pinned(route.request(), config)); }
      catch (error) { if (process.env.PAPER_MCP_DEBUG === '1') process.stderr.write(String(error.stack) + '\n'); await route.abort(); }
    });
    const page = await context.newPage(), steps = [], checks = [];
    if (config.html) await page.setContent(config.html, { waitUntil: 'domcontentloaded', timeout: 15000 });
    else await page.goto(config.url, { waitUntil: 'domcontentloaded', timeout: 20000 });
    for (const action of (config.actions || []).slice(0, 20)) {
      const target = page.locator(action.selector).first();
      if (action.type === 'click') await target.click({ timeout: 3000 });
      else if (action.type === 'fill') await target.fill(String(action.value), { timeout: 3000 });
      else throw Error('action denied');
      steps.push({ type: action.type, selector: action.selector, completed: true });
    }
    for (const check of (config.checks || []).slice(0, 40)) {
      let passed;
      if (check.kind === 'text') passed = (await page.locator('body').innerText()).includes(check.text);
      else if (check.kind === 'visible') passed = await page.locator(check.selector).first().isVisible();
      else if (check.kind === 'title') passed = (await page.title()).includes(check.text);
      else throw Error('check denied');
      checks.push({ ...check, passed });
    }
    checks.push({ kind: 'nonempty_document', passed: (await page.locator('body').innerText()).trim().length > 0 });
    const screenshot = (await page.screenshot({ type: 'png' })).toString('base64');
    const html = config.include_html ? await page.content() : undefined;
    if (html && Buffer.byteLength(html) > 2000000) throw Error('DOM size limit');
    process.stdout.write(JSON.stringify({ steps, checks, screenshot, html, captured_at: new Date().toISOString() }));
  } finally { await browser.close(); }
})().catch(error => { process.stderr.write(process.env.PAPER_MCP_DEBUG === '1' ? String(error.stack) + '\n' : 'Free browser scenario failed\n'); process.exitCode = 1; });
