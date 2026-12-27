// A loopback-only trial with synthetic model responses. No keys or local history.
import { test } from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { fileURLToPath } from "node:url";

test("邀请码进入 V3，按预览提交演示材料，额度耗尽后仍可管理内存历史", async t => {
  const script = `
from agent.v3.demo import DemoClient
from trial_server import TrialServer
from model_profiles import Connection, Profile
connection = Connection(Profile("trial", "trial", "https://model.example/v1", "example"), "synthetic-test-only")
with TrialServer(0, connection, ["one"], 1, factory=lambda _: DemoClient()) as server:
    print(server.origin, flush=True)
    server.serve_forever()`;
  const service = spawn(process.env.PYTHON || (process.platform === "win32" ? "python" : "python3"),
    ["-B", "-c", script], {cwd:fileURLToPath(new URL("../", import.meta.url)), windowsHide:true,
      stdio:["ignore", "pipe", "inherit"]});
  let browser;
  t.after(async () => {
    await browser?.close();
    if (service.pid && service.exitCode === null && service.signalCode === null) {
      const done = once(service, "exit");
      service.kill();
      await done;
    }
  });
  const line = await Promise.race([once(service.stdout, "data"), once(service, "exit").then(() => null)]);
  const base = line?.[0].toString().trim();
  assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
  try { browser = await chromium.launch({channel:"chrome", headless:true}); }
  catch { browser = await chromium.launch({channel:"msedge", headless:true}); }
  const page = await browser.newPage({viewport:{width:320, height:700}, serviceWorkers:"block"});
  page.setDefaultTimeout(6000);
  const errors = [], starts = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== base) {
      errors.push("blocked external request");
      await route.abort();
      return;
    }
    if (url.pathname === "/api/start") starts.push(req.postDataJSON());
    await route.continue();
  });
  await page.goto(base);
  assert.equal(await page.evaluate(() => document.body.scrollWidth), 320);
  await page.fill("#invite-code", "one");
  await page.click("#invite-submit");
  await page.waitForSelector("#message:enabled");
  await page.waitForSelector("#trial-quota");
  assert.match(await page.innerText("#trial-quota"), /剩余 1 轮/);
  assert.equal(await page.evaluate(() => document.body.scrollWidth), 320);
  await page.setViewportSize({width:1280, height:800});
  for (const id of ["new-private", "settings", "engine", "storage", "save", "scope"])
    assert.equal(await page.isVisible("#" + id), false, id);
  assert.equal(await page.getAttribute("#upload", "accept"), ".txt,.md");
  assert.equal(await page.title(), "邀请试用 · 订阅有数");
  assert.match(await page.innerText("#helper"), /上传到试用服务器/);
  await page.click("#privacy");
  assert.match(await page.innerText("#detail"), /试用服务器内存/);
  await page.keyboard.press("Escape");
  await page.fill("#message", "连续使用八个月多少钱？");
  await page.setInputFiles("#upload", {name:"offer.md", mimeType:"text/markdown",
    buffer:Buffer.from("前3个月每月16元，之后按标准月费续费。本套餐仅收月费。")});
  await page.waitForSelector("#attachments button");
  await page.click("#send");
  const preview = page.locator("#preview");
  await preview.waitFor();
  assert.match(await preview.innerText(), /试用服务器内存/);
  assert.match(await preview.innerText(), /前3个月每月16元/);
  assert.equal(starts.length, 0);
  await page.check("#preview input[type=checkbox]");
  await page.click("#preview button.solid");
  const answer = page.locator("#turns .answer").filter({hasText:"48 元"});
  await answer.waitFor();
  assert.match(await page.innerText("#turns"), /试用服务器计算/);
  await page.click("#memory");
  const panel = page.locator("#v3-dialog");
  assert.match(await panel.innerText(), /试用服务器内存/);
  await panel.locator(".source-entry").filter({hasText:"E1"}).getByText("更正识别").click();
  assert.doesNotMatch(await panel.innerText(), /本机/);
  await panel.locator("[name=old]").fill("16");
  await panel.locator("[name=new]").fill("18");
  await panel.locator("[name=basis]").fill("模拟核对");
  await panel.getByText("核对更正").click();
  await page.waitForSelector("#confirm");
  assert.match(await page.innerText("#confirm"), /写入试用服务器内存/);
  await page.keyboard.press("Escape");
  assert.equal(starts.length, 1);
  assert.equal(starts[0].consent, true);
  assert.match(await page.innerText("#trial-quota"), /用完/);
  assert.equal(await page.isDisabled("#send"), true);
  await page.reload();
  await page.click("#sessions button");
  await answer.waitFor();
  await page.click("#end");
  assert.match(await page.innerText("#confirm"), /试用服务器内存/);
  await page.click("#confirm button.danger");
  await page.waitForSelector("#sessions p");
  await page.click("#trial-logout");
  await page.waitForSelector("#invite-code");
  assert.deepEqual(errors, []);
});
