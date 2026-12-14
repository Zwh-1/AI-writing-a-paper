const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const assert = require("node:assert/strict"),
  path = require("node:path");
const f = require(process.env.MANUSCRIPT_TEST_FIXTURE);
(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.CHROMIUM_PATH || undefined,
  });
  let page;
  try {
    const c = await browser.newContext({
      viewport: { width: 1440, height: 960 },
    });
    const r = await c.request.post(f.origin + "/api/v1/session", {
      data: { token: f.token },
    });
    assert.equal(r.status(), 200);
    async function open() {
      const p = await c.newPage();
      page = p;
      p.setDefaultTimeout(35000);
      p.on("pageerror", (e) => console.log("pageerror", e.message));
      p.on("response", (r) => {
        if (r.status() >= 400)
          console.log(r.status(), new URL(r.url()).pathname);
      });
      await p.addInitScript(
        ({ pid, sid }) => {
          localStorage.setItem("paper_project", pid);
          localStorage.setItem("paper_section", sid);
        },
        { pid: f.pid, sid: f.sid },
      );
      await p.goto(f.origin);
      await p.getByText("进入正文编辑", { exact: true }).click();
      await p.getByText("Markdown 编辑", { exact: true }).click();
      const t = p.getByLabel("Markdown 正文源码");
      await p.waitForFunction(
        () =>
          document.querySelector('textarea[aria-label="Markdown 正文源码"]')
            ?.value.length > 0,
      );
      return [p, t];
    }
    const [a, x] = await open();
    const [b, y] = await open();
    const text = await x.inputValue();
    await x.fill(text + "\n\n公式 $x^2$ 。\n\n```ts\nconst a = 1\n```");
    await a.locator(".ms-panel .katex").first().waitFor();
    assert.match(await a.locator(".ms-panel pre code").innerText(), /const a/);
    console.log("preview formula and code OK");
    let stamp = Date.now().toString().slice(-5);
    await x.fill(text.replace("本章", "本章" + stamp));
    await y.fill(text.replace("独立段落", "独立段落" + stamp));
    const saved = a.waitForResponse(
      (r) =>
        new URL(r.url()).pathname.endsWith("/markdown") &&
        r.request().method() === "PUT",
    );
    await a.getByText("保存 Markdown", { exact: true }).click();
    assert.equal((await saved).status(), 200);
    await b.getByText("保存 Markdown", { exact: true }).click();
    await b
      .getByText("当前修订已变化。对照三份内容后再合并。", { exact: true })
      .waitFor();
    await b.getByText("合并不同段落的修改", { exact: true }).click();
    assert.equal((await y.inputValue()).split(stamp).length, 3);
    await b.getByText("保存 Markdown", { exact: true }).click();
    await b.getByText("确认本章版本", { exact: true }).click();
    await b.waitForFunction(() =>
      /最近确认 [a-f0-9]{8}/.test(document.body.innerText),
    );
    await b.screenshot({ path: ".runtime/08-edit.png" });
    console.log("merged and approved");
    await b.setViewportSize({ width: 390, height: 840 });
    await b.waitForTimeout(400);
    assert.equal(
      await b.evaluate(() => document.documentElement.scrollWidth),
      390,
    );
    console.log("mobile width OK");
    await b.setViewportSize({ width: 1440, height: 960 });
    await b.getByText("返回富文本", { exact: true }).click();
    await b
      .getByRole("navigation")
      .getByRole("button", { name: /排版与导出|导出交付|^导出$|排版导出/ })
      .first()
      .click();
    await b.getByText("导出记录与多格式", { exact: true }).click();
    await b.getByText("本次导出版本").waitFor();
    await b.getByLabel("导出格式", { exact: true }).selectOption("markdown");
    await b.getByText("生成导出文件", { exact: true }).click();
    await b
      .locator("a")
      .filter({ hasText: "document.md" })
      .first()
      .waitFor({ timeout: 60000 });
    const href = await b
      .locator("a")
      .filter({ hasText: "document.md" })
      .first()
      .getAttribute("href");
    const data = await c.request.get(new URL(href, f.origin).href);
    assert.equal(data.status(), 200);
    assert.equal((await data.text()).split(stamp).length, 3);
    console.log("Markdown export and download OK");
    await b.screenshot({ path: ".runtime/08-export.png" });
  } catch (e) {
    if (page)
      console.log((await page.locator("body").innerText()).slice(-1050));
    console.error(e.message);
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
