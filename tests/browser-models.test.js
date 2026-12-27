// Loopback UI test. Only synthetic profiles are configured. No model or search requests.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, realpath, rm } from "node:fs/promises";
import { join, dirname, basename } from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";

let service, browser, base, folder, tmp;
before(async()=>{
  tmp = await realpath(tmpdir());
  folder = await mkdtemp(join(tmp,"subscription-model-ui-"));
  const env = {...process.env, PYTHONIOENCODING:"utf-8"};
  delete env.OPENAI_API_KEY;
  delete env.SUBSCRIPTION_MODEL_DEEPSEEK;
  delete env.SUBSCRIPTION_MODEL_PARATERA;
  service = spawn(env.PYTHON || (process.platform === "win32" ? "python":"python3"),
    ["-B","app.py","--v3","--port","0","--data-dir",folder],
    {env, cwd:fileURLToPath(new URL("../",import.meta.url)),windowsHide:true,stdio:["ignore","pipe","inherit"]});
  const line = await Promise.race([once(service.stdout,"data"),once(service,"exit").then(()=>null)]);
  base = line?.[0].toString().match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
  assert.ok(base,"本机服务未启动");
  try { browser = await chromium.launch({channel:"chrome",headless:true}); }
  catch { browser = await chromium.launch({channel:"msedge",headless:true}); }
});
after(async()=>{
  await browser?.close();
  if (service?.pid && service.exitCode===null && service.signalCode===null) {
    const done = once(service,"exit");
    service.kill();
    await done;
  }
  if (folder && dirname(await realpath(folder)) === tmp && basename(folder).startsWith("subscription-model-ui-"))
    await rm(folder,{recursive:true,force:true,maxRetries:3});
});

test("custom model selection, search preview and return to built-in", async t=>{
  const page = await browser.newPage({viewport:{width:1200,height:800}, serviceWorkers:"block"});
  page.setDefaultTimeout(6000);
  t.after(()=>page.close());
  const errors = [];
  page.on("pageerror",e=>errors.push(e.message));
  await page.route("**/*", async route=>{
    const url=new URL(route.request().url());
    if (url.origin!==base || url.pathname==="/api/start") {
      errors.push("unexpected request to "+url.pathname);
      return route.abort();
    }
    if (url.pathname==="/api/models/discover") return route.fulfill({json:{models:["fixture-model"]}});
    if (url.pathname==="/api/models/test") return route.fulfill({json:{checks:["结构化输出"],elapsed_ms:10}});
    return route.continue();
  });
  await page.goto(base);
  await page.click("#settings");
  await page.click("#open-model-settings");
  const form = page.locator("#model-form");
  await form.locator("[name=protocol]").selectOption("chat");
  await form.locator("[name=label]").fill("本地测试");
  await form.locator("[name=base_url]").fill("http://127.0.0.1:11434/v1");
  await form.locator("[name=auth]").selectOption("none");
  await page.click("#discover-models");
  await page.waitForFunction(()=>document.querySelector("#model-form [name=model]").value==="fixture-model");
  await page.click("#test-model");
  await page.locator("#model-status").getByText(/测试通过/).waitFor();
  await page.click("#save-model");
  await page.waitForSelector("#model-settings",{state:"hidden"});
  const id = await page.inputValue("#chat-model");
  assert.ok(id);
  assert.match(await page.innerText("#engine"),/本地测试/);
  await page.reload();
  await page.waitForSelector("#chat-model:enabled");
  assert.equal(await page.inputValue("#chat-model"),id);
  await page.fill("#message","帮我查一下 B 站大会员的取消和退款条件");
  const preview = page.waitForResponse(base+"/api/preview");
  await page.click("#send");
  const data = await (await preview).json();
  assert.equal(data.profile_id,id);
  assert.equal(data.review_recipient,"http://127.0.0.1:11434/v1/chat/completions");
  assert.equal(data.scope.auto,true);
  assert.equal(data.scope.web,true);
  assert.match(await page.innerText("#preview"),/fixture-model/);
  assert.match(await page.innerText("#preview"),/发给搜索服务/);
  assert.match(await page.innerText("#preview"),/Exa 请求它返回的同一公开网址的正文副本/);
  await page.locator("#preview").getByText("返回修改").click();
  await page.setViewportSize({width:375,height:760});
  assert.ok(await page.locator("#composer").evaluate(e=>e.scrollWidth<=e.clientWidth));
  await page.selectOption("#chat-model","manage");
  await page.waitForSelector("#model-settings[open]");
  assert.ok(await page.locator("#model-settings").evaluate(e=>e.scrollWidth<=e.clientWidth));
  page.once("dialog",d=>d.accept());
  await page.click("#remove-model");
  await page.waitForFunction(()=>document.querySelector("#chat-model").value==="");
  await page.click("#close-model-settings");
  assert.match(await page.innerText("#engine"),/本机演练/);
  assert.deepEqual(errors,[]);
});
