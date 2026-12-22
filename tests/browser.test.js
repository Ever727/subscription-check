// Offline browser checks. Only the loopback service and synthetic fixtures are reachable.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { execFileSync, spawn } from "node:child_process";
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
  await page.locator("#new:enabled").waitFor();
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

test("恢复已审计算时，正文和明细都保留原始计价单位", async t=>{
  const answer="连续使用6个月，合计102元。";
  const {page}=await newPage(t, path=>{
    if (path==="/api/conversations") return {conversations:[{id:"saved",title:"已审计算"}]};
    if (path==="/api/conversations/saved") return {
      id:"saved",revision:1,saved:true,legacy:false,turns:[{
        message:"6个月多少钱？",materials:[],number:1,mode:"normal",demo:false,model:"模拟模型",
        result:{status:"complete",answer,gaps:[],claims:[{
          text:answer,verdict:"SUPPORTED",evidence:[],calculation:{
            value:"102",currency:"CNY",display_unit:"元",currency_verified:false,
            expression:"p*m+q*(n-m)", assumptions:[], inputs:{
              p:{value:"9",unit:"money"},q:{value:"25",unit:"money"},
              m:{value:"3",unit:"months"},n:{value:"6",unit:"months"}
            }
          }
        }]}
      }]
    };
  });
  await page.locator("#sessions button").click();
  await page.locator("#turns .answer summary").click();
  const body=await page.innerText("#turns .answer");
  assert.ok(body.startsWith(answer));
  assert.match(body,/查看计算 · 102 元/);
  assert.match(body,/p = 9 元/);
  assert.doesNotMatch(body,/CNY|\{amount\}/);
});

function billingClaim({id,label,period,value,rate="",quantity="",condition="",depends=[],derivation="",evidence=[]}) {
  return {verdict:condition ? "CONDITIONAL":"SUPPORTED",text:label+" "+period+"合计"+value+"元。",evidence,
    calculation:{id,value,currency:"CNY",display_unit:"元",currency_verified:false,
      expression:depends.length ? "intro+normal":"price*months",inputs:{},assumptions:[],
      billing:{version:1,plan_id:"P1",line_id:id,role:depends.length ? "total":"line",label,period,
        quantity,unit_price:rate,condition,derivation,depends_on:depends}}};
}

async function openBill(t, turns) {
  const {page} = await newPage(t,path=>{
    if (path==="/api/conversations") return {conversations:[{id:"bill",title:"保存的费用方案"}]};
    if (path==="/api/conversations/bill") return {id:"bill",saved:true,legacy:false,revision:turns.length,
      turns:turns.map(({claims,message,mode="normal",gaps=[]},i)=>({
        message,mode,materials:[],number:i+1,history_size:i,model:"模拟模型",demo:false,
        result:{status:gaps.length ? "partial":"complete",claims,gaps,answer:"未审核的原始草稿"}
      }))};
  });
  await page.locator("#sessions button").click();
  await page.waitForSelector("#turns article");
  return page;
}

test("分段收费表只展示一次，手机可展开已审原句、推导、公式和引用",async t=>{
  const first = billingClaim({id:"P1.K1",label:"起始月费",period:"第1–3个月",rate:"9元/月",quantity:"3个月",value:"27"});
  const later = billingClaim({id:"P1.K2",label:"后续月费",period:"第4–6个月",rate:"25元/月",quantity:"3个月",value:"75",
    derivation:"连续6个月，扣除起始3个月，剩余3个月。",
    evidence:[{kind:"text",turn:1,label:"套餐条款",quote:"之后每月25元。"}]});
  later.calculation.inputs={price:{value:"25",unit:"money"},months:{value:"3",unit:"months"}};
  const total = billingClaim({id:"P1.K3",label:"合计",period:"6个月",value:"102",depends:["P1.K1","P1.K2"]});
  const page=await openBill(t,[{message:"使用6个月需要多少钱？",claims:[first,later,total]}]);
  const table=page.getByRole("table",{name:"费用明细"});
  assert.deepEqual(await table.locator(".billing-amount strong").allTextContents(),["27 元","75 元","102 元"]);
  assert.doesNotMatch(await page.innerText("#turns"),/原始草稿|CNY|\{amount\}/);
  assert.equal(await page.getByText(later.text,{exact:true}).count(),1);
  assert.equal(await page.getByText(later.text,{exact:true}).isVisible(),false);
  await page.setViewportSize({width:375,height:820});
  const button=table.getByRole("button",{name:/后续月费.*计算与依据/});
  await button.click();
  assert.equal(await button.getAttribute("aria-expanded"),"true");
  const detail=table.locator(".billing-details:visible");
  assert.match(await detail.innerText(),/后续月费 第4–6个月合计75元。.*剩余3个月.*price\*months = 75.*price = 25 元/s);
  assert.equal(await page.locator("#feed").evaluate(el=>el.scrollWidth<=el.clientWidth),true);
  await detail.locator(".cite").click();
  assert.equal(await page.innerText("#detail blockquote"),"之后每月25元。");
  await page.keyboard.press("Escape");
  await button.click();
  assert.equal(await button.getAttribute("aria-expanded"),"false");
});

test("已保存的更正结果展示前提和历史引文，另一轮同名编号不能补足缺失的明细",async t=>{
  const initial = billingClaim({id:"P1.K1",label:"月费",period:"首月",value:"25",rate:"25元/月",quantity:"1个月"});
  const condition="假设本次为新开通";
  const fee = billingClaim({id:"P1.K2",label:"开通费",period:"首次",value:"25",rate:"25元",quantity:"1次",condition,
    evidence:[{kind:"text",label:"套餐说明",quote:"一次性开通费25元",historical:true,turn:1}]});
  const amount = billingClaim({id:"P1.K3",label:"首月合计",period:"首月",value:"55",condition,depends:["P1.K1","P1.K2"]});
  const page=await openBill(t,[
    {message:"我准备开通。",claims:[initial]},
    {message:"更正月费，其他条件不变。",mode:"correction",gaps:["月费仍待核实。"],claims:[
      {text:"权益保留至月底。",verdict:"SUPPORTED",evidence:[]},
      {...initial,text:"未获准的新月费",verdict:"INSUFFICIENT"},fee,amount
    ]}
  ]);
  const turn=page.locator("#turns article").last();
  assert.equal(await turn.locator("tbody").count(),1);
  assert.doesNotMatch(await turn.textContent(),/未获准|草稿|55|首月合计/);
  assert.match(await turn.innerText(),/权益保留至月底.*开通费.*25 元.*有条件.*假设本次为新开通.*月费仍待核实/s);
  await turn.locator(".billing-toggle").click();
  await turn.locator(".billing .cite").click();
  assert.match(await page.innerText("#detail"),/历史材料 · 第 1 轮.*一次性开通费25元/s);
});

test("只更正月费后保留原开通费，更正记录和更正依据随明细展示",async t=>{
  // Exercise the actual plan, review and saved JSON schema with the offline client.
  const source=`
import json
from storage.history import snapshot, restore
from tests.acceptance.scenarios import case_input, run_case
turns, previous = [], None
for number, case in enumerate(("F1","F2"),1):
    request = case_input(case)
    previous = run_case(case, previous=previous)
    turns.append(dict(number=number, demo=False, model="Offline", history_size=number-1,
                      result=previous, **{k:request[k] for k in ("message","mode","materials","scope")}))
saved = snapshot({"turns":turns,"revision":2})
print(json.dumps(restore("bill",saved)))
`;
  const env={...process.env};
  delete env.SUBSCRIPTION_MODEL_DEEPSEEK;
  const session=JSON.parse(execFileSync(env.PYTHON || (process.platform==="win32"?"python":"python3"),
    ["-B","-c",source],{env,cwd:fileURLToPath(new URL("../",import.meta.url)),windowsHide:true,encoding:"utf8"}));
  const {page}=await newPage(t,path=>{
    if(path==="/api/conversations") return {conversations:[{id:"bill",title:"已保存的费用"}]};
    if(path==="/api/conversations/bill") return session;
  });
  await page.locator("#sessions button").click();
  const tables=page.getByRole("table",{name:"费用明细"});
  await tables.nth(1).waitFor();
  assert.deepEqual(await tables.first().locator("strong").allTextContents(),["25 元","25 元","50 元"]);
  assert.deepEqual(await tables.last().locator("strong").allTextContents(),["30 元","25 元","55 元"]);
  assert.match(await tables.last().innerText(),/按用户更正/);
  assert.doesNotMatch(await tables.last().innerText(),/有条件/);
  await tables.last().locator(".billing-toggle").first().click();
  await tables.last().locator(".cite:visible").last().click();
  assert.match(await page.innerText("#detail"),/本轮材料 · 第 2 轮.*新值 月费30元/s);
});

test("本机演练、出处回看、历史授权、保存与删除",async t=>{
  const {page,requests}=await newPage(t);
  await page.click("#example"); await page.click("#send");
  await page.waitForSelector("#preview[open]");
  assert.equal(await page.isDisabled("#preview .solid"),true);
  assert.equal(requests.some(r=>r.path==="/api/start"),false);
  assert.match(await page.textContent("#preview"),/16000.*120000/s);
  assert.doesNotMatch(await page.textContent("#preview"),/结构化费用核算/);
  await approve(page);
  await page.waitForSelector("#turns .answer");
  assert.match(await page.innerText("#turns"),/歌单和已保存/);
  await page.locator(".answer .cite").first().click();
  assert.match(await page.innerText("#detail blockquote"),/香港官网/);
  await page.keyboard.press("Escape");
  await page.click("#save"); await page.click("#confirm .solid");
  await page.waitForSelector("#sessions button");
  await page.selectOption("#mode","correction");
  await page.fill("[name=old]","原值 A"); await page.fill("[name=new]","新值 B");
  await page.fill("[name=basis]","材料第 2 页"); await page.fill("#message","请更正");
  await page.check("[name=history]"); await page.click("#send");
  await page.waitForSelector("#preview[open]");
  assert.match(await page.innerText("#preview"),/新值 B.*携带的历史/s);
  await page.keyboard.press("Escape");
  await page.waitForSelector("#send:enabled");
  await page.selectOption("#mode","after"); await page.click("#send");
  assert.match(await page.innerText("#error"),/同一订阅/);
  await page.check("[name=same]"); await page.click("#send");
  await page.waitForSelector("#preview[open]"); await page.keyboard.press("Escape");
  await page.waitForSelector("#send:enabled");
  await page.selectOption("#mode","switch"); await page.click("#send");
  await page.waitForSelector("#preview[open]");
  assert.match(await page.innerText("#preview"),/不携带历史/);
  await page.keyboard.press("Escape");
  await page.reload(); await page.click("#sessions button"); await page.waitForSelector(".answer");
  await page.click("#end"); await page.click("#confirm .danger");
  await page.waitForSelector("#sessions button",{state:"detached"});
  assert.equal(requests.filter(x=>x.path==="/api/start").length,1);
});

test("真实 PDF.js 选页、实色遮盖、撤销及本机保存字节一致",async t=>{
  const {page,requests}=await newPage(t);
  await page.click("#example");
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
  await page.click("#save");await page.click("#confirm .solid");await page.waitForSelector("#sessions button");
  await page.reload();await page.click("#sessions button");await page.click(".question .cite");
  assert.equal(await page.getAttribute("#detail img","src"),image);
});

test("90° 旋转页按屏幕坐标遮盖，排除未选页及 PDF 隐藏字符串",async t=>{
  const {page,requests}=await newPage(t);
  await page.click("#example");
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
  await page.click("#example");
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

test("模拟联网预览、收窄、追加授权与停止，全程零外发",async t=>{
  let approved=false,stopped=false;
  const {page,requests}=await newPage(t,(path,data)=>{
    if(path==="/api/config") return {demo_only:false,has_key:true,model:"Fake"};
    if(path==="/api/preview") return {...data,preview_id:"local",history:[],materials:[],recipient:"model.invalid",
      search_recipient:"search.invalid",model:"Fake",budget:{calls:6,output_tokens:16000,total_tokens:120000},expires_in:90};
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
  await page.click("#send");await page.getByText("仅分析所选材料").click();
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

test("上一条审批的迟到响应不能清空同一任务的新审批",async t=>{
  let second=false, released=false, done=false;
  const {promise,resolve}=Promise.withResolvers();
  t.after(resolve);
  const {page,requests}=await newPage(t,async (path,data)=>{
    if(path==="/api/config") return {demo_only:false,has_key:true,model:"Fake"};
    if(path==="/api/preview") return {...data,preview_id:"local",history:[],materials:[],recipient:"model.invalid",
      search_recipient:"search.invalid",model:"Fake",budget:{calls:6,output_tokens:16000,total_tokens:120000},expires_in:90};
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

test("模拟密钥、追加主题、带前提的费用、未决问题和依据分开呈现",async t=>{
  const fake="synthetic-session-value";
  let allowed=false, draft;
  const {page,requests}=await newPage(t,(path,data)=>{
    if(path==="/api/config"||path==="/api/key") return {demo_only:false,has_key:path==="/api/key",model:"Fake"};
    if(path==="/api/preview") {
      draft={...data,billing:true,preview_id:"preview-local",history:[],materials:[],recipient:"model.invalid",
        search_recipient:"search.invalid",model:"Fake",budget:{calls:6,output_tokens:16000,total_tokens:120000},expires_in:90};
      return draft;
    }
    if(path==="/api/start") return {job_id:"local"};
    if(path==="/api/approve") {allowed=data.allow;return {ok:true};}
    if(path==="/api/jobs/local") {
      if(!allowed) return {status:"approval",message:"申请新主题",events:[],
        approval:{id:"b",kind:"query",value:"Software refund",reason:"核对退款条件"}};
      const evidence=[{kind:"user",turn:1,label:"用户原话",quote:"每席年付 96 美元"}];
      const calculation={expression:"96 × 3 + 18",currency:"USD",value:"306",inputs:{
        seats:{unit:"count",value:3}},assumptions:["首次开通一个团队"]};
      const claims=[{verdict:"CONDITIONAL",text:"若首次开通一个团队，实付 306 美元。",evidence,calculation}];
      return {status:"complete",events:[],result:{id:draft.id,saved:false,revision:1,
        turns:[{number:1,demo:false,model:"Fake",mode:"normal",scope:draft.scope,message:draft.message,materials:[],
          result:{status:"partial",claims,gaps:["退款仍需核对。"],answer:"不应展示的原始草稿"}}]}};
    }
  });
  await page.click("#engine");await page.check('[value="live"]');
  await page.fill('[name="key"]',fake);await page.click("#settings-box .solid");
  await page.waitForSelector("#engine.live");
  assert.equal(await page.inputValue('[name="key"]'),"");
  await page.fill("#message","3 人每席年付 96 美元，另收团队开通费 18 美元。首次实付多少？");
  await page.click("#scope");await page.fill("[name=service]","Software");
  await page.check("[name=web]");await page.click("#scope-box .solid");
  await page.click("#send");
  await page.locator("#preview").getByText("结构化费用核算 · 逐项检查计费区间和来源",{exact:true}).waitFor();
  await approve(page);
  await page.getByText("Software refund",{exact:true}).waitFor();
  await page.getByText("允许本次查询").click();
  await page.waitForSelector(".answer .badge");
  assert.match(await page.innerText("#turns"),/若首次开通一个团队，实付 306 美元/);
  assert.match(await page.innerText(".gap"),/退款/);
  assert.doesNotMatch(await page.innerText("#turns"),/原始草稿/);
  await page.click(".answer summary");
  assert.match(await page.innerText(".answer details"),/假设.*首次开通一个团队/);
  await page.click(".answer .cite");
  assert.match(await page.innerText("#detail blockquote"),/每席年付 96 美元/);
  assert.equal(requests.filter(r=>r.path==="/api/key").length,1);
  assert.ok(!JSON.stringify(requests.filter(r=>r.path!=="/api/key")).includes(fake));
  assert.ok(!await page.evaluate(value=>JSON.stringify([localStorage,sessionStorage]).includes(value),fake));
});
