// Offline browser checks. Only the loopback service and synthetic fixtures are reachable.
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
  folder = await mkdtemp(join(tmp,"subscription-ui-"));
  const env = {...process.env, PYTHONIOENCODING:"utf-8"};
  delete env.SUBSCRIPTION_MODEL_DEEPSEEK;
  delete env.SUBSCRIPTION_MODEL_PARATERA;
  service = spawn(env.PYTHON || (process.platform === "win32" ? "python":"python3"),
    ["-B","app.py","--demo","--port","0","--data-dir",folder],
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
  if (folder && dirname(await realpath(folder)) === tmp && basename(folder).startsWith("subscription-ui-"))
    await rm(folder,{recursive:true,force:true,maxRetries:3});
});

async function newPage(t, mock) {
  const page = await browser.newPage({viewport:{width:1280,height:800}, serviceWorkers:"block"});
  page.setDefaultTimeout(6000);
  const errors=[], requests=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.on("console",e=>{if(e.type()==="error")errors.push(e.text());});
  await page.route("**/*",async route=>{
    const req=route.request(), url=new URL(req.url());
    if (url.origin!==base) {
      errors.push("外部请求被拦截"); await route.abort(); return;
    }
    const path=url.pathname;
    if(path.startsWith("/api/")) {
      const data=req.postDataJSON();
      requests.push({path,data});
      const response=await mock?.(path,data);
      if(response) {await route.fulfill({json:response});return;}
    }
    await route.continue();
  });
  t.after(async()=>{await page.close();assert.deepEqual(errors,[]);});
  await page.goto(base);
  await page.locator("#engine:enabled").waitFor();
  assert.match(await page.innerText("#engine"),/V3 · 本机演练/);
  return {page,requests};
}

function samplePdf(rotate=false) {
  const streams = ["0 0 1","1 0 0"].map(color=>color+" rg 0 0 200 120 re f\n");
  // Rotate 90° maps PDF (x, y) to screen (y, x) on this media box.
  if (rotate) streams[1]+="0 1 0 rg 20 12 20 12 re f\n";
  const entries = ["<< /Type /Catalog /Pages 2 0 R >>","<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
    ...[5,6].map(n=>"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 120] /Resources <<>> /Contents "+n+
      " 0 R /PrivateString ("+(n===5?"UNSELECTED-PAGE":"HIDDEN-MARKER")+") /Rotate "+(n===6&&rotate?90:0)+" >>"),
    ...streams.map(s=>"<< /Length "+s.length+" >>\nstream\n"+s+"endstream")];
  let text = "%PDF-1.4\n", pointers = "0000000000 65535 f \n";
  entries.forEach((entry,i)=>{
    pointers += String(text.length).padStart(10,"0")+" 00000 n \n";
    text += (i+1)+" 0 obj\n"+entry+"\nendobj\n";
  });
  const pos=text.length;
  return Buffer.from(text+"xref\n0 7\n"+pointers+"trailer\n<< /Root 1 0 R /Size 7 >>\nstartxref\n"+pos+"\n%%EOF\n");
}

async function approve(page) {
  const check=page.locator('#preview input[type=checkbox]');
  await check.check();
  await page.locator("#preview button.solid").click();
}

test("旧版记录只读，能查看原问、答复和材料，无发送或更正入口",async t=>{
  const {page,requests}=await newPage(t,path=>{
    if (path==="/api/conversations") return {conversations:[{id:"past",title:"历史存档"}]};
    if (path==="/api/conversations/past") return {
      id:"past",revision:1,saved:true,legacy:true,
      turns:[{message:"还能用几天？",number:1,mode:"normal",demo:false,
        materials:[{kind:"text",label:"当时的条款",content:"月底到期"}],
        result:{status:"legacy",answer:"本期会员有效至月底。"}}]
    };
  });
  await page.click("#sessions button");
  await page.locator("#turns article").waitFor();
  assert.match(await page.innerText("#turns"),/还能用几天.*旧版记录.*有效至月底/s);
  assert.ok(await page.isHidden("#composer"));
  assert.ok(await page.isHidden("#v3-tools"));
  await page.click(".question .cite");
  assert.match(await page.innerText("#detail"),/月底到期/);
  await page.keyboard.press("Escape");
  assert.equal(requests.filter(r=>r.path==="/api/start"||r.path==="/api/preview").length,0);
});

test("真实 PDF.js 选页、实色遮盖、撤销及本机保存字节一致",async t=>{
  const {page,requests}=await newPage(t);
  await page.fill("#message","请核对附件");
  await page.setInputFiles("#upload",{name:"SYNTHETIC-PRIVATE.pdf",mimeType:"application/pdf",buffer:samplePdf()});
  await page.getByText("下一页",{exact:true}).click();
  await page.getByText("逐页遮盖",{exact:true}).click();
  const canvas=page.locator(".redaction-canvas");
  await canvas.waitFor();
  const pixel=()=>canvas.evaluate(c=>Array.from(c.getContext("2d").getImageData(c.width/2,c.height/2,1,1).data));
  const draw=async()=>{
    const b=await canvas.boundingBox();
    await page.mouse.move(b.x+b.width*0.7,b.y+b.height*0.7);
    await page.mouse.down();
    await page.mouse.move(b.x+b.width*0.3,b.y+b.height*0.3);
    await page.mouse.up();
  };
  assert.deepEqual(await pixel(),[255,0,0,255]);
  await draw(); assert.deepEqual(await pixel(),[0,0,0,255]);
  await page.getByText("撤销上一次遮盖").click();
  assert.deepEqual(await pixel(),[255,0,0,255]);
  await draw();
  await page.click(".privacy-dialog .primary");
  await page.waitForSelector(".attachment");
  assert.equal(requests.some(r=>r.path==="/api/preview"),false);
  await page.click("#send");await page.waitForSelector("#preview img");
  const image=await page.getAttribute("#preview img","src");
  const payload=requests.find(r=>r.path==="/api/preview").data.attachments;
  assert.deepEqual(payload,[{name:"attachment.png",data:image.split(",")[1],page:2}]);
  assert.equal(JSON.stringify(requests).includes("SYNTHETIC-PRIVATE"),false);
  await approve(page);await page.waitForSelector(".answer");
  await page.waitForSelector("#sessions button");
  assert.equal(requests.filter(r=>r.path==="/api/save").length,0);
  assert.match(new URL(page.url()).search, /chat=[a-f0-9]{32}/);
  await page.reload();await page.click("#sessions button");await page.click(".question .cite");
  assert.equal(await page.getAttribute("#detail img","src"),image);
});

test("90° 旋转页按屏幕坐标遮盖，排除未选页及 PDF 隐藏字符串",async t=>{
  const {page,requests}=await newPage(t);
  await page.fill("#message","请核对附件");
  const pdf=samplePdf(true);
  await page.setInputFiles("#upload",{name:"PRIVATE-ROTATED.pdf",mimeType:"application/pdf",buffer:pdf});
  await page.getByText("下一页",{exact:true}).click();
  await page.getByText("逐页遮盖",{exact:true}).click();
  const canvas=page.locator(".redaction-canvas");
  await canvas.waitFor();
  const b=await canvas.boundingBox();
  assert.ok(Math.abs(b.width/b.height-0.6)<0.005);
  const marker=()=>canvas.evaluate(c=>Array.from(c.getContext("2d").getImageData(c.width*.15,c.height*.15,1,1).data));
  assert.deepEqual(await marker(),[0,255,0,255]);
  await page.mouse.move(b.x+b.width*.08,b.y+b.height*.08);
  await page.mouse.down();
  await page.mouse.move(b.x+b.width*.22,b.y+b.height*.22);await page.mouse.up();
  assert.deepEqual(await marker(),[0,0,0,255]);
  await page.click(".privacy-dialog .primary");
  await page.click("#send");await page.waitForSelector("#preview img");
  const samples=await page.locator("#preview img").evaluate(async img=>{
    await img.decode();
    const c=document.createElement("canvas");c.width=img.naturalWidth;c.height=img.naturalHeight;
    const ctx=c.getContext("2d");ctx.drawImage(img,0,0);
    return [.15,.5].map(p=>Array.from(ctx.getImageData(c.width*p,c.height*p,1,1).data));
  });
  assert.deepEqual(samples,[[0,0,0,255],[255,0,0,255]]);
  const {attachments}=requests.find(x=>x.path==="/api/preview").data;
  assert.equal(attachments.length,1);
  assert.equal(attachments[0].page,2);
  const bytes=Buffer.from(attachments[0].data,"base64");
  assert.equal(bytes.toString("ascii",1,4),"PNG");
  for(const mark of ["UNSELECTED-PAGE","HIDDEN-MARKER"]) {
    assert.ok(pdf.includes(mark));
    assert.ok(!bytes.includes(mark));
    assert.ok(!JSON.stringify(requests).includes(mark));
  }
  assert.ok(!JSON.stringify(requests).includes("PRIVATE-ROTATED"));
});

test("手机截图本机处理，返回修改后只使用新预览",async t=>{
  const {page,requests}=await newPage(t);
  await page.setViewportSize({width:390,height:844});
  const raw = await page.evaluate(()=>{
    const c=document.createElement("canvas");c.width=390;c.height=600;
    const ctx=c.getContext("2d");ctx.fillStyle="#fff";ctx.fillRect(0,0,390,600);
    ctx.fillStyle="black";ctx.fillText("SYNTHETIC-USER",20,30);
    return c.toDataURL().split(",")[1];
  });
  const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
  assert.equal(await fits(),true);
  await page.fill("#message","请核对附件");
  await page.setInputFiles("#upload",{name:"PRIVATE.png",mimeType:"image/png",buffer:Buffer.from(raw,"base64")});
  await page.click(".privacy-dialog .primary");
  await page.click("#send");await page.waitForSelector("#preview img");
  await page.getByText("返回修改").click();await page.waitForSelector("#send:enabled");
  await page.getByText("继续遮盖").click();
  const b=await page.locator(".redaction-canvas").boundingBox();
  await page.mouse.move(b.x+3,b.y+2);
  await page.mouse.down();await page.mouse.move(b.x+135,b.y+45);await page.mouse.up();
  await page.click(".privacy-dialog .primary");
  await page.click("#send");await page.waitForSelector("#preview img");
  const previews=requests.filter(r=>r.path==="/api/preview").map(r=>r.data.attachments[0]);
  assert.notEqual(previews[0].data,previews[1].data);
  assert.equal(previews[1].name,"attachment.png");
  assert.equal(requests.filter(r=>r.path==="/api/discard").length,1);
  assert.equal(requests.filter(r=>r.path==="/api/start").length,0);
  await approve(page);await page.waitForSelector(".answer");
  assert.equal(await fits(),true);
  await page.click("#end");await page.click("#confirm .danger");
  await page.waitForSelector("#welcome");
  assert.equal(await page.locator(".attachment").count(),0);
});

const mockConfig={engine:"v3",demo_only:false,has_key:true,model:"Fake",provider_label:"测试服务",recipient:"model.invalid"};
function mockPreview(data) {
  return {...data,preview_id:"local",history:[],materials:[],documents:[],number:1,
    recipient:"model.invalid",search_recipient:"search.invalid",model:"Fake",
    review_model:"Fake",review_recipient:"model.invalid",expires_in:90,budget:{
      calls:6,output_tokens:16000,total_tokens:120000,request_seconds:85,seconds:240,
      searches:2,pages:4,http_requests:12
    }};
}

test("模拟联网预览、收窄、追加授权与停止，全程零外发",async t=>{
  let approved=false,stopped=false;
  const {page,requests}=await newPage(t,(path,data)=>{
    if(path==="/api/config") return mockConfig;
    if(path==="/api/preview") return mockPreview(data);
    if(path==="/api/start")return {job_id:"test"};
    if(path==="/api/jobs/test")return {status:stopped?"cancelled":approved?"running":"approval",events:[],message:stopped?"已停止":"本机模拟",
      approval:approved?null:{id:"a",kind:"domain",value:"https://source.invalid/new",reason:"模拟新增域名"}};
    if(path==="/api/approve"){approved=true;return {ok:true};}
    if(path==="/api/cancel"){stopped=true;return {ok:true};}
  });
  await page.click("#engine");await page.check('[value="live"]');await page.click("#settings-box .solid");
  await page.fill("#message","需要核对 <img src=x onerror=alert(1)> 的条款");
  await page.click("#scope");await page.fill("[name=service]","Music");
  await page.check("[name=web]");await page.fill("[name=topics]","试用，歌单");await page.click("#scope-box .solid");
  await page.click("#send");await page.getByRole("button",{name:"仅分析所选材料"}).click();
  await page.getByText("不调用外部搜索服务，也不访问公开网站。").waitFor();
  assert.equal(await page.locator("#preview img").count(),0);
  assert.equal(requests.filter(r=>r.path==="/api/preview").at(-1).data.scope.web,false);
  await page.getByText("返回修改").click();
  await page.click("#scope");await page.check("[name=web]");await page.click("#scope-box .solid");
  await page.click("#send");await approve(page);
  await page.getByText("拒绝并继续").click();
  await page.waitForFunction(()=>!document.querySelector("#approval").children.length);
  assert.equal(requests.find(r=>r.path==="/api/approve").data.allow,false);
  await page.click("#stop");await page.waitForSelector("#error");
  assert.match(await page.innerText("#error"),/已停止/);
  assert.equal(requests.filter(r=>r.path==="/api/start").length,1);
});

test("自然提问由模型申请搜索，在窄屏逐次核对查询词并允许或拒绝",async t=>{
  const question="帮我看看网易云音乐有有哪些会员，订阅一个月和一年都要多少钱，哪个更划算";
  const proposals=["网易云音乐 会员 月费 年费","网易云音乐 会员 年付 优惠条件"];
  const decisions=[];
  const {page,requests}=await newPage(t,(path,data)=>{
    if(path==="/api/config") return mockConfig;
    if(path==="/api/preview") return {...mockPreview(data),scope:{...data.scope,auto:data.auto_web}};
    if(path==="/api/start") return {job_id:"research"};
    if(path==="/api/jobs/research") {
      const turn=decisions.length;
      if(turn===proposals.length) return {status:"cancelled",events:[],message:"模拟审批结束"};
      return {status:"approval",events:[],message:"等待确认",
        approval:{id:"proposal-"+turn,kind:"research",value:proposals[turn],reason:"请核对搜索词。"}};
    }
    if(path==="/api/approve") {decisions.push(data);return {ok:true};}
  });
  await page.setViewportSize({width:350,height:690});
  await page.click("#engine");await page.check('[value="live"]');await page.click("#settings-box .solid");
  await page.fill("#message",question);
  await page.click("#send");
  await page.locator("#preview[open]").waitFor();
  const body=requests.find(r=>r.path==="/api/preview").data;
  assert.equal(body.message,question);
  assert.equal(body.auto_web,true);
  assert.deepEqual(body.scope.topics,[]);
  assert.equal(body.scope.web,false);
  assert.equal(requests.some(r=>r.path==="/api/start"),false);
  assert.match(await page.innerText("#preview"),/经你确认后才发给搜索服务/);
  await approve(page);
  const pane=page.locator("#approval");
  for(const [i,query] of proposals.entries()){
    await pane.getByText(query,{exact:true}).waitFor();
    assert.equal(decisions.length,i);
    assert.equal(await pane.locator(".copy").textContent(),query);
    assert.match(await pane.innerText(),/search\.invalid/);
    assert.match(await pane.innerText(),/Exa 获取该结果页的正文副本/);
    assert.ok(await pane.evaluate(p=>p.scrollWidth<=p.clientWidth));
    await pane.getByText(i===0?"允许本次查询":"拒绝并继续").click();
  }
  await page.locator("#error").waitFor();
  assert.deepEqual(decisions,[
    {job_id:"research",approval_id:"proposal-0",allow:true},
    {job_id:"research",approval_id:"proposal-1",allow:false}
  ]);
});

test("修订和复审需单独授权，只展示本轮模型、追加次数和费用提醒",async t=>{
  let answered=false;
  const {page,requests}=await newPage(t,(path,data)=>{
    if(path==="/api/config") return mockConfig;
    if(path==="/api/preview") {
      const p=mockPreview(data);
      p.budget.revision_extension=2;
      return p;
    }
    if(path==="/api/start") return {job_id:"editing"};
    if(path==="/api/jobs/editing") return answered ?
      {status:"cancelled",events:[],message:"模拟审批结束"} :
      {status:"approval",events:[],message:"等待确认",approval:{id:"extra",kind:"revision",
        reason:"剩余次数不足。",value:"本轮最多追加 2 次请求"}};
    if(path==="/api/approve") {answered=true;return {ok:true};}
  });
  await page.click("#engine");await page.check('[value="live"]');await page.click("#settings-box .solid");
  await page.fill("#message","核对年费");
  await page.click("#send");
  await page.locator("#preview[open]").waitFor();
  assert.match(await page.innerText("#preview"),/默认最多 6 次模型请求.*另行询问是否追加最多 2 次模型请求.*未经你同意不会追加/s);
  await approve(page);
  const pane=page.locator("#approval");
  await pane.getByText("停止本轮",{exact:true}).waitFor();
  assert.match(await pane.innerText(),/剩余次数不足.*本轮最多追加 2 次请求.*Fake.*不再联网.*额外费用/s);
  assert.doesNotMatch(await pane.innerText(),/搜索|search\.invalid|Exa/);
  assert.equal(answered,false);
  await pane.getByText("允许修订和复审",{exact:true}).click();
  await page.locator("#error").waitFor();
  assert.deepEqual(requests.filter(r=>r.path==="/api/approve").map(r=>r.data),[
    {job_id:"editing",approval_id:"extra",allow:true}
  ]);
});

test("上一条审批的迟到响应不能清空同一任务的新审批",async t=>{
  let second=false, released=false, done=false;
  const {promise,resolve}=Promise.withResolvers();
  t.after(resolve);
  const {page,requests}=await newPage(t,async (path,data)=>{
    if(path==="/api/config") return mockConfig;
    if(path==="/api/preview") return mockPreview(data);
    if(path==="/api/start") return {job_id:"rapid"};
    if(path==="/api/jobs/rapid") {
      if(done) return {status:"cancelled",events:[],message:"模拟审批结束"};
      return {status:"approval",events:[],message:released?"新审批仍待处理":"本机模拟",approval:second?
        {id:"two",kind:"domain",value:"https://source.invalid/terms",reason:"第二次审批"}:
        {id:"one",kind:"query",value:"Example refund",reason:"第一次审批"}};
    }
    if(path==="/api/approve") {
      if(data.approval_id==="one") {second=true;await promise;}
      else done=true;
      return {ok:true};
    }
  });
  await page.click("#engine");await page.check('[value="live"]');await page.click("#settings-box .solid");
  await page.fill("#message","核对退费条款");
  await page.click("#scope");await page.fill("[name=service]","Example");
  await page.check("[name=web]");await page.click("#scope-box .solid");
  await page.click("#send");await approve(page);
  await page.getByText("允许本次查询").click();
  await page.getByText("第二次审批").waitFor();
  const late=page.waitForResponse(r=>r.url()===base+"/api/approve");
  resolve();
  await (await late).finished();
  released=true;
  await page.getByText("新审批仍待处理").waitFor();
  assert.match(await page.innerText("#approval"),/第二次审批/);
  await page.getByText("拒绝并继续").click();
  await page.locator("#error").waitFor();
  assert.deepEqual(requests.filter(r=>r.path==="/api/approve").map(r=>r.data),[
    {job_id:"rapid",approval_id:"one",allow:true},{job_id:"rapid",approval_id:"two",allow:false}]);
});

test("密钥只发给本机密钥接口，外发前显示主答及审查接收方",async t=>{
  const fake="synthetic-session-value";
  const {page,requests}=await newPage(t,(path,data)=>{
    if(path==="/api/config"||path==="/api/key") return {...mockConfig,has_key:path==="/api/key"};
    if(path==="/api/preview") return mockPreview(data);
  });
  await page.click("#engine");await page.check('[value="live"]');
  await page.fill('[name="key"]',fake);await page.click("#settings-box .solid");
  await page.waitForSelector("#engine.live");
  assert.equal(await page.inputValue('[name="key"]'),"");
  await page.fill("#message","请核对续费条款");
  await page.click("#send");
  await page.locator("#preview[open]").waitFor();
  assert.match(await page.innerText("#preview"),/主模型 · Fake.*model.invalid.*审查模型 · Fake.*model.invalid/s);
  assert.ok(await page.isDisabled("#preview button.solid"));
  await page.getByText("返回修改").click();
  assert.equal(requests.filter(r=>r.path==="/api/start").length,0);
  assert.equal(requests.filter(r=>r.path==="/api/key").length,1);
  assert.ok(!JSON.stringify(requests.filter(r=>r.path!=="/api/key")).includes(fake));
  assert.ok(!await page.evaluate(value=>JSON.stringify([localStorage,sessionStorage]).includes(value),fake));
});
