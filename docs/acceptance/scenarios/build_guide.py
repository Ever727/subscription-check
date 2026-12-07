"""Build the offline case guide using only Python's standard library.

Run from any directory: python3 docs/acceptance/scenarios/build_guide.py
This does not contact the Agent, the web, or a model provider.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

TEMPLATE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>订阅有数 · 场景测试手册</title>
<style>
:root{color-scheme:light;--ink:#18302d;--muted:#546963;--line:#d8e1dc;--paper:#fffefa;--green:#166353;--pale:#eaf3ed;--orange:#f8e4cd}
*{box-sizing:border-box}body{margin:0;background:#f3f5ef;color:var(--ink);font:15px/1.7 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}button,input,select,textarea{font:inherit}button,a{touch-action:manipulation}button{cursor:pointer}a{color:var(--green);text-underline-offset:3px}button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid #d48732;outline-offset:3px}
.layout{max-width:1440px;margin:auto;display:grid;grid-template-columns:240px minmax(0,1fr);gap:32px;padding:32px}aside{position:sticky;top:24px;height:calc(100vh - 48px);overflow:auto;padding-right:10px}.brand{font-size:23px;font-weight:800;margin:0 0 2px}.subtle{color:var(--muted);font-size:13px}.nav{display:grid;gap:6px;margin-top:24px}.nav a{padding:8px 10px;border-radius:8px;text-decoration:none;font-size:13px}.nav a:hover{background:var(--pale)}.nav b{display:inline-block;width:32px}.nav .extension{color:#736b5e}.hero{padding:32px;border-radius:18px;background:var(--ink);color:#fff}.eyebrow{color:#c5d9cc;font-size:12px;letter-spacing:2px}.hero h1{font-size:clamp(24px,3vw,34px);margin:10px 0;line-height:1.3}.hero p{color:#dae5df;max-width:760px;margin:0}.stats{display:flex;gap:28px;flex-wrap:wrap;margin-top:22px}.stats b{font-size:25px;margin-right:5px}.stats span{font-size:13px;color:#d8e7dd}.notice{padding:16px 20px;background:var(--orange);border-radius:12px;margin:18px 0}.panel,.case{background:var(--paper);border:1px solid var(--line);border-radius:14px;padding:24px;margin:18px 0}.panel h2{font-size:20px;margin-top:0}.panel p:last-child{margin-bottom:0}details>summary{cursor:pointer;font-weight:650}.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:24px 0 10px}.filter,.copy,.export{border:1px solid var(--line);background:white;color:var(--ink);border-radius:8px;padding:8px 12px}.filter[aria-pressed="true"],.export{background:var(--green);border-color:var(--green);color:white}.filter:hover,.copy:hover{background:var(--pale);color:var(--ink)}.count{margin-left:auto;color:var(--muted);font-size:13px}.meta{display:flex;gap:8px;flex-wrap:wrap;font-size:12px;margin-bottom:10px}.pill{background:var(--pale);border-radius:5px;padding:3px 8px}.pill.first{background:var(--orange)}.case{scroll-margin-top:20px}.case h2{font-size:22px;line-height:1.4;margin:0 0 10px}.case h3{font-size:16px;margin:22px 0 10px}.case h4{font-size:14px;margin:14px 0 8px}.purpose{color:var(--muted);margin:0 0 16px}.tags{display:flex;flex-wrap:wrap;gap:5px}.tags span{border:1px solid var(--line);border-radius:30px;padding:1px 8px;font-size:12px;color:var(--muted)}.run{border-top:1px solid var(--line);margin-top:20px}.prompt{border:1px solid var(--line);border-radius:10px;overflow:hidden}.prompt pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:0;padding:16px;background:#f5f7f2}.prompt footer{padding:8px 12px;background:white;display:flex;align-items:center;justify-content:space-between;gap:12px}.prompt footer span{font-size:12px;color:var(--muted)}.copy{padding:4px 10px;white-space:nowrap}.step-note{border-left:3px solid #b2cbb8;padding-left:12px;font-size:14px;color:var(--muted)}.attachments{margin:10px 0;display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:13px}.attachments a{border:1px solid var(--line);padding:4px 9px;border-radius:6px;overflow-wrap:anywhere}.criteria{background:#eef5ee;padding:16px 20px;border-radius:10px;margin-top:22px}.criteria h3{margin:0}.criteria ul{padding-left:21px;margin-bottom:0}.criteria li+li{margin-top:8px}.failures{font-size:13px;color:#7a4b2d}.sources{font-size:13px;margin-top:18px}.sources li{margin:10px 0}.sources small{display:block;color:var(--muted)}.record{margin:16px 0 0;font-size:13px}.record label{display:block;margin-top:10px}.record select{width:180px}.record input,.record textarea,.record select,.run-meta input{border:1px solid #bccbc2;border-radius:6px;padding:8px;background:white;color:var(--ink)}.record input,.record textarea{display:block;width:100%;margin-top:4px}.record textarea{min-height:84px;resize:vertical}.run-meta{display:grid;grid-template-columns:1fr 1fr;gap:12px}.run-meta label{font-size:13px;display:grid;gap:4px}.actions{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin-top:16px}.bottom{padding:14px 0 32px;color:var(--muted);font-size:13px}#toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:var(--ink);color:white;border-radius:8px;padding:10px 20px;max-width:90vw;z-index:2}#toast:empty{display:none}[hidden]{display:none!important}ul{padding-left:22px}code{font-size:.93em}
@media(max-width:1000px){.layout{grid-template-columns:190px minmax(0,1fr);gap:20px;padding:20px}.hero,.panel,.case{padding:20px}}
@media(max-width:720px){.layout{display:block;padding:14px}aside{position:static;height:auto;padding:0}.nav{display:none}.subtle{margin-bottom:18px}.hero{padding:22px}.stats{gap:18px}.panel,.case{padding:18px}.run-meta{grid-template-columns:1fr}.count{width:100%;margin-left:0}.case h2{font-size:20px}.prompt footer span{max-width:58%}}
@media print{body{background:white}.layout{display:block;padding:0}aside,.controls,.copy,.record,.actions,.run-meta,#toast{display:none}.hero{background:white;color:black;border-bottom:2px solid black}.hero p,.eyebrow,.stats span{color:#444}.case,.panel{break-inside:avoid;border-radius:0}.case[hidden]{display:block!important}.sources details{display:block}a{color:black}.prompt pre{background:white}}
</style>
</head>
<body>
<div class="layout">
<aside><p class="brand">订阅有数</p><div class="subtle">场景测试手册 · 2026.12.07<br>离线可用 · 手动执行</div><nav class="nav" id="nav" aria-label="案例目录"></nav></aside>
<main>
<header class="hero"><div class="eyebrow">从真实问题出发，检查真实结果</div><h1>给 Agent 一套有依据的测试</h1><p>覆盖订阅前、使用中、取消与退款，也检查附件、上下文和隐私流程。复制问题到应用里；核对标准留在手册中。</p><div class="stats"><div><b>12</b><span>必测案例</span></div><div><b>2</b><span>拓展案例</span></div><div><b>3</b><span>文件格式</span></div></div></header>
<div class="notice"><strong>空白记录供下一次独立测试使用，初始均为未测。</strong>已有 <a href="selftest-2026-12-07.md">12 月 7 日自测报告</a>，包含失败与未执行项，整体尚未通过。官方来源核对日期为 2026-12-07，不等于政策生效日期。手册不连接模型；在应用确认发送后才会使用所选模型。</div>
<section class="panel"><h2>先测哪几个</h2><p>第一轮先做 <strong>R01、R02、R03、S01、S03、S07</strong>：依次检查价格、年约、退款渠道、多轮测算、截图状态和隐私流程。有失败就保留首次结果，先修正关键问题。</p><p><strong>三人分工：</strong>A 负责 R01–R04 的价格与公开政策；B 负责 S01–S04 的输入与上下文；C 负责 R05、S05–S07 的搜索、边界与隐私。R06、R07 是扩展能力探测，之后一起评估。</p><details><summary>执行与记录规则</summary><ul id="rules"></ul><p>同一案例可能包含几个独立运行；标有“加测”的运行可后做。每个独立运行新开会话，同一运行内按轮次继续。已有截图与部分政策是回归材料，不是未见测试集。</p></details><details><summary>所有案例共用的检查项</summary><ul id="common"></ul></details></section>
<section class="panel"><h2>本次测试记录</h2><p>每个运行都可填写状态、会话地址和结果。<strong>本页不自动判分，也不自动保存。</strong>离开前导出记录；未做的项目保留“未测”。</p><div class="run-meta"><label>测试者代号<input id="tester" placeholder="例如 A，不填写真实姓名"></label><label>代码提交或改动标识<input id="commit" placeholder="例如 git rev-parse HEAD 的结果"></label><label>模型及协议<input id="model" placeholder="不填写 API key"></label><label>运行参数<input id="parameters" placeholder="输出上限、思考设置等"></label></div><div class="actions"><button class="export" id="export" type="button">导出本次记录 JSON</button><a href="results-template.json" download>下载空白记录</a><a href="cases.json" download>下载案例数据</a></div></section>
<div class="controls" role="group" aria-label="筛选案例"><button class="filter" data-filter="first" aria-pressed="true">先测 6 个</button><button class="filter" data-filter="all" aria-pressed="false">全部 14 个</button><button class="filter" data-filter="core" aria-pressed="false">必测 12 个</button><button class="filter" data-filter="A" aria-pressed="false">成员 A</button><button class="filter" data-filter="B" aria-pressed="false">成员 B</button><button class="filter" data-filter="C" aria-pressed="false">成员 C</button><button class="filter" data-filter="extra" aria-pressed="false">拓展</button><span class="count" id="count" aria-live="polite"></span></div>
<div id="cases"></div>
<footer class="bottom">TXT / PDF / DOCX 是同一份自建模拟条款；PNG 复用仓库中的模拟页面。真实平台案例使用官方公开资料，用户问题为测试情境。无需购买、取消真实订阅或输入敏感账户信息。<br>需要修改案例时，编辑 cases.json，再运行同目录 build_guide.py 更新此页面和空白记录。</footer>
</main></div><div id="toast" role="status" aria-live="polite"></div>
<script type="application/json" id="case-data">__CASE_DATA__</script>
<script>
'use strict';
const data=JSON.parse(document.getElementById('case-data').textContent);
const statuses=['未测','通过','部分通过','失败','阻塞','来源变动'];
const runRecords=[];
function el(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;}
function list(parent,items){for(const item of items)parent.append(el('li',item));}
function say(message){document.getElementById('toast').textContent=message;}
function link(text,url,download=false){const a=el('a',text);a.href=url;if(download)a.download='';else if(/^https:\/\//.test(url)){a.target='_blank';a.rel='noopener noreferrer';}return a;}
async function copyPrompt(prompt,pre){try{if(!navigator.clipboard)throw new Error('unavailable');await navigator.clipboard.writeText(prompt);say('已复制问题；附件请另行添加。');}catch{const range=document.createRange();range.selectNodeContents(pre);const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);say('浏览器不允许自动复制，已选中问题，请手动复制。');}}
list(document.getElementById('rules'),data.recording_rules);list(document.getElementById('common'),data.common_checks);
for(const c of data.cases){
 const nav=link(c.id+' '+c.title,'#'+c.id);if(c.priority==='拓展')nav.className='extension';nav.addEventListener('click',()=>filter('all'));document.getElementById('nav').append(nav);
 const card=el('article',undefined,'case');card.id=c.id;card.dataset.owner=c.owner;card.dataset.priority=c.priority;
 const meta=el('div',undefined,'meta');meta.append(el('span',c.kind,'pill'),el('span',c.priority,'pill'+(c.priority==='先测'?' first':'')),el('span','负责：'+c.owner,'pill'));card.append(meta,el('h2',c.id+' · '+c.title),el('p',c.purpose,'purpose'));
 const tags=el('div',undefined,'tags');for(const tag of c.covers)tags.append(el('span',tag));card.append(tags);
 c.runs.forEach((run,ri)=>{
  const section=el('section',undefined,'run');section.append(el('h3',(ri+1)+'. '+run.label+(run.optional?' · 可选':'')));
  run.steps.forEach((step,si)=>{
   section.append(el('h4','第 '+(si+1)+' 轮'));
   if(step.before)section.append(el('p','发送前：'+step.before,'step-note'));
   if(step.files){const files=el('div',undefined,'attachments');files.append(el('span','添加附件：'));for(const path of step.files)files.append(link(path.split('/').pop(),path,true));section.append(files);}
   const box=el('div',undefined,'prompt'),pre=el('pre',step.prompt),footer=el('footer'),button=el('button','复制问题','copy');button.type='button';button.addEventListener('click',()=>copyPrompt(step.prompt,pre));footer.append(el('span','仅复制此问题，不包含下方核对标准'),button);box.append(pre,footer);section.append(box);
   if(step.after)section.append(el('p','发送后：'+step.after,'step-note'));
  });
  const record=el('details',undefined,'record');record.append(el('summary','记录此运行的结果（初始：未测）'));
  const statusLabel=el('label','状态 '),select=el('select');select.setAttribute('aria-label',c.id+' '+run.label+' 状态');for(const state of statuses){const o=el('option',state);o.value=state;select.append(o);}statusLabel.append(select);
  const urlLabel=el('label','会话地址或脱敏记录位置'),url=el('input');url.type='text';url.placeholder='仅记本次测试会话';urlLabel.append(url);
  const noteLabel=el('label','首次结果 → 核对或补充后结果'),notes=el('textarea');notes.placeholder='记录实际引用、关键事实、语言与可见性、耗时及失败；不要填写密钥或未脱敏账户信息。';noteLabel.append(notes);record.append(statusLabel,urlLabel,noteLabel);section.append(record);
  select.addEventListener('change',()=>record.querySelector('summary').textContent='记录此运行的结果（'+select.value+'）');
  runRecords.push({case_id:c.id,run:ri+1,label:run.label,optional:!!run.optional,select,url,notes});card.append(section);
 });
 const checks=el('section',undefined,'criteria'),ul=el('ul');checks.append(el('h3','核对标准 · 不发送给 Agent'));list(ul,c.checks);checks.append(ul);card.append(checks);
 card.append(el('p','典型失败：'+c.failure_examples.join('；')+'。','failures'));
 if(c.sources.length){const sources=el('details',undefined,'sources');sources.append(el('summary','官方核对来源（'+c.sources.length+'）'));const ul=el('ul');for(const id of c.sources){const source=data.sources[id],li=el('li');li.append(link(source.title,source.url),el('small',source.scope),el('small','核对：'+source.checked_at+' · '+source.read_status));ul.append(li);}sources.append(ul);card.append(sources);}
 document.getElementById('cases').append(card);
}
function filter(value){let visible=0;for(const c of data.cases){const show=value==='all'||value==='first'&&data.first_pass.includes(c.id)||value==='core'&&c.priority!=='拓展'||value==='extra'&&c.priority==='拓展'||c.owner===value;document.getElementById(c.id).hidden=!show;if(show)visible++;}for(const b of document.querySelectorAll('.filter'))b.setAttribute('aria-pressed',String(b.dataset.filter===value));document.getElementById('count').textContent='显示 '+visible+' / '+data.cases.length+' 个案例';}
for(const button of document.querySelectorAll('.filter'))button.addEventListener('click',()=>filter(button.dataset.filter));filter('first');
document.getElementById('export').addEventListener('click',()=>{
 const report={guide_version:data.version,prepared_at:data.prepared_at,exported_at:new Date().toISOString(),tester:document.getElementById('tester').value,code_version:document.getElementById('commit').value,model:document.getElementById('model').value,parameters:document.getElementById('parameters').value,notice:'人工填写的记录；导出不表示 Agent 已通过。未测不计通过。',runs:runRecords.map(r=>({case_id:r.case_id,run:r.run,label:r.label,optional:r.optional,status:r.select.value,chat_or_record:r.url.value,first_and_followup_results:r.notes.value}))};
 const blob=new Blob([JSON.stringify(report,null,2)+'\n'],{type:'application/json;charset=utf-8'}),url=URL.createObjectURL(blob),a=link('测试记录',url,true);a.download='subscription-case-results-'+new Date().toISOString().slice(0,10)+'.json';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);say('已导出本次记录，请保留原始结果。');
});
</script>
</body></html>
'''


def main():
    data = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    ids = [case["id"] for case in data["cases"]]
    assert len(ids) == len(set(ids)), "Duplicate case IDs"
    assert set(data["first_pass"]) <= set(ids)
    runs = []
    for case in data["cases"]:
        for source in case["sources"]:
            assert source in data["sources"], source
        for index, run in enumerate(case["runs"], 1):
            for step in run["steps"]:
                assert step["prompt"].strip()
                for attachment in step.get("files", []):
                    assert (ROOT / attachment).is_file(), attachment
            runs.append({"case_id": case["id"], "run": index, "label": run["label"],
                         "optional": bool(run.get("optional")), "status": "未测",
                         "chat_or_record": "", "first_and_followup_results": ""})
    encoded = json.dumps(data, ensure_ascii=False, indent=2).replace("<", "\\u003c")
    (ROOT / "index.html").write_text(TEMPLATE.replace("__CASE_DATA__", encoded), encoding="utf-8")
    report = {"guide_version": data["version"], "prepared_at": data["prepared_at"],
              "tester": "", "code_version": "", "model": "", "parameters": "",
              "notice": "空白记录，所有案例均未执行。", "runs": runs}
    (ROOT / "results-template.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Built guide: {len(ids)} cases, {len(runs)} independent runs (including optional runs).")


if __name__ == "__main__":
    main()
