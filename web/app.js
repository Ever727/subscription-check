import { setupModels } from "./models.js";
import { initGuest, guestControls, guestFiles, guestResponse } from "./guest.js";
import { $, action, decision, el, icon, setupDialog, EMPTY_SCOPE,
  draftBody, scopeLabel, scopeFrom, withoutWeb } from "./ui.js";
import { editImage, previewDialog } from "./privacy.js";
import { encode, processFiles } from "./documents.js";
import { renderLegacy, detail } from "./turns.js";
import { currentTurns, memoryDialog, pickTask, renderV3, showChanges, taskLabel, taskOf } from "./v3.js";

const form = $("composer");
const field = name => form.elements.namedItem(name);
let config, cloud, session, job = null, busy = false, demo = true;
let drafts = [], urls = [], scope = {...EMPTY_SCOPE}, generation = new AbortController();
let idleTimer, autoWeb = true, materialsOnly = false;
const canSearch = () => !demo && !config?.trial && config?.allow_web !== false;
const autoSearch = () => canSearch() && autoWeb && !materialsOnly && !scope.web;
const onServer = () => config?.trial || config?.public_trial;
const hasInput = () => !!($("message").value.trim() || drafts.length);
const autoSaved = () => session?.saved || config?.autosave && !session?.temporary;
const activeTurns = () => session && !session.legacy ?
  session.turns.filter(t=>t.task_id===session.active_task) : session?.turns || [];
for (const node of document.querySelectorAll("[data-icon]")) node.prepend(icon(node.dataset.icon));
for (const button of document.querySelectorAll("[data-close]")) button.onclick = () => button.closest("dialog").close();

async function api(path, body) {
  if (cloud?.ended) throw new DOMException("试用已结束","AbortError");
  let response;
  try {
    response = await fetch("/api/" + path, body === undefined ? {cache:"no-store"} :
      {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
  } catch {
    throw Error("无法连接服务，请检查连接。不会自动重新提交。");
  }
  const value = await response.json();
  if (cloud?.ended) throw new DOMException("试用已结束","AbortError");
  guestResponse(path,response.status,value);
  cloud?.response(path,response.status,value);
  if (!response.ok) throw Object.assign(Error(value.error || "操作未完成。"),{status:response.status});
  return value;
}
const target = () => ({id:session.id,revision:session.revision});
function status(text="",node=$("error")) {
  node.textContent = text;
  node.hidden = !text;
}
function report(e) {
  if (e.name !== "AbortError") status(e.message);
}
function menu(open) {
  $("rail").classList.toggle("open",open);
  $("screen").hidden = !open;
  if (open) $("close-menu").focus();
}
$("menu").onclick = ()=>menu(true);
$("screen").onclick = $("close-menu").onclick = ()=>menu(false);
window.addEventListener("keydown",e=>{ if (e.key === "Escape") menu(false); });

async function locked(fn) {
  if (busy || job) return;
  busy = true; status(); controls();
  try { await fn(); }
  catch(e) { report(e); }
  finally { busy = false; status("",$("local-state")); controls(); }
}

function controls() {
  if (cloud?.ended) return;
  const disabled = busy || !!job || !session;
  const saved = !!session?.saved, old = !!session?.legacy, hasTurns = !!activeTurns().length;
  for (const input of form.elements) input.disabled = disabled || old;
  $("send").disabled = disabled || old || !hasInput();
  $("engine").disabled = $("settings").disabled = disabled;
  $("new").disabled = $("new-private").disabled = busy || !!job || !config;
  $("new-private").hidden = onServer() || !config?.autosave;
  const engine = "V3 · " + (demo ? "本机演练" : config.provider_label);
  $("engine").replaceChildren(icon(demo ? "monitor" : "globe"), engine, icon("down"));
  $("engine").classList.toggle("live",!demo);
  $("storage").disabled = !session;
  $("storage").replaceChildren(icon(autoSaved() ? "bookmark":"clock"),saved ? "已保存" : autoSaved() ? "自动保存" : "临时会话");
  $("storage").title = autoSaved() ? "分析完成后自动保存至本机" : "临时会话 · 空闲 60 分钟清除 · 50 MiB 上限";
  $("save").hidden = !!autoSaved();
  $("end").hidden = !session?.turns?.length && !job;
  $("save").disabled = disabled || !session?.turns.length;
  $("end").disabled = busy || !session;
  $("end").replaceChildren(icon("trash"),saved ? "删除会话" : "结束并清除");
  $("end").title = saved ? "删除会话" : "结束并清除";
  for (const b of $("sessions").querySelectorAll("button")) b.disabled = disabled;
  const empty = !hasTurns && !job;
  $("workspace").classList.toggle("empty",empty);
  $("welcome").hidden = !empty;
  $("feed").hidden = empty;
  $("running").hidden = !job;
  $("example").hidden = !empty || !demo || old;
  $("example").disabled = disabled;
  $("examples").hidden = !empty || demo || old || disabled || !!config?.trial && !config.remaining_turns;
  $("v3-tools").hidden = !session || old || !!job;
  if (!$("v3-tools").hidden) {
    $("task-picker").querySelector("span").textContent = taskLabel(taskOf(session));
    $("continue-example").hidden = !demo || activeTurns().length!==1 || !activeTurns()[0].demo;
    for (const b of $("v3-tools").querySelectorAll("button")) b.disabled=disabled;
  }
  form.hidden = !!job || old;
  let hint = autoSaved() ? "每轮完成后自动保存至本机，可随时删除。" : "临时会话 · 空闲 60 分钟清除 · 累计材料上限 50 MiB";
  if (demo) hint = "本机演练使用固定示例，不联网，不计费。" +
    (config?.demo_only ? "" : "分析自己的问题请切换到 " + (config?.provider_label || "DeepSeek") + "。");
  $("helper").textContent = old ? "旧版记录只供查阅，请新建会话继续。" : job ? "" : hint;
  $("message").placeholder = hasTurns ? "继续追问，或补充新的材料…" : "输入你的问题，或粘贴一段订阅条款…";
  $("same").hidden = $("later").hidden = $("mode").value !== "after";
  $("scope").setAttribute("aria-pressed",String(scope.web || autoSearch()));
  $("scope").replaceChildren(icon("globe"),scope.web ? "可联网" : autoSearch() ? "按需联网" : "范围");
  $("scope-summary").textContent = [scopeLabel(scope),...(scope.web ? scope.topics : [])].filter(Boolean).join(" · ");
  $("scope-summary").hidden = demo || !$("scope-summary").textContent;
  guestControls(config);
  cloud?.controls(disabled);
}

function refreshSelection() {
  const selection = [...$("history-list").querySelectorAll("[name=selected_turn]:checked")].map(x=>Number(x.value));
  for (const row of $("history-list").querySelectorAll(".selected-change")) row.hidden=!selection.includes(Number(row.dataset.turn));
  $("history-selection").querySelector("summary").textContent = "本轮携带历史材料 · " +
    (selection.length ? "已选 " + selection.length + " 轮" : "未选择");
}
function renderSelection(preserve=false) {
  const box = $("history-selection"), list = $("history-list");
  const checks = new Map();
  if (preserve) {
    for (const input of list.querySelectorAll("input"))
      checks.set(input.name+input.value,input.checked);
  }
  list.replaceChildren();
  const choices = currentTurns(session,demo,scope,config.recipient,config.model,config.custom_id);
  box.hidden = !choices.length;
  box.open = !box.hidden && preserve && box.open;
  for (const turn of choices) {
    const row = el("label","","tick"), check = el("input");
    check.type = "checkbox"; check.name = "selected_turn"; check.value = turn.number;
    check.checked = choices.slice(-2).includes(turn);
    const title = "第 " + turn.number + " 轮 · " + turn.materials.length + " 份附件 · " + turn.message.slice(0,100);
    row.append(check,el("span",title));
    list.append(row);
  }
  if (choices.length) showChanges(list,session,[]);
  for (const input of list.querySelectorAll("input"))
    input.checked=checks.get(input.name+input.value) ?? input.checked;
  refreshSelection();
}
$("history-list").onchange = refreshSelection;
$("message").oninput = ()=>{
  $("send").disabled = !!job || busy || !hasInput();
  guestControls(config);
  cloud?.checkSend();
};
$("message").onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!$("send").disabled) form.requestSubmit();
  }
};
$("mode").onchange = ()=>{
  field("same").checked = field("later").checked = false;
  controls();
};
$("example").onclick = $("continue-example").onclick = ()=>locked(async()=>{
  const step=config.demo_steps[activeTurns().length?1:0];
  if ((drafts.length || $("message").value.trim()) &&
      !await confirm("载入演练材料？","当前尚未提交的草稿和附件将被替换。","载入")) return;
  clearDraft(); scope = {...EMPTY_SCOPE};
  $("message").value=step.message;
  files([{file:new File([step.material],"attachment.txt",{type:"text/plain"})}]);
  renderSelection();
});

function files(next) {
  drafts = next;
  for (const url of urls) URL.revokeObjectURL(url);
  urls = [];
  $("attachments").replaceChildren();
  for (const [i,item] of drafts.entries()) {
    const box = el("div","","attachment");
    if (item.file.type === "image/png") {
      const img = el("img");
      img.alt = "处理后缩略图"; img.src = URL.createObjectURL(item.file); urls.push(img.src);
      const open = action(item.page ? "第 " + item.page + " 页" : "处理后预览",
        ()=>detail(img.alt, img.cloneNode()));
      const edit = action("继续遮盖",()=>locked(async()=>{
        const updated = await editImage(item.file,generation.signal,item.page);
        if (updated) files(drafts.map(x=>x===item?{...item,file:updated}:x));
      }));
      box.append(img,open,edit);
    } else box.append(el("span","材料 " + (i+1) + " · " + item.file.name.split(".").at(-1).toUpperCase()));
    const remove = action("",()=>{files(drafts.filter(x=>x!==item));controls();},"icon-only");
    remove.append(icon("x")); remove.setAttribute("aria-label","移除材料 " + (i+1));
    box.append(remove);
    $("attachments").append(box);
  }
}
$("attach").onclick = ()=>$("upload").click();
function addFiles(list) {
  const chosen = [...list];
  if (!chosen.length) return;
  locked(async()=>{
    guestFiles(config,chosen,drafts);
    status("正在浏览器中处理材料…",$("local-state"));
    const next=await processFiles(chosen,drafts,generation.signal);
    cloud?.validateFiles(next);
    files(next);
  });
}
$("upload").onchange = e=>{ addFiles(e.target.files); e.target.value = ""; };
$("message").onpaste = e=>{
  if (e.clipboardData.files.length) { e.preventDefault(); addFiles(e.clipboardData.files); }
};

function confirm(title,text,label,warn=false) {
  const d = $("confirm");
  setupDialog(d,title);
  const buttons = el("div","","actions");
  buttons.append(action("取消",()=>d.close()),action(label,()=>d.close("yes"),warn?"danger":"solid"));
  d.append(el("p",text),buttons);
  return decision(d).then(value=>value==="yes");
}
$("storage").onclick = $("privacy").onclick = ()=>detail("隐私与存储",
  el("p","新会话在首轮分析完成后自动保存，刷新或重启后仍能从历史继续。需要避免落盘时，请从侧栏选择临时会话。"),
  el("p","临时会话空闲 60 分钟、离开会话或关闭服务后清除，材料最多 50 MiB。可手动保存。删除会话会清除本机记录和附件。"),
  el("p","截图和 PDF 在本机遮盖后再加入材料。文字与文档请先自行去除敏感信息。"),
  el("p","停止分析或本机删除不会撤回已发给服务商的内容。"));
async function listSessions() {
  const {conversations} = await api("conversations");
  $("sessions").replaceChildren();
  if (!conversations.length) $("sessions").append(el("p","暂无保存记录"));
  for (const row of conversations) {
    const b = action("",()=>openSession(row.id));
    b.title = row.title;
    b.append(icon("chat"),el("span",row.title));
    if (row.id===session?.id) b.setAttribute("aria-current","true");
    $("sessions").append(b);
  }
}
function clearDraft() { form.reset(); files([]); materialsOnly = false; }
function reset() {
  generation.abort(); generation = new AbortController();
  clearTimeout(idleTimer);
  job = null; session = null;
  clearDraft(); scope = {...EMPTY_SCOPE};
  renderSelection();
  $("turns").replaceChildren();
  $("events").replaceChildren();
  $("approval").replaceChildren();
  $("pending-text").textContent = "";
  $("stage").textContent = "";
}
function scheduleExpiry() {
  clearTimeout(idleTimer);
  if (autoSaved()) return;
  idleTimer = setTimeout(()=>{
    if (!session || session.saved || job) return;
    for (const d of document.querySelectorAll("dialog[open]")) d.close();
    reset(); controls();
    api("new",{temporary:true}).then(fresh=>{ session=fresh; controls(); scheduleExpiry(); }).catch(report);
    status("临时会话已空闲 60 分钟，已清除。");
  },60*60*1000);
}
function display(next, preserve=false) {
  session = next;
  const url = new URL(location.href);
  if (session.saved && !onServer()) url.searchParams.set("chat",session.id);
  else url.searchParams.delete("chat");
  history.replaceState(null,"",url);
  scheduleExpiry();
  if (next.legacy) renderLegacy(next.turns);
  else renderV3(session,onServer(),cloud?.feedback);
  renderSelection(preserve);
  controls();
  const feed = $("feed"), latest = $("turns").lastElementChild;
  // Read the beginning of a long reply, without jumping past its first claim.
  if (latest) feed.scrollTop += latest.getBoundingClientRect().top - feed.getBoundingClientRect().top - 12;
}
function openSession(id,temporary=false) {
  menu(false);
  return locked(async()=>{
    if (session?.id === id && id) return;
    if (session) {
      const pending = drafts.length || $("message").value.trim() || (!session.saved && session.turns.length);
      if (pending && !await confirm("离开当前会话？",autoSaved() ? "未发送的草稿会被清除。" : "未发送的草稿和临时会话中的材料、分析记录将清除。","继续",true)) return;
      await api("end",target()).catch(e=>{if(e.status !== 404) throw e;});
    }
    reset();
    let next;
    try {
      next = id ? await api("conversations/"+encodeURIComponent(id)) : await api("new",temporary ? {temporary:true} : {});
    } catch (e) {
      if (!id || e.status !== 404) throw e;
      next = await api("new",{});
      status("找不到这段历史会话，已打开新对话。");
    }
    if (next.turns.length && !next.legacy) {
      const last=next.turns.findLast(t=>t.task_id===next.active_task);
      if (last) {
        demo = !onServer() && (last.demo || config.demo_only || !config.has_key);
      }
    }
    display(next); await listSessions();
  });
}
$("new").onclick = ()=>openSession();
$("new-private").onclick = ()=>openSession(null,true);
$("task-picker").onclick = ()=>locked(async()=>{
  const signal=generation.signal;
  const selection=await pickTask(session,signal);
  if (!selection) return;
  if ((drafts.length || $("message").value.trim()) &&
      !await confirm("切换任务？","未提交的草稿和附件将清除，历史记录仍留在原任务。","切换")) return;
  signal.throwIfAborted();
  const next=await api("task/select",{...target(),...selection});
  signal.throwIfAborted();
  clearDraft();
  const task=taskOf(next);
  if (task.demo!==undefined) demo = !onServer() && (task.demo || config.demo_only || !config.has_key);
  scope = {...EMPTY_SCOPE};
  display(next);
});
$("memory").onclick = ()=>locked(async()=>{
  const signal=generation.signal;
  const proposal=await memoryDialog(session,signal,onServer());
  if (!proposal) return;
  const {action,old,new:value,basis,source_id}=proposal;
  const task=taskOf(session);
  const description=action==="correct" ?
    ["原件 "+source_id+(proposal.region ? " · "+proposal.region : " · 第 "+(proposal.offset+1)+" 字"),
      "原值 · "+old,"新值 · "+value,"依据 · "+basis,
      "确认后写入"+(onServer() ? "试用服务器内存" : "本机")+"，旧值将不再随原件发出。"].join("\n") :
    action==="dismiss_questions" ? "移除这一轮列出的待核事项，保留历史答复与原件。原任务摘要将失效。" :
    action==="revoke" ? "撤回后，原件中的旧值可以再次用于核对。" :
      "此条记忆不再自动带入。历史答复与原件保留，仍可手动选择原件。";
  const label={correct:"确认更正",revoke:"撤回更正",withdraw:"停用记忆",dismiss_questions:"移除待核事项"}[action];
  if (!await confirm(label+"？",description,label)) return;
  signal.throwIfAborted();
  const next=await api("memory/change",{...target(),task_id:task.id,task_revision:task.revision,...proposal});
  signal.throwIfAborted();
  display(next,true);
  if (!$("history-selection").hidden) $("history-selection").open=true;
});
$("save").onclick = ()=>locked(async()=>{
  if (!await confirm("保存本次会话？","当前已提交的材料、证据、分析结果和本会话的后续轮次将保存在本机。","保存到本机")) return;
  display(await api("save",target()),true); await listSessions();
});
$("end").onclick = async()=>{
  const saved = session.saved, id=session.id;
  const ok = await confirm(saved?"删除已保存的会话？":onServer()?"结束并清除试用会话？":"结束并清除临时会话？",
    onServer() ? "试用服务器内存中的材料和分析记录将清除，进行中的任务会停止。此操作无法撤回已发送的内容。" :
      "本机材料、附件和分析记录将清除，进行中的任务会停止。此操作无法撤回已发送的内容。",saved?"删除会话":"结束并清除",true);
  if (!ok || session?.id !== id) return;
  busy = true; controls();
  try {
    await api(saved?"delete":"end",target()).catch(e=>{if(e.status!==404)throw e;});
    reset(); status(); display(await api("new",{})); await listSessions();
  } catch(e) { report(e); }
  finally { busy=false; controls(); }
};

const setup = $("setup"), setupBox = $("settings-box");
function keyOptions() {
  $("credential").hidden = setup.elements.provider.value !== "live" || !!config.custom_id;
  $("key-note").textContent = config.has_key ? "本机已配置密钥。可留空沿用，或输入新密钥替换。" :
    "密钥只交给本机服务，在进程内存中使用。关闭服务后需重新配置。";
  $("forget").hidden = !config.has_key;
}
$("settings").onclick = $("engine").onclick = ()=>{
  menu(false);
  setup.reset(); status("",setup.querySelector(".notice"));
  setup.elements.provider.value = demo ? "demo":"live";
  setup.querySelector('[value="live"]').disabled = config.demo_only;
  $("provider-note").textContent = config.demo_only ? "当前服务仅支持本机演练。" :
    config.model + " · 真实模型调用可能产生费用，每轮发送前单独确认。";
  keyOptions(); setupBox.showModal();
};
setupBox.onclose = ()=>setup.reset();
setup.onchange = keyOptions;
function chooseMode(value) {
  if (demo !== value) {
    demo = value;
    scope = {...EMPTY_SCOPE};
    field("same").checked = field("later").checked = false;
    renderSelection();
  }
  controls();
}
$("forget").onclick = async()=>{
  if (!await confirm("清除本机密钥？","本机服务不会继续使用当前密钥。","清除并回到演练",true)) return;
  try {
    config = await api("key",{key:""});
    chooseMode(true); setupBox.close();
  } catch(e){ status(e.message,setup.querySelector(".notice")); }
};
setup.onsubmit = async e=>{
  e.preventDefault();
  const next = setup.elements.provider.value === "demo";
  e.submitter.disabled = true;
  try {
    if (!next) {
      const key = setup.elements.key.value.trim();
      if (key && !config.custom_id) config = await api("key",{key});
      if (!config.has_key) throw Error("请先输入密钥。");
    }
    if (setupBox.open) { chooseMode(next); setupBox.close(); }
  } catch(error) { status(error.message,setup.querySelector(".notice")); }
  finally { setup.elements.key.value = ""; e.submitter.disabled = false; }
};

const scopeForm = $("scope-form");
function syncScopeOptions() {
  const manual = scopeForm.elements.web.checked;
  $("web-options").hidden = !manual;
  scopeForm.elements.auto.disabled = manual || !canSearch();
  $("auto-option").hidden = $("auto-help").hidden = scopeForm.elements.auto.disabled;
}
$("scope").onclick = ()=>{
  for (const [key,value] of Object.entries(scope)) {
    const input = scopeForm.elements.namedItem(key);
    if (!input) continue;
    if (key === "web") input.checked = value;
    else input.value = Array.isArray(value) ? value.join("，") : value;
  }
  status("",scopeForm.querySelector(".notice"));
  scopeForm.elements.auto.checked = autoWeb && !materialsOnly;
  $("manual-option").hidden = !canSearch();
  scopeForm.elements.web.disabled = !canSearch();
  $("scope-demo").hidden = !demo;
  syncScopeOptions();
  $("scope-box").showModal();
};
scopeForm.elements.web.onchange = syncScopeOptions;
scopeForm.onsubmit = e=>{
  e.preventDefault();
  try {
    scope = scopeFrom(new FormData(scopeForm),!canSearch());
    if (scope.web || scopeForm.elements.auto.checked) materialsOnly = false;
    if (canSearch() && !scope.web && !materialsOnly) autoWeb = scopeForm.elements.auto.checked;
    renderSelection(true);
    $("scope-box").close(); controls();
  } catch(error) { status(error.message,scopeForm.querySelector(".notice")); }
};

function showProgress(jobId,data) {
  $("stage").textContent = data.message || "正在分析…";
  $("events").replaceChildren(...data.events.map(row=>el("li",row.message+" · "+row.seconds+" 秒")));
  const holder = $("approval");
  const req = data.approval;
  if (!req) { holder.replaceChildren(); delete holder.dataset.pending; return; }
  if (holder.dataset.pending === req.id) return;
  holder.dataset.pending = req.id;
  const approve = async allow=>{
    for (const button of holder.querySelectorAll("button")) button.disabled = true;
    try {
      await api("approve",{job_id:jobId,approval_id:req.id,allow});
      // Polling may already have displayed the next request for this job.
      if (job === jobId && holder.dataset.pending === req.id) holder.replaceChildren();
    } catch(e) {
      if (job === jobId && holder.dataset.pending === req.id) { delete holder.dataset.pending; report(e); }
    }
  };
  const buttons = el("div","","actions");
  if (req.kind === "revision") {
    buttons.append(action("停止本轮",()=>approve(false)),action("允许修订和复审",()=>approve(true),"solid"));
    holder.replaceChildren(el("h3","允许追加模型请求？"),el("p",req.reason),el("p",req.value,"copy"),
      el("small","仅用本轮已选模型 " + jobModel + " 修订和复审，不再联网。追加请求可能产生额外费用。"));
  } else {
    const domain = req.kind === "domain", research = req.kind === "research";
    const title = domain ? "允许读取这个网站？" : research ? "允许模型搜索这些内容？" : "允许新增这次搜索？";
    buttons.append(action("拒绝并继续",()=>approve(false)),action(domain?"允许该域名":"允许本次查询",()=>approve(true),"solid"));
    holder.replaceChildren(el("h3",title),el("p",req.reason),el("p",req.value,"copy"),
      el("small",domain ? "本轮可继续读取此域名的公开页面，相关正文交给 " + jobModel + " 核对。" :
        "将以上搜索词发送给 " + jobSearch));
    if (research) holder.append(el("p","允许后可读取搜索结果中的网站，相关正文交给 " + jobModel +
      " 核对。若页面无法直接读取，可向 Exa 获取该结果页的正文副本。其他域名需另行确认。","note"));
  }
  holder.append(buttons);
  $("feed").scrollTop = $("feed").scrollHeight;
}
let jobSearch = "", jobModel = "";
async function poll(jobId) {
  while (job === jobId) {
    let data;
    try {
      data = await api("jobs/"+encodeURIComponent(jobId));
    } catch(e) {
      if (job !== jobId) return;
      if (e.status === 404 || e.status === 401) {
        job = null; controls(); report(e);
      } else {
        $("stage").textContent = "暂时无法读取进度";
        $("events").replaceChildren(action("重新查看进度",()=>poll(jobId)));
      }
      return;
    }
    if (job !== jobId) return;
    showProgress(jobId,data);
    if (["complete","cancelled","error"].includes(data.status)) {
      job = null;
      $("pending-text").textContent = "";
      if (data.status === "complete") {
        clearDraft();
        // Historical scope travels through selected turns only. Never copy
        // it into a new request as if the visitor had typed these fields.
        scope = {...EMPTY_SCOPE};
        display(data.result);
        if (session.saved) await listSessions().catch(report);
      } else {
        status(data.message || "分析已停止。草稿已保留。");
        controls(); scheduleExpiry();
      }
      return;
    }
    await new Promise(resolve=>setTimeout(resolve,500));
  }
}
$("stop").onclick = async()=>{
  const id = job;
  $("stop").disabled = true;
  try { await api("cancel",{job_id:id}); if (job===id) $("stage").textContent = "正在停止…"; }
  catch(e) { if (job===id) { report(e); $("stop").disabled = false; } }
};

form.onsubmit = e=>{
  e.preventDefault();
  if (!hasInput()) return;
  const data = new FormData(form);
  locked(async()=>{
    cloud?.validateFiles(drafts);
    const body = draftBody(session,data,scope,demo,drafts.length > 0);
    body.auto_web = autoSearch();
    const signal = generation.signal;
    body.attachments = await Promise.all(drafts.map(encode));
    signal.throwIfAborted();
    let renewed = false;
    while (true) {
      status(onServer() ? "正在将本轮材料提交到试用服务器生成预览…" : "正在本机准备预览…",$("local-state"));
      let p;
      try {
        p = await api("preview",body);
      } catch (error) {
        // An empty unsaved tab can outlive the service's in-memory session.
        // Never recreate a deleted conversation or repeat a model request.
        if (error.status!==404 || renewed || onServer() || session.saved || !autoSaved() ||
            session.revision!==0 || session.turns.length || !session.id) throw error;
        signal.throwIfAborted();
        renewed = true;
        const fresh = await api("new",{});
        signal.throwIfAborted();
        display(fresh);
        Object.assign(body, target(), {task_id:fresh.active_task,task_revision:taskOf(fresh).revision});
        continue;
      }
      scheduleExpiry();
      let choice;
      try {
        cloud?.validatePreview(p);
        choice = await previewDialog(p,session.saved,signal);
      } finally {
        if (choice !== "send") await api("discard",{id:p.id,preview_id:p.preview_id});
      }
      signal.throwIfAborted();
      if (choice === "expired") throw Error("预览已过期，请重新核对后发送。");
      if (choice === "narrow") {
        materialsOnly = true;
        body.auto_web = false;
        body.scope = scope = withoutWeb(scope);
        continue;
      }
      if (choice !== "send") return;
      const started = await api("start",{id:p.id,revision:p.revision,preview_id:p.preview_id,consent:true});
      signal.throwIfAborted();
      job = started.job_id;
      jobSearch = p.search_recipient;
      jobModel = p.model;
      clearTimeout(idleTimer);
      $("pending-text").textContent = p.message;
      $("stage").textContent = "已提交本轮分析";
      $("events").replaceChildren(); $("approval").replaceChildren();
      delete $("approval").dataset.pending;
      $("stop").disabled = false;
      controls();
      $("feed").scrollTop = $("feed").scrollHeight;
      poll(job).catch(report);
      return;
    }
  });
};
try {
  config = await api("config");
  const updateProvider = () => {
    $("provider-name").textContent = config.provider_label;
    $("key-label").textContent = config.provider_label+" API Key";
  };
  updateProvider();
  if (config.public_trial) {
    demo = false;
    const { initPublic } = await import("./public.js");
    cloud = initPublic(config,api,()=>menu(false),confirm,report,reset,()=>{
      scope = {...EMPTY_SCOPE};
      field("same").checked = field("later").checked = false;
      renderSelection();
      controls();
    });
  } else if (config.trial) {
    demo = false;
    initGuest(config,api,report,controls);
  } else {
    demo = config.demo_only || !config.has_key || !config.models_enabled;
    setupModels(config,api,next=>{
      config = next;
      scope = {...EMPTY_SCOPE};
      field("same").checked = field("later").checked = false;
      updateProvider();
      chooseMode(!next.has_key);
      renderSelection();
    });
  }
  const selected = new URL(location.href).searchParams.get("chat");
  await openSession(!onServer() && /^[a-f0-9]{32}$/.test(selected || "") ? selected : null);
  if (!config.demo_only) {
    const response = await fetch("/examples.json");
    if (response.ok) for (const example of await response.json()) {
      const button = action(example.label,()=>locked(async()=>{
        if (drafts.length || $("message").value.trim()) {
          if (!await confirm("载入示例？","将替换未发送的草稿和附件。","载入")) return;
        }
        clearDraft();
        $("message").value=example.message;
        $("message").focus();
      }));
      $("examples").append(button);
    }
  }
} catch(e) { report(e); }
