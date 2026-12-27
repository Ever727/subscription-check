// Offline V3 integration. Only the loopback rehearsal server receives the synthetic fixtures.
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
  folder = await mkdtemp(join(tmp,"subscription-v3-ui-"));
  const env = {...process.env, PYTHONIOENCODING:"utf-8"};
  delete env.SUBSCRIPTION_MODEL_DEEPSEEK;
  delete env.SUBSCRIPTION_MODEL_PARATERA;
  service = spawn(env.PYTHON || (process.platform === "win32" ? "python":"python3"),
    ["-B","app.py","--v3","--demo","--port","0","--data-dir",folder],
    {env, cwd:fileURLToPath(new URL("../",import.meta.url)),windowsHide:true,stdio:["ignore","pipe","inherit"]});
  const line = await Promise.race([once(service.stdout,"data"),once(service,"exit").then(()=>null)]);
  base = line?.[0].toString().match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
  assert.ok(base,"演练服务未启动");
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
  if (folder && dirname(await realpath(folder)) === tmp && basename(folder).startsWith("subscription-v3-ui-"))
    await rm(folder,{recursive:true,force:true,maxRetries:3});
});

async function open(t,width=1280) {
  const page=await browser.newPage({viewport:{width,height:800},serviceWorkers:"block"});
  page.setDefaultTimeout(5000);
  const errors=[], requests=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.route("**/*",async route=>{
    const req=route.request(), url=new URL(req.url());
    if (url.origin!==base) {
      errors.push("blocked external request");
      await route.abort(); return;
    }
    if (url.pathname.startsWith("/api/")) requests.push({path:url.pathname.slice(5),data:req.postDataJSON()});
    await route.continue();
  });
  t.after(async()=>{
    if (await page.isVisible("#error")) errors.push(await page.innerText("#error"));
    await page.close();
    assert.deepEqual(errors,[]);
  });
  await page.goto(base);
  await page.locator("#engine:enabled").waitFor();
  assert.match(await page.innerText("#engine"),/V3 · 本机演练/);
  return {page, log:path=>requests.filter(r=>r.path===path).map(r=>r.data)};
}

async function approve(page,expected) {
  const button=page.locator("#preview button.solid");
  assert.ok(await button.isDisabled());
  await page.check("#preview input[type=checkbox]");
  await button.click();
  await page.locator("#turns .answer").filter({hasText:expected}).waitFor();
  assert.doesNotMatch(await page.innerText("#turns"),/undefined|\[object Object\]|\{\{calc/);
}
async function first(page) {
  await page.click("#example");
  await page.click("#send");
  await approve(page,/3 × 16 = 48 元/);
}

async function checkCalculations(article, expected) {
  const details=article.locator("details").filter({hasText:"本机计算"});
  const summary=details.locator("summary");
  assert.equal(await summary.innerText(),`本机计算 · ${expected.length} 个算式`);
  await summary.click();
  assert.deepEqual(await details.locator("p").allInnerTexts(),expected);
  await summary.click();
}

test("V3 演练先预览，再补交标准价，跨轮核对原件及本机更正",async t=>{
  const {page,log}=await open(t);
  await page.click("#example");
  await page.click("#send");
  const preview=page.locator("#preview");
  await preview.waitFor();
  assert.match(await preview.innerText(),/前3个月每月16元/);
  assert.match(await preview.innerText(),/直接使用/);
  assert.doesNotMatch(await preview.innerText(),/undefined/);
  assert.equal(log("start").length,0);
  await preview.getByText("返回修改").click();
  await page.click("#send");
  await approve(page,/3 × 16 = 48 元/);
  assert.equal(log("discard").length,1);
  assert.equal(log("start")[0].consent,true);
  await page.click("#continue-example");
  await page.click("#send");
  await preview.waitFor();
  assert.match(await preview.innerText(),/标准月费每月27元/);
  assert.match(await preview.innerText(),/本轮携带的记忆/);
  assert.match(await preview.innerText(),/尚待核实/);
  await preview.getByText(/授权历史/).click();
  assert.match(await preview.innerText(),/前3个月每月16元/);
  const draft=log("preview").at(-1);
  assert.deepEqual(draft.history_selection,[1]);
  assert.ok(draft.task_id && draft.demo && !draft.scope.web && !("include_history" in draft));
  await approve(page,/3 × 16 \+ 5 × 27 = 183 元/);
  const reply=page.locator("#turns article").last();
  assert.match(await reply.innerText(),/5 × 27 = 135 元/);
  await checkCalculations(reply,["3*16+5*27 = 183.00","3*16 = 48.00","5*27 = 135.00"]);
  await reply.getByRole("button",{name:"E1",exact:true}).first().click();
  assert.match(await page.innerText("#detail"),/前3个月每月16元/);
  await page.keyboard.press("Escape");
  await reply.getByRole("button",{name:"E2",exact:true}).first().click();
  assert.match(await page.innerText("#detail"),/标准月费每月27元/);
  await page.keyboard.press("Escape");
  await page.click("#memory");
  const panel=page.locator("#v3-dialog");
  await panel.locator(".source-entry").filter({hasText:"E2"}).getByText("更正识别").click();
  await panel.locator("[name=old]").fill("27");
  await panel.locator("[name=new]").fill("29");
  await panel.locator("[name=basis]").fill("演练核对");
  await panel.getByText("核对更正").click();
  await page.locator("#confirm").waitFor();
  assert.match(await page.innerText("#confirm"),/原值 · 27[\s\S]*新值 · 29/);
  assert.equal(log("memory/change").length,0);
  await page.click("#confirm .solid");
  await page.locator(".selected-change").waitFor();
  assert.equal(log("memory/change").length,1);
  assert.match(await reply.innerText(),/已有用户更正/);
  await page.fill("#message","按更正的价格重新核对");
  await page.click("#send");
  await preview.waitFor();
  assert.deepEqual(log("preview").at(-1).correction_selection,["C1"]);
  assert.match(await preview.textContent(),/29/);
  assert.doesNotMatch(await preview.textContent(),/27元|27 元/);
  await preview.getByText("返回修改").click();
  await page.uncheck("[name=selected_correction]");
  await page.click("#send");
  await preview.waitFor();
  assert.deepEqual(log("preview").at(-1).correction_selection,[]);
  assert.doesNotMatch(await preview.textContent(),/27元|27 元|29|演练核对/);
  await preview.getByText("返回修改").click();
  await page.click("#memory");
  await panel.getByText("撤回更正").click();
  await page.click("#confirm .solid");
  await page.locator(".selected-change").waitFor({state:"detached"});
  assert.equal(log("memory/change").at(-1).action,"revoke");
  assert.equal(log("start").length,2);
});

test("V3 保存、任务切换、撤下记忆和删除，窄屏不溢出",async t=>{
  const {page,log}=await open(t,375);
  await page.click("#menu");
  await page.click("#new-private");
  await page.locator("#storage").filter({hasText:"临时会话"}).waitFor();
  await first(page);
  assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  await page.click("#memory");
  const panel=page.locator("#v3-dialog");
  await panel.getByText("停用记忆").first().click();
  await page.click("#confirm .solid");
  await page.click("#save:enabled");
  await page.click("#confirm .solid");
  await page.locator("#save").waitFor({state:"hidden"});
  assert.equal(log("memory/change")[0].action,"withdraw");
  await page.click("#task-picker");
  await panel.locator("input").fill("练习任务");
  await panel.getByText("新建任务").click();
  await page.locator("#task-picker").filter({hasText:"练习任务"}).waitFor();
  assert.equal(await page.locator("#turns article").count(),0);
  assert.ok(await page.isHidden("#history-selection"));
  await page.click("#task-picker");
  await panel.locator(".task-option:enabled").click();
  await page.locator("#turns article").waitFor();
  assert.equal(log("task/select").length,2);
  await page.click("#menu");
  await page.click("#new");
  await page.locator("#turns article").waitFor({state:"detached"});
  await page.click("#menu");
  await page.click("#sessions button:enabled");
  await page.locator("#turns article").waitFor();
  assert.match(await page.innerText("#turns .answer"),/3 × 16 = 48 元/);
  assert.doesNotMatch(await page.innerText("#turns"),/\{\{calc/);
  await checkCalculations(page.locator("#turns article"),["3*16 = 48.00"]);
  await page.click("#memory");
  assert.match(await panel.innerText(),/已停用/);
  await page.keyboard.press("Escape");
  await page.click("#end");
  await page.click("#confirm .danger");
  await page.locator("#turns article").waitFor({state:"detached"});
  assert.equal(log("delete").length,1);
});

test("V3 图片本机遮盖后加入预览，操作后页面需逐轮选择和确认",async t=>{
  const {page,log}=await open(t);
  await first(page);
  await page.selectOption("#mode","after");
  await page.fill("#message","帮我核对操作后的状态");
  await page.click("#send");
  await page.locator("#error").filter({hasText:"同一订阅"}).waitFor();
  assert.equal(log("preview").length,1);
  await page.check("#same input");
  const original=await page.evaluate(()=>{
    const c=document.createElement("canvas");
    c.width=200; c.height=120;
    const ctx=c.getContext("2d");
    ctx.fillStyle="red";
    ctx.fillRect(0,0,c.width,c.height);
    return c.toDataURL().split(",")[1];
  });
  await page.setInputFiles("#upload",{name:"PRIVATE.png",mimeType:"image/png",buffer:Buffer.from(original,"base64")});
  const canvas=page.locator(".redaction-canvas");
  await canvas.waitFor();
  const b=await canvas.boundingBox();
  await page.mouse.move(b.x+b.width/3,b.y+b.height/3);
  await page.mouse.down();
  await page.mouse.move(b.x+b.width*2/3,b.y+b.height*2/3);
  await page.mouse.up();
  await page.click(".privacy-dialog .primary");
  await page.click("#send");
  const image=page.locator("#preview img");
  await image.waitFor();
  const bytes=(await image.getAttribute("src")).split(",")[1];
  assert.notEqual(bytes,original);
  const body=log("preview").at(-1);
  assert.deepEqual(body.attachments,[{name:"attachment.png",data:bytes}]);
  assert.ok(body.same_subscription && !body.later_observation);
  assert.match(await page.innerText("#preview"),/尚未确认状态记录/);
  await page.locator("#preview").getByText("返回修改").click();
  assert.equal(log("start").length,1);
});

test("V3 答复加粗和列表保留可点击引用，HTML 与链接只显示为文字",async t=>{
  const {page}=await open(t,375);
  await page.route("**/api/jobs/*",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    if (data.status==="complete") {
      data.result.turns.at(-1).result.answer=[
        "**3 × 16 = 48 元〔E1〕**，仅为前三个月。", "标准价待补。", "",
        "- **已知单价** 每月16元〔E1〕", "* 未知编号〔W7〕", "• 计算 3*16", "",
        "**<img src=x>** 和 [详情](https://example.invalid/)，保留 **未闭合"
      ].join("\r\n");
    }
    await route.fulfill({json:data});
  });
  await first(page);
  const answer=page.locator("#turns .answer");
  assert.deepEqual(await answer.locator("strong").allTextContents(),["3 × 16 = 48 元E1","已知单价","<img src=x>"]);
  assert.match(await answer.locator("p").first().innerText(),/前三个月。\n标准价待补。/);
  assert.deepEqual(await answer.locator("ul > li").allTextContents(),["已知单价 每月16元E1","未知编号〔W7〕","计算 3*16"]);
  assert.equal(await answer.locator("a,img").count(),0);
  assert.match(await answer.innerText(),/\[详情\]\(https:\/\/example.invalid\/\)，保留 \*\*未闭合/);
  assert.equal(await answer.getByRole("button").count(),2);
  assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  await answer.locator("strong").getByRole("button",{name:"E1"}).click();
  assert.match(await page.innerText("#detail"),/前3个月每月16元/);
});

test("V3 先显示短答，条款和操作独立展开，保留依据且不执行标记",async t=>{
  const {page}=await open(t,375);
  await page.route("**/api/jobs/*",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    if (data.status==="complete") {
      const result=data.result.turns.at(-1).result;
      result.review.fold_details=true;
      result.answer=[
        "**3 × 16 = 48 元**，仅为前三个月。〔E1〕",
        "## 条款细节","- **首期**每月16元〔E1〕","- 标准价待补。",
        "## 操作步骤","打开 <img src=x> 核对后续价格。"
      ].join("\n");
    }
    await route.fulfill({json:data});
  });
  await first(page);
  const answer=page.locator("#turns .answer"), sections=answer.locator("details");
  assert.deepEqual(await sections.locator("summary").allTextContents(),["条款细节","操作步骤"]);
  assert.match(await answer.innerText(),/仅为前三个月/);
  assert.equal(await answer.locator("details[open]").count(),0);
  assert.equal(await answer.getByRole("button",{name:"E1"}).count(),1);
  const terms=sections.first(), steps=sections.last();
  await terms.locator("summary").press("Enter");
  assert.ok(await terms.locator("li strong").isVisible());
  assert.ok(await steps.locator("p").isHidden());
  await terms.getByRole("button",{name:"E1"}).click();
  assert.match(await page.innerText("#detail"),/前3个月每月16元/);
  await page.keyboard.press("Escape");
  await steps.locator("summary").click();
  assert.equal(await answer.locator("details[open]").count(),2);
  assert.match(await steps.innerText(),/<img src=x>/);
  assert.equal(await steps.locator("img").count(),0);
  assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  await terms.locator("summary").click();
  assert.ok(await terms.locator("li strong").isHidden());
  assert.ok(await steps.locator("p").isVisible());
});

test("V3 旧版摘录仍标识为部分信息，并列出未读材料",async t=>{
  const {page}=await open(t);
  await page.route("**/api/jobs/*",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    if (data.status==="complete") {
      const r=data.result.turns.at(-1).result;
      r.review={decision:"approve",revision:2,scope:"excerpt"};
      r.outcome="partial";
      r.incomplete_sources={unread:["E2"],partial:["E1"],truncated:["W1_1"]};
    }
    await route.fulfill({json:data});
  });
  await first(page);
  const text=await page.innerText("#turns");
  assert.match(text,/已审查 · 部分信息/);
  assert.match(text,/审查确认可以独立成立/);
  assert.match(text,/未读取 E2 · 只读了部分 E1 · 网页正文截断 W1_1/);
  await checkCalculations(page.locator("#turns article"),["3*16 = 48.00"]);
  await page.locator("#turns").getByRole("button",{name:"E1",exact:true}).first().click();
  assert.match(await page.innerText("#detail"),/前3个月每月16元/);
});

test("V3 审查未通过时不展示草稿，记忆损坏单独提示",async t=>{
  const {page}=await open(t);
  await page.route("**/api/jobs/*",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    if (data.status==="complete") {
      const result=data.result.turns.at(-1).result;
      result.review={decision:"revise"};
      result.memory_status="skipped";
      result.answer="未核验的临时草稿";
    }
    await route.fulfill({json:data});
  });
  await page.click("#example");
  await page.click("#send");
  await page.check("#preview input[type=checkbox]");
  await page.click("#preview button.solid");
  await page.locator("#turns article").waitFor();
  const text=await page.innerText("#turns");
  assert.doesNotMatch(text,/未核验的临时草稿/);
  assert.doesNotMatch(await page.textContent("#turns"),/本机计算|3\*16 = 48\.00/);
  assert.match(text,/未取得可核验的答复/);
  assert.match(text,/记忆未更新/);
});

test("V3 可按轮移除本地待核事项，取消确认不影响后续选择",async t=>{
  const {page,log}=await open(t);
  await first(page);
  const panel=page.locator("#v3-dialog");
  await page.click("#memory");
  assert.match(await panel.innerText(),/第 1 轮 · 待核事项/);
  assert.match(await panel.innerText(),/标准月费是多少/);
  await panel.getByText("移除待核事项").click();
  await page.locator("#confirm").getByRole("button",{name:"取消",exact:true}).click();
  await page.locator("#memory:enabled").waitFor();
  assert.equal(log("memory/change").length,0);
  await page.click("#memory");
  await panel.getByText("移除待核事项").click();
  await page.click("#confirm .solid");
  await page.click("#memory:enabled");
  await panel.waitFor();
  assert.doesNotMatch(await panel.innerText(),/标准月费是多少/);
  assert.match(await panel.innerText(),/计划使用八个月/);
  assert.equal(log("memory/change")[0].action,"dismiss_questions");
  assert.equal(log("memory/change")[0].turn,1);
  assert.equal(log("start").length,1);
});

test("V3 默认自动保存，刷新后能继续核对，删除后旧链接不再显示内容", async t=>{
  const {page,log}=await open(t);
  await first(page);
  const saved=page.url();
  assert.match(saved,/\?chat=[0-9a-f]{32}/);
  await page.reload();
  await page.locator("#turns .answer").filter({hasText:"48 元"}).waitFor();
  await page.click("#continue-example");
  await page.click("#send");
  await approve(page,/183 元/);
  assert.deepEqual(log("preview").at(-1).history_selection,[1]);
  assert.equal(log("save").length,0);
  assert.equal(page.url(),saved);
  await page.click("#end");
  await page.click("#confirm .danger");
  await page.locator("#turns article").first().waitFor({state:"detached"});
  await page.waitForURL(base+"/");
  await page.goto(saved);
  await page.locator("#engine:enabled").waitFor();
  assert.equal(new URL(page.url()).search,"");
  assert.equal(await page.locator("#turns article").count(),0);
  assert.match(await page.innerText("#error"),/找不到/);
  await page.click("#new");
  await page.locator("#error").waitFor({state:"hidden"});
});

test("空白标签页在服务清理后仍可预览草稿，确认前不发送", async t=>{
  const {page,log}=await open(t);
  await page.click("#example");
  await page.click("#send");
  await page.getByText("返回修改").click();
  const {id,revision}=log("preview")[0];
  const ended=await page.evaluate(async data=>(await fetch("/api/end",{
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
  })).ok,{id,revision});
  assert.ok(ended);
  await page.click("#send");
  await page.locator("#preview").waitFor();
  assert.match(await page.innerText("#preview"),/前3个月每月16元/);
  assert.notEqual(log("preview").at(-1).id,id);
  assert.equal(log("start").length,0);
  await approve(page,/3 × 16 = 48 元/);
  assert.equal(log("start").length,1);
});

test("检索服务的正文副本在行内引用和详情中均标明来源",async t=>{
  const {page}=await open(t);
  await page.route("**/api/jobs/*",async route=>{
    const response=await route.fetch();
    const data=await response.json();
    if (data.status==="complete") {
      const turn=data.result.turns.at(-1);
      turn.sources.push({id:"W1_1",kind:"web",turn:1,version:1,label:"测试服务协议",
        url:"https://help.example.org/terms",content:"模拟协议正文",retrieval:"exa"});
      turn.result.answer+="〔W1_1〕";
      turn.result.citations.push({label:"W1_1",source_id:"W1_1",turn:1,kind:"web",source_version:1});
    }
    await route.fulfill({json:data});
  });
  await first(page);
  await page.locator(".answer").getByRole("button",{name:"W1_1 · 网页副本"}).click();
  assert.match(await page.innerText("#detail"),/Exa 提供的网页副本/);
  assert.match(await page.innerText("#detail"),/模拟协议正文/);
});
