const fs = require("node:fs"),
  path = require("node:path"),
  assert = require("node:assert/strict");
const root = process.cwd(),
  [port, pid] = process.argv.slice(2);
const origin = `http://127.0.0.1:${port}`;
const { chromium } = require(
  path.join(root, ".runtime/browser/node_modules/playwright"),
);
(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: path.join(
      root,
      ".runtime/browsers/chromium-1234/chrome-win64/chrome.exe",
    ),
  });
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 980 },
    locale: "zh-CN",
  });
  const page = await ctx.newPage(),
    errors = [];
  try {
    const token = JSON.parse(
      fs.readFileSync(
        path.join(process.env.PAPER_SESSION_DIR, `session-${port}.json`),
        "utf8",
      ),
    ).bootstrap_token;
    assert.equal(
      (
        await ctx.request.post(origin + "/api/v1/session", { data: { token } })
      ).status(),
      200,
    );
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("response", (r) => {
      if (r.status() >= 400) errors.push([r.status(), r.url()]);
    });
    page.setDefaultTimeout(9000);
    await page.addInitScript(
      (id) => localStorage.setItem("paper_project", id),
      pid,
    );
    await page.goto(origin);
    const click = (name) =>
      page.getByText(name, { exact: true }).first().click();
    await click("文献与知识");
    await click("文献库");
    await click("全文预处理");
    const panel = page.locator(".lit-desk");
    const button = (name) =>
      panel.getByRole("button", { name, exact: true }).click();
    await button("启用文献预处理");
    await button("建立候选");
    await panel.getByLabel("复核人", { exact: true }).fill("验收");
    await panel.getByLabel("处理原因").fill("对照样本");
    await panel.getByLabel("原文转录").fill("验证蓝鲸关键词");
    await button("保存转录");
    await panel.getByText(/已保存到新候选/).waitFor();
    await button("版本与引用");
    await panel.getByLabel(/我已查看质量提示/).check();
    await button("发布阅读版");
    await panel.getByText(/正式版本已切换/).waitFor();
    await click("检索已发布全文");
    await panel.getByLabel("关键词", { exact: true }).fill("蓝鲸");
    await button("检索");
    await panel.getByText(/找到 [1-9].*条定位结果/).waitFor();
    await panel.locator(".lit-hit").first().click();
    await panel
      .locator(".lit-block[aria-pressed=true]")
      .filter({ hasText: "验证蓝鲸关键词" })
      .waitFor();
    await button("Markdown 全文");
    await panel.locator("pre").filter({ hasText: "<!-- source:" }).waitFor();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      button("导出阅读包"),
    ]);
    assert.equal(
      fs
        .readFileSync(await download.path())
        .subarray(0, 2)
        .toString(),
      "PK",
    );
    await button("原文对照");
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(300);
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth + 1,
        ),
      );
    }
    assert.deepEqual(errors, []);
    console.log("PASS: publish, search, download, desktop, mobile");
  } catch (e) {
    console.error(
      errors,
      (await page.locator("body").innerText()).slice(-1600),
    );
    throw e;
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
