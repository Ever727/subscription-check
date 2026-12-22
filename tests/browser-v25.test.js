// Exercise the real HTTP service and SQLite reader with a deterministic model transport.
import test from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, realpath, rm } from "node:fs/promises";
import { dirname, join, basename } from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { locateCitation } from "../web/turns.js";
import { correctionOptions, draftBody, selectableTurns } from "../web/ui.js";

test("跨轮引用须同时匹配任务、原件、版本、位置，不能用同名图片兜底",()=>{
  const image = {kind:"image",source_id:"file",version:2,content:"png-2",label:"attachment-1.png"};
  const text = {kind:"text",source_id:"doc",version:1,content:"🎵会员 30 天，收藏 30 天"};
  const prior = {number:1,task_id:"a",materials:[image,text],message:"原问",result:{},user_source_id:"u"};
  const other = {...prior,number:2,materials:[{...image,content:"png-1",version:1}]};
  const now = {...prior,number:4,history_size:2,materials:[]};
  const rows = [prior,other,now];
  const ref = {source_id:"file",kind:"image",version:2,turn_id:1};
  assert.equal(locateCitation(ref,now,rows).item.content,"png-2");
  for (const extra of [{version:1},{turn_id:2},{source_id:"missing"},{kind:"text"}]) {
    assert.equal(locateCitation({...ref,...extra},now,rows),undefined);
  }
  assert.equal(locateCitation(ref,{...now,task_id:"another"},rows),undefined);
  const quote = {turn_id:1,kind:"text",source_id:"doc",version:1,quote:"30",offset:12,
    context:"会员 ██ 天，收藏 30 天",context_offset:1};
  assert.equal(locateCitation(quote,now,rows).before,"会员 ██ 天，收藏 ");
  assert.equal(locateCitation({...quote,offset:13},now,rows),undefined);
  const opts = correctionOptions(rows,[1],"30");
  assert.deepEqual(opts.map(row=>row.target.offset),[undefined,4,12]);
  const later = {number:5,correction:{source_id:"doc",version:1,old:"30",offset:4}};
  const visible = correctionOptions([...rows,later],[1],"30");
  assert.deepEqual(visible.map(row=>row.target.offset),[undefined,12]);
  assert.match(visible[1].name,/会员 ██ 天，收藏 30 天/);
  assert.equal(correctionOptions([...rows,later],[1],"会员 3").filter(x=>!x.image).length,0);
});

test("仅勾选的轮次进入 V2.5 预览，改变套餐或切换任务不会自动继承",()=>{
  const scope = {service:"示例",plan:"甲"};
  const turns = [1,2,3].map(number=>({number,scope,task_id:"A"}));
  assert.deepEqual(selectableTurns(turns,{...scope,plan:"乙"}),[]);
  assert.deepEqual(selectableTurns([...turns,{number:4,scope,task_id:"B"}],scope).map(t=>t.number),[4]);
  const data = new FormData();
  data.set("message","请核对"); data.set("mode","normal");
  const run = ()=>draftBody({turns},data,scope,false,true);
  assert.deepEqual(run().history_selection,[]);
  data.append("selected_turn","1"); data.append("selected_turn","3");
  assert.deepEqual(run().history_selection,[1,3]);
  assert.ok(!("include_history" in run()));
  data.set("mode","after");
  data.set("same","on");
  assert.equal(run().later_observation,false);
  data.set("later","on");
  assert.equal(run().later_observation,true);
  data.set("mode","switch");
  assert.deepEqual(run().history_selection,[]);
  assert.ok(!("later_observation" in run()));
});

async function start(folder,r2) {
  const env = {...process.env, PYTHONIOENCODING:"utf-8"};
  delete env.SUBSCRIPTION_MODEL_DEEPSEEK;
  const child = spawn(env.PYTHON || (process.platform === "win32" ? "python":"python3"),
    ["-B","-m",r2 ? "tests.script_ui_r2" : "tests.script_ui_v25",folder],
    {env, cwd:fileURLToPath(new URL("../",import.meta.url)),windowsHide:true,stdio:["pipe","pipe","inherit"]});
  const done = once(child,"exit");
  const line = await Promise.race([once(child.stdout,"data"),done.then(()=>[])]);
  const base = line[0]?.toString().trim();
  assert.match(base || "",/^http:\/\/127\.0\.0\.1:\d+$/);
  return {base,stop:async()=>{child.stdin.end(); await done;}};
}

async function openCase(t,{r2=false}={}) {
  const tmp = await realpath(tmpdir());
  const folder = await mkdtemp(join(tmp,"v25-browser-"));
  let service, browser;
  t.after(async()=>{
    await browser?.close();
    await service?.stop();
    if (dirname(await realpath(folder)) === tmp && basename(folder).startsWith("v25-browser-"))
      await rm(folder,{recursive:true,force:true,maxRetries:3});
  });
  service = await start(folder,r2);
  try { browser = await chromium.launch({channel:"chrome",headless:true}); }
  catch { browser = await chromium.launch({channel:"msedge",headless:true}); }
  const page = await browser.newPage({viewport:{width:1280,height:860},serviceWorkers:"block"});
  const errors = [], requests = [];
  t.after(()=>assert.deepEqual(errors,[]));
  page.on("pageerror",e=>errors.push(e.message));
  page.setDefaultTimeout(8000);
  await page.route("**/*", async route=>{
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== service.base) { errors.push("外部请求被拦截"); await route.abort(); return; }
    if (url.pathname.startsWith("/api/")) requests.push({path:url.pathname,data:req.postDataJSON()});
    await route.continue();
  });
  const launch = async()=>{
    await page.goto(service.base);
    await page.waitForSelector("#new:enabled");
    assert.match(await page.innerText("#engine"),r2 ? /本机验证 · V2\.5 R2/ : /本机验证 · V2\.5$/);
    assert.equal(await page.locator("#engine").isDisabled(),true);
    assert.equal(await page.locator("#engine.live").count(),0);
  };
  const restart = async()=>{
    await page.goto("about:blank");
    await service.stop();
    service = await start(folder,r2);
    await launch();
    await page.locator("#sessions button").click();
    await page.waitForSelector("#turns article");
  };
  const preview = async (message,doc,selected=[])=>{
    const checked = page.locator("#history-list input:checked");
    assert.equal(await checked.count(),0);
    if (selected.length) {
      await page.locator("#history-selection:not([open]) summary").click();
      for (const n of selected) await page.locator('#history-list input[value="' + n + '"]').check();
    }
    if (doc) {
      await page.locator("#upload").setInputFiles({name:"same.txt",mimeType:"text/plain",buffer:Buffer.from(doc)});
      await page.waitForSelector(".attachment");
    }
    await page.fill("#message",message);
    const previous = requests.filter(r=>r.path==="/api/start").length;
    await page.click("#send");
    await page.waitForSelector("#preview[open]");
    const payload = requests.findLast(r=>r.path==="/api/preview").data;
    assert.deepEqual(payload.history_selection,selected);
    assert.equal(payload.demo,false);
    assert.ok(!("include_history" in payload));
    assert.equal(requests.filter(r=>r.path==="/api/start").length,previous);
    assert.ok(await page.locator("#preview button.solid").isDisabled());
    assert.match(await page.innerText("#preview"),/本机受控测试/);
  };
  const confirm = async count=>{
    await page.locator('#preview input[type="checkbox"]').check();
    await page.click("#preview button.solid");
    await page.waitForSelector("#turns article:nth-child(" + count + ")");
    return page.locator("#turns article").last();
  };
  const cite = async (article,i,n,text,button=0)=>{
    await article.locator(".topic").nth(i).locator("button.cite").nth(button).click();
    assert.match(await page.innerText("#detail .note"),new RegExp("第 " + n + " 轮"));
    assert.equal(await page.innerText("#detail mark"),text);
    await page.click("#detail button.solid");
  };
  await launch();
  return {page,requests,preview,confirm,cite,restart};
}

const question = "关闭续费后本期还能用吗？收藏会保留吗？";
const first = "关闭续费后本期权益保留至到期日。";

test("本机 V2.5 服务 · 预览返回修改后必须重新核对，取消时未启动",async t=>{
  const {page,preview,requests} = await openCase(t);
  await page.setViewportSize({width:390,height:720});
  await preview(question,first);
  await page.locator('#preview input[type="checkbox"]').check();
  await page.getByText("返回修改",{exact:true}).click();
  await page.waitForSelector("#send:enabled");
  await preview("更改后的问题",null);
  assert.equal(await page.locator('#preview input[type="checkbox"]').isChecked(),false);
  assert.match(await page.textContent("#preview"),/更改后的问题/);
  await page.getByText("返回修改",{exact:true}).click();
  await page.waitForSelector("#send:enabled");
  assert.equal(requests.filter(r=>r.path==="/api/discard").length,2);
  assert.ok(!requests.some(r=>r.path==="/api/start"));
});

test("本机 V2.5 服务 · 审查中断不发布草稿，不重复索取已提交的条款", async t=>{
  const {page,preview,confirm} = await openCase(t);
  await preview(question + "（模拟审查超时）",first);
  const last = await confirm(1);
  const body = await last.innerText();
  assert.match(body,/核验未完成|尚未完成核验/);
  assert.ok(!body.includes(first));
  assert.doesNotMatch(body,/请补充/);
  assert.equal(await page.locator(".answer .cite").count(),0);
});

for (const timeout of [false,true]) {
  test("本机 V2.5 服务 · 条款漏答后复审" + (timeout ? "超时保留首项" : "成功补齐两项"), async t=>{
    const {preview,confirm,cite} = await openCase(t);
    const second = "收藏保留 30 天。";
    await preview(question + (timeout ? "（模拟复审超时）" : ""),first + second);
    const last = await confirm(1);
    const topics = last.locator(".topic");
    assert.match(await last.locator(".meta").innerText(),/模拟请求 4 次/);
    assert.equal(await topics.count(),2);
    assert.ok((await topics.nth(0).locator(".answer").innerText()).includes(first));
    await cite(last,0,1,first);
    if (timeout) {
      assert.equal(await topics.nth(1).locator(".unverified").count(),1);
      assert.equal(await topics.nth(1).locator(".answer,.cite").count(),0);
      assert.ok(!(await last.innerText()).includes(second));
      assert.match(await last.locator(".gap").innerText(),/复审超时/);
    } else {
      assert.equal(await last.locator(".answered").count(),2);
      assert.equal(await last.locator(".gap").count(),0);
      assert.ok((await topics.nth(1).locator(".answer").innerText()).includes(second));
      await cite(last,1,1,second);
    }
  });
}

test("本机 V2.5 服务 · 分问题补证、重启回查、非连续授权和删除", async t=>{
  const {page,requests,preview,confirm,cite,restart} = await openCase(t);
  const second = "收藏保留 30 天。", third = "收藏保留 60 天。";
  await preview(question,first);
  const a = await confirm(1);
  assert.equal(await a.locator(".topic").count(),2,await a.innerText());
  assert.equal(await a.locator(".topic .answered").count(),1);
  assert.equal(await a.locator(".topic .waiting").count(),1);
  assert.equal(await a.locator(".topic .gap").count(),1);
  await cite(a,0,1,first);
  await page.click("#save");
  await page.click("#confirm button.solid");
  await page.waitForSelector("#sessions button");
  await restart();
  await preview("补交同一套餐的收藏规则。","🎵试用 30 天。" + second,[1]);
  await page.locator("#preview details summary").click();
  assert.match(await page.innerText("#preview details"),/第 1 轮/);
  const b = await confirm(2);
  assert.equal(await b.locator(".topic .answered").count(),2);
  await cite(b,0,1,first);
  await cite(b,1,2,second);

  // Never send either the obsolete term or a previous answer derived from it.
  await preview("改按另一份收藏说明核对。",third,[1]);
  assert.ok(!(await page.textContent("#preview")).includes(second));
  await confirm(3);
  await preview("核对此前选中的两份条款。",null,[1,3]);
  assert.ok(!(await page.textContent("#preview")).includes(second));
  const d = await confirm(4);
  await cite(d,0,1,first);
  await cite(d,1,3,third);
  await restart();
  assert.equal(await page.locator("#turns article").count(),4);
  await cite(page.locator("#turns article").last(),0,1,first);
  await cite(page.locator("#turns article").last(),1,3,third);

  await page.selectOption("#mode","correction");
  await page.check('#history-list input[value="2"]');
  await page.fill('[name="old"]',"30");
  await page.fill('[name="new"]',"45");
  await page.fill('[name="basis"]',"原文第二处");
  await page.fill("#message","仅更正收藏期限。");
  await page.selectOption('[name="location"]',"1");
  await page.click("#send");
  await page.waitForSelector("#preview[open]");
  assert.match(await page.innerText("#preview"),/已更正/);
  assert.match(await page.textContent("#preview details"),/试用 30 天。收藏保留 ██ 天/);
  assert.match(await page.innerText("#preview"),/新值 · 45/);
  const change = requests.findLast(r=>r.path==="/api/preview").data.correction;
  assert.equal(change.offset,Array.from("🎵试用 30 天。收藏保留 ").length);
  assert.ok(change.source_id);
  await page.getByText("返回修改",{exact:true}).click();
  await page.click("#end");
  await page.click("#confirm button.danger");
  await page.waitForSelector("#welcome:visible");
  await page.reload();
  await page.waitForSelector("#new:enabled");
  assert.equal(await page.locator("#sessions button").count(),0);
  assert.equal(await page.locator("#turns article").count(),0);
  assert.equal(requests.filter(r=>r.path==="/api/start").length,4);
});

test("V2.5 R2 · 收藏追问可见，补证后保留两轮引用，重启可查且删除生效", async t=>{
  const {page,requests,preview,confirm,cite,restart} = await openCase(t,{r2:true});
  await preview("关闭续费后，本期权益还能用吗？收藏会怎样？","甲套餐关闭续费后，本期权益保留至到期。");
  const a = await confirm(1);
  assert.equal(await a.locator(".topic .answered").count(),1,await a.innerText());
  assert.equal(await a.locator(".topic .waiting").count(),1);
  assert.equal(await a.locator(".topic .gap").innerText(),"请补充关闭续费后收藏如何处理的条款。");
  await cite(a,0,1,"本期权益保留至到期");
  await page.click("#save");
  await page.click("#confirm button.solid");
  await page.waitForSelector("#sessions button");
  await restart();
  await preview("这是同一套餐的收藏条款，请补充回答。","关闭续费后，同一套餐的收藏保留 30 天。",[1]);
  assert.match(await page.textContent("#preview details"),/本期权益保留至到期/);
  const b = await confirm(2);
  assert.equal(await b.locator(".answered").count(),2,await b.innerText());
  assert.equal(await b.locator(".gap").count(),0);
  assert.match(await b.locator(".topic").nth(1).innerText(),/收藏仍可保留 30 天/);
  await cite(b,0,1,"本期权益保留至到期");
  await cite(b,1,2,"同一套餐的收藏保留 30 天");
  await restart();
  assert.equal(await page.locator("#turns article").count(),2);
  await cite(page.locator("#turns article").last(),1,2,"同一套餐的收藏保留 30 天");
  await page.click("#end");
  await page.click("#confirm button.danger");
  await page.waitForSelector("#welcome:visible");
  await page.reload();
  await page.waitForSelector("#new:enabled");
  assert.equal(await page.locator("#sessions button, #turns article").count(),0);
  assert.equal(requests.filter(r=>r.path==="/api/start").length,2);
});

test("V2.5 R2 · 已审费用表与自由解释同步展示，补价后分行核对出处", async t=>{
  const {page,preview,confirm} = await openCase(t,{r2:true});
  await preview("连续使用八个月共多少钱？请解释费用构成。",
    "甲套餐前 3 个月每月 16 元，之后按标准月费续费。本套餐仅收月费。");
  const a = await confirm(1);
  assert.equal(await a.locator(".topic .partial").count(),1,await a.innerText());
  assert.deepEqual(await a.locator(".billing-amount strong").allTextContents(),["48 元","48 元"]);
  assert.match(await a.locator(".billing-sum").innerText(),/已知项目小计/);
  assert.match(await a.locator(".gap").innerText(),/第 4 至第 8 个月/);
  assert.match(await a.locator(".answer").innerText(),/前三个月按每月 16 元计，共 48 元/);
  await preview("这是同一套餐的续费页，请接着算。","甲套餐标准月费每月 27 元，续费仅收月费。",[1]);
  const b = await confirm(2);
  assert.equal(await b.locator(".answered").count(),1,await b.innerText());
  assert.equal(await b.locator(".gap").count(),0);
  assert.deepEqual(await b.locator(".billing-amount strong").allTextContents(),["48 元","135 元","183 元"]);
  assert.match(await b.locator(".billing-sum").innerText(),/合计/);
  assert.match(await b.locator(".answer").last().innerText(),/连续使用八个月共需 183 元/);
  for (const [line,turn,quote] of [[0,1,"每月 16 元"],[1,2,"每月 27 元"]]) {
    const row = b.locator(".billing tbody").nth(line);
    await row.locator(".billing-toggle").click();
    await row.locator(".billing-details .cite").last().click();
    assert.match(await page.innerText("#detail .note"),new RegExp("第 " + turn + " 轮"));
    assert.equal(await page.innerText("#detail mark"),quote);
    await page.click("#detail button.solid");
  }
});

for (const timeout of [false,true]) {
  test("V2.5 R2 · 同问拒绝错误期限后" + (timeout ? "复审超时保留正确项" : "仅修订期限"),async t=>{
    const {preview,confirm,cite} = await openCase(t,{r2:true});
    await preview("关闭续费后收藏会怎样？" + (timeout ? "（模拟复审超时）" : ""),
      "仍可查看。试用用户的收藏保留 30 天。");
    const last = await confirm(1);
    assert.equal(await last.locator(".topic").count(),1,await last.innerText());
    assert.doesNotMatch(await last.innerText(),/60 天/);
    assert.match(await last.locator(".meta").innerText(),/模拟请求 4 次/);
    assert.equal(await last.locator(".answer").count(),timeout ? 1 : 2);
    await cite(last,0,1,"仍可查看。");
    if (timeout) {
      assert.equal(await last.locator(".partial").count(),1);
      assert.match(await last.locator(".gap").innerText(),/复审超时/);
      assert.doesNotMatch(await last.innerText(),/30 天/);
    } else {
      assert.equal(await last.locator(".answered").count(),1);
      assert.match(await last.innerText(),/试用用户的收藏保留 30 天/);
      await cite(last,0,1,"试用用户的收藏保留 30 天。",1);
    }
  });
}
