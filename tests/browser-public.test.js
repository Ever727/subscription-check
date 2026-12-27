// Real WSGI and browser sessions on loopback. Model and probe replies are synthetic.
import { test } from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { fileURLToPath } from "node:url";

async function fixture(t, hosted=true) {
  const program=`
from wsgiref.simple_server import make_server, WSGIRequestHandler
from agent.v3.demo import DemoClient
from public_trial.server import PublicApp
from public_trial import models
import web_tools
class Quiet(WSGIRequestHandler):
    def log_message(self,*args):
        pass
def deny(*args, **kwargs):
    raise AssertionError("No outside requests")
web_tools._resolve = web_tools.search_public_web = web_tools.read_public_page = deny
models.VisitorModels.client = lambda self: DemoClient()
models._probe = lambda connection: {"ok": True, "message": "模拟连接成功"}
with make_server("127.0.0.1", 0, None, handler_class=Quiet) as httpd:
    origin = f"http://127.0.0.1:{httpd.server_port}"
    app = PublicApp({"SUBSCRIPTION_TRIAL_API_KEY":"${hosted?"synthetic-only":""}",
                     "PUBLIC_HOSTED_DAILY":"1"}, origin=origin)
    httpd.set_app(app)
    print(origin, flush=True)
    httpd.serve_forever()`;
  const service=spawn(process.env.PYTHON || (process.platform==="win32"?"python":"python3"),
    ["-B","-c",program],{cwd:fileURLToPath(new URL("../",import.meta.url)),
      windowsHide:true,stdio:["ignore","pipe","inherit"]});
  let browser;
  const errors=[];
  t.after(async()=>{
    await browser?.close();
    if (service.pid && service.exitCode===null && service.signalCode===null) {
      const exit=once(service,"exit");
      service.kill();
      await exit;
    }
    assert.deepEqual(errors,[]);
  });
  const output=await Promise.race([once(service.stdout,"data"),once(service,"exit").then(()=>null)]);
  const base=output?.[0].toString().trim();
  assert.match(base||"",/^http:\/\/127\.0\.0\.1:\d+$/);
  try { browser=await chromium.launch({channel:"chrome",headless:true}); }
  catch { browser=await chromium.launch({channel:"msedge",headless:true}); }
  return async(width=1280,shared=null)=>{
    const context=shared || await browser.newContext({viewport:{width,height:800},serviceWorkers:"block"});
    const page=await context.newPage();
    if (shared) await page.setViewportSize({width,height:800});
    const posts=[];
    page.setDefaultTimeout(6000);
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.origin!==base) {
        errors.push("unexpected external request");
        await route.abort();
        return;
      }
      if (req.method()==="POST") {
        const body=req.postDataJSON();
        if ("api_key" in body && !["/api/cloud/test","/api/cloud/model"].includes(url.pathname))
          errors.push("unexpected credential recipient");
        posts.push({path:url.pathname,body});
      }
      await route.continue();
    });
    await page.goto(base);
    await page.waitForSelector("#engine:enabled");
    return {page,posted:path=>posts.filter(r=>r.path==="/api/"+path).map(r=>r.body)};
  };
}

async function personalModel(page) {
  const form=page.locator("#cloud-form");
  await form.locator("[name=base_url]").selectOption("https://api.openai.com/v1");
  await form.locator("[name=protocol]").selectOption("responses");
  await form.locator("[name=model]").fill("my-fixture");
  await form.locator("[name=api_key]").fill("synthetic-visitor-key");
  await page.click("#cloud-test");
  await page.locator("#cloud-status").filter({hasText:"连接成功"}).waitFor();
  await page.click("#cloud-save");
  await page.locator("#cloud-model").waitFor({state:"hidden"});
  assert.match(await page.innerText("#engine"),/个人付费/);
  assert.equal(await form.locator("[name=api_key]").inputValue(),"");
  assert.doesNotMatch(await page.evaluate(()=>JSON.stringify([location.href,localStorage,sessionStorage,document.cookie,document.body.innerText])),/synthetic-/);
}

test("公开试用免登录，托管额度、访客历史、反馈、联网预览和个人密钥相互隔离",async t=>{
  const open=await fixture(t);
  const {page,posted}=await open(320);
  assert.match(await page.innerText("#engine"),/团队提供/);
  assert.match(await page.innerText("#cloud-quota"),/剩余 1 轮/);
  assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  assert.ok(await page.locator("#composer").evaluate(e=>e.scrollWidth<=e.clientWidth));
  assert.ok(await page.isHidden("#new-private"));
  await page.click("#storage");
  assert.match(await page.innerText("#detail"),/试用服务器内存/);
  await page.keyboard.press("Escape");

  await page.fill("#message","帮我查一下 B 站大会员的取消和退款条件");
  await page.click("#send");
  await page.locator("#preview[open]").waitFor();
  assert.match(await page.innerText("#preview"),/每次搜索前都会展示完整搜索词/);
  assert.equal(posted("preview")[0].auto_web,true);
  await page.locator("#preview").getByText("返回修改").click();
  await page.locator("#send:enabled").waitFor();
  assert.equal(posted("start").length,0);
  await page.setViewportSize({width:1280,height:800});
  await page.click("#scope");
  await page.fill("#scope-form [name=service]","演示音乐");
  await page.fill("#scope-form [name=region]","香港");
  await page.click("#scope-form .solid");
  await page.fill("#message","连续使用八个月多少钱？");
  await page.setInputFiles("#upload",{name:"demo.md",mimeType:"text/markdown",
    buffer:Buffer.from("前3个月每月16元，之后按标准月费续费。本套餐仅收月费。")});
  await page.waitForSelector("#attachments button");
  await page.click("#send");
  await page.locator("#preview[open]").waitFor();
  assert.match(await page.innerText("#preview"),/项目组承担/);
  assert.match(await page.innerText("#preview"),/试用服务器内存/);
  await page.check("#preview input[type=checkbox]");
  await page.click("#preview button.solid");
  await page.locator("#turns .answer").filter({hasText:"48 元"}).waitFor();
  assert.equal(posted("start").length,1);
  assert.match(await page.innerText("#cloud-quota"),/剩余 0 轮/);
  assert.doesNotMatch(page.url(),/chat=/);
  assert.ok(await page.isHidden("#scope-summary"));
  await page.click("#scope");
  assert.equal(await page.inputValue("#scope-form [name=service]"),"");
  assert.equal(await page.inputValue("#scope-form [name=region]"),"");
  await page.keyboard.press("Escape");
  await page.fill("#message","继续核对");
  assert.ok(await page.isDisabled("#send"));

  const feedback=page.locator("#turns article .feedback");
  await feedback.getByText("已解决",{exact:true}).click();
  await page.selectOption("#cloud-feedback [name=source]","friend");
  await page.fill("#cloud-feedback [name=comment]","费用清晰");
  assert.equal(posted("cloud/feedback").length,0);
  await page.click("#cloud-submit");
  await feedback.getByText("感谢反馈").waitFor();
  assert.deepEqual(posted("cloud/feedback"),[
    {id:posted("start")[0].id,turn:1,solved:true,source:"friend",comment:"费用清晰"}]);

  await page.click("#engine");
  await personalModel(page);
  assert.ok(await page.isEnabled("#send"));
  assert.ok(await page.locator("#history-selection").isHidden());
  await page.click("#send");
  await page.locator("#preview[open]").waitFor();
  assert.match(await page.innerText("#preview"),/my-fixture/);
  assert.match(await page.innerText("#preview"),/个人密钥/);
  assert.deepEqual(posted("preview").at(-1).history_selection,[]);
  await page.locator("#preview").getByText("返回修改").click();

  const {page:tab,posted:second}=await open(1280,page.context());
  await tab.click("#sessions button");
  await tab.locator("#turns .answer").filter({hasText:"48 元"}).waitFor();
  await tab.fill("#message","继续核对");
  await tab.click("#send");
  await tab.locator("#preview[open]").waitFor();
  assert.deepEqual(second("preview")[0].history_selection,[]);
  assert.equal(second("preview")[0].scope.service,"");
  assert.equal(second("preview")[0].scope.region,"");
  await tab.locator("#preview").getByText("返回修改").click();
  await tab.click("#engine");
  await tab.fill("#cloud-form [name=api_key]","unsent-credential");

  const {page:other}=await open();
  await other.locator("#sessions p").waitFor();
  assert.match(await other.innerText("#cloud-quota"),/剩余 1 轮/);
  await other.click("#engine");
  assert.equal(await other.locator("#cloud-personal").count(),0);
  await page.click("#settings");
  await page.click("#cloud-hosted");
  await page.locator("#cloud-model").waitFor({state:"hidden"});
  assert.ok(await page.isDisabled("#send"));
  await page.click("#engine");
  await page.click("#cloud-personal");
  await page.locator("#cloud-model").waitFor({state:"hidden"});
  assert.match(await page.innerText("#engine"),/个人付费/);
  await page.click("#engine");
  await page.click("#cloud-forget");
  await page.locator("#cloud-model").waitFor({state:"hidden"});
  assert.match(await page.innerText("#engine"),/团队提供/);
  await page.click("#cloud-clear");
  await Promise.all([page.waitForEvent("load"),page.click("#confirm button.danger")]);
  await page.locator("#sessions p").waitFor();
  assert.ok(await page.isHidden("#turns .answer"));
  await tab.locator("#cloud-ended").filter({hasText:"已在其他标签页清除"}).waitFor();
  assert.equal(await tab.locator("#turns article,#sessions button,dialog[open]").count(),0);
  assert.equal(await tab.inputValue("#message"),"");
  assert.equal(await tab.inputValue("#cloud-form [name=api_key]"),"");
  assert.equal(await other.locator("#cloud-ended").count(),0);
});

test("试用超时或服务器失去会话时清空打开的页面，不自动重发",async t=>{
  const open=await fixture(t);
  const {page,posted}=await open();
  await page.clock.install();
  await page.reload();
  await page.waitForSelector("#engine:enabled");
  await page.fill("#message","过期未发的草稿");
  await page.clock.fastForward(119*60*1000);
  assert.equal(await page.inputValue("#message"),"过期未发的草稿");
  await page.clock.fastForward(61*1000);
  await page.locator("#cloud-ended").waitFor();
  assert.equal(await page.inputValue("#message"),"");
  await page.click("#cloud-ended button");
  await page.waitForSelector("#engine:enabled");
  const {page:tab}=await open(1280,page.context());
  await tab.fill("#message","另一标签页的草稿");
  await page.fill("#message","会话失效");
  await page.context().clearCookies();
  await page.click("#send");
  await page.locator("#cloud-ended").waitFor();
  assert.equal(await page.inputValue("#message"),"");
  await tab.locator("#cloud-ended").waitFor();
  assert.equal(await tab.inputValue("#message"),"");
  assert.equal(posted("start").length,0);
});

test("仅个人模型时清楚引导配置，不自动发送草稿，忘记后再次阻止提交",async t=>{
  const open=await fixture(t,false);
  const {page,posted}=await open(375);
  await page.fill("#message","请核对");
  assert.ok(await page.isDisabled("#send"));
  await page.click("#helper button");
  assert.equal(await page.locator("#cloud-hosted").count(),0);
  assert.ok(await page.locator("#cloud-model").evaluate(e=>e.scrollWidth<=e.clientWidth));
  await personalModel(page);
  assert.ok(await page.isEnabled("#send"));
  assert.equal(posted("preview").length,0);
  assert.equal(posted("start").length,0);
  await page.click("#engine");
  await page.click("#cloud-forget");
  await page.locator("#cloud-model").waitFor({state:"hidden"});
  assert.ok(await page.isDisabled("#send"));
  assert.equal(await page.inputValue("#message"),"请核对");
});
