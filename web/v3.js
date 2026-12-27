// Task navigation and local memory operations. Neither opens a model request.
import { $, action, decision, el, group, scopeLabel, setupDialog } from "./ui.js";
import { detail } from "./turns.js";
import { memorySection, MODES, showMaterial } from "./privacy.js";

export const taskOf = session => session.tasks[session.active_task];
export const taskLabel = task => task.title || scopeLabel(task.scope || {}) || "当前任务";

export function currentTurns(session, demo, scope, recipient, model, profileId="") {
  if (!session || session.legacy) return [];
  const task=taskOf(session);
  if (task.demo!==demo || !demo && task.recipient!==recipient) return [];
  if (["service","channel","plan","region"].some(key=>
    task.scope[key] && scope[key] && task.scope[key].toLowerCase()!==scope[key].toLowerCase())) return [];
  const turns=session.turns.filter(t=>t.task_id===session.active_task);
  if (!demo && [task, ...turns].some(item=>
    (item.profile_id || "")!==profileId || item.model && model && item.model!==model)) return [];
  return turns;
}

export function showChanges(list, session, selected) {
  for (const event of session.events) {
    if (event.task_id!==session.active_task || event.action!=="correct" || !event.active) continue;
    const row = el("label","","tick selected-change");
    const check = el("input");
    check.type = "checkbox"; check.name = "selected_correction"; check.value = event.id;
    check.checked = true;
    row.dataset.turn = event.turn;
    row.hidden = !selected.includes(event.turn);
    row.append(check,el("span","第 " + event.turn + " 轮更正 · " + event.new));
    list.append(row);
  }
}

export async function pickTask(session,signal) {
  const d=$("v3-dialog");
  setupDialog(d,"订阅任务");
  const body=el("div","","dialog-body");
  body.append(el("p","不同任务的材料和记忆分别保存。切换任务只会更改当前会话。","note"));
  for (const task of Object.values(session.tasks)) {
    const count = session.turns.filter(t=>t.task_id===task.id).length;
    const current = session.active_task===task.id;
    const b = action("",()=>d.close(task.id),"task-option");
    b.append(el("strong",taskLabel(task)),el("small",(current?"当前 · ":"")+count+" 轮"));
    b.disabled=current;
    body.append(b);
  }
  const label=el("label","新任务名称（选填）");
  const title=el("input");
  title.maxLength=40; title.placeholder="例如，云盘续费"; title.autocomplete="off";
  label.append(title); body.append(el("hr"),label);
  const controls=el("div","","actions");
  controls.append(action("取消",()=>d.close()),action("新建任务",()=>d.close("create"),"solid"));
  d.append(body,controls);
  const key=await decision(d,signal);
  if (signal.aborted || !key || key==="cancel") return;
  if (key==="create") return title.value.trim() ? {title:title.value.trim()} : {};
  if (Object.hasOwn(session.tasks,key)) return {task_id:key};
}

function taskSources(session,taskId) {
  return session.turns.filter(t=>t.task_id===taskId).flatMap(t=>t.sources);
}

function correctionSource(record) {
  return {id:record.id,turn:record.turn,kind:"correction",label:record.active?"用户更正":"已撤回的用户更正",
    content:record.new,basis:record.basis,corrects:record.source_id,region:record.region,offset:record.offset};
}

function openSource(source) {
  if (!source) return detail("未能定位原件",el("p","请回到历史会话中核对。"));
  return detail("第 " + source.turn + " 轮 · " + source.id,showMaterial(source));
}

export function locations(source,old,edits) {
  if (!old || source.kind==="image") return [];
  const text=Array.from(source.content), size=Array.from(old).length;
  const blocked=edits.filter(e=>e.active && e.source_id===source.id && Number.isInteger(e.offset))
    .map(e=>[e.offset,e.offset + Array.from(e.old).length]);
  for (const [start,end] of blocked) text.fill("█",start,end);
  const positions=[];
  for (let i=source.content.indexOf(old); i!==-1; i=source.content.indexOf(old,i+1)) {
    const offset=Array.from(source.content.slice(0,i)).length;
    if (blocked.some(([start,end])=>offset < end && offset+size > start)) continue;
    positions.push({offset,label:"第 "+(offset+1)+" 字 · "+text.slice(Math.max(0,offset-12),offset+size+12).join("")});
    if (positions.length>100) break;
  }
  return positions;
}

function editor(session, source, controls, finish) {
  const form=el("form","","memory-editor");
  form.append(el("h3","更正识别 · "+source.id),showMaterial(source),
    el("p","更正后仍保留原件，旧值退出后续分析，已有回答仅保留为历史。","note"));
  function field(name,text,limit) {
    const label=el("label",text), input=el("input");
    input.name=name; input.required=true; input.maxLength=limit; input.autocomplete="off";
    label.append(input); form.append(label);
    return input;
  }
  const old=field("old","原值",300);
  const image=source.kind==="image";
  if (image) field("region","图中的位置",100);
  else {
    const label=el("label","原值位置"), select=el("select");
    select.name="offset"; select.required=true; label.append(select); form.append(label);
    old.oninput=()=>{
      const positions=locations(source,old.value.trim(),session.events);
      select.replaceChildren();
      if (positions.length!==1) select.add(new Option(!positions.length ? "输入原值后选择位置" :
        positions.length>100 ? "符合的位置太多，请补充前后文" : "请选择准确位置",""));
      if (positions.length<=100) for (const item of positions) select.add(new Option(item.label,item.offset));
    };
    old.oninput();
  }
  field("new","新值",300); field("basis","更正依据",500);
  const apply=el("button","核对更正","solid"); apply.type="submit";
  controls.append(apply);
  form.append(controls);
  form.onsubmit=e=>{
    e.preventDefault();
    const data=Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,v.trim()]));
    if (Object.values(data).some(v=>!v)) return;
    if (!image) data.offset=Number(data.offset);
    finish({action:"correct",source_id:source.id,version:source.version,...data});
  };
  return form;
}

// Return an operation only after an explicit choice. The caller confirms and commits to this session.
export async function memoryDialog(session,signal,trial=false) {
  const d=$("v3-dialog"), task=taskOf(session);
  setupDialog(d,"记忆与更正");
  const body=el("div","","dialog-body");
  const controls=el("div","","actions");
  controls.append(action("关闭",()=>d.close()));
  const sources=taskSources(session,task.id);
  const changes=session.events.filter(e=>e.action==="correct" && e.task_id===task.id);
  const all=[...sources,...changes.map(correctionSource)];
  let proposal;
  const finish=value=>{ proposal=value; d.close("change"); };
  const location = trial ? "更改保存在试用服务器内存中。" : "仅在本机查看和修改。";
  body.append(el("p",taskLabel(task)+" · "+location+"下一轮发送范围以预览为准。","note"));
  const memo=memorySection({...task,open_questions:[]},{
    state(fact) {
      if (fact.status==="superseded" && changes.some(c=>c.active && fact.sources.includes(c.source_id))) return "已更正";
      if (fact.kind==="correction" && fact.status==="active") return "用户更正";
    },
    row(row,fact) {
      for (const id of fact.sources) row.append(action(id,()=>openSource(all.find(s=>s.id===id)),"cite"));
      if (fact.kind!=="correction" && ["active","disputed","uncertain"].includes(fact.status))
        row.append(action("停用记忆",()=>finish({action:"withdraw",fact_id:fact.id}),"small-button"));
    },
  });
  const pending=task.question_groups ?? (task.open_questions?.length ?
    [{turn:0,items:task.open_questions}] : []);
  for (const group of pending) {
    const row=el("section","","memory-fact");
    row.append(el("strong",(group.turn ? "第 "+group.turn+" 轮" : "历史记录")+" · 待核事项"));
    for (const question of group.items) row.append(el("p",question));
    row.append(action("移除待核事项",()=>finish({action:"dismiss_questions",turn:group.turn}),"small-button"));
    memo.append(row);
  }
  if (task.previous_summary?.text) {
    const prior=task.previous_summary, box=el("details","","memory-fact");
    box.append(el("summary",(prior.turn ? "第 "+prior.turn+" 轮" : "历史")+"摘要 · 未刷新，不随本轮发送"),
      el("p",prior.text,"copy"));
    memo.append(box);
  }
  if (!memo.childElementCount) memo.append(el("p","还没有可复用的记忆。","note"));
  body.append(memo);
  if (changes.length) body.append(el("h3","用户更正"));
  for (const c of changes) {
    const row=el("div","","memory-fact");
    row.append(el("strong",c.source_id+" · "+c.old+" → "+c.new),el("p",c.basis,"note"));
    if (c.active) row.append(action("撤回更正",()=>finish({action:"revoke",event_id:c.id}),"cite"));
    else row.append(el("small","已撤回"));
    body.append(row);
  }
  if (sources.length) body.append(el("h3","原始材料 · "+sources.length+" 份"));
  for (const src of [...sources].reverse()) {
    const row=el("div","","source-entry");
    row.append(action("第 "+src.turn+" 轮 · "+src.id+" · "+src.label,()=>openSource(src),"cite"));
    if (src.kind!=="correction") row.append(action("更正识别",()=>{
      const form=editor(session,src,controls,finish);
      body.replaceChildren(form); body.scrollTop=0;
      form.elements.old.focus({preventScroll:true});
    },"small-button"));
    body.append(row);
  }
  d.append(body,controls);
  if (await decision(d,signal)==="change") return proposal;
}

export function locateV3(ref,turn,session) {
  if (!Number.isInteger(ref.turn) || ref.turn>turn.number) return;
  const id=ref.source_id || ref.label.split(".")[0];
  const row=session.turns.find(t=>t.task_id===turn.task_id && t.number===ref.turn);
  if (!row) return;
  const items=row.sources.filter(s=>s.id===id);
  for (const event of session.events)
    if (event.task_id===turn.task_id && event.action==="correct" && event.turn===ref.turn && event.id===id)
      items.push(correctionSource(event));
  if (items.length!==1) return;
  const item=items[0];
  if (ref.kind && item.kind!==ref.kind || (item.version??1)!==(ref.source_version??1)) return;
  if (Number.isInteger(ref.start) && Number.isInteger(ref.end) && item.kind!=="image") {
    const chars=Array.from(item.content);
    if (ref.start<0 || ref.end<=ref.start || ref.end>chars.length) return;
    return {...item,content:chars.slice(ref.start,ref.end).join(""),label:item.label+" · 引用片段"};
  }
  return item;
}

const headings = new Map([
  ["## 条款细节","zh"], ["## 操作步骤","zh"],
  ["## Policy details","en"], ["## Steps","en"],
]);

// Never infer a safe stopping point from length, keywords or old saved answers.
export function answerSections({answer,review}) {
  const lines=answer.split(/\r\n?|\n/u);
  const full=[{lines}];
  if (review?.decision!=="approve" || review.fold_details!==true ||
      (review.scope!==undefined && review.scope!=="full")) return full;

  let current={lines:[]}, language;
  const sections=[current];
  for (const line of lines) {
    const heading=line.trim();
    if (!heading.startsWith("#")) {
      current.lines.push(line);
      continue;
    }
    const lang=headings.get(heading), title=heading.slice(3);
    if (!lang || (language && language!==lang) || sections.some(s=>s.title===title)) return full;
    language=lang;
    current={title,lines:[]};
    sections.push(current);
  }
  return sections.every(s=>s.lines.some(line=>line.trim())) ? sections : full;
}

function renderAnswer(turn,session) {
  const answer=el("div","","answer");
  const refs=new Map((turn.result.citations || []).map(ref=>["〔"+ref.label+"〕",ref]));
  for (const {title,lines} of answerSections(turn.result)) {
    const section=title ? group(title) : answer;
    if (title) answer.append(section);
    renderLines(section,lines,refs,turn,session);
  }
  return answer;
}

// Only known references become buttons. HTML and link syntax remain plain
// text, including inside emphasis and disclosures.
function renderLines(section,lines,refs,turn,session) {
  let block;
  for (const line of lines) {
    if (!line.trim()) { block=null; continue; }
    const bullet=line.match(/^\s*[-+*•]\s+(?=\S)/u);
    const tag=bullet ? "ul" : "p";
    if (block?.localName!==tag) {
      block=el(tag);
      section.append(block);
    }
    const row=bullet ? el("li") : block;
    if (bullet) block.append(row);
    else if (row.hasChildNodes()) row.append("\n");
    const content=bullet ? line.slice(bullet[0].length) : line;
    for (const [i,part] of content.split(/(\*\*.*?\*\*)/u).entries()) {
      if (!part) continue;
      const bold=i%2===1 && part.slice(2,-2).trim();
      const parent=bold ? el("strong") : row;
      if (bold) row.append(parent);
      for (const text of (bold ? part.slice(2,-2) : part).split(/(〔[^〔〕\n]+〕)/u)) {
        const ref=refs.get(text);
        if (!ref) { parent.append(text); continue; }
        const source=locateV3(ref,turn,session);
        const copy=source?.retrieval==="exa";
        const b=action(ref.label+(copy?" · 网页副本":""),()=>openSource(source),"cite");
        b.title="核对第 "+ref.turn+" 轮依据"; parent.append(b);
      }
    }
  }
}

const outcomes={answered:"已审查",partial:"已审查 · 部分信息",clarification:"已审查 · 需要补充",unavailable:"本轮未完成"};
export function renderV3(session,trial=false,feedback=null) {
  const fragment=document.createDocumentFragment();
  for (const t of session.turns.filter(t=>t.task_id===session.active_task)) {
    const r=t.result;
    const article=el("article");
    const q=el("div",t.message,"question");
    if (t.mode!=="normal") q.append(el("small",MODES[t.mode]));
    if (t.materials.length) q.append(action("查看材料 · "+t.materials.length,
      ()=>detail("第 "+t.number+" 轮材料",...t.materials.map(showMaterial)),"cite"));
    const heading=el("div","","answer-title"), logo=el("img");
    logo.src="/mark.svg"; logo.alt="";
    const approved=r.review?.decision==="approve" && r.outcome!=="unavailable" && !!r.answer?.trim();
    heading.append(logo,"订阅有数",el("span",t.demo?"本机演练":t.model,"badge"),
      el("span",approved ? outcomes[r.outcome] || "已审查" : outcomes.unavailable,"badge"));
    article.append(q,heading);
    if (approved) {
      article.append(renderAnswer(t,session));
      if (r.calculations?.length) {
        const math=group((trial ? "试用服务器计算" : "本机计算")+" · "+r.calculations.length+" 个算式");
        for (const item of r.calculations) math.append(el("p",item.expression+" = "+item.value));
        article.append(math);
      }
      if (r.review.scope==="excerpt")
        article.append(el("p","这里只显示审查确认可以独立成立的段落，未获核准的内容已省略。","gap"));
    } else article.append(el("p",r.review?.decision==="unavailable" && r.outcome==="unavailable" && r.answer?.trim() ?
      r.answer : "本轮未取得可核验的答复。可查看原材料后重新预览。","gap"));
    const pages=t.sources.filter(s=>s.kind==="web");
    if (pages.length) {
      const links=group("已读取网页 · "+pages.length);
      for (const page of pages) links.append(action(page.label+(page.retrieval==="exa"?" · 网页副本":""),()=>openSource(page),"cite"));
      article.append(links);
    }
    const edits=session.events.filter(e=>e.task_id===t.task_id && e.action==="correct");
    if (edits.some(e=>e.active && e.at>t.captured_at && r.citations?.some(c=>c.source_id===e.source_id)))
      article.append(el("p","引用的原件已有用户更正，当前显示的是历史答复。","gap"));
    if (edits.some(e=>!e.active && r.citations?.some(c=>c.source_id===e.id)))
      article.append(el("p","答复引用的用户更正已撤回。","gap"));
    if (approved && r.incomplete_sources) {
      const entries=[["unread","未读取"],["partial","只读了部分"],["truncated","网页正文截断"]];
      const info=entries.filter(([key])=>r.incomplete_sources[key]?.length)
        .map(([key,label])=>label+" "+r.incomplete_sources[key].join("、"));
      if (info.length)
        article.append(el("p","材料读取范围 · "+info.join(" · ")+"。需要核对这些内容时，可单独选取相应材料。","gap"));
    }
    if (r.memory_status==="skipped")
      article.append(el("p","本轮记忆未更新。下次可选中原始材料继续。","gap"));
    if (r.memory_changes?.summary==="stale")
      article.append(el("p","上次摘要本轮未刷新，已停止自动携带。可在记忆中查看。","gap"));
    const u=r.usage;
    if (u) article.append(el("small",[
      "第 "+t.number+" 轮",(t.demo?"模拟请求 ":"模型请求 ")+(u.calls??u.model_calls)+" 次",
      u.usage_missing?"用量未完整返回":u.total_tokens!=null?u.total_tokens+" tokens":null,
      "网页请求 "+(u.web?.http??u.web_requests??0)+" 次",
      u.elapsed_seconds!=null?u.elapsed_seconds+" 秒":null
    ].filter(Boolean).join(" · "),"meta"));
    if (feedback) article.append(feedback(session.id,t.number,approved));
    fragment.append(article);
  }
  $("turns").replaceChildren(fragment);
}
